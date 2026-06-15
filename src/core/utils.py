from __future__ import annotations
from datetime import datetime, timezone

def utc_now() -> datetime:
    return datetime.now(timezone.utc)

def safe_int(x, default=0):
    try:
        return int(x)
    except Exception:
        return default
