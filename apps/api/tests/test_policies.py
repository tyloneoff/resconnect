import pytest

from res_connect_api.models import RemnawaveUserMapping, User, UserSegment
from res_connect_api.policies import can_manage_user, require_managed_remnawave_mapping


def test_legacy_cannot_be_changed():
    user = User(segment=UserSegment.LEGACY.value)
    assert can_manage_user(user, "extend") is False
    assert can_manage_user(user, "reset_devices") is False
    assert can_manage_user(user, "update_email") is False
    assert can_manage_user(user, "read") is True


def test_remote_write_requires_an_explicit_managed_commercial_mapping():
    user = User(id="managed-user", segment=UserSegment.COMMERCIAL.value)
    valid = RemnawaveUserMapping(
        user_id=user.id,
        remnawave_user_uuid="remote-managed",
        remnawave_username="managed",
        segment=UserSegment.COMMERCIAL.value,
        management_mode="managed",
    )
    require_managed_remnawave_mapping(user, valid, "update_email")

    invalid_mappings = (
        None,
        RemnawaveUserMapping(
            user_id=user.id,
            remnawave_user_uuid="remote-legacy",
            remnawave_username="legacy",
            segment=UserSegment.LEGACY.value,
            management_mode="managed",
        ),
        RemnawaveUserMapping(
            user_id=user.id,
            remnawave_user_uuid="remote-protected",
            remnawave_username="protected",
            segment=UserSegment.COMMERCIAL.value,
            management_mode="protected",
        ),
        RemnawaveUserMapping(
            user_id="another-user",
            remnawave_user_uuid="remote-other",
            remnawave_username="other",
            segment=UserSegment.COMMERCIAL.value,
            management_mode="managed",
        ),
    )
    for mapping in invalid_mappings:
        with pytest.raises(PermissionError):
            require_managed_remnawave_mapping(user, mapping, "update_email")
