from __future__ import annotations

from typing import List, Tuple
import paramiko


def run_ssh_commands(host: str, port: int, user: str, passwd: str, commands: List[str], timeout: int = 8) -> Tuple[bool, str]:
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        client.connect(hostname=host, port=port, username=user, password=passwd, timeout=timeout)
        outputs = []
        for cmd in commands:
            stdin, stdout, stderr = client.exec_command(cmd)
            out = stdout.read().decode(errors="ignore")
            err = stderr.read().decode(errors="ignore")
            outputs.append(f"$ {cmd}\n{out}{err}")
        return True, "\n".join(outputs)
    except Exception as e:
        return False, f"ssh error: {e}"
    finally:
        try:
            client.close()
        except Exception:
            pass
