from __future__ import annotations

from typing import Dict, Optional, List, Any
import re

import requests
from ping3 import ping

from .models import Device, CheckResult

# Paramiko for SSH checks (works with older Cisco SSH algorithms in EVE-NG)
import paramiko


def ping_check(ip: str, timeout: float = 1.0) -> CheckResult:
    try:
        rtt = ping(ip, timeout=timeout, unit="ms")
        if rtt is None:
            return CheckResult(ok=False, detail="ping timeout")
        return CheckResult(ok=True, detail=f"rtt_ms={round(rtt, 2)}")
    except Exception as e:
        return CheckResult(ok=False, detail=f"ping error: {e}")


def http_check(url: str, timeout: float = 5.0) -> CheckResult:
    try:
        resp = requests.get(url, timeout=timeout)
        ok = 200 <= resp.status_code < 300
        return CheckResult(ok=ok, detail=f"http_status={resp.status_code}")
    except Exception as e:
        return CheckResult(ok=False, detail=f"http error: {e}")


def _get_ssh_config(dev: Device) -> Optional[dict]:
    """
    Support different Device schemas without crashing.
    - Preferred: dev.ssh is a dict {host, port, username, password, platform/netmiko_type(optional)}
    - Fallback: dev has username/password attributes (some schemas)
    """
    ssh_cfg = getattr(dev, "ssh", None)
    if isinstance(ssh_cfg, dict) and ssh_cfg.get("host") and ssh_cfg.get("username"):
        # Fill defaults safely
        if "port" not in ssh_cfg:
            ssh_cfg["port"] = 22
        return ssh_cfg

    # Fallback: flat fields
    host = getattr(dev, "ip", None)
    username = getattr(dev, "username", None)
    password = getattr(dev, "password", None)
    port = getattr(dev, "port", 22)

    if host and username and password:
        return {"host": host, "port": port, "username": username, "password": password}

    return None


def _is_cisco_device(dev: Device, ssh_cfg: Optional[dict]) -> bool:
    """
    Best-effort Cisco detection:
    - ssh.platform or ssh.netmiko_type contains 'cisco'
    - OR device role is router
    """
    platform = ""
    if ssh_cfg:
        platform = str(ssh_cfg.get("platform") or ssh_cfg.get("netmiko_type") or "")
    role = str(getattr(dev, "role", "") or "")
    p = (platform + " " + role).lower()
    return ("cisco" in p) or (role.lower() == "router")


def _truncate_output(text: str, limit: int = 2000) -> str:
    text = (text or "").strip()
    if len(text) > limit:
        return text[:limit] + "\n... (truncated)"
    return text if text else "ok"


def ssh_exec_check(dev: Device, command: str, timeout: float = 8.0) -> CheckResult:
    """
    Runs a single SSH command and returns output in detail.
    Uses Paramiko exec_command (works fine for 'show ...' on Cisco IOS/IOL).
    If no SSH config exists for this device, returns ok=False with a clear message.
    """
    ssh_cfg = _get_ssh_config(dev)
    if not ssh_cfg:
        return CheckResult(ok=False, detail="ssh not configured on device")

    host = ssh_cfg.get("host", getattr(dev, "ip", None))
    port = int(ssh_cfg.get("port", 22))
    username = ssh_cfg["username"]
    password = ssh_cfg["password"]

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())

    try:
        client.connect(
            hostname=host,
            port=port,
            username=username,
            password=password,
            look_for_keys=False,
            allow_agent=False,
            timeout=timeout,
            banner_timeout=timeout,
            auth_timeout=timeout,
        )

        stdin, stdout, stderr = client.exec_command(command, timeout=timeout)
        out = stdout.read().decode(errors="ignore")
        err = stderr.read().decode(errors="ignore")

        out_s = (out or "").strip()
        err_s = (err or "").strip()

        # Some Cisco images may echo errors to stdout, so treat "invalid input" as failure.
        combined = (out_s + "\n" + err_s).strip()
        lower = combined.lower()

        if not combined:
            return CheckResult(ok=True, detail="ok")

        if (
            "% invalid input" in lower
            or "% incomplete command" in lower
            or "% ambiguous command" in lower
            or "unknown command" in lower
        ):
            return CheckResult(ok=False, detail=_truncate_output(combined))

        # If stderr has content and stdout empty -> likely failure
        if err_s and not out_s:
            return CheckResult(ok=False, detail=_truncate_output(err_s))

        return CheckResult(ok=True, detail=_truncate_output(out_s if out_s else combined))
    except Exception as e:
        return CheckResult(ok=False, detail=f"ssh error: {e}")
    finally:
        try:
            client.close()
        except Exception:
            pass


def cisco_ifbrief_check(dev: Device) -> CheckResult:
    """
    Collect 'show ip interface brief' output if SSH is available.
    Classifier can parse this later to detect INTERFACE_DOWN dynamically.
    """
    return ssh_exec_check(dev, "show ip interface brief")


def _read_cli_checks(dev: Device) -> List[dict]:
    """
    Support both:
      - dev.cli_checks: [ {name, command}, ... ]
      - dev.checks / dev.ssh_checks (if you used other naming)
    """
    for attr in ("cli_checks", "ssh_checks", "checks"):
        val = getattr(dev, attr, None)
        if isinstance(val, list):
            return [x for x in val if isinstance(x, dict)]
    return []


def run_checks(dev: Device) -> Dict[str, CheckResult]:
    """
    Returns a dict of check results:
      - device_ping
      - ssh (optional: whether SSH is reachable)
      - ifbrief (optional: 'show ip interface brief' output)
      - cli:<name> (optional: custom CLI checks from dev.cli_checks)
      - service:<name> (HTTP checks if configured)
    """
    results: Dict[str, CheckResult] = {}

    # 1) Ping reachability
    results["device_ping"] = ping_check(dev.ip)

    # 2) HTTP service checks (if any)
    for sc in getattr(dev, "service_checks", []) or []:
        if isinstance(sc, dict) and sc.get("type") == "http" and sc.get("url"):
            name = sc.get("name", "http_service")
            results[f"service:{name}"] = http_check(sc["url"])

    # 3) SSH + platform-based checks
    ssh_cfg = _get_ssh_config(dev)
    if not ssh_cfg:
        # keep keys predictable for dashboard
        results["ssh"] = CheckResult(ok=False, detail="ssh not configured on device")
        results["ifbrief"] = CheckResult(ok=False, detail="skipped: ssh not configured")
        return results

    is_cisco = _is_cisco_device(dev, ssh_cfg)

    # Use a simple command to validate SSH login
    ssh_cmd = "show clock" if is_cisco else "echo ok"
    results["ssh"] = ssh_exec_check(dev, ssh_cmd)

    if not results["ssh"].ok:
        results["ifbrief"] = CheckResult(ok=False, detail="skipped: ssh down")
        # still populate cli checks as skipped for clarity
        for chk in _read_cli_checks(dev):
            nm = chk.get("name") or "unnamed"
            results[f"cli:{nm}"] = CheckResult(ok=False, detail="skipped: ssh down")
        return results

    # 4) Cisco interface brief
    if is_cisco:
        results["ifbrief"] = cisco_ifbrief_check(dev)
    else:
        results["ifbrief"] = CheckResult(ok=False, detail="skipped: not cisco")

    # 5) Custom CLI checks (Cisco or Linux, any SSH device)
    for chk in _read_cli_checks(dev):
        name = chk.get("name") or "unnamed"
        cmd = chk.get("command")
        if not cmd:
            results[f"cli:{name}"] = CheckResult(ok=False, detail="invalid cli_check: missing command")
            continue
        results[f"cli:{name}"] = ssh_exec_check(dev, cmd)

    return results