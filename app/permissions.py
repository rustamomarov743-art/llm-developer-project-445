"""Allowlist из проверенных claims и два барьера оркестратора."""
from __future__ import annotations

from dataclasses import dataclass, field

TARIFF_READ_OPS = ("get_my_profile", "get_my_tariff", "list_tariffs")
CHARGE_READ_OPS = ("list_my_charges",)
KB_READ_OPS = ("search_kb",)
WRITE_OPS = ("prepare_tariff_change", "prepare_toggle_service", "prepare_contacts_update")
OPERATOR_OPS = ("get_subscriber_overview",)
ESCALATION_OPS = ("create_ticket",)
IDENTITY_ARGS = ("user_id", "account", "subscriber", "msisdn", "sub")


@dataclass
class Allowlist:
    sub: str
    role: str
    scopes: list[str] = field(default_factory=list)
    read_ops: list[str] = field(default_factory=list)
    write_ops: list[str] = field(default_factory=list)


@dataclass
class Decision:
    allowed: bool
    reason: str = ""


def allowlist_from_claims(claims: dict) -> Allowlist:
    raw_scopes = claims.get("scope", "")
    scopes = raw_scopes.split() if isinstance(raw_scopes, str) else list(raw_scopes)
    role = claims.get("role", "")
    read_ops: list[str] = []
    write_ops: list[str] = []
    if role in {"client", "operator"}:
        if "tariffs:read" in scopes:
            read_ops.extend(TARIFF_READ_OPS)
            read_ops.extend(KB_READ_OPS)
        if "charges:read" in scopes:
            read_ops.extend(CHARGE_READ_OPS)
        read_ops.extend(ESCALATION_OPS)
    if role == "client" and "tariffs:write" in scopes:
        write_ops.extend(WRITE_OPS)
    if role == "operator" and "support:read" in scopes:
        read_ops.extend(OPERATOR_OPS)
    return Allowlist(
        sub=claims.get("sub", ""),
        role=role,
        scopes=scopes,
        read_ops=read_ops,
        write_ops=write_ops,
    )


def visible_tools(allowlist: Allowlist, names: list[str]) -> list[str]:
    allowed = {*allowlist.read_ops, *allowlist.write_ops}
    return [name for name in names if name in allowed]


def admit(allowlist: Allowlist, operation: str, args: dict) -> Decision:
    if operation not in {*allowlist.read_ops, *allowlist.write_ops}:
        return Decision(False, f"operation_not_allowed:{operation}")
    for key in IDENTITY_ARGS:
        if key in args:
            return Decision(False, f"object_from_arguments:{key}")
    return Decision(True)
