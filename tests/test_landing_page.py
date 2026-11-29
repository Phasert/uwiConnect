import re

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.database import engine
from app.main import app
from app.models.listing import Listing
from app.models.notification import Notification
from app.seed import seed
from tests.listing_auth_helpers import login as authenticate

ALUMNI_EMAIL = "alumni.verified@my.uwi.edu"
ALUMNI_PASSWORD = "alumni-dev"
ADMIN_EMAIL = "admin@uwi.edu"
ADMIN_PASSWORD = "admin-dev"

REMOVED_FEATURED_TEXT = (
    "Featured opportunities",
    "A snapshot of currently published jobs and events.",
    "Latest jobs",
    "Upcoming events",
    "All jobs",
    "All events",
    "Job opportunities are shared with verified alumni.",
    "Alumni events are shared with verified alumni.",
    "Sign in or register to explore jobs and events",
    "No featured job opportunities are available right now.",
    "No featured events are available right now.",
    "Browse all jobs",
    "Browse all events",
)
SAMPLE_PREVIEW_TEXT = (
    "Explore the board",
    "A preview of how jobs and events appear on UWI Connect.",
    "Junior Software Developer",
    "Example Technology Ltd.",
    "St. Augustine",
    "Build your experience developing web applications with a collaborative team.",
    "Alumni Career Networking Evening",
    "UWI St. Augustine",
    "Connect with fellow alumni and explore career opportunities.",
    "These examples are for illustration only and are not real opportunities.",
)


@pytest.fixture(scope="module", autouse=True)
def seeded_database():
    seed(reset=True)


def _client(email, password):
    client = TestClient(app)
    authenticate(client, email, password)
    return client


def _assert_featured_section_absent(html):
    assert 'id="featured"' not in html
    for text in REMOVED_FEATURED_TEXT:
        assert text not in html


def _preview_section(html):
    assert 'id="explore-board"' in html
    start = html.index('id="explore-board"')
    end = html.index("<footer", start)
    return html[start:end]


def _assert_sample_preview(html):
    section = _preview_section(html)
    for text in SAMPLE_PREVIEW_TEXT:
        assert text in section
    assert "Sample listings" not in section
    assert section.count('class="card h-100"') == 2
    assert section.count(">Example</span>") == 2
    assert section.count(">Job</span>") == 1
    assert section.count(">Event</span>") == 1
    for invented in ("Apply by", "How to apply", "Registration:", "Posted "):
        assert invented not in section
    return section


def test_landing_page_loads_with_uwi_connect_branding():
    page = TestClient(app).get("/")

    assert page.status_code == 200
    assert "UWI Connect" in page.text
    assert "CampusWire" not in page.text
    assert "Connect with Opportunities." in page.text
    assert "Stay Connected to UWI." in page.text
    assert "Discover career opportunities, explore alumni events" in page.text
    assert "Not an official UWI service." in page.text
    assert "admin@uwi.edu" not in page.text


def test_landing_page_contains_expected_sections():
    page = TestClient(app).get("/")

    for text in (
        "Career Opportunities",
        "Alumni Events",
        "Community Connections",
        "How UWI Connect works",
        "Explore the board",
    ):
        assert text in page.text

    assert len(re.findall(r"<h1\b", page.text)) == 1
    assert len(re.findall(r"<h2\b", page.text)) == 4
    _assert_featured_section_absent(page.text)
    _assert_sample_preview(page.text)


def test_removed_featured_section_is_absent_from_logged_out_landing():
    page = TestClient(app).get("/")

    assert page.status_code == 200
    _assert_featured_section_absent(page.text)


def test_explore_board_preview_shows_exactly_two_static_examples():
    page = TestClient(app).get("/")

    assert page.status_code == 200
    section = _assert_sample_preview(page.text)
    assert "Sign in to browse current jobs and events" in section
    assert re.search(r'href="[^"]*/login">Sign in</a>', section)
    assert re.search(r'href="[^"]*/register">Join UWI Connect</a>', section)
    assert "btn-landing-ghost-light" in section
    assert "?next=" not in section
    assert "redirect" not in section.lower()


def test_explore_board_preview_creates_no_listing_or_notification_records():
    def _counts():
        with Session(engine) as session:
            return (
                len(session.exec(select(Listing)).all()),
                len(session.exec(select(Notification)).all()),
            )

    before = _counts()
    page = TestClient(app).get("/")

    assert page.status_code == 200
    assert _preview_section(page.text)
    assert _counts() == before


def test_footer_back_to_top_targets_stable_top_id():
    page = TestClient(app).get("/")

    assert page.status_code == 200
    assert page.text.count('id="top"') == 1
    assert 'href="#top">Back to top</a>' in page.text
    assert ">Home</a>" not in page.text
    assert ">Sign in</a>" in page.text
    assert ">Join UWI Connect</a>" in page.text


def test_anonymous_navigation_shows_sign_in_and_no_board_links():
    page = TestClient(app).get("/")

    assert ">Sign in</a>" in page.text
    assert "/api/boards" not in page.text
    assert ">Home</a>" not in page.text
    assert ">Register</a>" not in page.text
    assert 'href="#top">Back to top</a>' in page.text
    assert re.search(r'href="[^"]*/app(?:/dashboard)?(?:[?#]|")', page.text) is None
    assert "My submissions" not in page.text
    assert "Admin dashboard" not in page.text
    assert "Sign out" not in page.text
    assert ">Browse boards</a>" not in page.text
    assert "/register" in page.text
    assert 'id="notificationMenu"' not in page.text
    assert re.search(r'action="[^"]*/logout"', page.text) is None
    assert "?next=" not in page.text


def test_alumni_navigation_shows_dashboard_bell_and_logout():
    page = _client(ALUMNI_EMAIL, ALUMNI_PASSWORD).get("/")

    assert page.status_code == 200
    assert "<title>UWI Connect · Alumni Opportunities and Events</title>" in page.text
    assert re.search(r'href="[^"]*/app/dashboard">My submissions</a>', page.text)
    assert ">My submissions</a>" in page.text
    assert 'id="notificationMenu"' in page.text
    assert 'data-stream-url="/api/notifications/stream"' in page.text
    assert re.search(r'action="[^"]*/logout"', page.text) is not None
    assert 'name="csrf_token"' in page.text
    assert page.text.count("notifications.js") == 1
    assert ">Admin dashboard</a>" not in page.text
    section = _assert_sample_preview(page.text)
    assert ">Browse boards</a>" in section
    assert "Sign in to browse current jobs and events" not in section


def test_admin_navigation_shows_admin_dashboard_link():
    page = _client(ADMIN_EMAIL, ADMIN_PASSWORD).get("/")

    assert page.status_code == 200
    assert re.search(r'href="[^"]*/admin"', page.text) is not None
    assert ">Admin dashboard</a>" in page.text
    assert "My submissions" not in page.text
    assert re.search(r'href="[^"]*/app/dashboard', page.text) is None
    section = _assert_sample_preview(page.text)
    assert ">Browse boards</a>" not in section
    assert re.search(r'href="[^"]*/admin">Go to dashboard</a>', section)
    assert "btn-landing-ghost-light" in section


def test_existing_protected_routes_still_require_authentication():
    client = TestClient(app)

    for path in (
        "/api/boards",
        "/app",
        "/app/dashboard",
        "/admin",
        "/admin/moderation",
        "/admin/revisions",
        "/admin/deletions",
        "/admin/campaigns",
        "/admin/campaigns/new",
    ):
        assert client.get(path).status_code == 401
