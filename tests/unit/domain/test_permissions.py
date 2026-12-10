from __future__ import annotations

import pytest

from app.domain.identity.permissions import (
    PermissionSet,
    parse_school_roles,
    validate_custom_capabilities,
)
from app.domain.identity.roles import PlatformRole, SchoolRole
from app.domain.identity.school_catalog import ROLE_ONLY_CAPABILITIES, SCHOOL_ROLE_PERMISSIONS
from app.domain.shared.errors import ValidationFailed


def test_every_school_role_has_a_catalog_entry() -> None:
    assert set(SCHOOL_ROLE_PERMISSIONS) == set(SchoolRole)


def test_bursar_processes_payments_but_cannot_approve_results() -> None:
    perms = PermissionSet.for_school([SchoolRole.BURSAR])
    assert perms.allows("payments:process")
    assert not perms.allows("results:approve")


def test_office_staff_have_no_part_in_tests() -> None:
    # Only leaders and a subject's teachers write and list tests (``cbt:manage``), and
    # ``cbt:read`` is the parents' view of their child's, so office staff hold neither.
    perms = PermissionSet.for_school([SchoolRole.ADMINISTRATIVE_STAFF])
    assert not perms.allows("cbt:read")
    assert not perms.allows("cbt:manage")


def test_director_cannot_process_payments() -> None:
    assert not PermissionSet.for_school([SchoolRole.DIRECTOR]).allows("payments:process")


def test_manage_implies_every_action_on_the_resource() -> None:
    perms = PermissionSet(frozenset({"inventory:manage"}))
    assert perms.allows("inventory:delete")
    assert not perms.allows("budgets:read")


def test_primary_owner_has_wildcard() -> None:
    assert PermissionSet.for_school([SchoolRole.DIRECTOR], primary_owner=True).allows(
        "anything:at_all"
    )


def test_platform_auditor_is_read_only() -> None:
    perms = PermissionSet.for_platform([PlatformRole.AUDITOR])
    assert perms.allows("tenants:read")
    assert not perms.allows("tenants:write")


def test_unknown_role_is_rejected() -> None:
    with pytest.raises(ValidationFailed):
        parse_school_roles(["director", "superuser"])


@pytest.mark.parametrize(
    "capability", sorted(ROLE_ONLY_CAPABILITIES & {"payments:process", "roles:assign"})
)
def test_role_only_capabilities_cannot_be_granted(capability: str) -> None:
    with pytest.raises(ValidationFailed):
        validate_custom_capabilities([capability])


def test_wildcard_capability_is_rejected() -> None:
    with pytest.raises(ValidationFailed):
        validate_custom_capabilities(["*"])


def test_known_capability_is_accepted() -> None:
    assert validate_custom_capabilities(["cbt:read"]) == {"cbt:read"}


@pytest.mark.parametrize("role", [SchoolRole.NURSE, SchoolRole.DIRECTOR])
def test_nurse_and_director_keep_the_clinic_record(role: SchoolRole) -> None:
    assert PermissionSet.for_school([role]).allows("clinic:manage")


@pytest.mark.parametrize("role", [SchoolRole.SCHOOL_ADMIN, SchoolRole.ADMINISTRATIVE_STAFF])
def test_office_roles_see_the_medical_alert_but_not_the_nurses_notes(role: SchoolRole) -> None:
    # Owner, 10 Dec 2026: clinic records and private notes are for the nurse and the director.
    # Anyone else the school trusts with them gets ``clinic:manage`` as a custom capability.
    perms = PermissionSet.for_school([role])
    assert perms.allows("clinic:read")
    assert not perms.allows("clinic:manage")


def test_clinic_record_can_still_be_granted_to_a_named_person() -> None:
    assert validate_custom_capabilities(["clinic:manage"]) == {"clinic:manage"}


@pytest.mark.parametrize(
    "permission",
    [
        "announcements:read",
        "announcements:create",
        # For a section head this reaches their own sections only (see ``_check_reach``).
        "announcements:school_wide",
        "notifications:view",
        "correspondence:manage",
        "lesson_notes:read",
        "timetable:read",
        "student_attendance:read",
        "student_attendance:view_all",
    ],
)
def test_assistant_head_teacher_announces_messages_and_reads_their_section(
    permission: str,
) -> None:
    assert PermissionSet.for_school([SchoolRole.ASSISTANT_HEAD_TEACHER]).allows(permission)


@pytest.mark.parametrize(
    "permission",
    [
        "announcements:update",
        "emergency:send",
        "lesson_notes:manage",
        "curriculum:manage",
        "timetable:manage",
        "student_attendance:update",
    ],
)
def test_assistant_head_teacher_only_reads_planning_and_registers(permission: str) -> None:
    assert not PermissionSet.for_school([SchoolRole.ASSISTANT_HEAD_TEACHER]).allows(permission)
