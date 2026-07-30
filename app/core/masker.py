"""Role-based data masking for sensitive information."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class PhoneMaskRule:
    mask_type: str = "middle"
    reveal_prefix: int = 3
    mask_length: int = 4
    reveal_suffix: int = 4


class DataMasker:
    def __init__(self, role: str):
        self.role = role
        self.is_admin = role == "admin"

    def mask_phone(self, phone: str | None, rule: PhoneMaskRule | None = None) -> str | None:
        if self.is_admin or not phone:
            return phone
        if rule is None:
            rule = PhoneMaskRule()
        return self._apply_mask(phone, rule)

    def _apply_mask(self, phone: str, rule: PhoneMaskRule) -> str:
        if len(phone) <= rule.reveal_prefix + rule.reveal_suffix:
            return phone
        prefix = phone[:rule.reveal_prefix]
        suffix = phone[-rule.reveal_suffix:]
        return f"{prefix}{'*' * rule.mask_length}{suffix}"

    def mask_caller_result(self, row: dict[str, Any]) -> dict[str, Any]:
        result = dict(row)
        if "caller" in result:
            result["caller"] = self.mask_phone(result.get("caller"))
        if not self.is_admin and "evidence" in result:
            result["evidence"] = self._strip_content_from_evidence(result["evidence"])
        return result

    def mask_sms_record(self, row: dict[str, Any]) -> dict[str, Any]:
        result = dict(row)
        result["caller"] = self.mask_phone(result.get("caller"))
        result["callee"] = self.mask_phone(result.get("callee"))
        if not self.is_admin:
            result.pop("content", None)
        return result

    def _strip_content_from_evidence(self, evidence: dict[str, Any]) -> dict[str, Any]:
        if not evidence:
            return {}
        result = dict(evidence)
        for key in ["sample_contents", "representative_contents"]:
            if key in result:
                result[key] = []
        return result
