from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, Optional, Any, List


@dataclass
class Device:
    name: str
    role: str
    ip: str

    ssh: Dict[str, Any] = field(default_factory=dict)
    service_checks: List[Dict[str, Any]] = field(default_factory=list)
    cli_checks: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class CheckResult:
    ok: bool
    detail: str
    ts: datetime = field(default_factory=datetime.utcnow)


@dataclass
class FaultEvent:
    fault_type: str
    device: str
    target: str
    detail: str
    down_ts: datetime

    service_name: Optional[str] = None

    recover_ts: Optional[datetime] = None
    action_taken: Optional[str] = None

    # Final result when incident closes
    success: Optional[bool] = None

    retries: int = 0

    # ⭐ NEW: remember if the last recovery attempt succeeded
    recovery_ok: Optional[bool] = None

    def downtime_seconds(self) -> Optional[int]:
        if not self.recover_ts:
            return None
        return int((self.recover_ts - self.down_ts).total_seconds())