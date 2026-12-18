from __future__ import annotations

from .models import RemnawaveUserMapping, User, UserSegment


LEGACY_WRITE_OPERATIONS = {
    "extend",
    "disable",
    "delete",
    "change_squads",
    "change_hwid",
    "revoke_profile",
    "delete_device",
    "reset_devices",
    "update_email",
}


def can_manage_user(user: User, operation: str) -> bool:
    return not (user.segment == UserSegment.LEGACY.value and operation in LEGACY_WRITE_OPERATIONS)


def require_manageable(user: User, operation: str) -> None:
    if not can_manage_user(user, operation):
        raise PermissionError("Существующие пользователи Remnawave защищены от автоматических изменений.")


def require_managed_remnawave_mapping(
    user: User,
    mapping: RemnawaveUserMapping | None,
    operation: str,
) -> None:
    require_manageable(user, operation)
    if (
        mapping is None
        or mapping.user_id != user.id
        or mapping.segment != UserSegment.COMMERCIAL.value
        or mapping.management_mode != "managed"
    ):
        raise PermissionError("Remnawave mapping is not verified for managed writes.")
