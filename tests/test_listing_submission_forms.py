import re
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.database import engine
from app.main import app
from app.models.user import User
from app.seed import seed
from app.services import board_auth, boards
from app.utilities.security import create_access_token
from tests.listing_auth_helpers import login

ALUMNI_EMAIL = "alumni.verified@my.uwi.edu"
ADMIN_EMAIL = "admin@uwi.edu"
UNVERIFIED_EMAIL = "alumni.pending@gmail.com"
PASSWORD = "alumni-dev"
ADMIN_PASSWORD = "admin-dev"


@pytest.fixture
def client():
    seed(reset=True)
    return TestClient(app)


def _login(
    client: TestClient,
    email: str = ALUMNI_EMAIL,
    password: str = PASSWORD,
) -> TestClient:
    login(client, email, password)
    return client


def _alumni_id() -> int:
    return board_auth.login(ALUMNI_EMAIL, PASSWORD)["id"]


def _job_data(**overrides):
    data = {
        "kind": "job",
        "title": "Graduate Developer",
        "body": "Build and maintain graduate services.",
        "location": "Mona",
        "category": "Engineering",
        "company_name": "UWI Labs",
        "application_instructions": "Apply at https://example.com/apply",
        "application_deadline": "2099-07-31",
        "faculty": "Science and Technology",
        "department": "Computing and Information Technology",
        "terms_agreed": "yes",
    }
    data.update(overrides)
    return data


def _event_data(**overrides):
    data = {
        "kind": "event",
        "title": "Alumni Career Workshop",
        "body": "A practical workshop for final-year students.",
        "location": "Teaching Complex",
        "category": "Workshop",
        "event_date": "2099-09-10",
        "event_time": "13:30",
        "registration_information": "Register at https://example.com/events/1",
        "terms_agreed": "yes",
    }
    data.update(overrides)
    return data


def test_authenticated_alumnus_can_open_submission_forms(client):
    logged_in = _login(client)
    dashboard = logged_in.get("/app/dashboard")

    assert dashboard.status_code == 200
    assert 'href="http://testserver/app/dashboard/submit">Create submission</a>' in dashboard.text
    assert 'id="listingSubmissionForm"' not in dashboard.text
    assert 'id="submissionPanel"' not in dashboard.text
    assert 'data-edit-id="' in dashboard.text
    assert 'data-delete-id="' in dashboard.text

    page = logged_in.get("/app/dashboard/submit")
    assert page.status_code == 200
    assert 'id="listingSubmissionForm"' in page.text
    assert 'action="http://testserver/app/dashboard/submit"' in page.text
    assert 'name="csrf_token"' in page.text
    assert 'href="http://testserver/app/dashboard">Back to My Submissions</a>' in page.text
    assert 'href="http://testserver/app/dashboard">Cancel</a>' in page.text


def test_unauthenticated_user_cannot_open_submission_form(client):
    assert client.get("/app/dashboard/submit").status_code == 401


def test_admin_cannot_open_submission_form(client):
    response = _login(client, ADMIN_EMAIL, ADMIN_PASSWORD).get(
        "/app/dashboard/submit"
    )

    assert response.status_code == 403


def test_unauthenticated_user_cannot_submit(client):
    csrf_token = client.get("/api/auth/csrf").json()["csrf_token"]
    response = client.post(
        "/app/dashboard/submit",
        data=_job_data(),
        headers={"X-CSRF-Token": csrf_token},
    )

    assert response.status_code == 401


def test_unverified_alumnus_cannot_submit(client):
    with Session(engine) as session:
        user_id = session.exec(select(User.id).where(User.email == UNVERIFIED_EMAIL)).one()
    client.cookies.set("access_token", create_access_token({"sub": str(user_id)}))
    token = client.get("/api/auth/csrf").json()["csrf_token"]
    assert client.get("/app/dashboard/submit").status_code == 401
    response = client.post(
        "/app/dashboard/submit", data=_job_data(), headers={"X-CSRF-Token": token}
    )

    assert response.status_code == 401


def test_job_fields_render_with_backend_field_names(client):
    page = _login(client).get("/app/dashboard/submit")
    job_fields = re.search(
        r'<fieldset id="jobFields".*?</fieldset>', page.text, re.DOTALL
    ).group(0)

    for field in (
        "company_name",
        "application_instructions",
        "application_deadline",
        "faculty",
        "department",
    ):
        assert f'name="{field}"' in job_fields
    assert 'name="event_date"' not in job_fields
    assert 'name="event_time"' not in job_fields
    assert 'name="registration_information"' not in job_fields
    assert 'type="date"' in job_fields
    assert 'name="location"' in page.text
    assert 'name="category"' in page.text

    for field in ("title", "body", "location", "company_name", "application_instructions"):
        tag = re.search(rf'<[^>]*name="{field}"[^>]*>', page.text).group(0)
        assert "required" in tag
    faculty_tag = re.search(r'<[^>]*name="faculty"[^>]*>', job_fields).group(0)
    department_tag = re.search(r'<[^>]*name="department"[^>]*>', job_fields).group(0)
    assert "required" not in faculty_tag
    assert "required" not in department_tag


def test_event_fields_render_with_backend_field_names(client):
    page = _login(client).get("/app/dashboard/submit")
    event_fields = re.search(
        r'<fieldset id="eventFields".*?</fieldset>', page.text, re.DOTALL
    ).group(0)

    for field in ("event_date", "event_time", "registration_information"):
        assert f'name="{field}"' in event_fields
    assert 'name="company_name"' not in event_fields
    assert 'name="application_instructions"' not in event_fields
    assert 'name="faculty"' not in event_fields
    assert 'type="date"' in event_fields
    assert 'type="time"' in event_fields

    for field in ("event_date", "event_time"):
        tag = re.search(rf'<[^>]*name="{field}"[^>]*>', event_fields).group(0)
        assert "required" in tag


def test_submission_terms_render_above_submit_button(client):
    page = _login(client).get("/app/dashboard/submit")
    terms = re.search(
        r'<section[^>]*aria-labelledby="submissionTermsHeading".*?</section>',
        page.text,
        re.DOTALL,
    ).group(0)

    assert "Submission terms" in terms
    assert (
        "Only submit content appropriate for the UWI alumni community. "
        "Inappropriate, discriminatory, misleading or spam content may result "
        "in your listing being rejected and a warning being issued. Serious or "
        "repeated violations may lead to account deletion after admin review."
    ) in terms
    assert "I have read and agree to the submission terms." in terms
    tag = re.search(r'<[^>]*name="terms_agreed"[^>]*>', terms).group(0)
    assert 'type="checkbox"' in tag
    assert "required" in tag
    assert "checked" not in tag
    assert page.text.index('id="submissionTerms"') < page.text.index(
        'id="submitListingButton"'
    )


def test_missing_terms_agreement_shows_error_and_preserves_input(client):
    data = _job_data(title="Needs Agreement", company_name="Retained Company")
    data.pop("terms_agreed")
    response = _login(client).post("/app/dashboard/submit", data=data)

    assert response.status_code == 200
    assert "you must agree to the submission terms" in response.text
    assert 'id="submissionTermsError"' in response.text
    assert "You must agree to the submission terms before submitting." in response.text
    assert 'value="Needs Agreement"' in response.text
    assert 'value="Retained Company"' in response.text
    assert "Listing submitted for review." not in response.text
    assert not any(
        row["title"] == "Needs Agreement" for row in boards.list_by_author(_alumni_id())
    )


def test_agreeing_to_terms_allows_job_and_event_submission(client):
    logged_in = _login(client)
    job = logged_in.post(
        "/app/dashboard/submit",
        data=_job_data(title="Agreed Job"),
        follow_redirects=False,
    )
    event = logged_in.post(
        "/app/dashboard/submit",
        data=_event_data(title="Agreed Event"),
        follow_redirects=False,
    )

    assert job.status_code == 303
    assert event.status_code == 303
    titles = [row["title"] for row in boards.list_by_author(_alumni_id())]
    assert "Agreed Job" in titles
    assert "Agreed Event" in titles


def test_job_form_sends_exact_payload_without_user_controlled_fields(client, monkeypatch):
    seen = {}

    def fake_submit(author_id, **kwargs):
        seen["author_id"] = author_id
        seen["payload"] = kwargs
        return {"ok": True, "listing": {}}

    monkeypatch.setattr("app.routers.user_home.boards.submit_listing", fake_submit)
    response = _login(client).post(
        "/app/dashboard/submit",
        data=_job_data(author_id="999", status="published"),
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert seen["author_id"] == _alumni_id()
    assert seen["payload"] == {
        "kind": "job",
        "title": "Graduate Developer",
        "body": "Build and maintain graduate services.",
        "company_name": "UWI Labs",
        "location": "Mona",
        "application_instructions": "Apply at https://example.com/apply",
        "application_deadline": "2099-07-31",
        "faculty": "Science and Technology",
        "department": "Computing and Information Technology",
        "category": "Engineering",
        "terms_agreed": True,
    }
    assert "author_id" not in seen["payload"]
    assert "status" not in seen["payload"]


def test_event_form_sends_only_event_fields(client, monkeypatch):
    seen = {}

    def fake_submit(author_id, **kwargs):
        seen["author_id"] = author_id
        seen["payload"] = kwargs
        return {"ok": True, "listing": {}}

    monkeypatch.setattr("app.routers.user_home.boards.submit_listing", fake_submit)
    response = _login(client).post(
        "/app/dashboard/submit",
        data=_event_data(company_name="Should Be Ignored", faculty="Ignored"),
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert seen["author_id"] == _alumni_id()
    assert seen["payload"] == {
        "kind": "event",
        "title": "Alumni Career Workshop",
        "body": "A practical workshop for final-year students.",
        "event_date": "2099-09-10",
        "event_time": "13:30",
        "location": "Teaching Complex",
        "category": "Workshop",
        "registration_information": "Register at https://example.com/events/1",
        "terms_agreed": True,
    }


def test_successful_job_submission_returns_to_dashboard_as_pending(client):
    logged_in = _login(client)
    response = logged_in.post(
        "/app/dashboard/submit",
        data=_job_data(title="Unique Graduate Role"),
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert "Listing submitted for review." in response.text
    assert "Unique Graduate Role" in response.text
    row = next(
        row
        for row in boards.list_by_author(_alumni_id())
        if row["title"] == "Unique Graduate Role"
    )
    assert row["status"] == "pending"
    public_ids = [row["id"] for row in logged_in.get("/api/boards").json()["listings"]]
    assert row["id"] not in public_ids


def test_successful_event_submission_returns_to_dashboard_as_pending(client):
    logged_in = _login(client)
    response = logged_in.post(
        "/app/dashboard/submit",
        data=_event_data(title="Unique Alumni Event"),
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert "Listing submitted for review." in response.text
    assert "Unique Alumni Event" in response.text
    row = next(
        row
        for row in boards.list_by_author(_alumni_id())
        if row["title"] == "Unique Alumni Event"
    )
    assert row["status"] == "pending"
    public_ids = [row["id"] for row in logged_in.get("/api/boards").json()["listings"]]
    assert row["id"] not in public_ids


def test_optional_fields_can_be_omitted(client):
    logged_in = _login(client)
    job = _job_data(title="Job Without Extras")
    job.pop("application_deadline")
    job.pop("category")
    job.pop("faculty")
    job.pop("department")
    event = _event_data(title="Event Without Extras")
    event.pop("registration_information")
    event.pop("category")

    assert (
        logged_in.post(
            "/app/dashboard/submit", data=job, follow_redirects=False
        ).status_code
        == 303
    )
    assert (
        logged_in.post(
            "/app/dashboard/submit", data=event, follow_redirects=False
        ).status_code
        == 303
    )


def test_invalid_dates_show_error_and_preserve_values(client):
    response = _login(client).post(
        "/app/dashboard/submit",
        data=_job_data(application_deadline="31/07/2099"),
    )

    assert response.status_code == 200
    assert "<title>Create submission · UWI Connect</title>" in response.text
    assert 'id="listingSubmissionForm"' in response.text
    assert "YYYY-MM-DD" in response.text
    assert 'value="31/07/2099"' in response.text
    assert "Listing submitted for review." not in response.text


def test_event_time_validation_shows_error(client):
    response = _login(client).post(
        "/app/dashboard/submit",
        data=_event_data(event_time="evening"),
    )

    assert response.status_code == 200
    assert "event_time must use HH:MM or HH:MM:SS" in response.text
    assert "Listing submitted for review." not in response.text


def test_whitespace_description_shows_error(client):
    response = _login(client).post(
        "/app/dashboard/submit",
        data=_job_data(body="   "),
    )

    assert response.status_code == 200
    assert "title and body are required" in response.text
    assert "Listing submitted for review." not in response.text


def test_backend_rejection_preserves_input_without_success(client, monkeypatch):
    def failed_submit(author_id, **kwargs):
        return {"ok": False, "error": "company_name is required for job listings"}

    monkeypatch.setattr("app.routers.user_home.boards.submit_listing", failed_submit)
    response = _login(client).post(
        "/app/dashboard/submit",
        data=_job_data(company_name="Acme"),
    )

    assert response.status_code == 200
    assert "company_name is required for job listings" in response.text
    assert 'value="Acme"' in response.text
    assert "Listing submitted for review." not in response.text


def test_rejected_form_escapes_and_preserves_submitted_text(client, monkeypatch):
    payload = 'A & B "<img src=x onerror=alert(1)>"'
    monkeypatch.setattr(
        "app.routers.user_home.boards.submit_listing",
        lambda author_id, **kwargs: {"ok": False, "error": "Invalid listing"},
    )
    response = _login(client).post(
        "/app/dashboard/submit",
        data=_job_data(title=payload, body=payload),
    )

    class FormParser(HTMLParser):
        def __init__(self):
            super().__init__()
            self.title = None
            self.body = None
            self.in_body = False

        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if tag == "input" and attrs.get("name") == "title":
                self.title = attrs.get("value")
            if tag == "textarea" and attrs.get("name") == "body":
                self.in_body = True

        def handle_data(self, data):
            if self.in_body:
                self.body = (self.body or "") + data

        def handle_endtag(self, tag):
            if tag == "textarea":
                self.in_body = False

    parser = FormParser()
    parser.feed(response.text)
    assert "<img src=x onerror=alert(1)>" not in response.text
    assert parser.title == payload
    assert parser.body == payload


def test_missing_csrf_token_rejects_submission(client):
    logged_in = _login(client)
    logged_in.headers.pop("X-CSRF-Token", None)

    response = logged_in.post(
        "/app/dashboard/submit",
        data=_job_data(),
        follow_redirects=False,
    )

    assert response.status_code == 403


def test_submission_does_not_trigger_notifications(client, monkeypatch):
    notified = []
    monkeypatch.setattr(
        "app.services.boards.notification_publisher.notify",
        lambda event: notified.append(event),
    )

    response = _login(client).post(
        "/app/dashboard/submit",
        data=_job_data(title="No Notification Job"),
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert notified == []
