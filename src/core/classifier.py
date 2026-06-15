from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from .models import Device, CheckResult


def _service_name_from_key(key: str) -> str:
    # key looks like "service:web"
    if ":" in key:
        return key.split(":", 1)[1].strip()
    return key.strip()


def _parse_cisco_ifbrief(output: str) -> List[Dict[str, str]]:
    """
    Parse Cisco 'show ip interface brief' output into a list of dicts:
    [
      {"interface": "Ethernet0/2", "ip": "192.168.136.10", "status": "up", "protocol": "up"}, ...
    ]

    Expected columns:
    Interface  IP-Address  OK?  Method  Status  Protocol
    Status can be "administratively down" (two words) so we join middle tokens.
    """
    rows: List[Dict[str, str]] = []
    if not output:
        return rows

    lines = [ln.rstrip() for ln in output.splitlines() if ln.strip()]
    if not lines:
        return rows

    # Find header
    start_idx = None
    for i, ln in enumerate(lines):
        if ln.lower().startswith("interface"):
            start_idx = i + 1
            break

    if start_idx is None:
        return rows

    for ln in lines[start_idx:]:
        parts = ln.split()
        if len(parts) < 6:
            continue

        iface = parts[0]
        ip = parts[1]
        protocol = parts[-1]
        status = " ".join(parts[4:-1])

        rows.append(
            {
                "interface": iface,
                "ip": ip,
                "status": status.lower(),
                "protocol": protocol.lower(),
            }
        )

    return rows


def _pick_down_interface(dev: Device, ifrows: List[Dict[str, str]]) -> Optional[Tuple[str, str]]:
    """
    Choose a down interface to heal, without hardcoding interface names.

    Heuristic:
      - Only consider interfaces with an assigned IP (ip != 'unassigned')
      - Only consider interfaces that are not up/up
      - Prefer non-mgmt interfaces first
    """
    if not ifrows:
        return None

    dev_ip = getattr(dev, "ip", None)

    candidates: List[Tuple[str, str]] = []
    mgmt_candidate: Optional[Tuple[str, str]] = None

    for r in ifrows:
        iface = (r.get("interface") or "").strip()
        ip = (r.get("ip") or "").strip()
        status = (r.get("status") or "").strip()
        proto = (r.get("protocol") or "").strip()

        if not iface:
            continue

        if ip.lower() == "unassigned":
            continue

        if status == "up" and proto == "up":
            continue

        detail = f"{iface} ip={ip} status={status} protocol={proto}"

        if dev_ip and ip == dev_ip:
            mgmt_candidate = (iface, detail)
        else:
            candidates.append((iface, detail))

    if candidates:
        return candidates[0]
    if mgmt_candidate:
        return mgmt_candidate
    return None


def _is_cli_ok(results: Dict[str, CheckResult], name: str) -> Optional[CheckResult]:
    """
    Helper to get a custom CLI check result.
    monitor.py stores them as "cli:<name>"
    """
    return results.get(f"cli:{name}")


def _parse_cisco_cpu_one_min(output: str) -> Optional[int]:
    """
    Parse Cisco 'show processes cpu' output and extract the 'one minute' CPU percent.

    Example line:
      CPU utilization for five seconds: 5%/0%; one minute: 12%; five minutes: 9%

    Returns: int percent (e.g., 12) or None if not found.
    """
    if not output:
        return None

    text = output.lower()
    key = "one minute:"
    idx = text.find(key)
    if idx == -1:
        return None

    after = text[idx + len(key):].strip()
    num = ""
    for ch in after:
        if ch.isdigit():
            num += ch
        else:
            break

    if not num:
        return None

    try:
        return int(num)
    except Exception:
        return None


def classify(dev: Device, results: Dict[str, CheckResult]) -> Optional[Dict[str, Any]]:
    """
    Convert check results into ONE fault dict or None if healthy.

    Fault dict format:
      {
        "fault_type": "...",
        "target": "...",
        "detail": "...",
        ... optional extra fields ...
      }
    """

    # 1) Device unreachable (ping)
    dp = results.get("device_ping")
    if dp and not dp.ok:
        return {
            "fault_type": "DEVICE_UNREACHABLE",
            "target": dev.name,
            "detail": dp.detail,
        }

    # 2) Service checks
    for k, v in results.items():
        if k.startswith("service:") and not v.ok:
            service_name = _service_name_from_key(k)
            return {
                "fault_type": "SERVICE_DOWN",
                "target": dev.name,
                "service_name": service_name,
                "detail": v.detail,
            }

    # 3) SSH check (optional)
    sshr = results.get("ssh")
    if sshr is not None and not sshr.ok:
        return {
            "fault_type": "SSH_UNREACHABLE",
            "target": dev.name,
            "detail": sshr.detail,
        }

    # 4) Custom CLI checks: DHCP disabled detection (FIXED - no false positives)
    dhcp_res = _is_cli_ok(results, "dhcp_disabled")
    if dhcp_res is not None:
        if not dhcp_res.ok:
            return {
                "fault_type": "CLI_CHECK_FAILED",
                "target": dev.name,
                "check_name": "dhcp_disabled",
                "detail": dhcp_res.detail,
            }

        out = (dhcp_res.detail or "").strip().lower()

        if "no service dhcp" in out:
            return {
                "fault_type": "DHCP_DISABLED",
                "target": dev.name,
                "detail": "DHCP service is disabled (found 'no service dhcp' in running-config)",
            }

    # 4.5) Custom CLI checks: Disk Full detection (Linux servers)
    disk_res = _is_cli_ok(results, "disk_usage_root")
    if disk_res is not None:
        if not disk_res.ok:
            return {
                "fault_type": "CLI_CHECK_FAILED",
                "target": dev.name,
                "check_name": "disk_usage_root",
                "detail": disk_res.detail,
            }

        out = (disk_res.detail or "").strip()
        try:
            parts = out.split()
            used_pct = int(parts[4].replace("%", ""))
            if used_pct >= 90:
                return {
                    "fault_type": "DISK_FULL",
                    "target": dev.name,
                    "detail": f"Disk usage high on /: {used_pct}%",
                    "used_percent": used_pct,
                }
        except Exception:
            pass

    # 4.8) Custom CLI checks: CPU High detection (Cisco switch/router)
    # In devices.yaml add:
    #   cli_checks:
    #     - name: cpu_usage
    #       command: "show processes cpu | include one minute"
    cpu_res = _is_cli_ok(results, "cpu_usage")
    if cpu_res is not None:
        if not cpu_res.ok:
            return {
                "fault_type": "CLI_CHECK_FAILED",
                "target": dev.name,
                "check_name": "cpu_usage",
                "detail": cpu_res.detail,
            }

        cpu_one_min = _parse_cisco_cpu_one_min(cpu_res.detail or "")
        if cpu_one_min is not None:
            # DEMO threshold (easy to trigger). Change to 70 for real usage.
            if cpu_one_min >= 10:
                return {
                    "fault_type": "CPU_HIGH",
                    "target": dev.name,
                    "detail": f"CPU high (1-min): {cpu_one_min}%",
                    "cpu_one_min": cpu_one_min,
                }

    # 5) Interface brief (Cisco) -> dynamic interface-down detection
    ifbr = results.get("ifbrief")
    if ifbr is not None and ifbr.ok:
        rows = _parse_cisco_ifbrief(ifbr.detail)
        pick = _pick_down_interface(dev, rows)
        if pick:
            iface, detail = pick
            return {
                "fault_type": "INTERFACE_DOWN",
                "target": iface,
                "device": dev.name,
                "detail": detail,
            }

    return None