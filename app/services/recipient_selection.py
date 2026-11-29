"""Shared audience selection for notification delivery.

Eligibility stays with the existing account helpers. Listing observers use
this selector independently; campaign delivery resolves it once per attempt
and shares the result with both observers.
"""

from __future__ import annotations

from typing import Any

from sqlmodel import Session, select

from app.database import engine
from app.models.listing import Listing
from app.models.user import User
from app.services.accounts import require_verified_alumni
from app.services.board_auth import public_user
from app.services.observer import CAMPAIGN_SENT, LISTING_PUBLISHED, NotificationEvent
from app.services.recipient_matching import (
    normalize_qualification,
    qualifications_match,
)

TARGET_AUDIENCE_TYPES = frozenset({"faculty", "department"})
AUDIENCE_TYPES = TARGET_AUDIENCE_TYPES | {"all"}


class RecipientSelectionError(RuntimeError):
    """Raised when an event's audience cannot be resolved for delivery."""


def _published_listing(
    event: NotificationEvent, session: Session
) -> Listing | None:
    if event.event_type != LISTING_PUBLISHED:
        return None
    listing = session.get(Listing, event.listing_id)
    if listing is None:
        raise RecipientSelectionError(
            f"listing {event.listing_id} not found for event {event.event_id}"
        )
    return listing


def select_recipients(
    event: NotificationEvent,
    session: Session,
    *,
    audience_type: str = "all",
    audience_value: str | None = None,
    for_bell: bool = False,
) -> list[dict[str, Any]]:
    """Return the shared audience for ``event`` as public user dicts.

    Listing events require a real listing and a qualification match. Campaign
    events use account eligibility before applying their audience criteria.
    """
    if event.event_type == CAMPAIGN_SENT:
        if audience_type not in AUDIENCE_TYPES:
            raise RecipientSelectionError("invalid campaign audience type")
        if audience_type == "all" and audience_value is not None:
            raise RecipientSelectionError("all-alumni audience cannot have a value")
        if audience_type != "all" and (
            not isinstance(audience_value, str) or not audience_value.strip()
        ):
            raise RecipientSelectionError("campaign audience value is required")
    wanted = normalize_qualification(audience_value)
    listing = _published_listing(event, session)
    if for_bell and listing is not None and listing.kind == "job" and not listing.faculty:
        return []
    users = session.exec(
        select(User).where(User.role == "alumni", User.email_verified == 1)
    ).all()

    recipients: list[dict[str, Any]] = []
    for user in users:
        public = public_user(user)
        if require_verified_alumni(public) is not None:
            continue
        if event.event_type == CAMPAIGN_SENT and audience_type != "all":
            value = public.get(audience_type)
            if not isinstance(value, str) or normalize_qualification(value) != wanted:
                continue
        if listing is not None:
            if for_bell:
                if listing.kind == "job":
                    faculty = normalize_qualification(listing.faculty)
                    department = normalize_qualification(listing.department)
                    if faculty != "all faculties" and (
                        normalize_qualification(user.faculty) != faculty
                        or (department and normalize_qualification(user.department) != department)
                    ):
                        continue
            elif not qualifications_match(
                recipient_faculty=public["faculty"],
                recipient_department=public["department"],
                target_faculty=listing.faculty,
                target_department=listing.department,
            ):
                continue
        recipients.append(public)
    return recipients


def email_recipient_selector(event: NotificationEvent) -> list[str]:
    """Reuse point for EmailNotificationObserver's injected selector (#6.6)."""
    with Session(engine) as session:
        return [user["email"] for user in select_recipients(event, session)]
