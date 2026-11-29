function confirmAction(title, message, action, options) {
  const dialog = document.getElementById('confirmation-dialog');
  if (dialog.open) return Promise.resolve(false);

  const settings = options || {};
  const form = dialog.querySelector('form');
  const confirmButton = document.getElementById('confirmation-action');
  const reasonGroup = document.getElementById('confirmation-reason-group');
  const reasonLabel = document.getElementById('confirmation-reason-label');
  const reasonRequired = document.getElementById('confirmation-reason-required');
  const reasonInput = document.getElementById('confirmation-reason');
  const reasonError = document.getElementById('confirmation-reason-error');
  const showReason = Boolean(settings.reason);

  document.getElementById('confirmation-title').textContent = title;
  document.getElementById('confirmation-message').textContent = message;
  confirmButton.textContent = action;
  dialog.returnValue = '';

  reasonGroup.classList.toggle('d-none', !showReason);
  if (reasonRequired) reasonRequired.classList.toggle('d-none', !showReason);
  reasonLabel.textContent = settings.reasonLabel || '';
  reasonInput.value = settings.reasonValue || '';
  reasonError.textContent = '';
  reasonError.classList.add('d-none');
  reasonInput.classList.remove('is-invalid');
  reasonInput.removeAttribute('aria-invalid');
  if (showReason) {
    reasonInput.setAttribute('required', '');
    reasonInput.setAttribute('aria-required', 'true');
  } else {
    reasonInput.removeAttribute('required');
    reasonInput.removeAttribute('aria-required');
  }

  function showReasonError(text) {
    reasonError.textContent = text;
    reasonError.classList.remove('d-none');
    reasonInput.classList.add('is-invalid');
    reasonInput.setAttribute('aria-invalid', 'true');
    reasonInput.focus();
  }

  function clearReasonError() {
    reasonError.textContent = '';
    reasonError.classList.add('d-none');
    reasonInput.classList.remove('is-invalid');
    reasonInput.removeAttribute('aria-invalid');
  }

  function handleSubmit(event) {
    if (event.submitter && event.submitter.value === 'cancel') return;
    event.preventDefault();
    if (confirmButton.disabled) return;

    if (showReason) {
      clearReasonError();
      if (!reasonInput.value.trim()) {
        showReasonError(settings.reasonError || 'Please provide a reason.');
        return;
      }
    }

    confirmButton.disabled = true;
    Promise.resolve()
      .then(function () {
        return settings.onConfirm ? settings.onConfirm(reasonInput.value) : true;
      })
      .then(function (result) {
        if (result && result.ok === false) {
          showReasonError(result.error || 'Unable to complete this action.');
          return;
        }
        dialog.close('confirm');
      })
      .catch(function () {
        showReasonError('Unable to complete this action. Please try again.');
      })
      .finally(function () {
        confirmButton.disabled = false;
      });
  }

  return new Promise(function (resolve) {
    function handleClose() {
      form.removeEventListener('submit', handleSubmit, true);
      resolve(dialog.returnValue === 'confirm');
    }

    form.addEventListener('submit', handleSubmit, true);
    dialog.addEventListener('close', handleClose, { once: true });
    dialog.showModal();
  });
}

const confirmedForms = new WeakSet();
document.addEventListener('submit', async function (event) {
  const form = event.target;
  if (!form.matches('form[data-confirm-message]') || confirmedForms.has(form)) return;

  event.preventDefault();
  event.stopImmediatePropagation();
  const approved = await confirmAction(
    form.dataset.confirmTitle, form.dataset.confirmMessage, form.dataset.confirmAction
  );
  if (!approved) return;

  confirmedForms.add(form);
  try {
    form.requestSubmit(event.submitter);
  } finally {
    confirmedForms.delete(form);
  }
}, true);
