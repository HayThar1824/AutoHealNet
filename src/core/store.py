from __future__ import annotations

from dataclasses import asdict
from typing import Dict, List, Optional
from datetime import datetime
import json
import os
import math

from .models import FaultEvent


class Store:
    """
    Simple in-memory store for:
      - current status snapshots
      - active incidents
      - history incidents
    Also writes JSON lines to logs/events.log
    """

    def __init__(self, log_path: str):
        self.status: Dict[str, dict] = {}
        self.active: Dict[str, FaultEvent] = {}
        self.history: List[FaultEvent] = []
        self.log_path = log_path

        log_dir = os.path.dirname(log_path)
        if log_dir:
            os.makedirs(log_dir, exist_ok=True)

    def _append_log(self, obj: dict) -> None:
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(obj, default=str) + "\n")

    # -------- Status --------
    def set_status(self, key: str, value: dict) -> None:
        self.status[key] = value

    def get_status(self) -> Dict[str, dict]:
        return self.status

    # -------- Incidents --------
    def get_active(self) -> Dict[str, FaultEvent]:
        return self.active

    def get_history(self) -> List[FaultEvent]:
        return self.history

    def start_fault(self, key: str, fe: FaultEvent) -> None:
        self.active[key] = fe
        self._append_log({"type": "FAULT_START", "key": key, **asdict(fe)})

    def update_fault(self, key: str, **kwargs) -> None:
        fe = self.active.get(key)
        if not fe:
            return
        for k, v in kwargs.items():
            setattr(fe, k, v)
        self._append_log({"type": "FAULT_UPDATE", "key": key, **asdict(fe)})

    def _downtime_seconds_safe(self, fe: FaultEvent) -> int:
        """
        Avoid 0s downtime for fast recoveries.
        """
        try:
            if fe.down_ts and fe.recover_ts:
                delta = (fe.recover_ts - fe.down_ts).total_seconds()
                return max(1, int(math.ceil(delta)))
        except Exception:
            pass
        return 1

    def resolve_fault(self, key: str, recover_ts: datetime, success: bool) -> Optional[FaultEvent]:
        fe = self.active.get(key)
        if not fe:
            return None

        fe.recover_ts = recover_ts
        fe.success = success
        self.history.append(fe)

        self._append_log({
            "type": "FAULT_RESOLVED",
            "key": key,
            **asdict(fe),
            "downtime_s": self._downtime_seconds_safe(fe),
        })

        del self.active[key]
        return fe