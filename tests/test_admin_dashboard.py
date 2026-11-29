import re

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.seed import seed
from app.services import board_auth, boards, campaigns
from app.services.observer import notification_publisher
from app.services.website_notifications import register_website_observer
from tests.campaign_test_helpers import RecordingObserver, add_user, isolate_publisher
from tests.csrf_test_helpers import csrf_token_from_html

ADMIN_EMAIL = "admin@uwi.edu"
ADMIN_PASSWORD = "admin-dev"
ALUMNI_EMAIL = "alumni.verified@my.uwi.edu"
ALUMNI_PASSWORD = "alumni-dev"

ADMIN_PAGES = (
    "/admin",
    "/admin/listings",
    "/admin/moderation",
    "/admin/revisions",
    "/admin/deletions",
    "/admin/campaigns",
    "/admin/campaigns/new",
)
ADMIN_SUBPAGES = ADMIN_PAGES[1:]


@pytest.fixture(scope="module", autouse=True)
def seeded_database():
    seed(reset=True)


def _login(email, password):
    client = TestClient(app)
    csrf_token = csrf_token_from_html(client.get("/login").text)
    response = client.post(
        "/login",
        data={
            "username": email,
            "password": password,
            "csrf_token": csrf_token,
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    csrf_token = client.get("/api/auth/csrf").json()["csrf_token"]
    client.headers.update({"X-CSRF-Token": csrf_token})
    return client


@pytest.fixture
def admin_client():
    return _login(ADMIN_EMAIL, ADMIN_PASSWORD)


@pytest.fixture
def alumni_client():
    return _login(ALUMNI_EMAIL, ALUMNI_PASSWORD)


def _alumni_id():
    return board_auth.login(ALUMNI_EMAIL, ALUMNI_PASSWORD)["id"]


def _admin_id():
    return board_auth.login(ADMIN_EMAIL, ADMIN_PASSWORD)["id"]


def _submit_listing(client, kind, title, **extra):
    data = {
        "kind": kind,
        "title": title,
        "body": "Detailed description for admin review.",
        "location": "St. Augustine",
    }
    if kind == "job":
        data.update(
            {
                "company_name": "Campus Employer",
                "application_instructions": "Apply through the portal",
                "faculty": "Science and Technology",
                "department": "Computing and Information Technology",
                "application_deadline": "2099-07-01",
                "category": "Engineering",
            }
        )
    else:
        data.update(
            {
                "event_date": "2099-06-15",
                "event_time": "18:00",
                "category": "Networking",
                "registration_information": "Register online",
            }
        )
    data.update(extra)
    data.setdefault("terms_agreed", "yes")
    response = client.post("/app/dashboard/submit", data=data, follow_redirects=False)
    assert response.status_code == 303
    rows = [row for row in boards.list_by_author(_alumni_id()) if row["title"] == title]
    return rows[-1]["id"]


def _request_deletion(client, listing_id, reason="Admin dashboard reason"):
    response = client.post(
        f"/api/boards/listings/{listing_id}/deletion-request",
        json={"reason": reason},
    )
    assert response.status_code == 200


def _create_campaign(client, subject="Demo campaign", body="Alumni update"):
    response = client.post(
        "/admin/campaigns",
        data={"subject": subject, "body": body},
        follow_redirects=False,
    )
    assert response.status_code == 303
    return next(row for row in campaigns.list_campaigns() if row["subject"] == subject)


def _sample_listing(listing_id, **overrides):
    row = {
        "id": listing_id,
        "author_id": 9988,
        "kind": "job",
        "title": f"Sample listing {listing_id}",
        "body": "Sample description",
        "company_name": "Example & Co",
        "location": "Kingston",
        "category": None,
        "faculty": "Science and Technology",
        "department": "Computing",
        "application_instructions": "Apply online",
        "application_deadline": "2099-07-01",
        "event_date": None,
        "event_time": None,
        "registration_information": None,
        "status": "pending",
        "deletion_requested": False,
        "rejection_reason": None,
        "created_at": "2099-01-01T00:00:00+00:00",
    }
    row.update(overrides)
    return row


def _sample_revision(listing_id):
    return {
        "listing_id": listing_id,
        "requesting_author_id": 9988,
        "status": "pending",
        "requested_at": "2099-05-01T00:00:00+00:00",
        "original": _sample_listing(
            listing_id, status="published", title="Original Role"
        ),
        "proposed": {
            "kind": "job",
            "title": "Updated Role",
            "body": "Updated description",
            "company_name": "Example & Co",
            "location": "Kingston",
            "faculty": "Science and Technology",
            "department": "Computing",
            "application_instructions": "Apply online",
            "application_deadline": "2099-07-01",
            "event_date": None,
            "event_time": None,
            "category": None,
            "registration_information": None,
        },
    }


def _sample_campaign(campaign_id, **overrides):
    row = {
        "id": campaign_id,
        "subject": f"Campaign {campaign_id}",
        "body": "Campaign body",
        "status": "draft",
        "scheduled_at": None,
        "sent_at": None,
    }
    row.update(overrides)
    return row


def _submission_details(html):
    return re.findall(r'<dialog\b([^>]*id="submissionDetails\d+"[^>]*)>(.*?)</dialog>', html, re.DOTALL)


def _isolate_admin_context(
    monkeypatch,
    *,
    pending=None,
    deletions=None,
    revisions=None,
    campaign_rows=None,
    published=None,
    rejected=None,
    author_display_name="Test Author",
):
    pending = pending or []
    deletions = deletions or []
    revisions = revisions or []
    campaign_rows = campaign_rows or []
    published = published or []
    rejected = rejected or []
    campaign_counts = {
        "total": len(campaign_rows),
        "draft": sum(1 for row in campaign_rows if row.get("status") == "draft"),
        "scheduled": sum(1 for row in campaign_rows if row.get("status") == "scheduled"),
        "sending": sum(1 for row in campaign_rows if row.get("status") == "sending"),
        "sent": sum(1 for row in campaign_rows if row.get("status") == "sent"),
    }
    monkeypatch.setattr(
        "app.routers.admin_home.boards.list_pending",
        lambda *args, **kwargs: list(pending),
    )
    monkeypatch.setattr(
        "app.routers.admin_home.boards.count_pending", lambda: len(pending)
    )
    monkeypatch.setattr(
        "app.routers.admin_home.boards.list_deletion_requests",
        lambda admin_id, *args, **kwargs: {"ok": True, "listings": list(deletions)},
    )
    monkeypatch.setattr(
        "app.routers.admin_home.boards.count_deletion_requests",
        lambda admin_id: len(deletions),
    )
    monkeypatch.setattr(
        "app.routers.admin_home.boards.list_revision_requests",
        lambda admin_id, *args, **kwargs: {"ok": True, "revision_requests": list(revisions)},
    )
    monkeypatch.setattr(
        "app.routers.admin_home.boards.count_revision_requests",
        lambda admin_id: len(revisions),
    )
    monkeypatch.setattr(
        "app.routers.admin_home.campaigns.list_campaigns",
        lambda *args, **kwargs: list(campaign_rows),
    )
    monkeypatch.setattr(
        "app.routers.admin_home.campaigns.campaign_summary", lambda: dict(campaign_counts)
    )
    monkeypatch.setattr(
        "app.routers.admin_home.boards.browse_published", lambda: list(published)
    )
    monkeypatch.setattr(
        "app.routers.admin_home.boards.list_published", lambda: list(published)
    )
    monkeypatch.setattr(
        "app.routers.admin_home.boards.count_published", lambda: len(published)
    )
    monkeypatch.setattr(
        "app.routers.admin_home.boards.list_rejected", lambda *args, **kwargs: list(rejected)
    )
    monkeypatch.setattr(
        "app.routers.admin_home.get_user",
        lambda author_id: {"display_name": author_display_name},
    )


def test_admin_dashboard_requires_admin_session(admin_client, alumni_client):
    anonymous = TestClient(app)

    for path in ADMIN_PAGES:
        assert anonymous.get(path).status_code == 401
        assert alumni_client.get(path).status_code == 403

    assert (
        alumni_client.post(
            "/admin/listings/999999/publish", follow_redirects=False
        ).status_code
        == 403
    )
    assert (
        alumni_client.post(
            "/admin/campaigns",
            data={"subject": "Blocked", "body": "Blocked"},
            follow_redirects=False,
        ).status_code
        == 403
    )

    page = admin_client.get("/admin")
    assert page.status_code == 200
    assert "Alumni administration" in page.text
    assert "Admin overview" in page.text
    assert "Everything that needs your attention, all in one place." in page.text


def test_admin_uses_admin_dashboard_not_alumni_board(admin_client):
    assert admin_client.get("/app").status_code == 403
    page = admin_client.get("/admin")
    assert page.status_code == 200
    assert "Admin dashboard" in page.text
    assert re.search(r'href="[^"]*/admin">Admin</a>', page.text)
    assert ">Browse boards</a>" not in page.text
    assert "My submissions" not in page.text
    assert re.search(r'href="[^"]*/app/dashboard', page.text) is None


def test_overview_links_resolve_to_authenticated_pages(admin_client):
    page = admin_client.get("/admin")

    for label, path in (
        ("Pending submissions", "/admin/moderation"),
        ("Revision requests", "/admin/revisions"),
        ("Deletion requests", "/admin/deletions"),
    ):
        assert label in page.text
        assert f'href="http://testserver{path}"' in page.text
        assert admin_client.get(path).status_code == 200

    assert "New campaign" in page.text
    assert "Manage campaigns" in page.text
    assert 'href="http://testserver/admin/campaigns/new"' in page.text
    assert 'href="http://testserver/admin/campaigns"' in page.text
    campaign_panel = page.text.split('id="campaignCardHeading"', 1)[1].split(
        "</section>", 1
    )[0]
    assert "New campaign" not in campaign_panel
    assert "Manage campaigns" in campaign_panel
    assert "#campaignHeading" not in page.text
    for path in ("/admin/campaigns/new", "/admin/campaigns"):
        assert admin_client.get(path).status_code == 200

    for description in (
        "Job and event submissions awaiting moderation",
        "Published listing changes awaiting review",
        "Listings authors asked to remove permanently",
        "Listings currently live on the job and event board",
    ):
        assert description in page.text
    assert "User management" not in page.text
    for control in (
        'name="rejection_reason"',
        'data-confirm-delete="true"',
        "data-schedule-form",
        'name="subject"',
    ):
        assert control not in page.text


def test_overview_counts_match_page_specific_data(admin_client, monkeypatch):
    _isolate_admin_context(
        monkeypatch,
        pending=[_sample_listing(1), _sample_listing(2)],
        deletions=[
            _sample_listing(3, deletion_requested=True),
            _sample_listing(4, deletion_requested=True),
            _sample_listing(5, deletion_requested=True),
        ],
        revisions=[_sample_revision(6) for _ in range(4)],
        campaign_rows=[
            _sample_campaign(7),
            _sample_campaign(8, status="scheduled"),
            _sample_campaign(9, status="sent"),
        ],
        published=[{"id": value} for value in range(10, 15)],
    )

    html = admin_client.get("/admin").text

    expected = {
        "Pending submissions": 2,
        "Revision requests": 4,
        "Deletion requests": 3,
        "Published listings": 5,
    }
    for label, count in expected.items():
        pattern = rf"{re.escape(label)}.*?admin-summary-value[^>]*>\s*{count}\s*<"
        assert re.search(pattern, html, re.DOTALL), label

    assert "Total campaigns" in html
    assert re.search(r"admin-campaign-stat-value[^>]*>\s*3\s*</span>\s*<span class=\"admin-campaign-stat-label\">Total campaigns", html, re.DOTALL)
    assert re.search(r"admin-campaign-stat-value[^>]*>\s*1\s*</span>\s*<span class=\"admin-campaign-stat-label\">Drafts", html, re.DOTALL)
    assert re.search(r"admin-campaign-stat-value[^>]*>\s*1\s*</span>\s*<span class=\"admin-campaign-stat-label\">Scheduled", html, re.DOTALL)
    assert re.search(r"admin-campaign-stat-value[^>]*>\s*1\s*</span>\s*<span class=\"admin-campaign-stat-label\">Sent", html, re.DOTALL)
    assert 'href="http://testserver/admin/listings?listing_status=published"' in html
    assert 'aria-label="Published listings: 5. View published listings."' in html


def test_overview_pending_preview_limit_order_and_review_links(admin_client, monkeypatch):
    rows = [
        _sample_listing(100 + i, title=f"Listing {i}", created_at=f"2099-01-{i:02d}T00:00:00+00:00")
        for i in range(1, 8)
    ]
    # list_pending default sort is newest-first; emulate it
    rows_sorted = sorted(rows, key=lambda r: (r["created_at"], r["id"]), reverse=True)
    seen = {}

    def fake_list_pending(*args, **kwargs):
        seen["kwargs"] = kwargs
        limit = kwargs.get("limit")
        result = list(rows_sorted)
        return result[:limit] if limit is not None else result

    _isolate_admin_context(monkeypatch, pending=rows_sorted)
    monkeypatch.setattr("app.routers.admin_home.boards.list_pending", fake_list_pending)

    html = admin_client.get("/admin").text

    assert seen["kwargs"].get("sort") == "created_desc"
    assert seen["kwargs"].get("limit") == 5
    assert "Needs your attention" in html
    for i in range(7, 2, -1):
        assert f"Listing {i}" in html
        assert f'href="http://testserver/admin/moderation#submission{100 + i}"' in html
        assert "Review listing" in html
    assert "Listing 2" not in html
    assert "Listing 1" not in html
    assert html.index("Listing 7") < html.index("Listing 6") < html.index("Listing 3")

    attention = html.split('id="needsAttentionHeading"', 1)[1].split("</section>", 1)[0]
    assert "View all" not in attention
    assert "admin-panel-link" not in attention
    assert "Review listing" in attention
    assert "Needs your attention" in attention
    assert 'href="http://testserver/admin/moderation"' in html
    assert "View listing moderation" in html


def test_overview_review_target_is_discoverable_on_moderation(admin_client, monkeypatch):
    listing = _sample_listing(4242, title="Anchor Target")
    _isolate_admin_context(monkeypatch, pending=[listing])

    html = admin_client.get("/admin/moderation").text

    assert 'id="submission4242"' in html
    assert 'id="submissionDetails4242"' in html
    assert 'data-review-dialog="submissionDetails4242"' in html
    assert "js/admin-review.js" in html


@pytest.mark.parametrize(
    ("subpage", "queue", "action", "service"),
    [
        ("moderation", "pending", "reject", "reject_listing"),
        ("revisions", "revisions", "revision-request/deny", "deny_revision"),
        ("deletions", "deletions", "deletion-request/deny", "deny_deletion"),
    ],
)
def test_review_pagination_and_last_page_removal(
    admin_client, monkeypatch, subpage, queue, action, service
):
    rows = [
        _sample_revision(i) if queue == "revisions" else _sample_listing(i)
        for i in range(9101, 9110)
    ]
    _isolate_admin_context(monkeypatch, **{queue: rows})
    path = f"/admin/{subpage}"
    first = admin_client.get(path, params={"q": "sample", "kind": "job"})
    assert first.text.count("data-review-dialog=") == 8
    assert "Page 1 of 2" in first.text
    assert "page=2\">Next" in first.text

    second = admin_client.get(path, params={"q": "sample", "kind": "job", "page": 2})
    assert second.text.count("data-review-dialog=") == 1
    assert "Page 2 of 2" in second.text
    assert "page=1\">Previous" in second.text
    assert "q=sample" in second.text and "kind=job" in second.text

    endpoint = f"/admin/listings/9109/{action}?q=sample&kind=job&page=2"
    headers = {"Accept": "application/json"}
    monkeypatch.setattr(boards, service, lambda *args, **kwargs: {"ok": False, "error": "Review failed"})
    failed = admin_client.post(endpoint, headers=headers, data={"rejection_reason": "Keep this text"})
    assert failed.status_code == 400
    assert failed.json() == {"detail": "Review failed"}
    assert len(rows) == 9

    def review(*args, **kwargs):
        rows.pop()
        return {"ok": True}

    monkeypatch.setattr(boards, service, review)
    approved = admin_client.post(endpoint, headers=headers, data={"rejection_reason": "Keep this text"})
    assert approved.status_code == 200
    redirect = approved.json()["redirect"]
    assert "page=2#reviewHeading" in redirect
    page = admin_client.get(redirect)
    assert ("Page 1 of 1" in page.text) == (subpage != "moderation")
    assert "page=2" not in str(page.url)
    assert page.text.count("data-review-dialog=") == 8
    assert 'aria-label="Dismiss notification"' in page.text


def test_overview_empty_attention_state(admin_client, monkeypatch):
    _isolate_admin_context(monkeypatch, pending=[])

    html = admin_client.get("/admin").text

    assert "No submissions are waiting for review." in html
    assert "New job and event submissions will appear here" in html
    assert "View all" not in html
    assert 'href="http://testserver/admin/moderation"' in html


def test_overview_escapes_pending_preview_user_content(admin_client, monkeypatch):
    listing = _sample_listing(
        5151,
        title="<script>alert('x')</script>",
        author_id=777,
        created_at="2099-03-04T05:06:07+00:00",
    )
    _isolate_admin_context(
        monkeypatch,
        pending=[listing],
        author_display_name="<img src=x onerror=alert(1)>",
    )

    html = admin_client.get("/admin").text

    assert "<script>alert('x')</script>" not in html
    assert "&lt;script&gt;alert(&#39;x&#39;)&lt;/script&gt;" in html
    assert "<img src=x onerror=alert(1)>" not in html
    assert "&lt;img src=x onerror=alert(1)&gt;" in html
    assert "2099-03-04T05:06:07+00:00" in html


def test_subpages_have_explicit_back_links_and_scoped_styles(admin_client):
    for path in ADMIN_SUBPAGES:
        html = admin_client.get(path).text

        assert "← Back to admin dashboard" in html
        assert 'href="http://testserver/admin"' in html
        assert html.index("← Back to admin dashboard") < html.index("<h1")
        assert 'href="http://testserver/static/css/app.css' in html
        assert 'href="http://testserver/static/css/admin-dashboard.css"' in html
        assert 'class="admin-dashboard' in html


def test_each_subpage_renders_only_relevant_management_content(
    admin_client, monkeypatch
):
    _isolate_admin_context(
        monkeypatch,
        pending=[_sample_listing(7001)],
        deletions=[_sample_listing(7002, deletion_requested=True, status="published")],
        revisions=[_sample_revision(7003)],
        campaign_rows=[_sample_campaign(7004)],
    )

    expected = {
        "/admin/moderation": 'name="rejection_reason"',
        "/admin/revisions": "Approve revision for #7003",
        "/admin/deletions": 'data-confirm-delete="true"',
        "/admin/campaigns/new": 'name="subject"',
        "/admin/campaigns": "campaign-card",
    }
    for path, marker in expected.items():
        html = admin_client.get(path).text

        assert marker in html
        assert "← Back to admin dashboard" in html
        for other_path, other_marker in expected.items():
            if other_path != path:
                assert other_marker not in html

    deletion_html = admin_client.get("/admin/deletions").text
    assert "Permanently delete this listing?" in deletion_html
    assert (
        "Permanently delete this listing?"
        not in admin_client.get("/admin/moderation").text
    )

    campaigns_html = admin_client.get("/admin/campaigns").text
    assert "data-schedule-form" in campaigns_html
    assert "data-schedule-form" not in admin_client.get("/admin/revisions").text
    assert 'name="subject"' not in campaigns_html
    assert 'id="campaignForm"' not in campaigns_html
    assert "← Back to admin dashboard" in campaigns_html
    assert "Back to admin overview" not in campaigns_html

    creation_html = admin_client.get("/admin/campaigns/new").text
    assert "campaign-card" not in creation_html
    assert 'href="http://testserver/admin/campaigns"' in creation_html
    assert "← Back to admin dashboard" in creation_html
    assert "Back to admin overview" not in creation_html
    assert "Campaign content" in creation_html
    assert "Recipients" in creation_html
    assert ">Save draft</button>" in creation_html
    assert ">Cancel</a>" in creation_html
    assert "Delivery options" not in creation_html
    assert 'id="campaignScheduleAt"' not in creation_html
    assert 'name="scheduled_at"' not in creation_html
    assert 'name="campaign_action" value="send"' not in creation_html
    assert 'name="campaign_action" value="schedule"' not in creation_html


def test_empty_states_render(admin_client, monkeypatch):
    _isolate_admin_context(monkeypatch)

    for path, expected in (
        ("/admin/moderation", "No job or event listings are awaiting review."),
        ("/admin/revisions", "No revision requests are awaiting review."),
        ("/admin/deletions", "No deletion requests are awaiting review."),
        ("/admin/campaigns", "No campaigns have been created yet."),
    ):
        assert expected in admin_client.get(path).text


def test_pending_listings_show_expanded_fields(admin_client, alumni_client):
    _submit_listing(alumni_client, "job", "Graduate Developer Role")
    _submit_listing(alumni_client, "event", "Alumni Networking Night")

    page = admin_client.get("/admin/moderation")

    assert page.status_code == 200
    for text in (
        "Graduate Developer Role",
        "Campus Employer",
        "Science and Technology",
        "Computing",
        "2099-07-01",
        "Apply through the portal",
        "Alumni Networking Night",
        "2099-06-15",
        "18:00",
        "Register online",
        "Verified Alum",
        'name="rejection_reason"',
        "Approve",
        "Reject",
    ):
        assert text in page.text


def test_pending_submission_dialogs_are_closed_by_default(admin_client, monkeypatch):
    _isolate_admin_context(
        monkeypatch,
        pending=[_sample_listing(8201), _sample_listing(8202)],
    )

    details = _submission_details(admin_client.get("/admin/moderation").text)

    assert len(details) == 2
    ids = []
    for attrs, content in details:
        assert "submission-details" in attrs
        assert not re.search(r"\bopen\b", attrs)
        assert "data-review-cancel" in content
        match = re.search(r'\bid="(submissionDetails\d+)"', attrs)
        assert match
        ids.append(match.group(1))
    assert len(set(ids)) == 2


def test_pending_submission_table_shows_key_information(admin_client, monkeypatch):
    _isolate_admin_context(
        monkeypatch,
        pending=[
            _sample_listing(
                8301,
                kind="job",
                title="Summary Job",
                created_at="2099-03-04T09:30:00+00:00",
            ),
            _sample_listing(
                8302,
                kind="event",
                title="Summary Event",
                created_at="2099-05-06T17:00:00+00:00",
            ),
        ],
    )

    html = admin_client.get("/admin/moderation").text
    summaries = re.findall(r'<tr id="submission\d+">(.*?)</tr>', html, re.DOTALL)

    assert len(summaries) == 2
    expected = (
        (8301, "Summary Job", "Job", "4 Mar 2099, 5:30 a.m."),
        (8302, "Summary Event", "Event", "6 May 2099, 1:00 p.m."),
    )
    for summary, (listing_id, title, kind, created_at) in zip(summaries, expected):
        assert title in summary
        assert f"Listing #{listing_id}" not in summary
        assert kind in summary
        assert "Test Author" in summary
        assert created_at in summary
        assert "Pending" in summary
        assert "Review details" in summary


def test_pending_submission_actions_stay_outside_summary_and_keep_csrf(
    admin_client, monkeypatch
):
    _isolate_admin_context(monkeypatch, pending=[_sample_listing(8401)])

    html = admin_client.get("/admin/moderation").text
    details = _submission_details(html)

    assert len(details) == 1
    _, content = details[0]
    summary_match = re.search(r'<button\b[^>]*data-review-dialog="submissionDetails8401"[^>]*>(.*?)</button>', html, re.DOTALL)
    assert summary_match
    summary = summary_match.group(1)

    assert "<form" not in summary
    assert 'type="submit"' not in summary
    assert content.count('<form method="post"') == 2
    assert "/admin/listings/8401/publish" in content
    assert "/admin/listings/8401/reject" in content
    assert content.count('name="csrf_token"') == 2
    assert 'name="rejection_reason"' in content
    assert 'id="moderationReject8401" hidden' in content
    assert ">Confirm rejection</button>" in content
    assert ">Approve listing</button>" in content
    assert "Optional. The author can see this reason." in content
    assert ">Reject listing</button>" in content
    assert content.count("data-admin-action") == 2
    assert "js/admin-review.js" in html


def test_admin_approves_pending_listing(admin_client, alumni_client):
    listing_id = _submit_listing(alumni_client, "job", "Approval Demo Role")

    response = admin_client.post(
        f"/admin/listings/{listing_id}/publish", follow_redirects=False
    )

    assert response.status_code == 303
    assert "/admin/moderation" in response.headers["location"]
    row = next(
        row for row in boards.list_by_author(_alumni_id()) if row["id"] == listing_id
    )
    assert row["status"] == "published"

    page = admin_client.get("/admin/moderation")
    assert f"Listing #{listing_id} approved and published." in page.text
    assert "Approval Demo Role" not in page.text


@pytest.mark.parametrize(
    "status,website,email,warning",
    [
        ("no_observers", "not_registered", "not_registered", "no observers are registered"),
        ("failed", "failed", "not_registered", "In-app notification processing failed"),
        ("partial", "processed", "failed", "Email notification processing failed"),
        ("processed", "not_registered", "processed", "In-app notification processing was not available"),
    ],
)
def test_publish_reports_notification_warning(
    admin_client, monkeypatch, status, website, email, warning
):
    monkeypatch.setattr(
        "app.routers.admin_home.boards.publish_listing",
        lambda admin_id, listing_id: {
            "ok": True,
            "notification_status": status,
            "notification_channels": {"website": website, "email": email},
        },
    )
    response = admin_client.post("/admin/listings/999/publish", follow_redirects=False)
    assert response.status_code == 303
    page = admin_client.get("/admin/moderation")
    assert "Listing #999 approved and published." in page.text
    assert warning in page.text
    assert "alert-warning" in page.text


def test_admin_rejects_with_reason(admin_client, alumni_client):
    listing_id = _submit_listing(alumni_client, "event", "Rejection Demo Event")

    response = admin_client.post(
        f"/admin/listings/{listing_id}/reject",
        data={"rejection_reason": "  Please add a confirmed venue.  "},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert "/admin/moderation" in response.headers["location"]
    row = next(
        row for row in boards.list_by_author(_alumni_id()) if row["id"] == listing_id
    )
    assert row["status"] == "rejected"
    assert row["rejection_reason"] == "Please add a confirmed venue."
    assert (
        f"Listing #{listing_id} rejected." in admin_client.get("/admin/moderation").text
    )


def test_backend_error_is_displayed(admin_client, monkeypatch):
    monkeypatch.setattr(
        "app.routers.admin_home.boards.publish_listing",
        lambda admin_id, listing_id: {"ok": False, "error": "listing is not pending"},
    )

    response = admin_client.post(
        "/admin/listings/999999/publish", follow_redirects=False
    )

    assert response.status_code == 303
    assert "/admin/moderation" in response.headers["location"]
    page = admin_client.get("/admin/moderation")
    assert "listing is not pending" in page.text
    assert "alert-danger" in page.text


def test_deletion_requests_display_and_deny(admin_client, alumni_client):
    listing_id = _submit_listing(alumni_client, "job", "Deletion Demo Role")
    _request_deletion(alumni_client, listing_id, "Please remove this role")

    page = admin_client.get("/admin/deletions")
    assert "Deletion requests" in page.text
    assert "Deletion Demo Role" in page.text
    assert "Please remove this role" in page.text
    assert "Approve deletion" in page.text
    assert "Deny request" in page.text
    assert "Permanently delete this listing?" in page.text

    response = admin_client.post(
        f"/admin/listings/{listing_id}/deletion-request/deny", follow_redirects=False
    )

    assert response.status_code == 303
    assert "/admin/deletions" in response.headers["location"]
    pending_ids = [
        row["id"] for row in boards.list_deletion_requests(_admin_id())["listings"]
    ]
    assert listing_id not in pending_ids
    assert (
        f"Deletion request for listing #{listing_id} denied."
        in admin_client.get("/admin/deletions").text
    )


def test_deletion_approval_removes_listing(admin_client, alumni_client):
    listing_id = _submit_listing(alumni_client, "event", "Permanent Deletion Demo")
    _request_deletion(alumni_client, listing_id)

    response = admin_client.post(
        f"/admin/listings/{listing_id}/deletion-request/approve",
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert "/admin/deletions" in response.headers["location"]
    assert listing_id not in [row["id"] for row in boards.list_by_author(_alumni_id())]
    assert (
        f"Listing #{listing_id} permanently deleted."
        in admin_client.get("/admin/deletions").text
    )

    response = admin_client.post(
        f"/admin/listings/{listing_id}/deletion-request/approve", follow_redirects=False
    )
    assert "/admin/deletions" in response.headers["location"]
    assert "listing not found" in admin_client.get("/admin/deletions").text


def test_campaign_draft_created_and_listed(admin_client):
    response = admin_client.post(
        "/admin/campaigns",
        data={"subject": "Scholarship update", "body": "Applications are open."},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert "/admin/campaigns?" in response.headers["location"]
    assert "created=" in response.headers["location"]
    page = admin_client.get(response.headers["location"])
    assert "Campaign draft created: Scholarship update (campaign #" in page.text
    assert '<article class="campaign-card is-new" id="campaign-' in page.text
    assert "Scholarship update" in page.text
    assert "Applications are open." in page.text
    assert "Draft" in page.text
    assert "Send now" in page.text
    assert "Schedule" in page.text
    assert '<span class="badge bg-secondary">Draft</span>' in page.text
    assert '<h3 class="campaign-card-title">Scholarship update</h3>' in page.text
    assert '<span class="campaign-card-label">Audience</span>' in page.text
    assert "All eligible alumni" in page.text
    assert re.search(r"Created <time[^>]*>\d{1,2} [A-Z][a-z]+ \d{4}</time>", page.text) is not None
    assert (
        "submission-actions campaign-card-actions d-flex flex-wrap align-items-center"
        in page.text
    )
    assert (
        '<button type="submit" class="btn btn-sm btn-primary">Send now</button>'
        in page.text
    )
    assert ">New</span>" in page.text
    assert "Campaign status reflects successful website notification delivery" not in page.text
    assert "<th" not in page.text
    assert "table-responsive" not in page.text


def test_new_campaign_page_has_form_without_existing_campaigns(admin_client):
    _create_campaign(admin_client, "Creation page isolation", "Should not appear")

    page = admin_client.get("/admin/campaigns/new")

    assert page.status_code == 200
    assert 'class="admin-dashboard campaign-create"' in page.text
    assert 'class="campaign-create-panel" id="campaignForm"' in page.text
    assert "Campaign content" in page.text
    assert "Recipients" in page.text
    assert "* Required fields" in page.text
    assert 'id="campaignSubject" name="subject" value="" required' in page.text
    assert 'id="campaignBody" name="body" rows="7" required' in page.text
    assert 'id="campaignAudience" name="audience_type" required' in page.text
    assert 'id="campaignFacultyGroup" hidden' in page.text
    assert 'id="campaignDepartmentGroup" hidden' in page.text
    assert 'id="campaignFaculty" name="faculty">' in page.text
    assert 'id="campaignDepartment" name="department">' in page.text
    assert ">Save draft</button>" in page.text
    assert ">Cancel</a>" in page.text
    assert page.text.count('href="http://testserver/admin/campaigns"') == 1
    assert "← Back to admin dashboard" in page.text
    assert "Back to admin overview" not in page.text
    assert "Should not appear" not in page.text
    assert "campaign-card" not in page.text
    assert 'name="q"' not in page.text
    assert "Create, send, or schedule a campaign for eligible alumni." not in page.text
    assert '<p class="app-hero-description">' not in page.text
    assert "Campaign details" not in page.text
    assert "Delivery options" not in page.text
    assert "Schedule for (local time)" not in page.text
    assert "Campaign status reflects successful website notification delivery" not in page.text
    assert 'name="scheduled_at"' not in page.text
    assert 'name="campaign_action" value="send"' not in page.text
    assert 'name="campaign_action" value="schedule"' not in page.text


def test_campaign_form_required_and_conditional_recipient_fields(admin_client):
    page = admin_client.get("/admin/campaigns/new").text

    for name in ("campaignSubject", "campaignBody", "campaignAudience"):
        tag = re.search(rf"<[^>]*id=\"{name}\"[^>]*>", page)
        assert tag is not None and " required" in tag.group(0)
    for name in ("campaignFaculty", "campaignDepartment"):
        tag = re.search(rf"<[^>]*id=\"{name}\"[^>]*>", page)
        assert tag is not None and " required" not in tag.group(0)
    for label in ("Campaign title", "Message", "Audience"):
        assert f'{label} <span class="text-danger">*</span></label>' in page
    assert "campaign-create-target" in page
    assert "facultyGroup.hidden = !needsFaculty" in page
    assert "departmentGroup.hidden = !needsDepartment" in page
    assert "faculty.required = needsFaculty" in page
    assert "department.required = needsDepartment" in page
    assert "option.dataset.faculty === faculty.value" in page
    assert "department.value = ''" in page
    assert "JavaScript is disabled" in page
    assert "campaignScheduleAt" not in page


def test_campaign_form_department_options_follow_selected_faculty(
    admin_client, monkeypatch
):
    monkeypatch.setattr(
        campaigns,
        "audience_options",
        lambda: {
            "faculty": ["Science and Technology", "Arts and Education"],
            "department": [
                "Computing and Information Technology",
                "Computer Science",
            ],
        },
    )
    monkeypatch.setattr(
        campaigns,
        "audience_options_by_faculty",
        lambda: {
            "Science and Technology": ["Computing and Information Technology"],
            "Arts and Education": ["Computer Science"],
        },
    )

    page = admin_client.get("/admin/campaigns/new").text
    assert (
        '<option value="Computing and Information Technology" '
        'data-faculty="Science and Technology">Computing and Information Technology</option>'
        in page
    )
    assert (
        '<option value="Computer Science" data-faculty="Arts and Education">'
        "Computer Science</option>" in page
    )

    matching = admin_client.post(
        "/admin/campaigns",
        data={
            "subject": "Department draft",
            "body": "Draft body",
            "audience_type": "department",
            "faculty": "Science and Technology",
            "department": "Computing and Information Technology",
        },
        follow_redirects=False,
    )
    assert matching.status_code == 303
    saved = next(
        row for row in campaigns.list_campaigns() if row["subject"] == "Department draft"
    )
    assert saved["audience_type"] == "department"
    assert saved["audience_value"] == "Computing and Information Technology"

    mismatched = admin_client.post(
        "/admin/campaigns",
        data={
            "subject": "Mismatched department",
            "body": "Draft body",
            "audience_type": "department",
            "faculty": "Arts and Education",
            "department": "Computing and Information Technology",
        },
        follow_redirects=False,
    )
    assert mismatched.status_code == 400
    assert "Choose a department for the selected faculty." in mismatched.text
    assert 'value="Mismatched department"' in mismatched.text
    assert 'value="Computing and Information Technology" data-faculty=' in mismatched.text


def test_manage_campaigns_page_has_submission_styled_tiles_without_creation_form(
    admin_client,
):
    campaign = _create_campaign(admin_client, "Managed campaign tile", "Tile body")

    page = admin_client.get("/admin/campaigns")

    assert page.status_code == 200
    assert '<article class="campaign-card" id="campaign-' in page.text
    assert f'id="campaign-{campaign["id"]}"' in page.text
    assert '<h3 class="campaign-card-title">Managed campaign tile</h3>' in page.text
    assert '<span class="campaign-card-label">Audience</span>' in page.text
    assert '<p class="campaign-preview">Tile body</p>' in page.text
    assert re.search(r"Created <time[^>]*>\d{1,2} [A-Z][a-z]+ \d{4}</time>", page.text) is not None
    assert (
        '<div class="submission-actions campaign-card-actions d-flex flex-wrap '
        'align-items-center gap-2" data-campaign-actions>' in page.text
    )
    assert "Tile body" in page.text
    assert "View full message" in page.text
    assert (
        '<summary class="btn btn-sm btn-outline-primary">View full message</summary>'
        in page.text
    )
    assert f'id="campaignScheduleToggle-{campaign["id"]}"' in page.text
    assert 'data-schedule-toggle aria-expanded="false"' in page.text
    assert f'aria-controls="campaignSchedulePanel-{campaign["id"]}"' in page.text
    assert f'id="campaignSchedulePanel-{campaign["id"]}"' in page.text
    assert 'data-schedule-panel role="region"' in page.text
    assert re.search(r"</footer>\s*<section class=\"campaign-schedule-panel\"", page.text) is not None
    assert "<h4 class=\"campaign-schedule-title\"" in page.text
    assert "Schedule campaign" in page.text
    assert "Schedule for campaign #" not in page.text
    assert f'for="scheduleAt{campaign["id"]}">Date and time (local time)</label>' in page.text
    assert ">Confirm schedule</button>" in page.text
    assert 'data-schedule-cancel type="button"' not in page.text
    assert 'type="button" class="btn btn-sm btn-outline-secondary" data-schedule-cancel>Cancel</button>' in page.text
    assert "new Date(scheduleInput.value).toISOString()" in page.text
    assert "panel.hidden = !open" in page.text
    assert "toggle.setAttribute('aria-expanded', open ? 'true' : 'false')" in page.text
    assert "actions.hidden = open" in page.text
    assert "sendForm.hidden = open" in page.text
    assert "toggle.hidden = open" in page.text
    assert "input.focus();" in page.text
    assert "event.preventDefault();" in page.text
    assert "setScheduleOpen(card, false, true)" in page.text
    assert "toggle.focus();" in page.text
    assert "Campaign status reflects successful website notification delivery" not in page.text
    assert "flex-lg-nowrap" not in page.text
    assert "<th" not in page.text
    assert "campaign-table" not in page.text
    assert "table-responsive" not in page.text
    assert "board-grid" not in page.text
    assert "board-card-layout" not in page.text
    assert 'href="http://testserver/admin/campaigns/new"' in page.text
    assert "← Back to admin dashboard" in page.text
    assert "Back to admin overview" not in page.text
    assert 'name="subject"' not in page.text
    assert 'id="campaignForm"' not in page.text


def test_manage_campaign_schedule_disclosure_is_scoped_and_preserves_submission(
    admin_client,
):
    first = _create_campaign(admin_client, "First schedule draft", "First body")
    second = _create_campaign(admin_client, "Second schedule draft", "Second body")

    html = admin_client.get("/admin/campaigns").text

    def card_for(campaign_id):
        pattern = (
            r'<article class="campaign-card(?: is-new)?" id="campaign-'
            + str(campaign_id)
            + r'".*?</article>'
        )
        match = re.search(pattern, html, re.DOTALL)
        assert match is not None
        return match.group(0)

    first_card = card_for(first["id"])
    second_card = card_for(second["id"])

    assert f'id="campaignScheduleToggle-{first["id"]}"' in first_card
    assert f'id="campaignScheduleToggle-{second["id"]}"' in second_card
    assert f'id="campaignSchedulePanel-{first["id"]}"' in first_card
    assert f'id="campaignSchedulePanel-{second["id"]}"' in second_card
    assert f'aria-controls="campaignSchedulePanel-{first["id"]}"' in first_card
    assert f'aria-controls="campaignSchedulePanel-{second["id"]}"' in second_card
    assert first_card.count("data-schedule-toggle") == 1
    assert second_card.count("data-schedule-toggle") == 1
    assert "<h4 class=\"campaign-schedule-title\"" in first_card
    assert "Schedule campaign" in first_card
    assert "Schedule for campaign #" not in html
    assert "Date and time (local time)" in first_card
    assert "Date and time (local time)" in second_card
    assert re.search(r"</form>\s*<button[^>]*data-schedule-toggle", first_card) is not None
    assert re.search(r"</footer>\s*<section class=\"campaign-schedule-panel\"", first_card) is not None
    assert first_card.count(
        '<button type="submit" class="btn btn-sm btn-primary">Confirm schedule</button>'
    ) == 1
    assert first_card.count(
        '<button type="button" class="btn btn-sm btn-outline-secondary" '
        'data-schedule-cancel>Cancel</button>'
    ) == 1
    assert first_card.count("<form") == 2
    assert first_card.count("</form>") == 2
    assert re.search(
        rf'action="(?:http://testserver)?/admin/campaigns/{first["id"]}/schedule(?:\?[^"]*)?"',
        first_card,
    ) is not None
    assert '<input type="hidden" name="scheduled_at">' in first_card
    assert '<input type="hidden" name="csrf_token"' in first_card
    assert "new Date(scheduleInput.value).toISOString()" in html
    assert "button.disabled = true" in html
    assert "button.textContent = 'Working...'" in html
    assert "sessionStorage.setItem(storageKey" in html
    assert "const hasError = document.querySelector('.alert-danger')" in html
    assert "input.value = pending.value" in html


def test_campaign_message_preview_is_bounded_with_full_message_available(admin_client):
    body = "Short preview. " + ("LongBody" * 40)
    _create_campaign(admin_client, "Long campaign message", body)

    page = admin_client.get("/admin/campaigns").text
    preview = re.search(r'<p class="campaign-preview">(.*?)</p>', page, re.DOTALL)

    assert preview is not None
    assert len(preview.group(1)) < len(body)
    assert body in page
    assert '<details class="campaign-message-details">' in page


def test_validation_error_keeps_all_entered_values(admin_client, monkeypatch):
    monkeypatch.setattr(
        campaigns,
        "audience_options",
        lambda: {
            "faculty": ["Science & Technology"],
            "department": ["Computing and Information Technology"],
        },
    )
    monkeypatch.setattr(
        campaigns,
        "audience_options_by_faculty",
        lambda: {"Science & Technology": ["Computing and Information Technology"]},
    )

    response = admin_client.post(
        "/admin/campaigns",
        data={
            "subject": "",
            "body": "Preserved body",
            "audience_type": "faculty",
            "faculty": "Science & Technology",
            "department": "Computing and Information Technology",
        },
        follow_redirects=False,
    )

    assert response.status_code == 400
    assert "Campaign title and message are required." in response.text
    assert "Preserved body" in response.text
    assert '<option value="faculty" selected' in response.text
    assert 'value="Science &amp; Technology" selected' in response.text
    assert (
        re.search(
            r'<option[^>]*value="Computing and Information Technology"[^>]* selected',
            response.text,
        )
        is not None
    )


def test_campaign_content_is_escaped_in_admin_list(admin_client):
    campaign = _create_campaign(
        admin_client,
        "<script>alert('campaign')</script>",
        "<img src=x onerror=alert(1)>",
    )

    page = admin_client.get("/admin/campaigns").text

    assert "&lt;script&gt;alert(&#39;campaign&#39;)&lt;/script&gt;" in page
    assert "&lt;img src=x onerror=alert(1)&gt;" in page
    assert f"/admin/campaigns/{campaign['id']}/send" in page
    assert "View full message" in page
    assert "campaign-message-full" in page
    assert 'name="subject"' not in page


def test_campaign_form_requires_title_and_message(admin_client):
    before = len(campaigns.list_campaigns())

    response = admin_client.post(
        "/admin/campaigns",
        data={"subject": " ", "body": ""},
        follow_redirects=False,
    )

    assert response.status_code == 400
    assert "Campaign title and message are required." in response.text
    assert 'name="subject"' in response.text
    assert 'value=" "' in response.text
    assert "campaign-card" not in response.text
    assert len(campaigns.list_campaigns()) == before


def test_whitespace_campaign_fields_are_rejected_with_input_preserved(
    admin_client, monkeypatch
):
    monkeypatch.setattr(
        campaigns,
        "audience_options",
        lambda: {
            "faculty": ["Science & Technology"],
            "department": ["Computing and Information Technology"],
        },
    )
    monkeypatch.setattr(
        campaigns,
        "audience_options_by_faculty",
        lambda: {"Science & Technology": ["Computing and Information Technology"]},
    )
    before = len(campaigns.list_campaigns())

    response = admin_client.post(
        "/admin/campaigns",
        data={
            "subject": "  ",
            "body": " \t ",
            "audience_type": "department",
            "faculty": "Science and Technology",
            "department": "Computing and Information Technology",
        },
        follow_redirects=False,
    )

    assert response.status_code == 400
    assert "Campaign title and message are required." in response.text
    assert 'id="campaignSubject" name="subject" value="  " required' in response.text
    body_tag = re.search(
        r'<textarea[^>]*id="campaignBody"[^>]*>(.*?)</textarea>',
        response.text,
        re.DOTALL,
    )
    assert body_tag is not None and body_tag.group(1) == " \t "
    assert '<option value="department" selected' in response.text
    assert (
        re.search(
            r'<option[^>]*value="Computing and Information Technology"[^>]* selected',
            response.text,
        )
        is not None
    )
    assert len(campaigns.list_campaigns()) == before


def test_campaign_form_creates_with_all_audience_without_targeting(admin_client):
    subject = "Valid all-audience campaign"

    response = admin_client.post(
        "/admin/campaigns",
        data={
            "subject": subject,
            "body": "Valid message",
            "audience_type": "all",
            "faculty": "",
            "department": "",
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    row = next(
        row for row in campaigns.list_campaigns() if row["subject"] == subject
    )
    assert row["body"] == "Valid message"
    assert row["audience_type"] == "all"
    assert row["audience_value"] is None


def test_saving_draft_does_not_schedule_or_deliver(admin_client, monkeypatch):
    monkeypatch.setattr(
        campaigns,
        "audience_options",
        lambda: {"faculty": ["Science and Technology"], "department": []},
    )
    monkeypatch.setattr(campaigns, "audience_options_by_faculty", dict)
    monkeypatch.setattr(
        campaigns,
        "send_campaign",
        lambda *args, **kwargs: pytest.fail("draft creation must not send"),
    )
    monkeypatch.setattr(
        campaigns,
        "schedule_campaign",
        lambda *args, **kwargs: pytest.fail("draft creation must not schedule"),
    )
    subject = "Draft only campaign"

    with isolate_publisher():
        observer = RecordingObserver()
        notification_publisher.subscribe(observer)
        response = admin_client.post(
            "/admin/campaigns",
            data={
                "subject": subject,
                "body": "Draft body",
                "audience_type": "faculty",
                "faculty": "Science and Technology",
                "campaign_action": "send",
                "scheduled_at": "2099-06-15T10:00:00Z",
            },
            follow_redirects=False,
        )
        assert observer.events == []

    assert response.status_code == 303
    row = next(row for row in campaigns.list_campaigns() if row["subject"] == subject)
    assert row["status"] == "draft"
    assert row["scheduled_at"] is None
    assert row["audience_type"] == "faculty"
    assert row["audience_value"] == "Science and Technology"
    page = admin_client.get(response.headers["location"])
    assert "Campaign draft created: Draft only campaign" in page.text
    assert "campaign-card is-new" in page.text


def test_campaign_form_selects_and_displays_audience(admin_client, monkeypatch):
    monkeypatch.setattr(
        campaigns,
        "audience_options",
        lambda: {"faculty": ["Science & Technology"], "department": ["Computing"]},
    )
    monkeypatch.setattr(
        campaigns,
        "audience_options_by_faculty",
        lambda: {"Science & Technology": ["Computing"]},
    )
    page = admin_client.get("/admin/campaigns/new")
    assert 'name="audience_type"' in page.text
    assert 'value="Science &amp; Technology"' in page.text
    assert 'value="Computing"' in page.text

    response = admin_client.post(
        "/admin/campaigns",
        data={
            "subject": "Faculty audience",
            "body": "Message",
            "audience_type": "faculty",
            "faculty": "Science & Technology",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    campaign = next(
        row for row in campaigns.list_campaigns() if row["subject"] == "Faculty audience"
    )
    assert campaign["audience_type"] == "faculty"
    assert campaign["audience_value"] == "Science & Technology"
    assert "Faculty: Science &amp; Technology" in admin_client.get("/admin/campaigns").text


def test_campaign_audience_and_filters_work_together(admin_client, monkeypatch):
    monkeypatch.setattr(
        campaigns,
        "audience_options",
        lambda: {"faculty": ["Science"], "department": ["Computing"]},
    )
    query = "q=Target&status=draft&sort=subject_asc"
    page = admin_client.get(f"/admin/campaigns?{query}")
    assert 'value="Target"' in page.text
    assert '<option value="draft" selected' in page.text

    creation = admin_client.get("/admin/campaigns/new")
    assert 'value="Science"' in creation.text

    response = admin_client.post(
        f"/admin/campaigns?{query}",
        data={
            "subject": "Target",
            "body": "Message",
            "audience_type": "faculty",
            "faculty": "Science",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert f"{query}&created=" in response.headers["location"]


@pytest.mark.parametrize(
    ("audience_type", "value"),
    [("unknown", ""), ("faculty", ""), ("department", "Unknown")],
)
def test_web_and_api_reject_invalid_audiences(
    admin_client, monkeypatch, audience_type, value
):
    monkeypatch.setattr(
        campaigns,
        "audience_options",
        lambda: {"faculty": ["Science"], "department": ["Computing"]},
    )
    before = len(campaigns.list_campaigns())
    web = admin_client.post(
        "/admin/campaigns",
        data={
            "subject": "Invalid web audience",
            "body": "Message",
            "audience_type": audience_type,
            "faculty": value,
            "department": value,
        },
        follow_redirects=False,
    )
    api = admin_client.post(
        "/api/admin/campaigns",
        json={
            "subject": "Invalid API audience",
            "body": "Message",
            "audience_type": audience_type,
            "audience_value": value,
        },
    )
    assert web.status_code == 400
    assert 'name="subject"' in web.text
    assert api.status_code == 400
    assert len(campaigns.list_campaigns()) == before


@pytest.mark.parametrize(
    "extra",
    [
        {"faculty": "Science"},
        {"department": "Computing"},
        {"audienceType": "faculty", "faculty": "Science"},
        {"audience_type": "faculty", "audience_value": "Science", "faculty": "Science"},
    ],
)
def test_api_rejects_unsupported_audience_fields(admin_client, extra):
    before = len(campaigns.list_campaigns())
    response = admin_client.post(
        "/api/admin/campaigns",
        json={"subject": "Invalid audience fields", "body": "Message", **extra},
    )

    assert response.status_code == 422
    assert any(error["type"] == "extra_forbidden" for error in response.json()["detail"])
    assert len(campaigns.list_campaigns()) == before


def test_api_defaults_to_all_alumni_when_audience_is_omitted(admin_client):
    response = admin_client.post(
        "/api/admin/campaigns", json={"subject": "All alumni", "body": "Message"}
    )

    assert response.status_code == 200
    assert response.json()["campaign"]["audience_type"] == "all"
    assert response.json()["campaign"]["audience_value"] is None


@pytest.mark.parametrize(
    ("audience_type", "value", "expected"),
    [("faculty", "science", "Science"), ("department", "computing", "Computing")],
)
def test_api_creates_targeted_campaign(
    admin_client, monkeypatch, audience_type, value, expected
):
    monkeypatch.setattr(
        campaigns,
        "audience_options",
        lambda: {"faculty": ["Science"], "department": ["Computing"]},
    )
    response = admin_client.post(
        "/api/admin/campaigns",
        json={
            "subject": "Department audience",
            "body": "Message",
            "audience_type": audience_type,
            "audience_value": value,
        },
    )
    assert response.status_code == 200
    assert response.json()["campaign"]["audience_type"] == audience_type
    assert response.json()["campaign"]["audience_value"] == expected


@pytest.mark.parametrize("field", ["faculty", "department"])
def test_web_all_alumni_rejects_stale_target_values(admin_client, field):
    before = len(campaigns.list_campaigns())
    subject = f"All alumni with {field}"
    stale_value = "Science" if field == "faculty" else "Computing"

    response = admin_client.post(
        "/admin/campaigns",
        data={
            "subject": subject,
            "body": "Message",
            "audience_type": "all",
            "faculty": "Science",
            "department": "Computing",
        },
        follow_redirects=False,
    )

    assert response.status_code == 400
    assert len(campaigns.list_campaigns()) == before
    assert "Choose only the values needed for the selected audience." in response.text
    assert f'value="{stale_value}"' in response.text


def test_admin_sends_campaign(admin_client):
    campaign = _create_campaign(admin_client, "Send demo", "Sent body")

    with isolate_publisher():
        register_website_observer()
        response = admin_client.post(
            f"/admin/campaigns/{campaign['id']}/send", follow_redirects=False
        )

    assert response.status_code == 303
    assert "/admin/campaigns" in response.headers["location"]
    row = next(row for row in campaigns.list_campaigns() if row["id"] == campaign["id"])
    assert row["status"] == "sent"
    page = admin_client.get("/admin/campaigns")
    assert "best-effort and does not confirm inbox receipt" in page.text
    assert "Sent" in page.text


def test_admin_schedules_campaign_with_utc_timestamp(admin_client):
    campaign = _create_campaign(admin_client, "Schedule demo", "Scheduled body")

    response = admin_client.post(
        f"/admin/campaigns/{campaign['id']}/schedule",
        data={"scheduled_at": "2099-06-15T10:00:00Z"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert "/admin/campaigns" in response.headers["location"]
    row = next(row for row in campaigns.list_campaigns() if row["id"] == campaign["id"])
    assert row["status"] == "scheduled"
    assert row["scheduled_at"] == "2099-06-15T10:00:00+00:00"
    page = admin_client.get("/admin/campaigns")
    assert "Scheduled" in page.text
    assert "Scheduled <time datetime=\"2099-06-15T10:00:00+00:00\">15 June 2099</time>" in page.text
    assert ">2099-06-15T10:00:00+00:00</time>" not in page.text


@pytest.mark.parametrize("legacy_action", ["send", "schedule"])
def test_creation_ignores_legacy_delivery_actions(
    admin_client, monkeypatch, legacy_action
):
    monkeypatch.setattr(
        campaigns,
        "audience_options",
        lambda: {"faculty": ["Science and Technology"], "department": []},
    )
    monkeypatch.setattr(campaigns, "audience_options_by_faculty", dict)
    monkeypatch.setattr(
        campaigns,
        "send_campaign",
        lambda *args, **kwargs: pytest.fail("creation must not send"),
    )
    monkeypatch.setattr(
        campaigns,
        "schedule_campaign",
        lambda *args, **kwargs: pytest.fail("creation must not schedule"),
    )
    subject = f"Draft only {legacy_action}"

    with isolate_publisher():
        observer = RecordingObserver()
        notification_publisher.subscribe(observer)
        response = admin_client.post(
            "/admin/campaigns",
            data={
                "subject": subject,
                "body": "Draft body",
                "audience_type": "faculty",
                "faculty": "Science and Technology",
                "campaign_action": legacy_action,
                "schedule_at_local": "2099-06-15T10:00",
                "scheduled_at": "2099-06-15T10:00:00Z",
            },
            follow_redirects=False,
        )
        assert observer.events == []

    assert response.status_code == 303
    assert "created=" in response.headers["location"]
    row = next(row for row in campaigns.list_campaigns() if row["subject"] == subject)
    assert row["status"] == "draft"
    assert row["scheduled_at"] is None
    page = admin_client.get(response.headers["location"])
    assert f"Campaign draft created: {subject}" in page.text
    assert "campaign-card is-new" in page.text
    assert "Campaign sent:" not in page.text
    assert "Campaign scheduled for" not in page.text


def test_management_schedule_requires_timestamp(admin_client):
    campaign = _create_campaign(admin_client, "Schedule needs time", "Missing timestamp")

    response = admin_client.post(
        f"/admin/campaigns/{campaign['id']}/schedule",
        data={"scheduled_at": ""},
        follow_redirects=False,
    )

    assert response.status_code == 303
    row = next(row for row in campaigns.list_campaigns() if row["id"] == campaign["id"])
    assert row["status"] == "draft"
    assert "scheduled_at is required" in admin_client.get("/admin/campaigns").text


def test_schedule_rejects_timestamp_without_timezone(admin_client):
    campaign = _create_campaign(admin_client, "Bad schedule", "Invalid timestamp")

    response = admin_client.post(
        f"/admin/campaigns/{campaign['id']}/schedule",
        data={"scheduled_at": "2099-06-15T10:00:00"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert "/admin/campaigns" in response.headers["location"]
    row = next(row for row in campaigns.list_campaigns() if row["id"] == campaign["id"])
    assert row["status"] == "draft"
    assert (
        "scheduled_at must include a UTC offset or Z"
        in admin_client.get("/admin/campaigns").text
    )


def test_admin_actions_require_csrf_token(admin_client):
    admin_client.headers.pop("X-CSRF-Token", None)

    actions = (
        ("/admin/listings/999999/publish", None),
        ("/admin/listings/999999/reject", {"rejection_reason": "Blocked"}),
        ("/admin/listings/999999/deletion-request/approve", None),
        ("/admin/listings/999999/deletion-request/deny", None),
        ("/admin/listings/999999/revision-request/approve", None),
        ("/admin/listings/999999/revision-request/deny", None),
        ("/admin/campaigns", {"subject": "Blocked", "body": "Blocked"}),
        ("/admin/campaigns/999999/send", None),
        ("/admin/campaigns/999999/schedule", {"scheduled_at": "2099-06-15T10:00:00Z"}),
    )
    for path, data in actions:
        response = admin_client.post(path, data=data, follow_redirects=False)
        assert response.status_code == 403, path


def test_pending_cards_escape_user_content_and_label_actions(admin_client, monkeypatch):
    _isolate_admin_context(
        monkeypatch,
        pending=[
            {
                "id": 4242,
                "author_id": 9988,
                "kind": "job",
                "title": "<script>alert('title')</script>",
                "body": "See https://example.invalid/a/very/long/path for details.",
                "company_name": "Example & Co",
                "location": "Kingston",
                "category": None,
                "faculty": None,
                "department": "Computing",
                "application_deadline": "2099-07-01",
                "application_instructions": "Apply online",
                "event_date": None,
                "event_time": None,
                "registration_information": None,
                "status": "pending",
                "rejection_reason": None,
                "created_at": "2099-01-01T00:00:00+00:00",
                "deletion_requested": False,
            }
        ],
        author_display_name="<img src=x onerror=alert(1)>",
    )

    html = admin_client.get("/admin/moderation").text

    assert "<script>alert('title')</script>" not in html
    assert "&lt;script&gt;" in html
    assert "&lt;img src=x onerror=alert(1)&gt;" in html
    assert "Example &amp; Co" in html
    assert "Listing #4242" in html
    assert ">Approve listing</button>" in html
    assert ">Reject listing</button>" in html
    assert 'name="rejection_reason"' in html
    assert "Optional. The author can see this reason." in html
    assert "text-break" in html


def test_deletion_card_identifies_listing_author_and_warning(admin_client, monkeypatch):
    _isolate_admin_context(
        monkeypatch,
        deletions=[
            {
                "id": 6100,
                "author_id": 9988,
                "kind": "event",
                "title": "Deletion Candidate",
                "status": "published",
                "deletion_requested": True,
                "company_name": None,
                "location": "Kingston",
                "category": None,
                "faculty": None,
                "department": None,
                "application_instructions": None,
                "application_deadline": None,
                "event_date": "2099-06-15",
                "event_time": "18:00",
                "registration_information": None,
                "rejection_reason": None,
                "created_at": "2099-01-01T00:00:00+00:00",
            }
        ],
        author_display_name="<script>alert('author')</script>",
    )

    html = admin_client.get("/admin/deletions").text

    assert "<script>alert('author')</script>" not in html
    assert "&lt;script&gt;" in html
    assert "Listing #6100 · Deletion Candidate" in html
    assert "Requested by" in html
    assert "Approving deletion permanently removes listing #6100" in html
    assert "Approve deletion of #6100" in html
    assert "Deny request for #6100" in html
    assert 'data-confirm-delete="true"' in html


def test_revision_diff_shows_non_title_changes_and_removals(admin_client, monkeypatch):
    _isolate_admin_context(
        monkeypatch,
        revisions=[
            {
                "listing_id": 5151,
                "requesting_author_id": 7766,
                "status": "pending",
                "requested_at": "2099-05-01T00:00:00+00:00",
                "original": {
                    "id": 5151,
                    "author_id": 7766,
                    "kind": "job",
                    "title": "Original Role",
                    "body": "Original body",
                    "company_name": "Old Employer",
                    "location": "Kingston",
                    "application_instructions": "Apply by post",
                    "application_deadline": "2099-06-01",
                    "faculty": "Science and Technology",
                    "department": "Computing",
                    "event_date": None,
                    "event_time": None,
                    "category": "Engineering",
                    "registration_information": None,
                    "status": "published",
                    "deletion_requested": False,
                    "rejection_reason": None,
                    "created_at": "2099-01-01T00:00:00+00:00",
                },
                "proposed": {
                    "kind": "event",
                    "title": "Updated Role",
                    "body": "Updated body",
                    "company_name": "New Employer",
                    "location": "Montego Bay",
                    "application_instructions": "Apply online",
                    "application_deadline": None,
                    "faculty": "Engineering",
                    "department": None,
                    "event_date": "2099-10-20",
                    "event_time": "19:00",
                    "category": "Careers",
                    "registration_information": "Register online",
                },
            }
        ],
        author_display_name="Revision Author",
    )

    html = admin_client.get("/admin/revisions").text

    for text in (
        "Changed fields",
        "Current",
        "Proposed",
        "Listing type",
        "Title",
        "Original Role",
        "Updated Role",
        "Description",
        "Original body",
        "Updated body",
        "Company",
        "Old Employer",
        "New Employer",
        "Location",
        "Kingston",
        "Montego Bay",
        "Faculty",
        "Science and Technology",
        "Engineering",
        "Department",
        "Computing",
        "How to apply",
        "Apply by post",
        "Apply online",
        "Application deadline",
        "2099-06-01",
        "Event date",
        "2099-10-20",
        "Event time",
        "19:00",
        "Category",
        "Careers",
        "Registration information",
        "Register online",
        "Removed",
        "Added",
        "No value",
        "Approve revision for #5151",
        "Deny revision for #5151",
    ):
        assert text in html
    assert "No field values changed" not in html


def test_admin_pages_keep_notification_hooks(admin_client):
    for path in ADMIN_PAGES:
        page = admin_client.get(path)

        assert page.status_code == 200
        for element_id in (
            "notificationMenu",
            "notificationBell",
            "notificationPanel",
            "notificationList",
            "notificationStatus",
            "notificationBadge",
            "notificationCount",
        ):
            assert f'id="{element_id}"' in page.text
        assert 'data-notifications-url="/api/notifications"' in page.text
        assert 'data-stream-url="/api/notifications/stream"' in page.text
        assert page.text.count("notifications.js") == 1


def test_alumni_dashboard_remains_available(alumni_client):
    page = alumni_client.get("/app/dashboard")

    assert page.status_code == 200
    assert "My submissions" in page.text

def test_moderation_filters_search_kind_sort_and_reset(admin_client, monkeypatch):
    rows = [
        _sample_listing(9101, title="Alpha Job", kind="job", created_at="2099-01-01T00:00:00+00:00"),
        _sample_listing(9102, title="Beta Event", kind="event", created_at="2099-01-02T00:00:00+00:00"),
        _sample_listing(9103, title="Gamma Job", kind="job", created_at="2099-01-03T00:00:00+00:00"),
    ]

    def fake_list_pending(*, q=None, kind=None, sort="created_desc"):
        result = list(rows)
        if kind in {"job", "event"}:
            result = [r for r in result if r["kind"] == kind]
        if q:
            ql = q.lower()
            result = [r for r in result if ql in r["title"].lower() or ql in r["body"].lower()]
        if sort == "created_asc":
            result.sort(key=lambda r: (r["created_at"], r["id"]))
        elif sort == "title_asc":
            result.sort(key=lambda r: (r["title"].lower(), r["id"]))
        elif sort == "title_desc":
            result.sort(key=lambda r: (r["title"].lower(), r["id"]), reverse=True)
        else:
            result.sort(key=lambda r: (r["created_at"], r["id"]), reverse=True)
        return result

    monkeypatch.setattr("app.routers.admin_home.boards.list_pending", fake_list_pending)
    monkeypatch.setattr("app.routers.admin_home.get_user", lambda aid: {"display_name": "Test Author"})

    page = admin_client.get("/admin/moderation?q=job&kind=job&sort=title_desc")
    assert page.status_code == 200
    assert "Gamma Job" in page.text
    assert "Alpha Job" in page.text
    assert "Beta Event" not in page.text
    assert page.text.index("Gamma Job") < page.text.index("Alpha Job")
    assert 'name="q"' in page.text and 'value="job"' in page.text
    assert '<option value="job" selected' in page.text
    assert '<option value="title_desc" selected' in page.text
    assert "2 results matching current filters." in page.text
    assert 'href="http://testserver/admin/moderation">Reset</a>' in page.text

    reset = admin_client.get("/admin/moderation")
    assert "Gamma Job" in reset.text and "Beta Event" in reset.text and "Alpha Job" in reset.text
    assert '<option value="created_desc" selected' in reset.text


def test_moderation_invalid_filter_values_fall_back_safely(admin_client, monkeypatch):
    seen = {}

    def fake_list_pending(*, q=None, kind=None, sort="created_desc"):
        seen["args"] = {"q": q, "kind": kind, "sort": sort}
        return [_sample_listing(9201)]

    monkeypatch.setattr("app.routers.admin_home.boards.list_pending", fake_list_pending)
    monkeypatch.setattr("app.routers.admin_home.get_user", lambda aid: {"display_name": "Test Author"})

    page = admin_client.get("/admin/moderation?q=%20+bad+%20&kind=oops&sort=DROP%20TABLE")
    assert page.status_code == 200
    assert seen["args"] == {"q": "bad", "kind": "", "sort": "created_desc"}
    assert 'value="bad"' in page.text
    assert '<option value="" selected' in page.text
    assert '<option value="created_desc" selected' in page.text


def test_moderation_empty_filtered_results_show_reset(admin_client, monkeypatch):
    monkeypatch.setattr("app.routers.admin_home.boards.list_pending", lambda **kwargs: [])
    monkeypatch.setattr("app.routers.admin_home.get_user", lambda aid: {"display_name": "Test Author"})

    page = admin_client.get("/admin/moderation?q=missing&kind=job")
    assert page.status_code == 200
    assert "No matching results." in page.text
    assert 'href="http://testserver/admin/moderation">Reset filters</a>' in page.text
    assert "No job or event listings are awaiting review." not in page.text
    assert 'value="missing"' in page.text


def test_moderation_action_preserves_valid_filters(admin_client, monkeypatch):
    monkeypatch.setattr(
        "app.routers.admin_home.boards.publish_listing",
        lambda admin_id, listing_id: {
            "ok": True,
            "notification_status": "processed",
            "notification_channels": {"website": "processed", "email": "not_registered"},
        },
    )
    response = admin_client.post(
        "/admin/listings/999/publish?q=Role&kind=job&sort=title_asc",
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].endswith("/admin/moderation?q=Role&kind=job&sort=title_asc")


def test_revision_filters_and_preserved_action(admin_client, monkeypatch):
    rows = [
        _sample_revision(9301) | {"requested_at": "2099-01-01T00:00:00+00:00"},
        _sample_revision(9302) | {"requested_at": "2099-01-02T00:00:00+00:00"},
    ]
    rows[0]["original"]["title"] = "Alpha Role"
    rows[0]["original"]["kind"] = "job"
    rows[0]["proposed"]["title"] = "Alpha Role"
    rows[0]["proposed"]["kind"] = "job"
    rows[1]["original"]["title"] = "Beta Event"
    rows[1]["original"]["kind"] = "event"
    rows[1]["proposed"]["title"] = "Beta Event"
    rows[1]["proposed"]["kind"] = "event"

    def fake_list_revision_requests(admin_id, *, q=None, kind=None, sort="requested_desc"):
        result = list(rows)
        if kind in {"job", "event"}:
            result = [r for r in result if r["original"]["kind"] == kind]
        if q:
            ql = q.lower()
            result = [r for r in result if ql in r["original"]["title"].lower()]
        if sort == "requested_asc":
            result.sort(key=lambda r: (r["requested_at"], r["listing_id"]))
        else:
            result.sort(key=lambda r: (r["requested_at"], r["listing_id"]), reverse=True)
        return {"ok": True, "revision_requests": result}

    monkeypatch.setattr("app.routers.admin_home.boards.list_revision_requests", fake_list_revision_requests)
    monkeypatch.setattr("app.routers.admin_home.get_user", lambda aid: {"display_name": "Test Author"})
    monkeypatch.setattr("app.routers.admin_home.boards.approve_revision", lambda admin_id, listing_id: {"ok": True})

    page = admin_client.get("/admin/revisions?kind=event&sort=requested_desc")
    assert page.status_code == 200
    assert "Beta Event" in page.text
    assert "Alpha Role" not in page.text
    assert '<option value="event" selected' in page.text

    response = admin_client.post(
        "/admin/listings/9302/revision-request/approve?kind=event&sort=requested_desc",
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].endswith("/admin/revisions?kind=event&sort=requested_desc")


def test_deletion_filters_and_preserved_action(admin_client, monkeypatch):
    rows = [
        _sample_listing(9401, title="Zulu Job", kind="job", deletion_requested=True, created_at="2099-01-01T00:00:00+00:00"),
        _sample_listing(9402, title="Alpha Event", kind="event", deletion_requested=True, created_at="2099-01-02T00:00:00+00:00"),
    ]

    def fake_list_deletion_requests(admin_id, *, q=None, kind=None, sort="created_desc"):
        result = list(rows)
        if kind in {"job", "event"}:
            result = [r for r in result if r["kind"] == kind]
        if sort == "title_asc":
            result.sort(key=lambda r: (r["title"].lower(), r["id"]))
        elif sort == "created_asc":
            result.sort(key=lambda r: (r["created_at"], r["id"]))
        else:
            result.sort(key=lambda r: (r["created_at"], r["id"]), reverse=True)
        return {"ok": True, "listings": result}

    monkeypatch.setattr("app.routers.admin_home.boards.list_deletion_requests", fake_list_deletion_requests)
    monkeypatch.setattr("app.routers.admin_home.get_user", lambda aid: {"display_name": "Test Author"})
    monkeypatch.setattr("app.routers.admin_home.boards.deny_deletion", lambda admin_id, listing_id: {"ok": True})

    page = admin_client.get("/admin/deletions?sort=title_asc")
    assert page.status_code == 200
    assert page.text.index("Alpha Event") < page.text.index("Zulu Job")
    assert '<option value="title_asc" selected' in page.text

    response = admin_client.post(
        "/admin/listings/9402/deletion-request/deny?sort=title_asc",
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].endswith("/admin/deletions?sort=title_asc")


def test_campaign_filters_status_search_sort_and_reset(admin_client, monkeypatch):
    rows = [
        _sample_campaign(9501, subject="Beta Draft", body="hello", status="draft"),
        _sample_campaign(9502, subject="Alpha Sent", body="world", status="sent"),
        _sample_campaign(9503, subject="Gamma Scheduled", body="hello there", status="scheduled"),
    ]
    rows[0]["created_at"] = "2099-01-02T00:00:00+00:00"
    rows[1]["created_at"] = "2099-01-03T00:00:00+00:00"
    rows[2]["created_at"] = "2099-01-01T00:00:00+00:00"

    def fake_list_campaigns(*, q=None, status=None, sort="created_desc"):
        result = list(rows)
        if status in {"draft", "scheduled", "sending", "sent"}:
            result = [r for r in result if r["status"] == status]
        if q:
            ql = q.lower()
            result = [r for r in result if ql in r["subject"].lower() or ql in r["body"].lower()]
        if sort == "created_asc":
            result.sort(key=lambda r: (r.get("created_at", ""), r["id"]))
        elif sort == "subject_asc":
            result.sort(key=lambda r: (r["subject"].lower(), r["id"]))
        elif sort == "subject_desc":
            result.sort(key=lambda r: (r["subject"].lower(), r["id"]), reverse=True)
        else:
            result.sort(key=lambda r: (r.get("created_at", ""), r["id"]), reverse=True)
        return result

    monkeypatch.setattr("app.routers.admin_home.campaigns.list_campaigns", fake_list_campaigns)

    page = admin_client.get("/admin/campaigns?q=hello&status=draft&sort=subject_desc")
    assert page.status_code == 200
    assert "Beta Draft" in page.text
    assert "Alpha Sent" not in page.text
    assert "Gamma Scheduled" not in page.text
    assert '<option value="draft" selected' in page.text
    assert '<option value="subject_desc" selected' in page.text
    assert "1 result matching current filters." in page.text

    reset = admin_client.get("/admin/campaigns")
    assert "Alpha Sent" in reset.text
    assert '<option value="created_desc" selected' in reset.text


def test_campaign_action_preserves_filters(admin_client, monkeypatch):
    monkeypatch.setattr(
        "app.routers.admin_home.campaigns.send_campaign",
        lambda admin_id, campaign_id: {"ok": True, "campaign": {"id": campaign_id}},
    )
    response = admin_client.post(
        "/admin/campaigns/77/send?q=Beta&status=draft&sort=subject_asc",
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].endswith("/admin/campaigns?q=Beta&status=draft&sort=subject_asc")

def test_listing_filters_service_level_search_kind_sort_and_ties(test_session, monkeypatch):
    from app.services import boards as boards_service
    from tests.listing_test_helpers import complete_listing_payload

    monkeypatch.setattr(boards_service, "engine", test_session.get_bind())
    monkeypatch.setattr("app.services.board_auth.engine", test_session.get_bind())
    admin = add_user(test_session, role="admin", email="admin-list@test.com")
    author = add_user(test_session, role="alumni", email="author-list@test.com")

    def add_listing(title, kind, created_at):
        from app.models.listing import Listing
        payload = complete_listing_payload({"kind": kind, "title": title, "body": f"{title} body"})
        row = Listing(author_id=author.id, **payload, status="pending", created_at=created_at)
        test_session.add(row)
        test_session.commit()
        test_session.refresh(row)
        return row

    l1 = add_listing("Beta Job", "job", "2099-01-01T00:00:00+00:00")
    l2 = add_listing("Alpha Job", "job", "2099-01-01T00:00:00+00:00")
    l3 = add_listing("Gamma Event", "event", "2099-01-02T00:00:00+00:00")

    jobs = boards_service.list_pending(q="job", kind="job", sort="title_asc")
    assert [r["title"] for r in jobs] == ["Alpha Job", "Beta Job"]
    assert all(r["kind"] == "job" for r in jobs)

    newest = boards_service.list_pending(sort="created_desc")
    same_day = [r for r in newest if r["created_at"] == "2099-01-01T00:00:00+00:00"]
    assert [r["id"] for r in same_day] == sorted([l1.id, l2.id], reverse=True)

    invalid = boards_service.list_pending(kind="bad", sort="bad")
    assert [r["id"] for r in invalid[:3]] == [l3.id, l2.id, l1.id]

    del_result = boards_service.list_deletion_requests(admin.id, q="Gamma", kind="event", sort="created_desc")
    assert del_result["ok"] is True
    assert del_result["listings"] == []


def test_published_card_links_to_listing_page_with_published_selected(
    admin_client, monkeypatch
):
    _isolate_admin_context(
        monkeypatch,
        published=[_sample_listing(1, status="published", title="Live Job")],
    )

    overview = admin_client.get("/admin")
    assert 'href="http://testserver/admin/listings?listing_status=published"' in overview.text
    assert 'aria-label="Published listings: 1. View published listings."' in overview.text

    page = admin_client.get("/admin/listings")
    assert page.status_code == 200
    assert "Listing management" in page.text
    assert '<option value="published" selected' in page.text


def test_admin_listing_page_requires_admin_session(admin_client, alumni_client):
    anonymous = TestClient(app)

    assert anonymous.get("/admin/listings").status_code == 401
    assert alumni_client.get("/admin/listings").status_code == 403
    assert admin_client.get("/admin/listings").status_code == 200


def test_admin_listings_show_required_columns_and_detail_dialogs(
    admin_client, monkeypatch
):
    rows = [
        _sample_listing(
            101,
            kind="job",
            title="Graduate Developer Role",
            status="published",
            created_at="2099-03-04T09:30:00+00:00",
        ),
        _sample_listing(
            102,
            kind="event",
            title="Alumni Networking Night",
            status="published",
            created_at="2099-03-05T18:00:00+00:00",
        ),
    ]
    _isolate_admin_context(monkeypatch, published=rows)

    html = admin_client.get("/admin/listings").text

    for heading in ("Title", "Type", "Submitted by", "Posted", "Status", "Action"):
        assert f'<th scope="col">{heading}</th>' in html
    for text in (
        "Graduate Developer Role",
        "Alumni Networking Night",
        "Test Author",
        "2099-03-04T09:30:00+00:00",
        "2099-03-05T18:00:00+00:00",
        "Job",
        "Event",
        "Published",
        "View details",
    ):
        assert text in html

    assert 'data-view-details="listing-details-1"' in html
    assert 'id="listing-details-1"' in html
    assert 'data-view-details="listing-details-2"' in html
    assert 'id="listing-details-2"' in html
    assert "document.querySelectorAll('[data-view-details]')" in html


def test_admin_listing_search_by_title_and_kind_filter(admin_client, monkeypatch):
    rows = [
        _sample_listing(
            201,
            kind="job",
            title="Alpha Job",
            body="Stable description",
            status="published",
            created_at="2099-01-01T00:00:00+00:00",
        ),
        _sample_listing(
            202,
            kind="event",
            title="Beta Event",
            body="Alpha body should not match",
            status="published",
            created_at="2099-01-02T00:00:00+00:00",
        ),
        _sample_listing(
            203,
            kind="job",
            title="Gamma Job",
            body="Other description",
            status="published",
            created_at="2099-01-03T00:00:00+00:00",
        ),
    ]
    _isolate_admin_context(monkeypatch, published=rows)

    page = admin_client.get("/admin/listings?q=alpha&kind=job")

    assert "Alpha Job" in page.text
    assert "Beta Event" not in page.text
    assert "Gamma Job" not in page.text
    assert 'value="alpha"' in page.text
    assert '<option value="job" selected' in page.text
    assert "1 result matching current filters." in page.text
    assert 'href="http://testserver/admin/listings">Reset</a>' in page.text


def test_admin_listing_page_pagination_matches_published_count(
    admin_client, monkeypatch
):
    rows = [
        _sample_listing(
            300 + number,
            title=f"Listing {number}",
            status="published",
            created_at=f"2099-01-{number:02d}T00:00:00+00:00",
        )
        for number in range(1, 24)
    ]
    _isolate_admin_context(monkeypatch, published=rows)

    total_published = boards.count_published()
    first_page = admin_client.get("/admin/listings")

    assert total_published == len(rows)
    assert f"{total_published} results." in first_page.text
    assert "Page 1 of 3" in first_page.text
    assert "Listing 23" in first_page.text
    assert "Listing 14" in first_page.text
    assert "Listing 13" not in first_page.text
    assert 'href="http://testserver/admin/listings?listing_status=published&amp;page=2"' in first_page.text

    second_page = admin_client.get("/admin/listings?page=2")

    assert "Page 2 of 3" in second_page.text
    assert "Listing 13" in second_page.text
    assert "Listing 4" in second_page.text
    assert "Listing 3" not in second_page.text
    assert 'href="http://testserver/admin/listings?listing_status=published&amp;page=1"' in second_page.text
    assert 'href="http://testserver/admin/listings?listing_status=published&amp;page=3"' in second_page.text

    filtered_page = admin_client.get("/admin/listings?q=Listing&kind=job&page=2")
    assert "Page 2 of 3" in filtered_page.text
    assert "q=Listing" in filtered_page.text
    assert "kind=job" in filtered_page.text


def test_admin_listing_escapes_user_content(admin_client, monkeypatch):
    _isolate_admin_context(
        monkeypatch,
        published=[
            _sample_listing(
                401,
                title="<script>alert('title')</script>",
                body="<img src=x onerror=alert(1)>",
                status="published",
            )
        ],
        author_display_name="<img src=x onerror=alert(2)>",
    )

    html = admin_client.get("/admin/listings").text

    assert "<script>alert('title')</script>" not in html
    assert "<img src=x onerror=alert(1)>" not in html
    assert "<img src=x onerror=alert(2)>" not in html
    assert "&lt;script&gt;alert(&#39;title&#39;)&lt;/script&gt;" in html
    assert "&lt;img src=x onerror=alert(1)&gt;" in html
    assert "&lt;img src=x onerror=alert(2)&gt;" in html
