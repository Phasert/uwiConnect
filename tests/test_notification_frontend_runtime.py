"""Runtime checks for the merged notification bell script.

The existing bell test only inspects source text. This harness executes the
real JavaScript in Node with minimal DOM, fetch, and EventSource fakes so that
live delivery, reconnect, duplicate suppression, and badge counts are observed
behavior.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

JS_PATH = (
    Path(__file__).resolve().parents[1]
    / "app"
    / "static"
    / "js"
    / "notifications.js"
)

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="Node.js is required for this runtime check"
)

_HARNESS = r"""
const fs = require('fs');
const vm = require('vm');
const source = fs.readFileSync(process.argv[1], 'utf8');
const config = JSON.parse(process.argv[2] || '{}');

function FakeElement(id) {
  this.id = id;
  this.children = [];
  this.textContent = '';
  this.dataset = {};
  this.attributes = {};
  this.listeners = {};
  const classes = new Set();
  this.classList = {
    add: (...names) => names.forEach((name) => classes.add(name)),
    remove: (...names) => names.forEach((name) => classes.delete(name)),
    contains: (name) => classes.has(name),
    toggle: (name, force) => {
      if (force === undefined) {
        if (classes.has(name)) classes.delete(name);
        else classes.add(name);
      } else if (force) {
        classes.add(name);
      } else {
        classes.delete(name);
      }
    },
    toString: () => Array.from(classes).join(' ')
  };
}
Object.defineProperty(FakeElement.prototype, 'firstChild', {
  get() { return this.children[0] || null; }
});
FakeElement.prototype.appendChild = function (child) {
  this.children.push(child);
  return child;
};
FakeElement.prototype.removeChild = function (child) {
  const index = this.children.indexOf(child);
  if (index >= 0) this.children.splice(index, 1);
  return child;
};
FakeElement.prototype.setAttribute = function (name, value) {
  this.attributes[name] = value;
};
FakeElement.prototype.addEventListener = function (name, handler) {
  this.listeners[name] = handler;
};
FakeElement.prototype.querySelector = function () { return null; };

const elements = {};
for (const id of [
  'notificationMenu',
  'notificationBell',
  'notificationStatus',
  'notificationList',
  'notificationBadge',
  'notificationCount',
  'notificationMarkRead',
  'notificationMore'
]) {
  elements[id] = new FakeElement(id);
}
elements.notificationMarkRead.disabled = true;
elements.notificationMenu.dataset = {
  notificationsUrl: '/api/notifications',
  streamUrl: '/api/notifications/stream',
  markReadUrl: '/api/notifications/mark-read',
  csrfToken: 'test-csrf-token',
  loginUrl: '/login'
};

global.document = {
  getElementById: (id) => elements[id] || null,
  createElement: (tag) => new FakeElement(tag)
};

const reconnectDelays = [];
let navigation = null;
global.window = {
  location: { pathname: '/app', assign(url) { navigation = url; } },
  addEventListener() {},
  setTimeout(handler, delay) {
    reconnectDelays.push(delay);
    return setTimeout(handler, Math.min(delay, 5));
  },
  clearTimeout(handle) { clearTimeout(handle); }
};

function notification(id, message, createdAt, eventType, isRead) {
  return {
    id,
    user_id: 7,
    event_type: eventType || 'listing.published',
    message,
    created_at: createdAt || '2026-11-25T00:00:00+00:00',
    is_read: isRead === true
  };
}
function configuredNotifications(values, prefix) {
  return values.map(function (value) {
    if (value && typeof value === 'object') return value;
    return notification(value, prefix + ' ' + value);
  });
}
const defaultInitial = [
  notification(2, 'Inbox older', '2026-11-24T00:00:00+00:00'),
  notification(1, 'Inbox oldest', '2026-11-23T00:00:00+00:00', 'campaign.sent')
];
const defaultReconciled = [
  notification(3, 'Live newer', '2026-11-25T00:00:00+00:00'),
  notification(2, 'Inbox older', '2026-11-24T00:00:00+00:00'),
  notification(1, 'Inbox oldest', '2026-11-23T00:00:00+00:00', 'campaign.sent')
];
const initialNotifications = Array.isArray(config.initial)
  ? configuredNotifications(config.initial, 'Inbox')
  : defaultInitial;
const reconciledNotifications = Array.isArray(config.reconcile)
  ? configuredNotifications(config.reconcile, 'Reconciled')
  : defaultReconciled;
const firstInitialId = initialNotifications.length
  ? initialNotifications[0].id
  : 1;

let inboxCalls = 0;
let markReadCalls = 0;
let markReadHeaders = null;
global.fetch = async (requestedUrl, options) => {
  const method = options && options.method ? options.method : 'GET';
  if (method === 'POST') {
    markReadCalls += 1;
    markReadHeaders = options.headers || {};
    if (config.failMarkRead) {
      return { status: 500, ok: false, json: async () => ({}) };
    }
    return { status: 200, ok: true, json: async () => ({ ok: true, marked: 1 }) };
  }
  inboxCalls += 1;
  if (inboxCalls > 1 && config.failReconcile) {
    return { status: 500, ok: false, json: async () => ({}) };
  }
  const notifications = inboxCalls === 1
    ? initialNotifications
    : reconciledNotifications;
  return { status: 200, ok: true, json: async () => ({ notifications }) };
};

const sources = [];
class FakeEventSource {
  constructor(url) {
    this.url = url;
    this.listeners = {};
    this.closed = false;
    sources.push(this);
  }
  addEventListener(name, handler) { this.listeners[name] = handler; }
  emit(name, payload) { this.listeners[name](payload); }
  close() { this.closed = true; }
}
global.EventSource = FakeEventSource;

function messages() {
  return elements.notificationList.children
    .map((row) => row.children[0].children[0].textContent);
}
function snapshot() {
  const rows = elements.notificationList.children;
  return {
    visible: messages(),
    moreHidden: elements.notificationMore.classList.contains('d-none'),
    moreLabel: elements.notificationMore.textContent,
    count: elements.notificationCount.textContent,
    badge: elements.notificationBadge.textContent,
    badgeHidden: elements.notificationBadge.classList.contains('d-none'),
    label: elements.notificationBell.attributes['aria-label'],
    status: elements.notificationStatus.textContent,
    markReadHidden: elements.notificationMarkRead.classList.contains('d-none'),
    markReadDisabled: elements.notificationMarkRead.disabled === true,
    unreadRows: rows.filter((row) =>
      row.classList.contains('app-notification-item--unread')
    ).length,
    sources: sources.length,
    inboxCalls,
    markReadCalls,
    csrfHeader: markReadHeaders ? markReadHeaders['X-CSRF-Token'] : null,
    firstClosed: sources.length ? sources[0].closed : null,
    streamUrls: sources.map((source) => source.url),
    reconnectDelays: reconnectDelays.slice()
  };
}

vm.runInThisContext(source, { filename: 'notifications.js' });

const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
(async () => {
  await wait(20);
  const initial = snapshot();
  let expanded, collapsed;
  if (config.toggleMore) {
    elements.notificationMore.listeners.click();
    expanded = snapshot();
    elements.notificationMore.listeners.click();
    collapsed = snapshot();
  }

  sources[0].emit('notification', {
    data: JSON.stringify(notification(3, 'Live newer')),
    lastEventId: '3'
  });
  await wait(5);
  const afterLive = snapshot();

  sources[0].emit('notification', {
    data: JSON.stringify(notification(3, 'Live newer duplicate')),
    lastEventId: '3'
  });
  sources[0].emit('notification', {
    data: JSON.stringify(notification(firstInitialId, 'Inbox duplicate')),
    lastEventId: String(firstInitialId)
  });
  await wait(5);
  const afterDuplicates = snapshot();

  elements.notificationMenu.listeners['show.bs.dropdown']();
  await wait(5);
  const afterDropdown = snapshot();

  let afterTick = null;
  let afterClick = null;
  if (config.singleRead) {
    const current = elements.notificationList.children[0];
    await current.children.find(child => child.attributes['aria-label'] === 'Mark as read').listeners.click();
    afterTick = snapshot();
    await elements.notificationList.children[1].children[0].listeners.click({ preventDefault() {} });
    afterClick = snapshot();
  }

  elements.notificationMarkRead.listeners['click']();
  await wait(5);
  const afterMarkRead = snapshot();

  sources[0].onerror();
  await wait(30);
  const afterError = snapshot();

  console.log(JSON.stringify({
    initial, expanded, collapsed, afterLive, afterDuplicates, afterDropdown, afterTick, afterClick, afterMarkRead, afterError, navigation
  }));
})().catch((error) => {
  console.error(error);
  process.exit(1);
});
"""


def _run_scenario(config: dict[str, object] | None = None) -> dict:
    command = ["node", "-e", _HARNESS, str(JS_PATH)]
    if config is not None:
        command.append(json.dumps(config))
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_tick_and_notification_click_update_the_unread_badge() -> None:
    report = _run_scenario({"singleRead": True})

    assert report["afterDropdown"]["badge"] == "3"
    assert report["afterTick"]["badge"] == "2"
    assert report["afterClick"]["badge"] == "1"
    assert report["navigation"] == "/notifications/2"
    assert report["afterMarkRead"]["badgeHidden"] is True


def test_script_delivers_reconnects_and_deduplicates_by_id() -> None:
    report = _run_scenario()

    assert report["initial"]["visible"] == ["Inbox older", "Inbox oldest"]
    assert report["initial"]["count"] == "2 unread"
    assert report["initial"]["badge"] == "2"
    assert report["initial"]["badgeHidden"] is False
    assert report["initial"]["label"] == "Notifications, 2 unread"
    assert report["initial"]["unreadRows"] == 2
    assert report["initial"]["sources"] == 1
    assert report["initial"]["streamUrls"] == ["/api/notifications/stream"]

    assert report["afterLive"]["visible"][0] == "Live newer"
    assert len(report["afterLive"]["visible"]) == 3
    assert report["afterLive"]["count"] == "3 unread"
    assert report["afterLive"]["badge"] == "3"
    assert report["afterLive"]["badgeHidden"] is False
    assert report["afterLive"]["label"] == "Notifications, 3 unread"
    assert report["afterLive"]["unreadRows"] == 3

    assert report["afterDuplicates"]["visible"] == report["afterLive"]["visible"]
    assert report["afterDuplicates"]["count"] == "3 unread"
    assert report["afterDuplicates"]["badge"] == "3"
    assert report["afterDuplicates"]["label"] == "Notifications, 3 unread"

    assert report["afterDropdown"]["badge"] == "3"
    assert report["afterDropdown"]["badgeHidden"] is False
    assert report["afterDropdown"]["label"] == "Notifications, 3 unread"
    assert report["afterDropdown"]["count"] == "3 unread"
    assert report["afterDropdown"]["unreadRows"] == 3
    assert report["afterDropdown"]["markReadHidden"] is False
    assert report["afterDropdown"]["markReadDisabled"] is False
    assert report["afterDropdown"]["inboxCalls"] == 1
    assert report["afterDropdown"]["markReadCalls"] == 0
    assert report["afterDropdown"]["visible"] == report["afterLive"]["visible"]

    assert report["afterMarkRead"]["badge"] == "0"
    assert report["afterMarkRead"]["badgeHidden"] is True
    assert report["afterMarkRead"]["label"] == "Notifications"
    assert report["afterMarkRead"]["count"] == "All caught up"
    assert report["afterMarkRead"]["unreadRows"] == 0
    assert report["afterMarkRead"]["markReadHidden"] is False
    assert report["afterMarkRead"]["markReadDisabled"] is True
    assert report["afterMarkRead"]["inboxCalls"] == 1
    assert report["afterMarkRead"]["markReadCalls"] == 1
    assert report["afterMarkRead"]["csrfHeader"] == "test-csrf-token"
    assert report["afterMarkRead"]["visible"] == report["afterLive"]["visible"]

    assert report["afterError"]["inboxCalls"] == 2
    assert report["afterError"]["firstClosed"] is True
    assert report["afterError"]["sources"] == 2
    assert report["afterError"]["streamUrls"] == [
        "/api/notifications/stream",
        "/api/notifications/stream",
    ]
    assert 1000 in report["afterError"]["reconnectDelays"]
    assert report["afterError"]["visible"] == report["afterLive"]["visible"]
    assert report["afterError"]["badge"] == "0"
    assert report["afterError"]["badgeHidden"] is True
    assert report["afterError"]["label"] == "Notifications"
    assert report["afterError"]["count"] == "All caught up"


def test_zero_notifications_hide_the_badge() -> None:
    initial = _run_scenario({"initial": []})["initial"]

    assert initial["visible"] == []
    assert initial["count"] == ""
    assert initial["badge"] == "0"
    assert initial["badgeHidden"] is True
    assert initial["label"] == "Notifications"
    assert initial["markReadHidden"] is False
    assert initial["markReadDisabled"] is True
    assert initial["status"] == "You have no notifications yet."


@pytest.mark.parametrize(
    ("total", "badge"),
    [
        (1, "1"),
        (99, "99"),
        (120, "99+"),
    ],
)
def test_badge_shows_unread_count_until_99_then_caps(total: int, badge: str) -> None:
    initial = _run_scenario({"initial": list(range(1, total + 1))})["initial"]

    assert len(initial["visible"]) == min(total, 5)
    assert initial["badge"] == badge
    assert initial["badgeHidden"] is False
    assert initial["label"] == f"Notifications, {total} unread"
    assert initial["count"] == f"{total} unread"


def test_notification_preview_expands_and_collapses() -> None:
    report = _run_scenario({"initial": list(range(1, 8)), "toggleMore": True})

    assert report["initial"]["moreLabel"] == "View more"
    assert report["initial"]["moreHidden"] is False
    assert len(report["expanded"]["visible"]) == 7
    assert report["expanded"]["moreLabel"] == "See less"
    assert report["collapsed"]["visible"] == report["initial"]["visible"]
    assert report["collapsed"]["count"] == "7 unread"


def test_read_notifications_do_not_raise_the_indicator() -> None:
    initial = _run_scenario(
        {
            "initial": [
                {
                    "id": 1,
                    "user_id": 7,
                    "event_type": "listing.published",
                    "message": "Already read",
                    "created_at": "2026-11-25T00:00:00+00:00",
                    "is_read": True,
                },
                {
                    "id": 2,
                    "user_id": 7,
                    "event_type": "listing.published",
                    "message": "Still new",
                    "created_at": "2026-11-25T00:00:00+00:00",
                    "is_read": False,
                },
            ]
        }
    )["initial"]

    assert initial["visible"] == ["Still new", "Already read"]
    assert initial["badge"] == "1"
    assert initial["label"] == "Notifications, 1 unread"
    assert initial["unreadRows"] == 1


def test_opening_dropdown_keeps_unread_until_mark_read_button_is_clicked() -> None:
    report = _run_scenario()

    after_live = report["afterLive"]
    after_dropdown = report["afterDropdown"]
    after_mark_read = report["afterMarkRead"]

    assert after_live["badge"] == "3"
    assert after_dropdown["badge"] == "3"
    assert after_dropdown["markReadHidden"] is False
    assert after_dropdown["markReadCalls"] == 0
    assert after_dropdown["visible"] == after_live["visible"]
    assert after_dropdown["inboxCalls"] == after_live["inboxCalls"] == 1

    assert after_mark_read["badge"] == "0"
    assert after_mark_read["badgeHidden"] is True
    assert after_mark_read["label"] == "Notifications"
    assert after_mark_read["count"] == "All caught up"
    assert after_mark_read["markReadHidden"] is False
    assert after_mark_read["markReadDisabled"] is True
    assert after_mark_read["markReadCalls"] == 1
    assert after_mark_read["visible"] == after_live["visible"]
    assert after_mark_read["inboxCalls"] == after_live["inboxCalls"] == 1


def test_failed_mark_read_keeps_the_unread_indicator() -> None:
    report = _run_scenario({"failMarkRead": True})
    after_mark_read = report["afterMarkRead"]

    assert after_mark_read["markReadCalls"] == 1
    assert after_mark_read["markReadHidden"] is False
    assert after_mark_read["markReadDisabled"] is False
    assert after_mark_read["badge"] == "3"
    assert after_mark_read["badgeHidden"] is False
    assert after_mark_read["unreadRows"] == 3
    assert "Could not mark notifications as read" in after_mark_read["status"]


def test_reconciliation_only_counts_notifications_newer_than_mark_read() -> None:
    report = _run_scenario({"reconcile": [4, 3, 2, 1]})
    after_error = report["afterError"]

    assert report["initial"]["badge"] == "2"
    assert report["afterLive"]["badge"] == "3"
    assert report["afterDuplicates"]["badge"] == "3"
    assert after_error["inboxCalls"] == 2
    assert after_error["badge"] == "1"
    assert after_error["badgeHidden"] is False
    assert after_error["label"] == "Notifications, 1 unread"
    assert after_error["count"] == "1 unread"
    assert after_error["visible"] == [
        "Reconciled 4",
        "Reconciled 3",
        "Reconciled 2",
        "Reconciled 1",
    ]


def test_failed_reconciliation_retains_the_marked_read_state() -> None:
    report = _run_scenario({"failReconcile": True})
    after_error = report["afterError"]

    assert after_error["inboxCalls"] == 2
    assert after_error["firstClosed"] is True
    assert after_error["visible"] == report["afterLive"]["visible"]
    assert after_error["badge"] == "0"
    assert after_error["badgeHidden"] is True
    assert after_error["label"] == "Notifications"
    assert after_error["count"] == "All caught up"
    assert "temporarily unavailable" in after_error["status"]
