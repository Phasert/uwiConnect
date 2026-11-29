(function () {
  'use strict';

  var DISMISS_DELAY = 7000;
  var successAlerts = document.querySelectorAll('[data-flash-success]');
  var hasBootstrapAlert = !!(window.bootstrap && window.bootstrap.Alert);

  function closeAlert(alert) {
    if (!alert || !alert.isConnected) {
      return;
    }
    if (hasBootstrapAlert) {
      window.bootstrap.Alert.getOrCreateInstance(alert).close();
      return;
    }
    alert.classList.remove('show');
    alert.remove();
  }

  Array.prototype.forEach.call(successAlerts, function (alert) {
    var configured = parseInt(alert.getAttribute('data-flash-delay'), 10);
    var remaining = isNaN(configured) ? DISMISS_DELAY : configured;
    var startedAt = 0;
    var timer = null;
    var hovered = alert.matches(':hover');
    var focused = alert.contains(document.activeElement);
    var dismissed = false;

    if (remaining <= 0) {
      remaining = DISMISS_DELAY;
    }

    function clearTimer() {
      if (timer !== null) {
        window.clearTimeout(timer);
        timer = null;
      }
    }

    function pause() {
      if (timer !== null) {
        remaining -= Date.now() - startedAt;
        clearTimer();
      }
    }

    function resume() {
      if (dismissed || hovered || focused || remaining <= 0) {
        return;
      }
      startedAt = Date.now();
      timer = window.setTimeout(function () {
        timer = null;
        dismissed = true;
        closeAlert(alert);
      }, Math.max(remaining, 1));
    }

    alert.addEventListener('mouseenter', function () {
      hovered = true;
      pause();
    });
    alert.addEventListener('mouseleave', function () {
      hovered = false;
      resume();
    });
    alert.addEventListener('focusin', function () {
      focused = true;
      pause();
    });
    alert.addEventListener('focusout', function (event) {
      focused = !!(event.relatedTarget && alert.contains(event.relatedTarget));
      resume();
    });

    if (hasBootstrapAlert) {
      alert.addEventListener('close.bs.alert', function () {
        dismissed = true;
        clearTimer();
      });
    } else {
      var closeButton = alert.querySelector('[data-bs-dismiss="alert"]');
      if (closeButton) {
        closeButton.addEventListener('click', function () {
          dismissed = true;
          clearTimer();
          closeAlert(alert);
        });
      }
    }

    resume();
  });
})();
