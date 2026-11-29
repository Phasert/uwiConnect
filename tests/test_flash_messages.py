import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.seed import seed
from app.services import campaigns
from tests.csrf_test_helpers import csrf_token_from_html

ROOT = Path(__file__).resolve().parents[1]
ADMIN_EMAIL = "admin@uwi.edu"
ADMIN_PASSWORD = "admin-dev"


@pytest.fixture(scope="module", autouse=True)
def seeded_database():
    seed(reset=True)


def _login(email, password):
    client = TestClient(app)
    csrf_token = csrf_token_from_html(client.get("/login").text)
    response = client.post(
        "/login",
        data={"username": email, "password": password, "csrf_token": csrf_token},
        follow_redirects=False,
    )
    assert response.status_code == 303
    csrf_token = client.get("/api/auth/csrf").json()["csrf_token"]
    client.headers.update({"X-CSRF-Token": csrf_token})
    return client


@pytest.fixture
def admin_client():
    return _login(ADMIN_EMAIL, ADMIN_PASSWORD)


def test_success_flash_uses_shared_dismissible_markup(admin_client):
    response = admin_client.post(
        "/admin/campaigns",
        data={"subject": "Flash demo", "body": "Draft body"},
        follow_redirects=False,
    )
    assert response.status_code == 303

    page = admin_client.get(response.headers["location"]).text
    match = re.search(
        r'<div class="alert alert-success[^"]*"[^>]*data-flash-success[^>]*>.*?</div>',
        page,
        re.DOTALL,
    )
    assert match is not None
    alert = match.group(0)
    tag = alert.split(">", 1)[0] + ">"

    assert 'role="alert"' in tag
    assert "data-flash-delay=\"7000\"" in tag
    assert "alert-dismissible" in tag
    assert "flash-alert fade show" in tag
    assert "display: none" not in tag
    assert (
        '<button type="button" class="btn-close" data-bs-dismiss="alert" '
        'aria-label="Dismiss notification"></button>' in alert
    )
    assert "Campaign draft created: Flash demo" in alert

    row = next(row for row in campaigns.list_campaigns() if row["subject"] == "Flash demo")
    assert row["status"] == "draft"
    assert f'/admin/campaigns/{row["id"]}/send' in page
    assert f'/admin/campaigns/{row["id"]}/schedule' in page


def test_error_flash_is_not_auto_dismissed():
    client = TestClient(app)
    csrf_token = csrf_token_from_html(client.get("/login").text)
    response = client.post(
        "/login",
        data={
            "username": ADMIN_EMAIL,
            "password": "wrong-password",
            "csrf_token": csrf_token,
        },
        follow_redirects=False,
    )
    assert response.status_code == 303

    page = client.get(response.headers["location"]).text
    match = re.search(
        r'<div class="alert alert-danger[^"]*"[^>]*>.*?</div>', page, re.DOTALL
    )
    assert match is not None
    alert = match.group(0)

    assert "Incorrect username or password" in alert
    assert 'role="alert"' in alert
    assert "data-flash-success" not in alert
    assert "data-flash-delay" not in alert
    assert "Dismiss notification" not in alert


def test_persistent_info_notice_is_not_auto_dismissed(admin_client, monkeypatch):
    monkeypatch.setattr(campaigns, "list_campaigns", lambda *args, **kwargs: [])

    page = admin_client.get("/admin/campaigns").text
    match = re.search(r'<div class="alert alert-info"[^>]*role="status"[^>]*>', page)
    assert match is not None
    assert "data-flash-success" not in match.group(0)
    assert "No campaigns have been created yet." in page


def test_shared_macro_targets_only_success_flashes():
    source = (ROOT / "app/templates/partials/flash_messages.html").read_text(
        encoding="utf-8"
    )

    assert "{% set is_success = message.type == 'success' %}" in source
    assert "{% set dismissible = is_success or dismiss_review_alerts %}" in source
    assert "{% if is_success %} data-flash-success data-flash-delay=\"7000\"{% endif %}" in source
    assert "aria-label=\"{{ 'Dismiss notification' if is_success else 'Dismiss message' }}\"" in source
    assert source.count("data-flash-success") == 1


def test_flash_script_uses_success_only_timer_pause_and_manual_dismissal():
    script = (ROOT / "app/static/js/flash-messages.js").read_text(encoding="utf-8")

    assert "var DISMISS_DELAY = 7000" in script
    assert "querySelectorAll('[data-flash-success]')" in script
    assert "window.bootstrap && window.bootstrap.Alert" in script
    assert "getOrCreateInstance(alert).close()" in script
    assert "close.bs.alert" in script
    assert "window.setTimeout" in script
    assert "window.clearTimeout" in script
    for event in ("mouseenter", "mouseleave", "focusin", "focusout"):
        assert f"'{event}'" in script
    assert "event.relatedTarget" in script
    assert "alert.matches(':hover')" in script
    assert "alert.contains(document.activeElement)" in script
    assert "dismissed = true" in script
    assert "submit()" not in script
    assert ".focus()" not in script


def test_shared_flash_script_is_loaded_once():
    base = (ROOT / "app/templates/base.html").read_text(encoding="utf-8")
    assert base.count("js/flash-messages.js") == 1
