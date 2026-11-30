"""End-to-end notification verification against an isolated fake-SMTP stack.

These tests deliberately exercise the real publisher, shared recipient
selector, website store, email delivery store, and SMTP adapter. The SMTP
socket factory is replaced with an in-memory fake, and every service uses the
isolated in-memory SQLite engine supplied by ``test_session``.
"""

from __future__ import annotations

from email.utils import getaddresses
from types import SimpleNamespace
from typing import Self

import pytest
from pydantic import SecretStr
from sqlmodel import Session, select

import app.services.board_auth as board_auth_module
import app.services.boards as boards_module
import app.services.campaigns as campaigns_module
import app.services.email_delivery as email_delivery_module
import app.services.email_notifications as email_notifications_module
import app.services.email_service as email_service_module
import app.services.notification_stream as notification_stream_module
import app.services.notifications as notifications_module
import app.services.recipient_selection as recipient_selection_module
import app.services.website_notifications as website_module
from app.config import Settings
from app.models.email_delivery import EmailDelivery
from app.models.listing import Listing
from app.models.notification import Notification
from app.models.user import User
from app.services.email_notifications import register_email_observer
from app.services.observer import (
    CAMPAIGN_SENT,
    LISTING_PUBLISHED,
    NotificationEvent,
    NotificationRecipient,
    notification_publisher,
)
from app.services.website_notifications import register_website_observer
from tests.campaign_test_helpers import isolate_publisher


class FakeSmtpClient:
    def __init__(self, transport: FakeSmtpTransport) -> None:
        self._transport = transport

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def starttls(self, *, context: object | None = None) -> None:
        self._transport.tls_calls += 1

    def login(self, username: str, password: str) -> None:
        self._transport.logins.append((username, password))

    def send_message(self, message) -> dict[str, tuple[int, bytes]]:
        recipients = [
            address for _, address in getaddresses([str(message.get("To", ""))])
        ]
        self._transport.messages.append(
            {
                "recipients": recipients,
                "subject": str(message.get("Subject", "")),
                "body": message.get_body(preferencelist=("plain",))
                .get_content()
                .strip(),
            }
        )
        return {
            recipient: (550, b"fake recipient rejection")
            for recipient in recipients
            if recipient in self._transport.fail_recipients
        }


class FakeSmtpTransport:
    def __init__(self) -> None:
        self.messages: list[dict[str, object]] = []
        self.connections: list[tuple[object, ...]] = []
        self.logins: list[tuple[str, str]] = []
        self.tls_calls = 0
        self.fail_recipients: set[str] = set()

    def smtp_factory(self, host, port, **kwargs) -> FakeSmtpClient:
        self.connections.append((host, port, kwargs.get("timeout")))
        return FakeSmtpClient(self)


class RecordingObserver:
    def __init__(self) -> None:
        self.events: list[NotificationEvent] = []

    def __call__(self, event: NotificationEvent) -> None:
        self.events.append(event)


def _settings(*, enabled: bool = True) -> Settings:
    return Settings(
        _env_file=None,
        database_uri="sqlite://",
        secret_key="test-key",
        env="test",
        smtp_host="smtp.invalid.test",
        smtp_port=2525,
        smtp_username="sender@example.test",
        smtp_password=SecretStr("fake-not-a-secret"),
        smtp_from_email="no-reply@example.test",
        smtp_from_name="UWI Connect",
        smtp_use_tls=True,
        smtp_timeout=2.0,
        notification_email_enabled=enabled,
    )


@pytest.fixture
def stack(test_session, monkeypatch):
    bound_engine = test_session.get_bind()
    for module in (
        board_auth_module,
        boards_module,
        campaigns_module,
        email_delivery_module,
        notification_stream_module,
        notifications_module,
        recipient_selection_module,
        website_module,
    ):
        monkeypatch.setattr(module, "engine", bound_engine)

    transport = FakeSmtpTransport()
    monkeypatch.setattr(email_service_module.smtplib, "SMTP", transport.smtp_factory)
    # Avoid reusing a globally registered observer bound to the application DB.
    monkeypatch.setattr(email_notifications_module, "email_notification_observer", None)
    return SimpleNamespace(session=test_session, engine=bound_engine, transport=transport)


def _user(
    session,
    email: str,
    *,
    role: str = "alumni",
    verified: int = 1,
    faculty: str | None = "Science and Technology",
    department: str | None = "Computer Science",
    account_active: bool = True,
    account_revoked: bool = False,
) -> User:
    user = User(
        username=email,
        email=email,
        password="x",
        role=role,
        email_verified=verified,
        display_name="Test",
        programme="Computer Science",
        faculty=faculty,
        department=department,
        account_active=account_active,
        account_revoked=account_revoked,
    )
    session.add(user)
    session.commit()
    session.refresh(user)
    return user


def _audience(session) -> SimpleNamespace:
    return SimpleNamespace(
        matching=_user(session, "matching@my.uwi.edu"),
        unqualified=_user(
            session, "unqualified@my.uwi.edu", faculty=None, department=None
        ),
        other_faculty=_user(session, "other@my.uwi.edu", faculty="Engineering"),
        admin=_user(session, "admin@uwi.edu", role="admin"),
        unverified=_user(session, "unverified@my.uwi.edu", verified=0),
        inactive=_user(session, "inactive@my.uwi.edu", account_active=False),
        revoked=_user(session, "revoked@my.uwi.edu", account_revoked=True),
        external=_user(session, "external@example.com"),
    )


def _pending_listing(
    session,
    admin_id: int,
    *,
    kind: str,
    title: str,
    faculty: str | None = "Science and Technology",
    department: str | None = "Computer Science",
) -> Listing:
    listing = Listing(
        author_id=admin_id,
        kind=kind,
        title=title,
        body="Body",
        status="pending",
        created_at="2026-11-24T00:00:00+00:00",
        faculty=faculty,
        department=department,
    )
    session.add(listing)
    session.commit()
    session.refresh(listing)
    return listing


def _email_recipients(transport: FakeSmtpTransport, *, subject: str) -> list[str]:
    recipients: list[str] = []
    for message in transport.messages:
        if message["subject"] == subject:
            recipients.extend(message["recipients"])  # type: ignore[arg-type]
    return recipients


def _notification_rows(bound_engine, event_type: str | None = None) -> list[Notification]:
    with Session(bound_engine) as session:
        statement = select(Notification)
        if event_type is not None:
            statement = statement.where(Notification.event_type == event_type)
        return list(session.exec(statement).all())


def test_approved_job_and_event_publication_use_bell_and_email_audiences(stack) -> None:
    people = _audience(stack.session)
    captured = RecordingObserver()
    settings = _settings()

    with isolate_publisher():
        notification_publisher.subscribe(captured)
        register_website_observer()
        assert register_email_observer(settings) is True

        results = [
            boards_module.publish_listing(
                people.admin.id,
                _pending_listing(
                    stack.session,
                    people.admin.id,
                    kind=kind,
                    title=f"Verified {kind.title()}",
                ).id,
            )
            for kind in ("job", "event")
        ]

    assert all(result["ok"] and result["notified"] for result in results)
    assert all(result["notification_status"] == "processed" for result in results)
    assert all(
        result["notification_channels"] == {"website": "processed", "email": "processed"}
        for result in results
    )
    assert [event.event_type for event in captured.events] == [
        LISTING_PUBLISHED,
        LISTING_PUBLISHED,
    ]

    expected = [people.matching.email, people.matching.email]
    assert (
        sorted(_email_recipients(stack.transport, subject="New UWI Connect listing"))
        == expected
    )

    rows = _notification_rows(stack.engine, LISTING_PUBLISHED)
    assert {row.user_id for row in rows} == {
        people.matching.id, people.unqualified.id, people.other_faculty.id
    }
    assert len(rows) == 4

    inbox = notifications_module.inbox(people.matching.id)
    assert len(inbox) == 2
    assert {row["message"] for row in inbox} == {
        "New job on the board: Verified Job",
        "New event on the board: Verified Event",
    }

    accessible, stream_rows = notification_stream_module._read_batch(
        user_id=people.matching.id, cursor=0, batch_size=10
    )
    assert accessible
    assert {row["message"] for row in stream_rows} == {
        row["message"] for row in inbox
    }

    for event_only in (people.unqualified, people.other_faculty):
        assert [row["message"] for row in notifications_module.inbox(event_only.id)] == [
            "New event on the board: Verified Event"
        ]

    for excluded in (
        people.admin,
        people.unverified,
        people.inactive,
        people.revoked,
        people.external,
    ):
        assert notifications_module.inbox(excluded.id) == []

    assert not any(
        excluded.email
        in _email_recipients(stack.transport, subject="New UWI Connect listing")
        for excluded in (
            people.unqualified,
            people.other_faculty,
            people.admin,
            people.unverified,
            people.inactive,
            people.revoked,
            people.external,
        )
    )


@pytest.mark.parametrize(
    "faculty,department,expected",
    [
        (None, None, {"matching", "unqualified", "other_faculty", "faculty_only", "department_only"}),
        (" science AND technology ", None, {"matching", "faculty_only"}),
        (None, " computer SCIENCE ", {"matching", "other_faculty", "department_only"}),
    ],
)
def test_listing_targets_reach_same_eligible_website_and_email_audience(
    stack, faculty, department, expected
) -> None:
    people = _audience(stack.session)
    people.faculty_only = _user(stack.session, "faculty@my.uwi.edu", department=None)
    people.department_only = _user(stack.session, "department@my.uwi.edu", faculty=None)
    listing = _pending_listing(
        stack.session, people.admin.id, kind="job", title="Targets",
        faculty=faculty, department=department,
    )

    with isolate_publisher():
        register_website_observer()
        assert register_email_observer(_settings()) is True
        result = boards_module.publish_listing(people.admin.id, listing.id)

    assert result["notification_status"] == "processed"
    assert {row.user_id for row in _notification_rows(stack.engine, LISTING_PUBLISHED)} == {
        getattr(people, name).id for name in expected
    }
    assert set(_email_recipients(stack.transport, subject="New UWI Connect listing")) == {
        getattr(people, name).email for name in expected
    }


@pytest.mark.parametrize(
    (
        "website_enabled,website_fails,email_enabled,email_fails,"
        "status,website_status,email_status,notified"
    ),
    [
        (False, False, False, False, "no_observers", "not_registered", "not_registered", False),
        (True, False, False, False, "processed", "processed", "not_registered", True),
        (True, False, True, True, "partial", "processed", "failed", True),
        (True, True, True, False, "partial", "failed", "processed", False),
        (True, True, True, True, "failed", "failed", "failed", False),
        (False, False, True, False, "processed", "not_registered", "processed", False),
    ],
)
def test_listing_reports_independent_notification_outcomes(
    stack,
    monkeypatch,
    website_enabled,
    website_fails,
    email_enabled,
    email_fails,
    status,
    website_status,
    email_status,
    notified,
) -> None:
    people = _audience(stack.session)
    listing = _pending_listing(stack.session, people.admin.id, kind="job", title="Report")
    if website_fails:
        def fail_selection(event, session):
            raise RuntimeError("simulated website failure")

        monkeypatch.setattr(website_module, "select_recipients", fail_selection)
    if email_fails:
        stack.transport.fail_recipients = {people.matching.email}

    with isolate_publisher():
        if website_enabled:
            register_website_observer()
        if email_enabled:
            assert register_email_observer(_settings()) is True
        result = boards_module.publish_listing(people.admin.id, listing.id)

    assert result["ok"] is True
    assert result["listing"]["status"] == "published"
    assert result["notified"] is notified
    assert result["notification_status"] == status
    assert result["notification_channels"] == {
        "website": website_status,
        "email": email_status,
    }
    with Session(stack.engine) as session:
        assert session.get(Listing, listing.id).status == "published"
    rows = _notification_rows(stack.engine, LISTING_PUBLISHED)
    assert len(rows) == int(website_enabled and not website_fails)
    assert len(stack.transport.messages) == int(email_enabled)


def test_auxiliary_observer_does_not_count_as_website_delivery(stack) -> None:
    people = _audience(stack.session)
    listing = _pending_listing(stack.session, people.admin.id, kind="job", title="Report")
    observer = RecordingObserver()

    with isolate_publisher():
        notification_publisher.subscribe(observer)
        result = boards_module.publish_listing(people.admin.id, listing.id)

    assert len(observer.events) == 1
    assert result["notification_status"] == "processed"
    assert result["notification_channels"]["website"] == "not_registered"
    assert result["notified"] is False


def test_campaign_includes_unqualified_eligible_alumni_and_replay_is_idempotent(
    stack,
) -> None:
    people = _audience(stack.session)
    captured = RecordingObserver()
    body = "A new opportunity. " * 10 + "\nFinal campaign details."

    with isolate_publisher():
        notification_publisher.subscribe(captured)
        register_website_observer()
        assert register_email_observer(_settings()) is True

        created = campaigns_module.create_draft(
            people.admin.id, subject=" alumni update ", body=body
        )
        assert created["ok"] is True
        campaign_id = created["campaign"]["id"]
        sent = campaigns_module.send_campaign(people.admin.id, campaign_id)

        assert sent["ok"] is True
        assert sent["campaign"]["status"] == "sent"
        assert len(captured.events) == 1
        event = captured.events[0]
        assert event.event_id == f"campaign-{campaign_id}-sent"
        assert event.campaign_body == body
        assert event.message == f"Campaign:  alumni update  - {body[:120]}"

        website_before = _notification_rows(stack.engine, CAMPAIGN_SENT)
        assert all(row.message == event.message for row in website_before)
        email_before = list(stack.transport.messages)

        notification_publisher.notify(event)
        website_after = _notification_rows(stack.engine, CAMPAIGN_SENT)

    expected_ids = {
        people.matching.id,
        people.unqualified.id,
        people.other_faculty.id,
    }
    assert {row.user_id for row in website_before} == expected_ids
    assert len(website_before) == len(expected_ids)
    assert website_after == website_before

    expected_emails = {
        people.matching.email,
        people.unqualified.email,
        people.other_faculty.email,
    }
    assert (
        set(_email_recipients(stack.transport, subject="alumni update"))
        == expected_emails
    )
    assert stack.transport.messages == email_before

    assert all(message["body"] == body for message in stack.transport.messages)


def test_partial_smtp_failure_keeps_website_and_healthy_observer_success(stack) -> None:
    people = _audience(stack.session)
    healthy = RecordingObserver()
    settings = _settings()
    stack.transport.fail_recipients = {people.unqualified.email}

    created = campaigns_module.create_draft(
        people.admin.id, subject="Partial failure", body="Some mail is rejected."
    )
    campaign_id = created["campaign"]["id"]
    event = NotificationEvent(
        CAMPAIGN_SENT,
        campaign_id=campaign_id,
        message="Campaign: Partial failure",
        event_id="fake-smtp-partial-failure",
        campaign_subject="Partial failure",
        campaign_body="Some mail is rejected.",
        recipients=tuple(
            NotificationRecipient(user.id, user.email)
            for user in (people.matching, people.unqualified, people.other_faculty)
        ),
    )

    with isolate_publisher():
        register_website_observer()
        assert register_email_observer(settings) is True
        email_observer = email_notifications_module.email_notification_observer
        assert email_observer is not None
        notification_publisher.subscribe(healthy)

        result = notification_publisher.notify(event)

    assert result.succeeded is False
    assert email_observer in result.failed_observers
    assert website_module.website_notification_observer in result.succeeded_observers
    assert healthy in result.succeeded_observers
    assert healthy.events == [event]

    expected_ids = {
        people.matching.id,
        people.unqualified.id,
        people.other_faculty.id,
    }
    assert {
        row.user_id
        for row in _notification_rows(stack.engine, CAMPAIGN_SENT)
    } == expected_ids

    sent_emails = {
        recipient
        for message in stack.transport.messages
        for recipient in message["recipients"]  # type: ignore[union-attr]
    }
    assert sent_emails == {
        people.matching.email,
        people.unqualified.email,
        people.other_faculty.email,
    }

    with Session(stack.engine) as session:
        recorded = {
            row.recipient
            for row in session.exec(
                select(EmailDelivery).where(EmailDelivery.event_id == event.event_id)
            ).all()
        }
    assert recorded == {
        people.matching.email,
        people.other_faculty.email,
    }

    assert stack.transport.connections == [
        (settings.smtp_host, settings.smtp_port, settings.smtp_timeout)
    ] * 3
    assert stack.transport.logins == [
        (settings.smtp_username, settings.smtp_password.get_secret_value())
    ] * 3
    assert stack.transport.tls_calls == 3


def test_enable_disable_and_duplicate_registration_are_safe(stack) -> None:
    disabled = _settings(enabled=False)
    enabled = _settings()

    with isolate_publisher():
        assert register_email_observer(disabled) is False
        assert email_notifications_module.email_notification_observer is None
        assert notification_publisher._observers == []

        register_website_observer()
        register_website_observer()
        assert notification_publisher._observers == [
            website_module.website_notification_observer
        ]

        assert register_email_observer(enabled) is True
        observer = email_notifications_module.email_notification_observer
        assert observer is not None
        assert register_email_observer(enabled) is True
        assert email_notifications_module.email_notification_observer is observer
        assert notification_publisher._observers == [
            website_module.website_notification_observer,
            observer,
        ]

        assert register_email_observer(disabled) is False
        assert email_notifications_module.email_notification_observer is None
        assert notification_publisher._observers == [
            website_module.website_notification_observer
        ]

    # Registration validates configuration; it must never contact SMTP.
    assert stack.transport.connections == []
    assert stack.transport.messages == []
