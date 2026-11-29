from fastapi.testclient import TestClient
from sqlalchemy import inspect, text
from sqlmodel import Session, create_engine, select

from app import database as database_module
from app.database import engine
from app.main import app
from app.models.user import User
from app.seed import seed
from app.services import boards
from app.services.observer import (
    LISTING_PUBLISHED,
    LISTING_REMOVED,
    LISTING_WARNING,
    notification_publisher,
)
from app.services.website_notifications import (
    register_website_observer,
    website_notification_observer,
)
from app.utilities.security import encrypt_password
from tests.listing_auth_helpers import auth_headers, login
from tests.listing_test_helpers import complete_listing_payload

ADMIN_EMAIL = "admin@uwi.edu"
ADMIN_PASSWORD = "admin-dev"
ALUMNI_EMAIL = "alumni.verified@my.uwi.edu"
ALUMNI_PASSWORD = "alumni-dev"
SECOND_ALUMNI_EMAIL = "alumni.second@my.uwi.edu"

client = TestClient(app)


def setup_module() -> None:
    seed(reset=True)
    with Session(engine) as session:
        existing = session.exec(
            select(User).where(User.email == SECOND_ALUMNI_EMAIL)
        ).one_or_none()
        if existing is None:
            session.add(
                User(
                    username=SECOND_ALUMNI_EMAIL,
                    email=SECOND_ALUMNI_EMAIL,
                    password=encrypt_password(ALUMNI_PASSWORD),
                    role="alumni",
                    email_verified=1,
                    display_name="Second Verified Alum",
                    programme="BSc Computer Science",
                    faculty="Science and Technology",
                    department="Computing and Information Technology",
                )
            )
            session.commit()
    register_website_observer()
    for email, password in (
        (ADMIN_EMAIL, ADMIN_PASSWORD),
        (ALUMNI_EMAIL, ALUMNI_PASSWORD),
        (SECOND_ALUMNI_EMAIL, ALUMNI_PASSWORD),
    ):
        login(client, email, password)


def teardown_module() -> None:
    notification_publisher.unsubscribe(website_notification_observer)


def _user_id(email: str) -> int:
    with Session(engine) as session:
        return int(
            session.exec(select(User.id).where(User.email == email)).one()
        )


def _login(email: str, password: str) -> dict:
    return login(client, email, password)


def _submit_and_publish(title: str, author_id: int, admin_id: int) -> int:
    payload = complete_listing_payload(
        {
            "kind": "job",
            "title": title,
            "body": "Moderation test body",
            "faculty": "Science and Technology",
            "department": "Computing and Information Technology",
        }
    )
    response = client.post(
        "/api/boards/listings",
        json=payload,
        headers=auth_headers(client, author_id),
    )
    assert response.status_code == 200
    listing_id = response.json()["listing"]["id"]
    published = client.post(
        f"/api/admin/listings/{listing_id}/publish",
        headers=auth_headers(client, admin_id),
    )
    assert published.status_code == 200
    return listing_id


def _moderation_post(path: str, admin_id: int, field: str, value: str):
    return client.post(
        path,
        data={field: value},
        headers=auth_headers(client, admin_id),
        follow_redirects=False,
    )


def _inbox(user_id: int) -> list[dict]:
    response = client.get("/api/notifications", headers=auth_headers(client, user_id))
    assert response.status_code == 200
    return response.json()["notifications"]


def _notices(user_id: int, event_type: str, needle: str) -> list[dict]:
    return [
        row for row in _inbox(user_id)
        if row["event_type"] == event_type and needle in row["message"]
    ]


def _row(listing_id: int) -> dict:
    author_id = _user_id(ALUMNI_EMAIL)
    return next(row for row in boards.list_by_author(author_id) if row["id"] == listing_id)


def test_warning_keeps_listing_live_and_notifies_only_author():
    author_id = _user_id(ALUMNI_EMAIL)
    admin_id = _user_id(ADMIN_EMAIL)
    second_id = _user_id(SECOND_ALUMNI_EMAIL)
    title = "Warning Keeps Live Listing"
    listing_id = _submit_and_publish(title, author_id, admin_id)

    # The original publish notification is deliberately broad.
    assert _notices(author_id, LISTING_PUBLISHED, title)
    assert _notices(second_id, LISTING_PUBLISHED, title)

    message = "Update the salary range <script>alert(1)</script>"
    response = _moderation_post(
        f"/admin/listings/{listing_id}/warn", admin_id, "warning_message", message
    )
    assert response.status_code == 303

    row = _row(listing_id)
    assert row["status"] == "published"
    assert row["warning_message"] == message
    assert row["warned_by"] == admin_id
    assert row["warned_at"]

    public_rows = client.get(
        "/api/boards", headers=auth_headers(client, author_id)
    ).json()["listings"]
    public_row = next(row for row in public_rows if row["id"] == listing_id)
    for field in (
        "warning_message", "warned_by", "warned_at", "removal_reason",
        "removed_by", "removed_at", "removal_event_id",
    ):
        assert field not in public_row

    author_notices = _notices(author_id, LISTING_WARNING, title)
    assert len(author_notices) == 1
    assert message in author_notices[0]["message"]
    assert not [row for row in _inbox(second_id) if row["event_type"] == LISTING_WARNING]
    assert not [row for row in _inbox(admin_id) if row["event_type"] == LISTING_WARNING]

    page = client.get(
        "/admin/listings", headers=auth_headers(client, admin_id)
    ).text
    assert "Warn author" in page
    assert "Remove from boards" in page
    assert "<option value=\"removed\"" in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "<script>alert(1)</script>" not in page


def test_removal_hides_listing_preserves_record_and_notifies_author():
    author_id = _user_id(ALUMNI_EMAIL)
    admin_id = _user_id(ADMIN_EMAIL)
    second_id = _user_id(SECOND_ALUMNI_EMAIL)
    title = "Removed Policy Violation Listing"
    listing_id = _submit_and_publish(title, author_id, admin_id)
    count_before = boards.count_published()

    reason = "Misleading details <img src=x onerror=alert(1)>"
    response = _moderation_post(
        f"/admin/listings/{listing_id}/remove", admin_id, "removal_reason", reason
    )
    assert response.status_code == 303

    row = _row(listing_id)
    assert row["status"] == "removed"
    assert row["removal_reason"] == reason
    assert row["removed_by"] == admin_id
    assert row["removed_at"]
    assert row["removal_event_id"] == f"listing-removed:{listing_id}"

    assert boards.count_published() == count_before - 1
    public_ids = [
        row["id"] for row in client.get(
            "/api/boards", headers=auth_headers(client, author_id)
        ).json()["listings"]
    ]
    assert listing_id not in public_ids
    board_page = client.get(
        "/app", headers=auth_headers(client, author_id)
    ).text
    assert title not in board_page

    admin_page = client.get(
        "/admin/listings?listing_status=removed",
        headers=auth_headers(client, admin_id),
    ).text
    assert title in admin_page
    assert "Removed by" in admin_page
    assert "&lt;img src=x onerror=alert(1)&gt;" in admin_page
    assert "<img src=x onerror=alert(1)>" not in admin_page

    published_page = client.get(
        "/admin/listings?listing_status=published",
        headers=auth_headers(client, admin_id),
    ).text
    assert title not in published_page

    dashboard = client.get(
        "/app/dashboard", headers=auth_headers(client, author_id)
    ).text
    assert "Removed by admin" in dashboard
    assert "Reason:" in dashboard
    assert "&lt;img src=x onerror=alert(1)&gt;" in dashboard

    author_notices = _notices(author_id, LISTING_REMOVED, title)
    assert len(author_notices) == 1
    assert reason in author_notices[0]["message"]
    assert not [row for row in _inbox(second_id) if row["event_type"] == LISTING_REMOVED]
    assert not [row for row in _inbox(admin_id) if row["event_type"] == LISTING_REMOVED]


def test_retrying_completed_removal_does_not_duplicate_notification():
    author_id = _user_id(ALUMNI_EMAIL)
    admin_id = _user_id(ADMIN_EMAIL)
    title = "Idempotent Removal Listing"
    listing_id = _submit_and_publish(title, author_id, admin_id)

    first = boards.remove_listing_from_boards(admin_id, listing_id, "Original reason")
    second = boards.remove_listing_from_boards(admin_id, listing_id, "Retry reason")

    assert first["ok"] is True
    assert first["already_removed"] is False
    assert second["ok"] is True
    assert second["already_removed"] is True

    notices = _notices(author_id, LISTING_REMOVED, title)
    assert len(notices) == 1
    assert "Original reason" in notices[0]["message"]


def test_moderation_requires_admin_role_csrf_and_reasons():
    author_id = _user_id(ALUMNI_EMAIL)
    admin_id = _user_id(ADMIN_EMAIL)
    title = "Protected Moderation Listing"
    listing_id = _submit_and_publish(title, author_id, admin_id)

    assert client.post(
        f"/admin/listings/{listing_id}/warn",
        data={"warning_message": "Forbidden"},
        headers=auth_headers(client, author_id),
        follow_redirects=False,
    ).status_code == 403
    assert client.post(
        f"/admin/listings/{listing_id}/remove",
        data={"removal_reason": "Forbidden"},
        headers=auth_headers(client, author_id),
        follow_redirects=False,
    ).status_code == 403

    anonymous = TestClient(app)
    assert anonymous.post(
        f"/admin/listings/{listing_id}/warn", data={"warning_message": "Forbidden"}
    ).status_code in {401, 403}

    auth_headers(client, admin_id)
    client.headers.pop("X-CSRF-Token", None)
    assert client.post(
        f"/admin/listings/{listing_id}/warn",
        data={"warning_message": "No CSRF"},
        follow_redirects=False,
    ).status_code == 403

    auth_headers(client, admin_id)
    assert client.post(
        f"/admin/listings/{listing_id}/warn",
        data={"warning_message": "   "},
        follow_redirects=False,
    ).status_code == 303
    assert client.post(
        f"/admin/listings/{listing_id}/remove",
        data={"removal_reason": "  "},
        follow_redirects=False,
    ).status_code == 303

    row = _row(listing_id)
    assert row["status"] == "published"
    assert row["warning_message"] is None

    page = client.get("/admin/listings").text
    assert "warning message is required" in page
    assert "removal reason is required" in page


def test_existing_database_gains_moderation_columns(tmp_path, monkeypatch):
    legacy_engine = create_engine(f"sqlite:///{tmp_path / 'moderation-legacy.db'}")
    with legacy_engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE listing ("
                "id INTEGER PRIMARY KEY, author_id INTEGER, kind VARCHAR, "
                "title VARCHAR, body VARCHAR, status VARCHAR, created_at VARCHAR)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO listing "
                "(id, author_id, kind, title, body, status, created_at) "
                "VALUES (1, 2, 'job', 'Legacy Job', 'Body', 'published', 'now')"
            )
        )
    monkeypatch.setattr(database_module, "engine", legacy_engine)

    database_module._ensure_listing_moderation_columns()
    database_module._ensure_listing_moderation_columns()

    columns = {
        column["name"] for column in inspect(legacy_engine).get_columns("listing")
    }
    assert {
        "warning_message", "warned_by", "warned_at",
        "removal_reason", "removed_by", "removed_at", "removal_event_id",
    } <= columns
