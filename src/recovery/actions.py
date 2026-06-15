from __future__ import annotations

from typing import Any, Dict, Tuple, List

import paramiko

# Cisco SSH (Netmiko)
try:
    from netmiko import ConnectHandler
except Exception:
    ConnectHandler = None


def _platform_from_ssh(ssh_cfg: Dict[str, Any]) -> str:
    return (ssh_cfg.get("platform") or ssh_cfg.get("netmiko_type") or "").strip().lower()


def _is_cisco(platform: str) -> bool:
    p = (platform or "").lower()
    return ("cisco" in p) or p in ("ios", "iosxe", "ios-xe", "cisco_ios", "cisco_xe")


def _is_linux(platform: str) -> bool:
    p = (platform or "").lower()
    return p in ("linux", "ubuntu", "debian", "centos", "rhel", "fedora", "alpine")


def _needs_pty(command: str) -> bool:
    c = (command or "").strip()
    return c.startswith("sudo ")


def _sudo_no_prompt(command: str) -> str:
    c = (command or "").strip()
    if c.startswith("sudo -n "):
        return c
    if c.startswith("sudo "):
        return "sudo -n " + c[len("sudo "):]
    return c


def _linux_run(ssh_cfg: Dict[str, Any], command: str, timeout: int = 20) -> Tuple[bool, str]:
    host = ssh_cfg.get("host") or ssh_cfg.get("ip")
    user = ssh_cfg.get("username") or ssh_cfg.get("user")
    pwd = ssh_cfg.get("password")
    port = int(ssh_cfg.get("port", 22))

    if not host or not user:
        return False, "Linux SSH missing host/username in ssh config"

    command = _sudo_no_prompt(command)

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())

    try:
        client.connect(
            hostname=host,
            port=port,
            username=user,
            password=pwd,
            look_for_keys=False,
            allow_agent=False,
            timeout=timeout,
            auth_timeout=timeout,
            banner_timeout=timeout,
        )

        cmd = f"bash -lc {command!r}"
        get_pty = _needs_pty(command)

        stdin, stdout, stderr = client.exec_command(cmd, timeout=timeout, get_pty=get_pty)

        out = stdout.read().decode(errors="ignore").strip()
        err = stderr.read().decode(errors="ignore").strip()
        rc = stdout.channel.recv_exit_status()

        if rc == 0:
            return True, out or "ok"

        if "sudo:" in err and ("a password is required" in err.lower() or "no tty" in err.lower()):
            hint = (
                "SUDO FAILED. Fix by allowing passwordless sudo for the needed command, e.g. via visudo:\n"
                "ubuntu ALL=(ALL) NOPASSWD: /bin/systemctl restart web8000\n"
                "Or avoid sudo in the command."
            )
            return False, (err + "\n" + hint).strip()

        return False, err or out or f"exit_code={rc}"

    except Exception as e:
        return False, f"linux ssh error: {e}"

    finally:
        try:
            client.close()
        except Exception:
            pass


def _linux_run_many(ssh_cfg: Dict[str, Any], commands: List[str], timeout: int = 25) -> Tuple[bool, str]:
    outs: List[str] = []
    for c in commands:
        c = (c or "").strip()
        if not c:
            continue
        ok, detail = _linux_run(ssh_cfg, c, timeout=timeout)
        outs.append(f"$ {c}\n{detail}")
        if not ok:
            return False, "\n\n".join(outs)
    return True, "\n\n".join(outs) if outs else "ok"


def _cisco_connect(ssh_cfg: Dict[str, Any]):
    if ConnectHandler is None:
        raise RuntimeError("netmiko is not installed. Install with: pip install netmiko")

    host = ssh_cfg.get("host") or ssh_cfg.get("ip")
    user = ssh_cfg.get("username") or ssh_cfg.get("user")
    pwd = ssh_cfg.get("password")
    port = int(ssh_cfg.get("port", 22))

    if not host or not user:
        raise RuntimeError("Cisco SSH missing host/username in ssh config")

    device_type = ssh_cfg.get("netmiko_type") or ssh_cfg.get("platform") or "cisco_ios"
    device_type = str(device_type).strip()

    return ConnectHandler(
        device_type=device_type,
        host=host,
        username=user,
        password=pwd,
        port=port,
        fast_cli=False,
    )


def _cisco_disable_paging(conn) -> None:
    try:
        conn.send_command_timing("terminal length 0")
    except Exception:
        pass


def _cisco_send_show(ssh_cfg: Dict[str, Any], commands: List[str]) -> Tuple[bool, str]:
    conn = None
    try:
        conn = _cisco_connect(ssh_cfg)
        _cisco_disable_paging(conn)

        output_all: List[str] = []
        for c in commands:
            c = (c or "").strip()
            if not c:
                continue
            out = conn.send_command_timing(c)
            output_all.append(f"{c}\n{out}".strip())

        return True, "\n\n".join(output_all).strip() or "ok"

    except Exception as e:
        return False, f"cisco show error: {e}"

    finally:
        if conn:
            try:
                conn.disconnect()
            except Exception:
                pass


def _cisco_config_commands(
    ssh_cfg: Dict[str, Any],
    commands: List[str],
    save: bool = False,
) -> Tuple[bool, str]:
    conn = None
    try:
        conn = _cisco_connect(ssh_cfg)
        _cisco_disable_paging(conn)

        cmds = [str(c).strip() for c in commands if str(c or "").strip()]
        if not cmds:
            return False, "no config commands provided"

        out = conn.send_config_set(cmds)

        if save:
            try:
                conn.save_config()
            except Exception:
                try:
                    conn.send_command_timing("write memory")
                except Exception:
                    pass

        return True, out.strip() or "ok"

    except Exception as e:
        return False, f"cisco config error: {e}"

    finally:
        if conn:
            try:
                conn.disconnect()
            except Exception:
                pass


def _cisco_exec_commands(ssh_cfg: Dict[str, Any], commands: List[str]) -> Tuple[bool, str]:
    return _cisco_send_show(ssh_cfg, commands)


def _cisco_no_shutdown(ssh_cfg: Dict[str, Any], interface_name: str) -> Tuple[bool, str]:
    return _cisco_config_commands(ssh_cfg, [f"interface {interface_name}", "no shutdown"], save=True)


def do_action(action: str, ssh_cfg: Dict[str, Any], params: Dict[str, Any], simulation: bool) -> Tuple[bool, str]:
    action = (action or "").strip().upper()
    params = params or {}

    if simulation:
        return True, f"SIMULATION: would run action={action} params={params}"

    platform = _platform_from_ssh(ssh_cfg) or "linux"
    is_cisco = _is_cisco(platform)
    is_linux = _is_linux(platform)

    # ---- Cisco actions ----
    if action == "NO_SHUTDOWN":
        if not is_cisco:
            return False, f"NO_SHUTDOWN is Cisco-only, but platform={platform}"
        iface = params.get("interface") or params.get("target_interface") or params.get("mgmt_interface") or params.get("target")
        if not iface:
            return False, "NO_SHUTDOWN needs params.interface (e.g. Ethernet0/0)"
        return _cisco_no_shutdown(ssh_cfg, str(iface).strip())

    if action == "LINK_FAILOVER":
        if not is_cisco:
            return False, f"LINK_FAILOVER is Cisco-only, but platform={platform}"
        commands = params.get("commands") or []
        if not isinstance(commands, list) or not commands:
            return False, "LINK_FAILOVER needs params.commands as a non-empty list"
        return _cisco_exec_commands(ssh_cfg, commands)

    if action == "CISCO_EXEC_COMMANDS":
        if not is_cisco:
            return False, f"CISCO_EXEC_COMMANDS is Cisco-only, but platform={platform}"
        commands = params.get("commands") or []
        if not isinstance(commands, list) or not commands:
            return False, "CISCO_EXEC_COMMANDS needs params.commands as a non-empty list"
        return _cisco_exec_commands(ssh_cfg, commands)

    if action == "CISCO_CONFIG_COMMANDS":
        if not is_cisco:
            return False, f"CISCO_CONFIG_COMMANDS is Cisco-only, but platform={platform}"
        commands = params.get("commands") or []
        if not isinstance(commands, list) or not commands:
            return False, "CISCO_CONFIG_COMMANDS needs params.commands as a non-empty list"
        save = bool(params.get("save", False))
        return _cisco_config_commands(ssh_cfg, commands, save=save)

    # ---- Linux actions ----
    if action == "RESTART_SERVICE":
        if not is_linux:
            return False, f"RESTART_SERVICE is Linux-only, but platform={platform}"
        svc = params.get("service") or params.get("service_name")
        if not svc:
            return False, "RESTART_SERVICE needs params.service (e.g. web8000)"
        return _linux_run(ssh_cfg, f"sudo systemctl restart {svc}")

    if action == "RUN_COMMAND":
        if not is_linux:
            return False, f"RUN_COMMAND is Linux-only, but platform={platform}"
        cmd = params.get("command")
        if not cmd:
            return False, "RUN_COMMAND needs params.command"
        return _linux_run(ssh_cfg, str(cmd))

    if action == "RUN_COMMANDS":
        if not is_linux:
            return False, f"RUN_COMMANDS is Linux-only, but platform={platform}"
        cmds = params.get("commands")
        if not isinstance(cmds, list) or not cmds:
            return False, "RUN_COMMANDS needs params.commands as list"
        return _linux_run_many(ssh_cfg, cmds)

    # ---- Alert only ----
    if action == "ALERT_ONLY":
        return False, "ALERT_ONLY: no remediation executed (logged only)"

    # ---- Escalation ----
    if action == "ESCALATE":
        return False, "ESCALATE: manual intervention required (logged)"

    return False, f"Unknown action: {action}"