document.querySelectorAll('[data-review-dialog]').forEach(function (button) {
  const dialog = document.getElementById(button.dataset.reviewDialog);
  button.addEventListener('click', () => dialog.showModal());
  dialog.querySelector('[data-review-cancel]').addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', () => button.focus());
  dialog.addEventListener('cancel', event => {
    if (dialog.dataset.saving) event.preventDefault();
  });

  dialog.querySelectorAll('form[data-admin-action]').forEach(function (form, index) {
    const field = form.querySelector('textarea');
    const action = form.querySelector('button[type="submit"]');
    const feedback = document.createElement('div');
    feedback.id = dialog.id + '-error-' + index;
    feedback.className = field ? 'invalid-feedback d-block' : 'text-danger small';
    feedback.setAttribute('role', 'alert');
    (field || action).after(feedback);
    const description = field?.getAttribute('aria-describedby');
    function clearError() {
      feedback.textContent = '';
      field?.classList.remove('is-invalid');
      field?.removeAttribute('aria-invalid');
      if (field && description) field.setAttribute('aria-describedby', description);
    }
    field?.addEventListener('input', clearError);

    form.addEventListener('submit', async function (event) {
      event.preventDefault();
      if (dialog.dataset.saving) return;
      clearError();
      const body = new FormData(form);
      const buttons = dialog.querySelectorAll('button');
      dialog.dataset.saving = 'true';
      buttons.forEach(control => { control.disabled = true; });
      try {
        const response = await fetch(form.action, {
          method: 'POST', headers: { Accept: 'application/json' }, body
        });
        const result = await response.json();
        if (response.ok && result.redirect) {
          dialog.close();
          const target = new URL(result.redirect);
          if (target.pathname === location.pathname && target.search === location.search) {
            history.replaceState(null, '', target);
            location.reload();
          } else {
            location.assign(target);
          }
          return;
        }
        feedback.textContent = typeof result.detail === 'string' ? result.detail : 'Review could not be saved.';
      } catch {
        feedback.textContent = 'Review could not be saved. Please try again.';
      } finally {
        delete dialog.dataset.saving;
        buttons.forEach(control => { control.disabled = false; });
      }
      if (field) {
        field.classList.add('is-invalid');
        field.setAttribute('aria-invalid', 'true');
        field.setAttribute('aria-describedby', [description, feedback.id].filter(Boolean).join(' '));
      }
      (field || action).focus();
    });
  });
});

const reviewSection = document.querySelector('[data-review-section]');
if (location.hash === '#reviewHeading') {
  const heading = document.getElementById(reviewSection.getAttribute('aria-labelledby'));
  heading.tabIndex = -1;
  heading.focus();
} else {
  document.getElementById(location.hash.slice(1))?.querySelector('[data-review-dialog]')?.click();
}
