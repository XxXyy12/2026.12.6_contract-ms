"""RBAC 与字段脱敏（纯函数，方便单测）。"""

from __future__ import annotations

from dataclasses import dataclass

from app.config import Settings, get_settings

ROLE_LEVEL = {"viewer": 1, "reviewer": 2, "admin": 3}

# 这些字段默认视为敏感字段（schema 中也可通过 pii: true 标记）
DEFAULT_PII_FIELDS = {
    "party_a",
    "party_b",
    "signatory_a",
    "signatory_b",
    "total_amount",
    "amount_in_words",
    "bank_account",
    "contact_phone",
    "id_number",
    "address",
}


@dataclass(frozen=True)
class Principal:
    id: str
    role: str

    @property
    def level(self) -> int:
        return ROLE_LEVEL.get(self.role, 0)


def authenticate(api_key: str | None, settings: Settings | None = None) -> Principal | None:
    """根据 API Key 解析身份；dev 环境允许匿名（按 dev_default_role）。"""
    settings = settings or get_settings()
    if api_key:
        role = settings.api_key_map.get(api_key)
        if role:
            return Principal(id=f"key:{api_key[:6]}", role=role)
        return None
    if not settings.is_production and settings.dev_default_role:
        return Principal(id="dev-anonymous", role=settings.dev_default_role)
    return None


def has_role(principal: Principal, *roles: str) -> bool:
    required = min((ROLE_LEVEL.get(r, 99) for r in roles), default=99)
    return principal.level >= required


def mask_text(value: str, keep: int = 1) -> str:
    if not value:
        return value
    if len(value) <= keep:
        return "*" * len(value)
    return value[:keep] + "*" * (len(value) - keep)


def mask_value(value: object) -> object:
    if isinstance(value, str):
        return mask_text(value)
    if isinstance(value, (int, float)):
        return "***"
    return "***"


def mask_extracted(extracted: dict, pii_fields: set[str] | None = None) -> dict:
    """按字段名脱敏，仅用于 viewer 角色的展示层。"""
    pii = set(DEFAULT_PII_FIELDS) | set(pii_fields or set())
    masked: dict = {}
    for name, entry in (extracted or {}).items():
        if isinstance(entry, dict) and name in pii:
            clone = dict(entry)
            clone["value"] = mask_value(clone.get("value"))
            clone["masked"] = True
            masked[name] = clone
        else:
            masked[name] = entry
    return masked
