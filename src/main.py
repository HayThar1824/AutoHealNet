from __future__ import annotations

import os
import sys
import time
import threading
import traceback
from datetime import datetime, timezone
from typing import Any, Dict, Optional

import yaml

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SRC_DIR = os.path.abspath(os.path.dirname(__file__))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from core.models import Device, FaultEvent  # noqa: E402
from core.monitor import run_checks, ping_check  # noqa: E402
from core.classifier import classify  # noqa: E402
from core.policy_engine import PolicyEngine  # noqa: E402
from core.store import Store  # noqa: E402
from recovery.actions import do_action  # noqa: E402
from dashboard.app import create_app  # noqa: E402


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def load_yaml(path: str) -> Dict[str, Any]:
    if not os.path.exists(path):
        raise FileNotFoundError(f"Missing config file: {path}")
    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    if data is None:
        raise ValueError(f"Empty YAML: {path}")
    return data


def as_int(v: Any, default: int) -> int:
    try:
        if v is None:
            return default
        return int(v)
    except Exception:
        return default


def as_bool(v: Any, default: bool = False) -> bool:
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("true", "yes", "1", "on"):
            return True
        if s in ("false", "no", "0", "off"):
            return False
    return default


def fault_key(ft: str, device: str, target: str, service_name: Optional[str] = None) -> str:
    if service_name:
        return f"{ft}:{device}:{service_name}:{target}"
    return f"{ft}:{device}:{target}"


def run_dashboard(store: Store, host: str = "0.0.0.0", port: int = 5000) -> None:
    try:
        print(f"[DASH] Starting dashboard at http://{host}:{port}")
        app = create_app(store)
        app.run(host=host, port=port, debug=False, use_reloader=False)
    except Exception as e:
        print("[DASH] Dashboard failed:", e)
        traceback.print_exc()


def _inc_fault_hit(fault_hits: Dict[str, int], key: str) -> int:
    fault_hits[key] = fault_hits.get(key, 0) + 1
    return fault_hits[key]


def _reset_fault_hit(fault_hits: Dict[str, int], key: str) -> None:
    if key in fault_hits:
        fault_hits[key] = 0


def resolve_faults_for_device(store: Store, dev_name: str) -> None:
    """
    Resolve incidents when device becomes healthy.
    Use stored recovery result if available.
    """
    for k, fe in list(store.get_active().items()):
        if fe.device == dev_name:
            success = bool(fe.recovery_ok) if fe.recovery_ok is not None else False
            store.resolve_fault(k, recover_ts=utcnow(), success=success)


def handle_fault(
    dev: Device,
    fault: Dict[str, Any],
    engine: PolicyEngine,
    store: Store,
    simulation: bool,
    max_retries: int,
    cooldown_sec: int,
    last_action_time: Dict[str, float],
    first_seen: Optional[datetime] = None,
) -> None:
    ft = fault["fault_type"]
    target = fault.get("target", dev.name)
    service_name = fault.get("service_name")

    key = fault_key(ft, dev.name, target, service_name=service_name)
    now_ts = time.time()

    # Cooldown guard
    if key in last_action_time and (now_ts - last_action_time[key]) < cooldown_sec:
        return

    # Start incident if not active
    if key not in store.get_active():
        fe = FaultEvent(
            fault_type=ft,
            device=dev.name,
            target=target,
            detail=fault.get("detail", ""),
            down_ts=first_seen or utcnow(),
            service_name=service_name,
        )
        store.start_fault(key, fe)

    # Match policy
    policy = engine.match(fault, dev.role, dev.name)
    if not policy:
        store.update_fault(key, action_taken="ESCALATE (no policy)", retries=1, recovery_ok=False)
        store.resolve_fault(key, recover_ts=utcnow(), success=False)
        last_action_time[key] = now_ts
        return

    action = str(policy["then"]["action"]).strip().upper()
    params = dict(policy["then"].get("params", {}) or {})

    active = store.get_active().get(key)
    retries = active.retries if active else 0

    if retries >= max_retries:
        store.update_fault(
            key,
            action_taken="ESCALATE (max retries)",
            retries=retries,
            recovery_ok=False,
        )
        store.resolve_fault(key, recover_ts=utcnow(), success=False)
        last_action_time[key] = now_ts
        return

    # Inject interface automatically for no shutdown
    if action == "NO_SHUTDOWN":
        params.setdefault("interface", target)

    ok, detail = do_action(action, dev.ssh, params, simulation)

    store.update_fault(
        key,
        action_taken=f"{action} | {detail}",
        retries=retries + 1,
        recovery_ok=ok,
    )

    if ok:
        print(f"[RECOVERY] {key} -> {action} executed (waiting for healthy check)")
    else:
        print(f"[RECOVERY] {key} -> {action} FAILED: {detail}")

    # Non-healing actions should close immediately as failed
    if action in ("ESCALATE", "ALERT_ONLY"):
        store.resolve_fault(key, recover_ts=utcnow(), success=False)
        last_action_time[key] = now_ts
        return

    last_action_time[key] = now_ts


def pick_router(devices: list[Device]) -> Optional[Device]:
    for d in devices:
        if str(d.role).lower() in ("router", "gateway", "edge", "core"):
            return d
    for d in devices:
        if str(d.name).upper() == "R1":
            return d
    return None


def monitor_loop(cfg_devices: Dict[str, Any], cfg_policies: Dict[str, Any], store: Store) -> None:
    mgr = cfg_devices.get("manager", {})

    poll = as_int(mgr.get("poll_interval_sec", 5), 5)
    confirm_attempts = as_int(mgr.get("confirm_attempts", 3), 3)
    cooldown_sec = as_int(mgr.get("cooldown_sec", 20), 20)
    max_retries = as_int(mgr.get("max_retries", 3), 3)
    simulation = as_bool(mgr.get("simulation_mode", True), default=True)

    devices = [Device(**d) for d in cfg_devices.get("devices", [])]
    if not devices:
        raise ValueError("No devices found in config/devices.yaml")

    engine = PolicyEngine(cfg_policies.get("policies", []))

    server_ip = None
    for d in devices:
        if str(d.role).lower() == "server":
            server_ip = d.ip
            break

    router_dev = pick_router(devices)

    last_action_time: Dict[str, float] = {}
    fault_hits: Dict[str, int] = {}
    fault_first_seen: Dict[str, datetime] = {}

    print("[MON] Monitor loop started.")
    print(
        f"[MON] Poll: {poll}s | Confirm: {confirm_attempts}x | Cooldown: {cooldown_sec}s | "
        f"Max retries: {max_retries} | Simulation: {simulation}"
    )
    print("[MON] Press Ctrl+C to stop.\n")

    tick = 0
    while True:
        tick += 1

        # 1) Per-device checks
        for dev in devices:
            results = run_checks(dev)

            store.set_status(
                dev.name,
                {
                    "ip": dev.ip,
                    "role": dev.role,
                    "device_ping": {
                        "ok": results["device_ping"].ok,
                        "detail": results["device_ping"].detail,
                    },
                    "services": {
                        k: {"ok": v.ok, "detail": v.detail}
                        for k, v in results.items()
                        if k.startswith("service:")
                    },
                    "ts": str(utcnow()),
                },
            )

            f = classify(dev, results)

            if f:
                k_confirm = fault_key(
                    f["fault_type"],
                    dev.name,
                    f.get("target", dev.name),
                    service_name=f.get("service_name"),
                )
                hits = _inc_fault_hit(fault_hits, k_confirm)

                if hits == 1:
                    fault_first_seen[k_confirm] = utcnow()

                if hits >= confirm_attempts:
                    first_seen = fault_first_seen.get(k_confirm, utcnow())

                    handle_fault(
                        dev,
                        f,
                        engine,
                        store,
                        simulation,
                        max_retries,
                        cooldown_sec,
                        last_action_time,
                        first_seen=first_seen,
                    )

                    _reset_fault_hit(fault_hits, k_confirm)
                    fault_first_seen.pop(k_confirm, None)
            else:
                resolve_faults_for_device(store, dev.name)

                for kk in list(fault_hits.keys()):
                    if f":{dev.name}:" in kk:
                        fault_hits[kk] = 0
                        fault_first_seen.pop(kk, None)

        # 2) Optional path check (demo)
        if server_ip and router_dev:
            r_ping = ping_check(router_dev.ip)
            s_ping = ping_check(server_ip)

            if r_ping.ok and (not s_ping.ok):
                fault = {
                    "fault_type": "LINK_DOWN",
                    "target": router_dev.name,
                    "detail": f"path to server failed: {s_ping.detail}",
                }
                k_confirm = fault_key("LINK_DOWN", router_dev.name, router_dev.name)
                hits = _inc_fault_hit(fault_hits, k_confirm)

                if hits == 1:
                    fault_first_seen[k_confirm] = utcnow()

                if hits >= confirm_attempts:
                    first_seen = fault_first_seen.get(k_confirm, utcnow())

                    handle_fault(
                        router_dev,
                        fault,
                        engine,
                        store,
                        simulation,
                        max_retries,
                        cooldown_sec,
                        last_action_time,
                        first_seen=first_seen,
                    )

                    _reset_fault_hit(fault_hits, k_confirm)
                    fault_first_seen.pop(k_confirm, None)
            else:
                resolve_faults_for_device(store, router_dev.name)
                k_confirm = fault_key("LINK_DOWN", router_dev.name, router_dev.name)
                _reset_fault_hit(fault_hits, k_confirm)
                fault_first_seen.pop(k_confirm, None)

        if tick % max(1, int(30 / max(1, poll))) == 0:
            print(f"[MON] Heartbeat: running... {utcnow().isoformat()}")

        time.sleep(max(1, poll))


def main() -> None:
    try:
        print("===================================")
        print(" AutoHealNet Manager starting...")
        print(" Project root:", PROJECT_ROOT)
        print("===================================\n")

        cfg_devices = load_yaml(os.path.join(PROJECT_ROOT, "config", "devices.yaml"))
        cfg_policies = load_yaml(os.path.join(PROJECT_ROOT, "config", "policies.yaml"))

        os.makedirs(os.path.join(PROJECT_ROOT, "logs"), exist_ok=True)
        store = Store(log_path=os.path.join(PROJECT_ROOT, "logs", "events.log"))

        dash_thread = threading.Thread(target=run_dashboard, args=(store, "0.0.0.0", 5000), daemon=True)
        dash_thread.start()

        print("[MAIN] Dashboard thread started.")
        print("[MAIN] Open: http://localhost:5000/\n")

        monitor_loop(cfg_devices, cfg_policies, store)

    except KeyboardInterrupt:
        print("\n[MAIN] Stopped by user (Ctrl+C).")
    except Exception as e:
        print("\n[MAIN] Fatal error:", e)
        traceback.print_exc()


if __name__ == "__main__":
    main()