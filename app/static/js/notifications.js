(function () {
  'use strict';

  const menu = document.getElementById('notificationMenu');
  if (!menu) {
    return;
  }

  const bell = document.getElementById('notificationBell');
  const status = document.getElementById('notificationStatus');
  const list = document.getElementById('notificationList');
  const badge = document.getElementById('notificationBadge');
  const count = document.getElementById('notificationCount');
  const markReadButton = document.getElementById('notificationMarkRead');
  const moreButton = document.getElementById('notificationMore');
  const url = menu.dataset.notificationsUrl || '/api/notifications';
  const streamUrl = menu.dataset.streamUrl || '/api/notifications/stream';
  const markReadUrl = menu.dataset.markReadUrl || '/api/notifications/mark-read';
  const csrfToken = menu.dataset.csrfToken || '';
  const loginUrl = menu.dataset.loginUrl || '/login';
  const controller = new AbortController();
  const items = new Map();
  const individuallyRead = new Set();

  const INITIAL_RECONNECT_DELAY_MS = 1000;
  const MAX_RECONNECT_DELAY_MS = 15000;

  let stream = null;
  let reconnectTimer = null;
  let reconnectDelay = INITIAL_RECONNECT_DELAY_MS;
  let loaded = false;
  let showAll = false;
  let handlingError = false;
  let pageHidden = false;
  let stopped = false;
  let readThroughId = 0;
  let markReadPromise = null;
  let loadPromise = null;

  function setStatus(text, isError) {
    status.textContent = text;
    status.classList.toggle('text-danger', Boolean(isError));
    status.classList.toggle('text-body-secondary', !isError);
  }

  function clear(element) {
    while (element.firstChild) {
      element.removeChild(element.firstChild);
    }
  }

  function humanise(value) {
    return String(value)
      .replace(/[._]/g, ' ')
      .replace(/\b\w/g, function (letter) {
        return letter.toUpperCase();
      });
  }

  function formatDate(value) {
    if (typeof value !== 'string' || !value) {
      return '';
    }
    const parsed = new Date(value);
    if (Number.isNaN(parsed.getTime())) {
      return value;
    }
    return parsed.toLocaleString();
  }

  function notificationId(item, lastEventId) {
    if (!item || typeof item !== 'object') {
      return null;
    }
    if (item.id !== undefined && item.id !== null && String(item.id).trim()) {
      return String(item.id).trim();
    }
    if (lastEventId !== undefined && lastEventId !== null && String(lastEventId).trim()) {
      return String(lastEventId).trim();
    }
    return null;
  }

  function normalise(item, lastEventId) {
    const id = notificationId(item, lastEventId);
    if (!id) {
      return null;
    }
    return {
      id: id,
      user_id: item.user_id,
      event_type: typeof item.event_type === 'string' ? item.event_type : '',
      message:
        typeof item.message === 'string' && item.message.trim()
          ? item.message
          : 'New notification',
      created_at: typeof item.created_at === 'string' ? item.created_at : '',
      is_read: item.is_read === true || item.is_read === 'true'
    };
  }

  function coerceReadState(item) {
    if (individuallyRead.has(item.id)) item.is_read = true;
    const numericId = Number(item.id);
    if (
      readThroughId > 0 &&
      Number.isFinite(numericId) &&
      numericId <= readThroughId
    ) {
      item.is_read = true;
    }
    return item;
  }

  function unreadCount() {
    let total = 0;
    items.forEach(function (item) {
      if (!item.is_read) {
        total += 1;
      }
    });
    return total;
  }

  function itemKey(item) {
    return 'id:' + item.id;
  }

  function createItem(item) {
    const row = document.createElement('li');
    row.className = 'app-notification-item';

    const message = document.createElement('a');
    message.className = 'app-notification-message small';
    const title = document.createElement('span');
    title.textContent = item.message;
    message.appendChild(title);
    message.href = '/notifications/' + encodeURIComponent(item.id);
    message.addEventListener('click', async function (event) {
      if (item.is_read || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      if (await markItemRead(item)) window.location.assign(message.href);
    });
    row.appendChild(message);

    const meta = document.createElement('span');
    meta.className = 'app-notification-meta text-body-secondary small';
    const parts = [];
    if (item.event_type) {
      parts.push(humanise(item.event_type));
    }
    const date = formatDate(item.created_at);
    if (date) {
      parts.push(date);
    }
    meta.textContent = parts.join(' · ');
    if (meta.textContent) {
      message.appendChild(meta);
    }
    if (!item.is_read) {
      row.classList.add('app-notification-item--unread');
      const tick = document.createElement('button');
      tick.type = 'button';
      tick.className = 'btn btn-sm btn-outline-primary app-notification-tick';
      tick.textContent = '✓';
      tick.setAttribute('aria-label', 'Mark as read');
      tick.addEventListener('click', async function () {
        tick.disabled = true;
        if (await markItemRead(item)) {
          list.querySelector('a[href="/notifications/' + encodeURIComponent(item.id) + '"]')?.focus();
        } else {
          tick.disabled = false;
        }
      });
      row.appendChild(tick);
    }
    return row;
  }

  function compareItems(a, b) {
    const firstId = Number(a.id);
    const secondId = Number(b.id);
    if (Number.isFinite(firstId) && Number.isFinite(secondId) && firstId !== secondId) {
      return secondId - firstId;
    }
    const firstDate = Date.parse(a.created_at || '');
    const secondDate = Date.parse(b.created_at || '');
    if (!Number.isNaN(firstDate) && !Number.isNaN(secondDate) && firstDate !== secondDate) {
      return secondDate - firstDate;
    }
    return 0;
  }

  function updateIndicators(notifications) {
    const unique = new Map();
    Array.from(notifications).forEach(function (item) {
      unique.set(itemKey(item), item);
    });
    const total = unique.size;
    let unread = 0;
    unique.forEach(function (item) {
      if (!item.is_read) {
        unread += 1;
      }
    });
    badge.textContent = unread > 99 ? '99+' : String(unread);
    badge.classList.toggle('d-none', unread === 0);
    if (markReadButton) {
      markReadButton.disabled = unread === 0;
    }
    bell.classList.toggle('app-notification-bell--unread', unread > 0);
    bell.setAttribute(
      'aria-label',
      unread ? 'Notifications, ' + unread + ' unread' : 'Notifications'
    );
    if (unread > 0) {
      count.textContent = unread + ' unread';
    } else {
      count.textContent = total ? 'All caught up' : '';
    }
  }

  function render(notifications) {
    const seen = new Set();
    const sorted = Array.from(notifications).sort(compareItems).filter(function (item) {
      const key = itemKey(item);
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    });
    clear(list);

    const hasMore = sorted.length > 5;
    if (!hasMore) showAll = false;
    (showAll ? sorted : sorted.slice(0, 5)).forEach(function (item) {
      list.appendChild(createItem(item));
    });
    if (moreButton) {
      moreButton.classList.toggle('d-none', !hasMore);
      moreButton.textContent = showAll ? 'See less' : 'View more';
      moreButton.setAttribute('aria-expanded', String(showAll));
    }

    updateIndicators(sorted);
    if (sorted.length === 0) {
      setStatus('You have no notifications yet.', false);
    } else {
      setStatus('', false);
    }
  }

  function renderItems() {
    render(items.values());
  }

  function applyInbox(payload) {
    if (!payload || !Array.isArray(payload.notifications)) {
      throw new Error('Unexpected response');
    }
    items.clear();
    payload.notifications.forEach(function (candidate) {
      const item = normalise(candidate);
      if (item) {
        items.set(item.id, coerceReadState(item));
      }
    });
    loaded = true;
    reconnectDelay = INITIAL_RECONNECT_DELAY_MS;
    renderItems();
  }

  function inboxRequest() {
    return fetch(url, {
      method: 'GET',
      credentials: 'same-origin',
      headers: { Accept: 'application/json' },
      signal: controller.signal
    });
  }

  function closeStream() {
    if (stream) {
      stream.close();
      stream = null;
    }
    if (reconnectTimer) {
      window.clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
  }

  function redirectToLogin() {
    stopped = true;
    closeStream();
    if (!window.location) {
      return;
    }
    if (window.location.pathname && window.location.pathname === '/login') {
      return;
    }
    if (typeof window.location.assign === 'function') {
      window.location.assign(loginUrl);
      return;
    }
    window.location.href = loginUrl;
  }

  function scheduleReconnect() {
    if (pageHidden || stopped || reconnectTimer) {
      return;
    }
    reconnectTimer = window.setTimeout(function () {
      reconnectTimer = null;
      openStream();
    }, reconnectDelay);
    reconnectDelay = Math.min(reconnectDelay * 2, MAX_RECONNECT_DELAY_MS);
  }

  function openStream() {
    if (pageHidden || stopped || stream) {
      return;
    }
    stream = new EventSource(streamUrl);
    stream.addEventListener('notification', function (event) {
      reconnectDelay = INITIAL_RECONNECT_DELAY_MS;
      let payload;
      try {
        payload = JSON.parse(event.data);
      } catch (error) {
        return;
      }
      const item = normalise(payload, event.lastEventId);
      if (!item || items.has(item.id)) {
        return;
      }
      items.set(item.id, coerceReadState(item));
      renderItems();
    });
    stream.onerror = function () {
      handleStreamError();
    };
  }

  async function handleStreamError() {
    if (handlingError) {
      return;
    }
    handlingError = true;
    closeStream();
    try {
      const response = await inboxRequest();
      if (response.status === 401 || response.status === 403) {
        redirectToLogin();
        return;
      }
      if (!response.ok) {
        throw new Error('Request failed');
      }
      applyInbox(await response.json());
    } catch (error) {
      if (error && error.name === 'AbortError') {
        return;
      }
      setStatus('Notifications are temporarily unavailable. Reconnecting…', true);
    } finally {
      handlingError = false;
    }
    scheduleReconnect();
  }

  async function markItemRead(item) {
    try {
      const response = await fetch(url + '/' + encodeURIComponent(item.id) + '/read', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { Accept: 'application/json', 'X-CSRF-Token': csrfToken },
        signal: controller.signal
      });
      if (response.status === 401) {
        redirectToLogin();
        return false;
      }
      if (!response.ok) throw new Error('Request failed');
      individuallyRead.add(item.id);
      const current = items.get(item.id);
      if (current) current.is_read = true;
      renderItems();
      return true;
    } catch (error) {
      if (error.name !== 'AbortError') setStatus('Could not mark this notification as read. Please try again.', true);
      return false;
    }
  }

  async function markAllRead() {
    if (stopped || unreadCount() === 0) {
      return false;
    }
    if (markReadPromise) {
      return markReadPromise;
    }
    if (markReadButton) {
      markReadButton.disabled = true;
    }
    markReadPromise = (async function () {
      try {
        const response = await fetch(markReadUrl, {
          method: 'POST',
          credentials: 'same-origin',
          headers: {
            Accept: 'application/json',
            'Content-Type': 'application/json',
            'X-CSRF-Token': csrfToken
          },
          body: '{}',
          signal: controller.signal
        });
        if (response.status === 401) {
          redirectToLogin();
          return false;
        }
        if (!response.ok) {
          throw new Error('Request failed');
        }
        items.forEach(function (item) {
          const numericId = Number(item.id);
          if (Number.isFinite(numericId) && numericId > readThroughId) {
            readThroughId = numericId;
          }
          item.is_read = true;
        });
        renderItems();
        return true;
      } catch (error) {
        if (error && error.name === 'AbortError') {
          return false;
        }
        setStatus(
          'Could not mark notifications as read. Please try again later.',
          true
        );
        return false;
      } finally {
        if (markReadButton) {
          markReadButton.disabled = unreadCount() === 0;
        }
        markReadPromise = null;
      }
    })();
    return markReadPromise;
  }

  function load() {
    if (loadPromise) {
      return loadPromise;
    }
    setStatus('Loading notifications…', false);
    loadPromise = (async function () {
      try {
        const response = await inboxRequest();
        if (response.status === 401 || response.status === 403) {
          redirectToLogin();
          return;
        }
        if (!response.ok) {
          throw new Error('Request failed');
        }
        applyInbox(await response.json());
      } catch (error) {
        if (error && error.name === 'AbortError') {
          return;
        }
        setStatus(
          'Notifications are temporarily unavailable. Please try again later.',
          true
        );
      } finally {
        loadPromise = null;
      }
    })();
    return loadPromise;
  }

  window.addEventListener('pagehide', function () {
    pageHidden = true;
    controller.abort();
    closeStream();
  });

  menu.addEventListener('show.bs.dropdown', function () {
    if (!loaded) {
      load();
    }
  });

  if (markReadButton) {
    markReadButton.addEventListener('click', function () {
      markAllRead();
    });
  }

  if (moreButton) {
    moreButton.addEventListener('click', function () {
      showAll = !showAll;
      renderItems();
    });
  }

  load().then(function () {
    openStream();
  });
})();
