"""Qualification matching for listing notification recipients."""

from __future__ import annotations


def normalize_qualification(value: str | None) -> str | None:
    """Trim and casefold a value; blanks count as missing."""
    if value is None:
        return None
    normalized = value.strip().casefold()
    return normalized or None


def qualifications_match(
    *,
    recipient_faculty: str | None,
    recipient_department: str | None,
    target_faculty: str | None = None,
    target_department: str | None = None,
) -> bool:
    """Return whether recipient qualifications satisfy a listing's targets.

    - A listing with no faculty/department target matches every recipient.
    - A single target requires only the corresponding recipient qualification.
    - When both targets are present, both must match (AND).
    - Values are trimmed and compared case-insensitively; blanks are missing.
    - Category is not a qualification target.
    """
    faculty = normalize_qualification(recipient_faculty)
    department = normalize_qualification(recipient_department)
    wanted_faculty = normalize_qualification(target_faculty)
    wanted_department = normalize_qualification(target_department)
    if wanted_faculty == "all faculties":
        return True
    if wanted_faculty is not None and faculty != wanted_faculty:
        return False
    return wanted_department is None or department == wanted_department
