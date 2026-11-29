import re
from html import unescape
from pathlib import Path

import pytest
from csrf_test_helpers import csrf_token_from_html
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.database import engine
from app.main import app
from app.models.listing import Listing
from app.seed import seed
from tests.listing_auth_helpers import (
    VERIFIED_ALUMNI_EMAIL,
    VERIFIED_ALUMNI_PASSWORD,
    auth_headers,
    login,
)
from tests.listing_test_helpers import complete_listing_payload


@pytest.fixture()
def client():
    seed(reset=True)
    return TestClient(app)


def _web_login(client: TestClient) -> None:
    csrf_token = csrf_token_from_html(client.get("/login").text)
    response = client.post(
        "/login",
        data={
            "username": VERIFIED_ALUMNI_EMAIL,
            "password": VERIFIED_ALUMNI_PASSWORD,
            "csrf_token": csrf_token,
        },
        follow_redirects=False,
    )
    assert response.status_code == 303


def _publish(client: TestClient, admin_id: int, alum_id: int, payload: dict) -> int:
    created = client.post(
        "/api/boards/listings",
        json=complete_listing_payload(payload),
        headers=auth_headers(client, alum_id),
    )
    assert created.status_code == 200, created.text
    listing_id = created.json()["listing"]["id"]
    published = client.post(
        f"/api/admin/listings/{listing_id}/publish",
        headers=auth_headers(client, admin_id),
    )
    assert published.status_code == 200, published.text
    return listing_id


def _tab_count(page: str, label: str) -> int:
    pattern = rf'{label}\s*<span class="board-tab-count">\((\d+)\)</span>'
    match = re.search(pattern, page)
    assert match, f"Missing tab count for {label}"
    return int(match.group(1))


def _tab_url(page: str, label: str) -> str:
    anchors = re.finditer(
        r'<a class="board-tab[^"]*" href="([^"]+)"[^>]*>.*?</a>',
        page,
        re.DOTALL,
    )
    for anchor in anchors:
        if re.search(rf'{label}\s*<span class="board-tab-count">', anchor.group(0)):
            return unescape(anchor.group(1))
    raise AssertionError(f"Missing tab link for {label}")


def _card_count(page: str) -> int:
    return page.count('<article class="card h-100">')


def test_default_illustrations_are_local_and_reusable(client):
    job = client.get("/static/images/default-job.svg")
    event = client.get("/static/images/default-event.svg")

    assert job.status_code == 200
    assert event.status_code == 200
    assert "<svg" in job.text and "<text" not in job.text.lower()
    assert "<svg" in event.text and "<text" not in event.text.lower()
    assert "#E8F0FA" in job.text and "#102B4E" in job.text
    assert "#FFF3DA" in event.text and "#B88913" in event.text


def test_cards_use_the_correct_default_illustration(client):
    admin = login(client, "admin@uwi.edu", "admin-dev")
    alum = login(client, VERIFIED_ALUMNI_EMAIL, VERIFIED_ALUMNI_PASSWORD)
    _publish(client, admin["id"], alum["id"], {
        "kind": "job", "title": "Illustration job", "body": "Redesign marker job",
    })
    _publish(client, admin["id"], alum["id"], {
        "kind": "event", "title": "Illustration event", "body": "Redesign marker event",
    })
    _web_login(client)

    page = client.get("/app", params={"q": "Redesign marker"})

    assert _card_count(page.text) == 2
    assert page.text.count("/static/images/default-job.svg") == 1
    assert page.text.count("/static/images/default-event.svg") == 1
    assert 'width="120" height="120" alt=""' in page.text
    assert "ResizeObserver" not in page.text
    assert 'data-board-details="board-details-' in page.text


def test_tab_counts_are_dynamic_and_hide_unavailable_listings(client):
    admin = login(client, "admin@uwi.edu", "admin-dev")
    alum = login(client, VERIFIED_ALUMNI_EMAIL, VERIFIED_ALUMNI_PASSWORD)
    _publish(client, admin["id"], alum["id"], {
        "kind": "job", "title": "Visible tab job", "body": "Tab marker",
    })
    _publish(client, admin["id"], alum["id"], {
        "kind": "event", "title": "Visible tab event", "body": "Tab marker",
    })
    with Session(engine) as session:
        session.add_all([
            Listing(
                author_id=alum["id"], kind="job", status="pending",
                title="Hidden pending tab job", body="Tab marker",
                created_at="2026-11-29",
            ),
            Listing(
                author_id=alum["id"], kind="event", status="rejected",
                title="Hidden rejected tab event", body="Tab marker",
                created_at="2026-11-29",
            ),
            Listing(
                author_id=alum["id"], kind="job", status="published",
                title="Hidden expired tab job", body="Tab marker",
                created_at="2026-11-29", application_deadline="2020-01-01",
            ),
            Listing(
                author_id=alum["id"], kind="event", status="published",
                title="Hidden expired tab event", body="Tab marker",
                created_at="2026-11-29", event_date="2020-01-01",
            ),
        ])
        session.commit()
    _web_login(client)

    page = client.get("/app", params={"q": "Tab marker"})
    visible = client.get("/api/boards", params={"q": "Tab marker"}).json()["listings"]
    expected_jobs = sum(1 for row in visible if row["kind"] == "job")
    expected_events = sum(1 for row in visible if row["kind"] == "event")

    assert _tab_count(page.text, "All") == len(visible)
    assert _tab_count(page.text, "Jobs") == expected_jobs
    assert _tab_count(page.text, "Events") == expected_events
    assert "http://testserver/app?q=Tab+marker&faculty=&department=&kind=" in unescape(page.text)
    for hidden in (
        "Hidden pending tab job",
        "Hidden rejected tab event",
        "Hidden expired tab job",
        "Hidden expired tab event",
    ):
        assert hidden not in page.text

    jobs_page = client.get(_tab_url(page.text, "Jobs"))
    assert "Visible tab job" in jobs_page.text
    assert "Visible tab event" not in jobs_page.text


def test_nine_cards_per_page_with_numbered_pagination_and_preserved_filters(client):
    alum = login(client, VERIFIED_ALUMNI_EMAIL, VERIFIED_ALUMNI_PASSWORD)
    with Session(engine) as session:
        for index in range(11):
            session.add(Listing(
                author_id=alum["id"], kind="job", status="published",
                title=f"Paged listing {index}", body="Pagination marker",
                created_at="2026-11-29", faculty="Engineering",
                department="Chemical Engineering",
            ))
        session.commit()
    _web_login(client)
    filters = {
        "q": "Pagination marker",
        "faculty": "Engineering",
        "department": "Chemical Engineering",
    }

    first = client.get("/app", params=filters)
    assert first.status_code == 200
    assert _card_count(first.text) == 9
    assert "Page 1 of 2" in first.text
    assert 'class="board-page is-active" aria-current="page">1</span>' in first.text
    assert ">2</a>" in first.text
    assert 'name="q" value="Pagination marker"' in first.text

    next_url = unescape(re.search(r'href="([^"]+)">Next</a>', first.text).group(1))
    second = client.get(next_url)
    assert _card_count(second.text) == 2
    assert "Page 2 of 2" in second.text
    assert ">Previous</a>" in second.text
    assert ">Next</a>" not in second.text
    assert "faculty" in second.text and "Chemical Engineering" in second.text

    clear_url = re.search(r'href="([^"]+)">Clear filters</a>', second.text).group(1)
    cleared = client.get(clear_url)
    assert clear_url == "http://testserver/app"
    assert 'name="q" value=""' in cleared.text
    assert "Paged listing 10" in cleared.text


def test_header_filter_panel_and_detail_dialog_are_present(client):
    admin = login(client, "admin@uwi.edu", "admin-dev")
    alum = login(client, VERIFIED_ALUMNI_EMAIL, VERIFIED_ALUMNI_PASSWORD)
    _publish(client, admin["id"], alum["id"], {
        "kind": "job", "title": "Detail dialog job", "body": "Dialog marker",
    })
    _web_login(client)

    page = client.get("/app", params={"q": "Dialog marker"})

    assert '<body class="boards-page">' in page.text
    assert 'class="app-page-hero"' in page.text
    assert "Alumni Boards" in page.text
    assert "Discover job opportunities and events within the UWI alumni community." in page.text
    assert 'class="filter-bar filter-bar--floating"' in page.text
    assert 'placeholder="Search jobs, events, or keywords..."' in page.text
    assert '>Clear filters</a>' in page.text
    assert "css/boards.css?v=" in page.text
    assert '<dialog' in page.text
    assert "dialog.showModal()" in page.text
    assert "Visible tab job" not in page.text


def test_header_stacks_and_illustrations_are_contained():
    css_path = Path(__file__).resolve().parents[1] / "app/static/css/boards.css"
    css = css_path.read_text(encoding="utf-8")

    header = re.search(r"\.board-header-inner\s*\{([^}]*)\}", css)
    assert header
    assert "flex-direction: column" in header.group(1)
    assert "align-items: flex-start" in header.group(1)

    media = re.search(r"\.board-card-media\s*\{([^}]*)\}", css)
    assert media
    assert "display: flex" in media.group(1)
    assert "align-items: center" in media.group(1)
    assert "justify-content: center" in media.group(1)

    image = re.search(r"\.board-card-media img\s*\{([^}]*)\}", css)
    assert image
    assert "width: 88px" in image.group(1)
    assert "height: 88px" in image.group(1)
    assert "object-fit: contain" in image.group(1)

    mobile_image = re.search(
        r"@media \(max-width: 767\.98px\).*?\.board-card-media img\s*\{([^}]*)\}",
        css,
        re.DOTALL,
    )
    assert mobile_image
    assert "width: 76px" in mobile_image.group(1)


def test_counts_fall_back_to_rendered_listings_without_route_context():
    from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader

    templates = Path(__file__).resolve().parents[1] / "app/templates"
    env = Environment(
        loader=ChoiceLoader([
            DictLoader({
                "authenticated-base.html": "{% block subpage_content %}{% endblock %}",
                "base.html": "{% block content %}{% endblock %}",
            }),
            FileSystemLoader(templates),
        ]),
        autoescape=False,
    )
    env.globals["url_for"] = lambda *args, **kwargs: "/"

    def sample(listing_id: int, kind: str) -> dict:
        return {
            "id": listing_id,
            "kind": kind,
            "title": f"Fallback {kind}",
            "body": "Fallback body",
            "created_at": "2026-11-29",
        }

    html = env.get_template("app.html").render(
        listings=[sample(1, "job"), sample(2, "event")],
        q="",
        kind="",
        user={"role": "alumni"},
    )

    assert 'All <span class="board-tab-count">(2)</span>' in html
    assert 'Jobs <span class="board-tab-count">(1)</span>' in html
    assert 'Events <span class="board-tab-count">(1)</span>' in html
    assert '<p class="board-results-count">2 results</p>' in html

    single = env.get_template("app.html").render(
        listings=[sample(3, "job")],
        q="",
        kind="",
        user={"role": "alumni"},
    )
    assert '<p class="board-results-count">1 result</p>' in single
