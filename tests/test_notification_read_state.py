from fastapi.testclient import TestClient
from sqlalchemy import inspect, text
from sqlmodel import Session, create_engine, select

from app import database as database_module
from app.database import engine
from app.main import app
from app.models.notification import Notification
from app.models.user import User
from app.seed import seed
from app.services.observer import LISTING_REJECTED, notification_publisher
from app.services.website_notifications import (
    register_website_observer,
    website_notification_observer,
)
from app.utilities.security import encrypt_password
from tests.csrf_test_helpers import csrf_token_from_html
from tests.listing_auth_helpers import login
from tests.listing_test_helpers import complete_listing_payload

ADMIN_EMAIL = "admin@uwi.edu"
ADMIN_PASSWORD = "admin-dev"
ALUMNI_EMAIL = "alumni.verified@my.uwi.edu"
ALUMNI_PASSWORD = "alumni-dev"
OTHER_EMAIL = "alumni.other@uwi.edu"

client = TestClient(app)


def setup_module() -> None:
    seed(reset=True)
    with Session(engine) as session:
        existing = session.exec(
            select(User).where(User.email == OTHER_EMAIL)
        ).one_or_none()
        if existing is None:
            session.add(
                User(
                    username=OTHER_EMAIL,
                    email=OTHER_EMAIL,
                    password=encrypt_password(ALUMNI_PASSWORD),
                    role="alumni",
                    email_verified=1,
                )
            )
            session.commit()
    register_website_observer()


def teardown_module() -> None:
    notification_publisher.unsubscribe(website_notification_observer)


def _login(email: str, password: str) -> dict:
    return login(client, email, password)


def _user_id(email: str) -> int:
    with Session(engine) as session:
        return int(session.exec(select(User.id).where(User.email == email)).one())


def _add_notification(
    user_id: int, message: str, event_id: str, *, is_read: bool = False
) -> None:
    with Session(engine) as session:
        session.add(
            Notification(
                user_id=user_id,
                event_type="listing.published",
                message=message,
                created_at="2026-11-25T00:00:00+00:00",
                event_id=event_id,
                is_read=is_read,
            )
        )
        session.commit()


def test_mark_read_requires_authentication() -> None:
    anonymous = TestClient(app)

    response = anonymous.post("/api/notifications/mark-read", json={})

    assert response.status_code == 401


def test_mark_read_requires_csrf_token() -> None:
    _login(ALUMNI_EMAIL, ALUMNI_PASSWORD)
    client.headers.pop("X-CSRF-Token", None)

    response = client.post("/api/notifications/mark-read", json={})

    assert response.status_code == 403
    _login(ALUMNI_EMAIL, ALUMNI_PASSWORD)


def test_mark_read_is_scoped_to_the_current_user_and_idempotent() -> None:
    owner_id = _login(ALUMNI_EMAIL, ALUMNI_PASSWORD)["id"]
    other_id = _user_id(OTHER_EMAIL)
    _add_notification(owner_id, "Owner unread", "read-state-owner-unread")
    _add_notification(
        owner_id, "Owner already read", "read-state-owner-read", is_read=True
    )
    _add_notification(other_id, "Other unread", "read-state-other-unread")

    inbox = client.get("/api/notifications").json()["notifications"]
    owner_rows = {
        row["message"]: row["is_read"]
        for row in inbox
        if row["user_id"] == owner_id
    }
    assert owner_rows == {"Owner unread": False, "Owner already read": True}

    response = client.post("/api/notifications/mark-read", json={})
    assert response.status_code == 200
    assert response.json() == {"ok": True, "marked": 1}

    inbox = client.get("/api/notifications").json()["notifications"]
    assert all(row["is_read"] is True for row in inbox if row["user_id"] == owner_id)

    with Session(engine) as session:
        other = session.exec(
            select(Notification).where(Notification.user_id == other_id)
        ).one()
        assert other.is_read is False

    repeated = client.post("/api/notifications/mark-read", json={})
    assert repeated.status_code == 200
    assert repeated.json() == {"ok": True, "marked": 0}


def test_web_rejection_creates_an_unread_bell_notification_for_the_author() -> None:
    alumni_id = _login(ALUMNI_EMAIL, ALUMNI_PASSWORD)["id"]
    title = "Web Rejected Submission"
    submitted = client.post(
        "/api/boards/listings",
        json=complete_listing_payload(
            {"kind": "job", "title": title, "body": "Body"}
        ),
    )
    assert submitted.status_code == 200
    listing_id = submitted.json()["listing"]["id"]

    _login(ADMIN_EMAIL, ADMIN_PASSWORD)
    csrf_token = csrf_token_from_html(client.get("/admin/moderation").text)
    decision = client.post(
        f"/admin/listings/{listing_id}/reject",
        data={"csrf_token": csrf_token, "rejection_reason": "Improve the title"},
        follow_redirects=False,
    )
    assert decision.status_code == 303

    _login(ALUMNI_EMAIL, ALUMNI_PASSWORD)
    rows = [
        row
        for row in client.get("/api/notifications").json()["notifications"]
        if title in row["message"]
    ]
    assert len(rows) == 1
    assert rows[0]["user_id"] == alumni_id
    assert rows[0]["event_type"] == LISTING_REJECTED
    assert rows[0]["is_read"] is False
    assert "Improve the title" in rows[0]["message"]
    notice = rows[0]["id"]
    assert client.post(f"/api/notifications/{notice}/read").status_code == 200
    detail = client.get(f"/notifications/{notice}")
    assert detail.url.path == "/app/dashboard"
    assert detail.url.params["listing_id"] == str(listing_id)
    assert "data-open-details" in detail.text
    assert "Improve the title" in detail.text
    _login(OTHER_EMAIL, ALUMNI_PASSWORD)
    assert client.post(f"/api/notifications/{notice}/read").status_code == 404
    assert client.get(f"/notifications/{notice}").status_code == 404


def test_approved_alert_opens_listing_and_single_read_persists() -> None:
    user_id = _login(ALUMNI_EMAIL, ALUMNI_PASSWORD)["id"]
    _add_notification(user_id, "Leave this unread", "single-read-test")
    submitted = client.post("/api/boards/listings", json=complete_listing_payload(
        {"kind": "event", "title": "Approved event link", "body": "Event details"}
    ))
    listing_id = submitted.json()["listing"]["id"]
    _login(ADMIN_EMAIL, ADMIN_PASSWORD)
    assert client.post(f"/api/admin/listings/{listing_id}/publish").status_code == 200
    _login(ALUMNI_EMAIL, ALUMNI_PASSWORD)
    rows = client.get("/api/notifications").json()["notifications"]
    notice = next(row for row in rows if "Approved event link" in row["message"])
    assert notice["is_read"] is False
    assert client.post(f"/api/notifications/{notice['id']}/read").status_code == 200
    detail = client.get(f"/notifications/{notice['id']}")
    assert detail.url.path == "/app"
    assert detail.url.params["listing_id"] == str(listing_id)
    assert "Event details" in detail.text
    assert "Seed Software Role" in detail.text
    assert detail.text.count("data-open-board-details\n") == 1
    _login(ALUMNI_EMAIL, ALUMNI_PASSWORD)
    inbox = {row["message"]: row["is_read"] for row in client.get("/api/notifications").json()["notifications"]}
    assert inbox[notice["message"]] is True
    assert inbox["Leave this unread"] is False


def test_existing_database_gains_read_column_with_legacy_rows_marked_read(
    tmp_path, monkeypatch
) -> None:
    legacy_engine = create_engine(f"sqlite:///{tmp_path / 'read-state-legacy.db'}")
    with legacy_engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE notification ("
                "id INTEGER PRIMARY KEY, user_id INTEGER, event_type VARCHAR, "
                "message VARCHAR, created_at VARCHAR)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO notification "
                "(id, user_id, event_type, message, created_at) "
                "VALUES (1, 2, 'listing.published', 'Legacy notice', 'now')"
            )
        )
    monkeypatch.setattr(database_module, "engine", legacy_engine)

    database_module._ensure_notification_read_column()
    database_module._ensure_notification_read_column()

    columns = {
        column["name"]
        for column in inspect(legacy_engine).get_columns("notification")
    }
    assert "is_read" in columns
    assert "listing_id" in columns
    with legacy_engine.connect() as connection:
        value = connection.execute(text("SELECT is_read FROM notification")).scalar()
        assert value == 1
