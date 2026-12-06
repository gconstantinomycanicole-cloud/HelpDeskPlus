(() => {
  const table = document.querySelector('.account-table[data-recovery-url]');
  const waiting = table ? Array.from(table.querySelectorAll('[data-owner-recovery]'), row => row.dataset.ownerRecovery) : [];
  if (waiting.length) {
    let busy = false;
    const refreshRestorations = async () => {
      if (busy || document.hidden || document.querySelector('dialog[open], .filter-menu[open]') ||
          document.activeElement?.matches('input, textarea, select')) return;
      busy = true;
      try {
        for (let i = 0; i < waiting.length; i += 50) {
          const ids = waiting.slice(i, i + 50);
          const url = new URL(table.dataset.recoveryUrl, location.origin);
          ids.forEach(id => url.searchParams.append('id', id));
          const response = await fetch(url, {cache: 'no-store'});
          if (!response.ok || response.redirected) return;
          const state = await response.json();
          if (ids.some(id => !state.waiting.includes(id))) {
            location.reload();
            return;
          }
        }
      } catch {
        // A later check can retry after a connection failure.
      } finally {
        busy = false;
      }
    };
    setInterval(refreshRestorations, 15000);
    document.addEventListener('visibilitychange', refreshRestorations);
  }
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

document.querySelectorAll('[data-lab]').forEach(input => {
  input.addEventListener('input', () => { input.value = input.value.replace(/\D/g, '').slice(0,1); });
});
const statusSelect = document.querySelector('form[enctype="multipart/form-data"] select[name="status"]');
const resolutionPhoto = document.querySelector('input[name="photo"]');
if (statusSelect && resolutionPhoto) {
  const notes = statusSelect.form.elements.notes;
  const syncResolutionFields = () => {
    const resolving = statusSelect.value === 'RESOLVED';
    resolutionPhoto.required = resolving;
    const message = 'To resolve this ticket, enter at least 10 characters of notes and attach a photo.';
    resolutionPhoto.setCustomValidity(resolving && !resolutionPhoto.files.length ? message : '');
    const missingResponse = statusSelect.value && !notes.value.trim();
    notes.setCustomValidity(resolving && notes.value.trim().length < 10 ? message :
      missingResponse ? 'Enter a response before changing the ticket status.' : '');
    notes.required = Boolean(statusSelect.value);
    notes.minLength = resolving ? 10 : 0;
  };
  statusSelect.addEventListener('change', syncResolutionFields);
  resolutionPhoto.addEventListener('change', syncResolutionFields);
  notes.addEventListener('input', syncResolutionFields);
  syncResolutionFields();
}

document.querySelectorAll('.nav-group').forEach(group => {
  if (group.querySelector('a.active')) group.open = true;
});

document.querySelectorAll('[data-campus-location]').forEach(group => {
  const field = name => group.querySelector('[name="' + name + '"]');
  const preview = group.closest('form')?.querySelector('#location');
  const original = preview?.value || '';
  const sync = () => {
    const building = field('building').value;
    const dest = field('destination').value;
    const selected = dest === 'Faculty' ? field('faculty').value : field('office').value;
    const visible = {building_other: building === 'Others', destination: !!building,
      faculty: building && dest === 'Faculty', office: building && dest === 'Office',
      custom_unit: building && ['Faculty','Office'].includes(dest) && selected === 'Others', unit: building && dest};
    for (const label of group.querySelectorAll('[data-show]')) label.hidden = !visible[label.dataset.show];
    const unit = field('unit');
    unit.required = Boolean(building && dest);
    unit.value = unit.value.replace(/\D/g,'').slice(0,unit.maxLength);
    group.querySelector('[data-unit-label]').textContent = dest === 'Com Lab' ? 'Computer lab number' : 'Unit number';
    if (preview) {
      const place = building === 'Others' ? field('building_other').value : building;
      const name = selected === 'Others' ? field('custom_unit').value : selected;
      preview.value = !building ? original : dest === 'Com Lab' ? place + ', Com Lab ' + unit.value : place + ', ' + dest + ': ' + name + ', Unit ' + unit.value;
      preview.dispatchEvent(new Event('input', {bubbles:true}));
    }
  };
  group.addEventListener('input',sync);
  sync();
});

document.querySelectorAll('[data-note], textarea[name="notes"][maxlength="15"]').forEach(input => {
  input.addEventListener('input', () => {
    input.value = input.value.replace(/^[^\p{L}]+/u, '').replace(/^\p{L}/u, ch => ch.toUpperCase()).slice(0, 15);
  });
});
