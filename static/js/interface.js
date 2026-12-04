(() => {
  const shell = document.querySelector('.app-shell');
  const trigger = document.querySelector('.nav-trigger');
  if (shell && trigger) {
    const sidebar = shell.querySelector('.sidebar');
    const close = sidebar.querySelector('.drawer-close');
    const content = shell.querySelector('.content');
    const toggle = (show) => {
      shell.classList.toggle('drawer-open', show);
      trigger.setAttribute('aria-expanded', String(show));
      content.inert = show;
      if (show) close.focus();
      else if (trigger.offsetWidth) trigger.focus();
    };
    trigger.addEventListener('click', () => toggle(true));
    close.addEventListener('click', () => toggle(false));
    shell.querySelector('.drawer-shade').addEventListener('click', () => toggle(false));
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && shell.classList.contains('drawer-open')) toggle(false);
    });
    window.addEventListener('resize', () => {
      if (!trigger.offsetWidth && shell.classList.contains('drawer-open')) toggle(false);
    });
  }

  document.addEventListener('submit', (event) => {
    if (!event.defaultPrevented && matchMedia('(pointer: coarse)').matches)
      document.activeElement?.blur();
  });

  const digits = [...document.querySelectorAll('.otp-digits input')];
  function distribute(index, text) {
    const numbers = text.replace(/[^0-9]/g, '').slice(0, digits.length - index);
    if (!numbers) return;
    [...numbers].forEach((number, i) => { digits[index + i].value = number; });
    digits[Math.min(index + numbers.length, digits.length - 1)].focus();
  }
  digits.forEach((input, i) => {
    input.addEventListener('focus', () => input.select());
    input.addEventListener('paste', (e) => {
      e.preventDefault();
      distribute(i, e.clipboardData.getData('text'));
    });
    input.addEventListener('input', () => {
      const text = input.value;
      input.value = '';
      distribute(i, text);
    });
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Backspace' && !input.value && i) {
        e.preventDefault(); digits[i-1].value = ''; digits[i-1].focus();
      }
      if (e.key === 'ArrowLeft' && i) digits[i-1].focus();
      if (e.key === 'ArrowRight' && i+1 < digits.length) digits[i+1].focus();
    });
  });

  const choice = document.querySelector('[data-remember-url]');
  if (choice) {
    const form = choice.closest('form'), identifier = form.elements.identifier;
    const checkbox = form.elements.remember;
    let timer, revision = 0;
    const check = () => {
      clearTimeout(timer);
      const version = ++revision, value = identifier.value.trim();
      choice.hidden = true;
      checkbox.disabled = true;
      checkbox.checked = false;
      if (!value) return;
      timer = setTimeout(async () => {
        try {
          const response = await fetch(choice.dataset.rememberUrl, {
            method: 'POST', credentials: 'same-origin', cache: 'no-store',
            body: new URLSearchParams({identifier: value, csrf_token: form.elements.csrf_token.value})
          });
          if (!response.ok) return;
          const data = await response.json();
          if (version === revision && data.available) { choice.hidden = false; checkbox.disabled = false; }
        } catch { /* A session-only login remains available. */ }
      }, 300);
    };
    identifier.addEventListener('input', check);
    check();
  }
})();

const equipmentEntry = document.querySelector('#equipment-entry');
if (equipmentEntry) {
  const rows = equipmentEntry.querySelector('#equipment-rows');
  document.querySelector('#add-equipment-row').addEventListener('click', () => {
    if (rows.children.length >= 100) return;
    rows.append(document.querySelector('#equipment-row').content.cloneNode(true));
    rows.lastElementChild.querySelector('select').focus();
  });
  rows.addEventListener('click', event => {
    if (event.target.closest('[data-remove-row]') && rows.children.length > 1)
      event.target.closest('.equipment-row').remove();
  });
}
const statusSelect = document.querySelector('select[name="status"]');
const resolutionPhoto = document.querySelector('input[name="photo"]');
if (statusSelect && resolutionPhoto) {
  const requirePhoto = () => { resolutionPhoto.required = statusSelect.value === 'RESOLVED'; };
  statusSelect.addEventListener('change', requirePhoto);
  requirePhoto();
}

document.querySelectorAll('.nav-group').forEach(group => {
  if (group.querySelector('a.active')) group.open = true;
});
