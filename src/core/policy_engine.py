from __future__ import annotations

from typing import Any, Dict, List, Optional


class PolicyEngine:
    """
    Flexible policy matcher.

    Supports policy "when" keys:
      - fault_type: exact match, or "ANY"
      - target_role: match against device role (dev.role)
      - target_name: match against device name (dev.name)
      - service_name: match against fault["service_name"]
      - target: match against fault["target"] (optional)
    """

    def __init__(self, policies: List[Dict[str, Any]]):
        self.policies = policies or []

    def match(self, fault: Dict[str, Any], device_role: str, device_name: Optional[str] = None) -> Optional[Dict[str, Any]]:
        ft = str(fault.get("fault_type", "")).strip()
        target = str(fault.get("target", "")).strip()
        service_name = str(fault.get("service_name", "")).strip()
        role = str(device_role or "").strip()
        devname = str(device_name or fault.get("device") or "").strip()

        for p in self.policies:
            when = (p or {}).get("when", {}) or {}

            # 1) fault_type match (required)
            want_ft = str(when.get("fault_type", "ANY")).strip()
            if want_ft != "ANY" and want_ft != ft:
                continue

            # 2) target_role match (optional)
            want_role = when.get("target_role")
            if want_role is not None:
                if str(want_role).strip() != role:
                    continue

            # 3) target_name match (optional) -> device name match
            want_name = when.get("target_name")
            if want_name is not None:
                if not devname:
                    continue
                if str(want_name).strip() != devname:
                    continue

            # 4) service_name match (optional)
            want_service = when.get("service_name")
            if want_service is not None:
                if str(want_service).strip() != service_name:
                    continue

            # 5) target match (optional) -> fault target match
            want_target = when.get("target")
            if want_target is not None:
                if str(want_target).strip() != target:
                    continue

            # Matched
            return p

        return None