"""Static landing preview and board browsing access control."""

import re

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.database import engine
from app.main import app
from app.models.user import User
from app.seed import seed
from app.services import boards
from app.utilities.security import create_access_token
from tests.listing_auth_helpers import (
    VERIFIED_ALUMNI_EMAIL,
    VERIFIED_ALUMNI_PASSWORD,
    login,
)

REMOVED_FEATURED_TEXT = (
    "Featured opportunities",
    "A snapshot of currently published jobs and events.",
    "Latest jobs",
    "Upcoming events",
    "Sign in or register to explore jobs and events",
    "No featured job opportunities are available right now.",
    "No featured events are available right now.",
    "Browse all jobs",
    "Browse all events",
)
DISTINCTIVE_DETAILS = (
    "Distinctive Graduate Role",
    "Only verified alumni may read this description.",
    "Distinctive Partner",
    "Mona",
    "Engineering",
    "2099-12-31",
)
SAMPLE_PREVIEW_TEXT = (
    "Junior Software Developer",
    "Example Technology Ltd.",
    "Alumni Career Networking Evening",
    "These examples are for illustration only and are not real opportunities.",
)


def setup_module() -> None:
    seed(reset=True)


def _user_id(email: str) -> int:
    with Session(engine) as session:
        return session.exec(select(User).where(User.email == email)).one().id


def _publish_distinctive() -> None:
    result = boards.submit_listing(
        _user_id(VERIFIED_ALUMNI_EMAIL),
        kind="job",
        title="Distinctive Graduate Role",
        body="Only verified alumni may read this description.",
        company_name="Distinctive Partner",
        location="Mona",
        category="Engineering",
        application_instructions="Apply by email",
        faculty="Science and Technology",
        application_deadline="2099-12-31",
    )
    assert result.get("ok"), result
    assert boards.publish_listing(
        _user_id("admin@uwi.edu"), result["listing"]["id"]
    ).get("ok")


def _assert_landing_has_no_featured_content(html):
    assert 'id="featured"' not in html
    for text in REMOVED_FEATURED_TEXT:
        assert text not in html


def _assert_static_preview_present(html):
    assert 'id="explore-board"' in html
    for text in SAMPLE_PREVIEW_TEXT:
        assert text in html
    assert html.count(">Example</span>") == 2


def test_anonymous_landing_omits_featured_content_and_listing_details():
    _publish_distinctive()

    page = TestClient(app).get("/")

    assert page.status_code == 200
    _assert_landing_has_no_featured_content(page.text)
    _assert_static_preview_present(page.text)
    assert re.search(r'href="[^"]*/login">Sign in</a>', page.text)
    assert re.search(r'href="[^"]*/register">Join UWI Connect</a>', page.text)
    for detail in DISTINCTIVE_DETAILS:
        assert detail not in page.text
    assert "/api/boards" not in page.text


def test_verified_alumni_keeps_board_access_without_landing_features():
    _publish_distinctive()
    client = TestClient(app)
    login(client, VERIFIED_ALUMNI_EMAIL, VERIFIED_ALUMNI_PASSWORD)

    page = client.get("/")

    assert page.status_code == 200
    _assert_landing_has_no_featured_content(page.text)
    _assert_static_preview_present(page.text)
    for detail in DISTINCTIVE_DETAILS:
        assert detail not in page.text
    assert ">Browse jobs</a>" in page.text
    assert ">Explore events</a>" in page.text
    assert client.get("/api/boards").status_code == 200


@pytest.mark.parametrize(
    ("email", "password", "status"),
    [
        ("alumni.pending@gmail.com", "alumni-dev", 401),
        ("admin@uwi.edu", "admin-dev", 403),
    ],
)
def test_ineligible_accounts_see_no_featured_content_and_cannot_browse(
    email, password, status
):
    _publish_distinctive()
    client = TestClient(app)
    if email == "alumni.pending@gmail.com":
        client.cookies.set(
            "access_token", create_access_token({"sub": str(_user_id(email))})
        )
    else:
        login(client, email, password)

    page = client.get("/")

    assert page.status_code == 200
    _assert_landing_has_no_featured_content(page.text)
    _assert_static_preview_present(page.text)
    for detail in DISTINCTIVE_DETAILS:
        assert detail not in page.text
    assert client.get("/api/boards").status_code == status
    assert client.get("/app").status_code == status


@pytest.mark.parametrize(
    ("account_active", "account_revoked"),
    [(False, False), (True, True)],
)
def test_inaccessible_account_loses_landing_features_and_board_access(
    account_active, account_revoked
):
    _publish_distinctive()
    client = TestClient(app)
    alum_id = login(client, VERIFIED_ALUMNI_EMAIL, VERIFIED_ALUMNI_PASSWORD)["id"]

    with Session(engine) as session:
        user = session.get(User, alum_id)
        original = (user.account_active, user.account_revoked)
        user.account_active = account_active
        user.account_revoked = account_revoked
        session.add(user)
        session.commit()

    try:
        page = client.get("/")

        assert page.status_code == 200
        _assert_landing_has_no_featured_content(page.text)
        _assert_static_preview_present(page.text)
        for detail in DISTINCTIVE_DETAILS:
            assert detail not in page.text
        assert client.get("/api/boards").status_code == 401
        assert client.get("/app").status_code == 401
    finally:
        with Session(engine) as session:
            user = session.get(User, alum_id)
            user.account_active, user.account_revoked = original
            session.add(user)
            session.commit()
