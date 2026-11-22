/* HelpDesk+ client-side behaviour: validation, auto-formatting, inline errors,
   password guide, Show/Hide, Enter-to-next-field, Clear button, focus. */
(() => {
  const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/;
  const USERNAME = /^[A-Za-z0-9._]{3,30}$/;               // lenient: login
  const NEW_USERNAME = /^[A-Za-z][A-Za-z0-9._]{2,29}$/;   // strict: new accounts
  const SMALL_WORDS = new Set(['of', 'in', 'and', 'the', 'for', 'at', 'on', 'to', 'a', 'an', '&']);
  const NAME_WORDS = /^[\p{L}\p{M}]+\.?(?:[ '-][\p{L}\p{M}]+\.?)*$/u;

  /* ---------- Auto-formatting while typing ---------- */
  const fixWord = (w) => {
    if (w === w.toLowerCase() || w === w.toUpperCase()) {
      return w.toLowerCase().replace(/(^|')(\p{L})/gu, (m, a, b) => a + b.toUpperCase());
    }
    return w.charAt(0).toUpperCase() + w.slice(1); // keep McDonald-style names
  };
  const titleName = (s) =>
    s.split(/(\s+)/).map((t) => (/^\s*$/.test(t) ? t : t.split('-').map(fixWord).join('-'))).join('');

  // Course / department / office: Capital Letter Starts Each Word (small words stay lowercase)
  const titlePhrase = (s) => {
    let n = 0;
    return s.split(/(\s+)/).map((tok) => {
      if (!tok || /^\s+$/.test(tok)) return tok;
      const first = n++ === 0;
      if (!first && SMALL_WORDS.has(tok.toLowerCase())) return tok.toLowerCase();
      return tok.replace(/(^|[/(-])([a-z])/g, (m, a, b) => a + b.toUpperCase());
    }).join('');
  };

  const formats = {
    // letters, spaces, hyphen, apostrophe and period only; Each Word Capitalised
    name: (v) => titleName(
      v.normalize('NFC').replace(/\u2019/g, "'")
        .replace(/[^\p{L}\p{M} .'-]/gu, '')
        .replace(/\s{2,}/g, ' ')
        .replace(/^[\s.'-]+/, '')
    ),
    initial: (v) => v.replace(/[^\p{L}]/gu, '').slice(0, 1).toUpperCase(),
    // keeps the capitals you type, but always starts with a capital letter
    username: (v) => {
      const t = v.replace(/[^A-Za-z0-9._]/g, '').replace(/^[^A-Za-z]+/, '');
      return t.charAt(0).toUpperCase() + t.slice(1);
    },
    // security answers: each word starts with a capital (matching ignores case anyway)
    answer: (v) => v.replace(/\s{2,}/g, ' ').replace(/^\s+/, '')
      .replace(/(^|[\s\-/(])(\p{Ll})/gu, (m, a, b) => a + b.toUpperCase()),
    phrase: (v) => titlePhrase(
      v.replace(/[^A-Za-z0-9 &.,'()/-]/g, '').replace(/\s{2,}/g, ' ').replace(/^[^A-Za-z0-9]+/, '')
    ),
    id: (v) => v.toUpperCase().replace(/[^A-Z0-9-]/g, '').slice(0, 20),
    tag: (v) => v.toUpperCase().replace(/[^A-Z0-9._/-]/g, '').slice(0, 40),
    // ticket title / location / names of things: first letter is a capital
    sentence: (v) => {
      const t = v.replace(/^\s+/, '').replace(/\s{2,}/g, ' ');
      return t.charAt(0).toUpperCase() + t.slice(1);
    },
    // long text: first letter is a capital, line breaks are kept
    sentenceml: (v) => {
      const t = v.replace(/^\s+/, '');
      return t.charAt(0).toUpperCase() + t.slice(1);
    },
    phone: (v) => v.replace(/[^\d+\s-]/g, '').slice(0, 20),
  };

  document.querySelectorAll('[data-format]').forEach((el) => {
    const fmt = formats[el.dataset.format];
    if (!fmt) return;
    el.addEventListener('input', () => {
      const before = el.value;
      const after = fmt(before);
      if (after === before) return;
      let pos = null;
      try { pos = el.selectionStart; } catch (e) { /* ignore */ }
      el.value = after;
      if (pos !== null) {
        const p = Math.max(0, pos - (before.length - after.length));
        try { el.setSelectionRange(p, p); } catch (e) { /* ignore */ }
      }
    });
    el.addEventListener('blur', () => { el.value = fmt(el.value).trim(); });
  });

  /* ---------- Password guide ---------- */
  const PW_RULES = {
    length: (v) => v.length >= 8 && v.length <= 64,
    upper: (v) => /[A-Z]/.test(v),
    lower: (v) => /[a-z]/.test(v),
    number: (v) => /[0-9]/.test(v),
    special: (v) => /[^A-Za-z0-9\s]/.test(v),
  };
  const passwordOk = (v) => Object.values(PW_RULES).every((r) => r(v));

  const updateRules = (input, flagUnmet) => {
    const list = document.querySelector(`[data-rules-for="${input.id}"]`);
    if (!list) return;
    list.querySelectorAll('li').forEach((li) => {
      const ok = PW_RULES[li.dataset.rule](input.value);
      li.classList.toggle('met', ok);
      li.classList.toggle('bad', !ok && !!flagUnmet);
    });
  };

  document.querySelectorAll('[data-rules-for]').forEach((list) => {
    const input = document.getElementById(list.dataset.rulesFor);
    if (input) input.addEventListener('input', () => updateRules(input, false));
  });

  /* ---------- Validation ---------- */
  const labelOf = (el) => {
    const l = document.querySelector(`label[for="${el.id}"]`);
    return (l ? l.textContent : 'this field').trim().toLowerCase();
  };

  const nameRule = (what) => (v) => {
    v = v.trim();
    if (!v) return `Please enter your ${what}.`;
    if (v.length < 2) return 'Enter at least 2 letters.';
    if (v.length > 40 || !NAME_WORDS.test(v)) {
      return 'Use letters only. Single spaces, hyphens, apostrophes and periods are allowed between words.';
    }
    return '';
  };

  const rules = {
    required: (v, el) => (v.trim() ? '' : `Please enter your ${labelOf(el)}.`),
    identifier: (v) => {
      v = v.trim();
      if (!v) return 'Please enter your username or email.';
      if (v.includes('@')) return EMAIL.test(v) ? '' : 'Enter a valid email address.';
      return USERNAME.test(v) ? '' : 'Usernames use letters, numbers, dots and underscores (3-30 characters).';
    },
    firstname: nameRule('first name'),
    surname: nameRule('surname'),
    mi: (v, el) => {
      if (el.disabled) return '';
      v = v.trim();
      if (!v) return 'Enter your middle initial, or tick the box below.';
      return /^\p{L}$/u.test(v) ? '' : 'Use a single letter.';
    },
    usertype: (v) => (v ? '' : 'Select what type of user you are.'),
    idnumber: (v, el) => {
      v = v.trim();
      if (!v) return `Please enter your ${labelOf(el)}.`;
      return /^[A-Za-z0-9-]{3,20}$/.test(v) ? '' : '3-20 characters: letters, numbers and hyphens only.';
    },
    dept: (v, el) => {
      v = v.trim().replace(/\s+/g, ' ');
      if (!v) return `Please enter your ${labelOf(el)}.`;
      return /^[A-Za-z0-9][A-Za-z0-9 &.,'()\/-]{1,79}$/.test(v) ? '' : 'Use letters, numbers and basic punctuation (2-80 characters).';
    },
    yearlevel: (v) => (v ? '' : 'Select your year level.'),
    tag: (v) => (/^[A-Za-z0-9][A-Za-z0-9._/-]{1,39}$/.test(v.trim()) ? '' : 'Use 2-40 characters: letters, numbers and - . / only.'),
    outage: (v) => (/^\d+$/.test(v.trim()) && +v >= 2 && +v <= 50 ? '' : 'Enter a number from 2 to 50.'),
    deletetext: (v) => (v.trim().toUpperCase() === 'DELETE' ? '' : 'Type the word DELETE to confirm.'),
    selectreq: (v, el) => (v ? '' : `Please select a ${labelOf(el)}.`),
    text: (v, el) => {
      const t = v.trim();
      const min = Number(el.dataset.min) || 1;
      const max = Number(el.dataset.max) || 0;
      if (!t) return `Please enter the ${labelOf(el)}.`;
      if (t.length < min) return `Please enter at least ${min} characters.`;
      if (max && t.length > max) return `Please keep it under ${max} characters.`;
      return '';
    },
    hours: (v) => (/^\d+$/.test(v.trim()) && +v >= 1 && +v <= 720 ? '' : 'Enter whole hours from 1 to 720.'),
    idopt: (v) => (!v.trim() || /^[A-Za-z0-9-]{3,20}$/.test(v.trim()) ? '' : '3-20 characters: letters, numbers and hyphens only.'),
    deptopt: (v) => (!v.trim() || /^[A-Za-z0-9][A-Za-z0-9 &.,'()\/-]{1,79}$/.test(v.trim().replace(/\s+/g, ' ')) ? '' : 'Use letters, numbers and basic punctuation (2-80 characters).'),
    phone: (v) => {
      const t = v.replace(/[\s()-]/g, '');
      if (!t) return '';
      return /^(\+63|63|0)9\d{9}$/.test(t) ? '' : 'Enter a valid mobile number, e.g. 0917 123 4567.';
    },
    username: (v) => {
      v = v.trim();
      if (!v) return 'Please choose a username.';
      return NEW_USERNAME.test(v) ? '' : '3-30 characters. Start with a letter; use letters, numbers, dots and underscores only.';
    },
    email: (v) => {
      v = v.trim();
      if (!v) return 'Please enter your email address.';
      return EMAIL.test(v) ? '' : 'Enter a valid email, e.g. name@example.com.';
    },
    newpassword: (v) => {
      if (!v) return 'Please enter a password.';
      return passwordOk(v) ? '' : 'Password does not meet all the requirements.';
    },
    confirm: (v, el) => {
      const other = document.getElementById(el.dataset.match);
      if (!v) return 'Please confirm your password.';
      return other && v === other.value ? '' : 'Passwords do not match.';
    },
    answer: (v) => (v.trim().length >= 2 ? '' : 'Please provide an answer.'),
    select: (v) => (v ? '' : 'Select a security question.'),
  };

  const setError = (el, msg) => {
    const wrap = el.closest('.field');
    const out = document.getElementById(`${el.id}-error`);
    wrap.classList.toggle('has-error', !!msg);
    el.setAttribute('aria-invalid', msg ? 'true' : 'false');
    if (out) out.textContent = msg;
  };

  const validate = (el) => {
    const rule = rules[el.dataset.validate];
    if (!rule) return true;
    const msg = el.disabled ? '' : rule(el.value, el);
    setError(el, msg);
    if (el.dataset.validate === 'newpassword') updateRules(el, !!msg);
    return !msg;
  };

  /* ---------- Focus helpers ---------- */
  const focusables = (form) =>
    [...form.querySelectorAll('input:not([type=hidden]):not([disabled]), select:not([disabled]), textarea:not([disabled])')];

  /* ---------- Details that depend on the user type ---------- */
  function syncTypeSections(form) {
    const sel = form.querySelector('#user_type');
    if (!sel) return;
    const type = sel.value;
    form.querySelectorAll('[data-type-section]').forEach((sec) => {
      const on = sec.dataset.typeSection.split(' ').includes(type);
      sec.hidden = !on;
      sec.querySelectorAll('input, select').forEach((el) => {
        el.disabled = !on;
        if (!on) setError(el, '');
      });
    });
    const dept = form.querySelector('#department');
    if (dept) {
      const staff = type === 'STAFF';
      const label = form.querySelector('label[for="department"]');
      if (label) label.textContent = staff ? 'Office / Unit' : 'College / Department';
      dept.placeholder = staff ? "e.g. Registrar's Office" : 'e.g. College of Education';
    }
  }

  /* ---------- Per-form wiring ---------- */
  document.querySelectorAll('form[data-form]').forEach((form) => {
    const fields = [...form.querySelectorAll('[data-validate]')];
    const submit = form.querySelector('button[type=submit]');

    fields.forEach((el) => {
      el.addEventListener('blur', () => { if (el.value !== '' || el.closest('.has-error')) validate(el); });
      el.addEventListener('input', () => {
        if (el.closest('.has-error')) validate(el);
        if (el.dataset.validate === 'newpassword') {
          const match = form.querySelector('[data-validate=confirm]');
          if (match && match.value) validate(match);
        }
      });
    });

    /* Student / Faculty / Staff specific fields */
    const typeSelect = form.querySelector('#user_type');
    if (typeSelect) typeSelect.addEventListener('change', () => syncTypeSections(form));
    syncTypeSections(form);

    /* "No middle name" checkbox */
    const syncNoMiddle = (box) => {
      const mi = document.getElementById(box.dataset.noMiddle);
      if (!mi) return;
      mi.disabled = box.checked;
      if (box.checked) { mi.value = ''; setError(mi, ''); }
    };
    form.querySelectorAll('input[data-no-middle]').forEach((box) => {
      syncNoMiddle(box);
      box.addEventListener('change', () => syncNoMiddle(box));
    });

    /* Enter moves to the next field; on the last field it submits */
    form.addEventListener('keydown', (e) => {
      if (e.key !== 'Enter' || e.isComposing) return;
      const t = e.target;
      if (!(t instanceof HTMLInputElement || t instanceof HTMLSelectElement)) return;
      e.preventDefault();
      const list = focusables(form);
      const next = list[list.indexOf(t) + 1];
      if (next) next.focus();
      else form.requestSubmit();
    });

    form.addEventListener('submit', (e) => {
      let first = null;
      const consent = form.querySelector('input[data-consent]');
      if (consent) {
        const box = document.getElementById('consent-error');
        if (!consent.checked) {
          if (box) box.textContent = 'Please read and accept the Privacy Notice to create an account.';
          first = consent;
        } else if (box) { box.textContent = ''; }
      }
      fields.forEach((el) => { if (!validate(el) && !first) first = el; });
      if (first) { e.preventDefault(); first.focus(); return; }
      if (submit && !(form.hasAttribute('data-confirm') && form.dataset.confirmed !== '1')) { submit.disabled = true; submit.dataset.label = submit.textContent; submit.textContent = 'Please wait...'; }
    });

    /* Clear button */
    form.querySelectorAll('[data-clear]').forEach((btn) => {
      btn.addEventListener('click', () => {
        form.querySelectorAll('input:not([type=hidden]), select, textarea').forEach((el) => {
          if (el.type === 'checkbox') el.checked = false; else el.value = '';
        });
        form.querySelectorAll('input[data-no-middle]').forEach(syncNoMiddle);
        syncTypeSections(form);
        fields.forEach((el) => { setError(el, ''); });
        form.querySelectorAll('[data-rules-for] li').forEach((li) => li.classList.remove('met', 'bad'));
        form.querySelectorAll('.alert').forEach((a) => a.remove());
        form.querySelectorAll('.toggle-pw').forEach(resetToggle);
        syncQuestions(form);
        const first = focusables(form)[0];
        if (first) first.focus();
      });
    });

    /* Initial focus: first field with a server error, else the first field */
    if (!form.hasAttribute('data-no-autofocus')) {
      const target = form.querySelector('.has-error input, .has-error select, .has-error textarea') || focusables(form)[0];
      if (target) target.focus();
    }

    // Show the guide state for any pre-filled password
    form.querySelectorAll('[data-rules-for]').forEach((list) => {
      const input = document.getElementById(list.dataset.rulesFor);
      if (input && input.value) updateRules(input, false);
    });

    syncQuestions(form);
  });

  window.addEventListener('pageshow', () => {
    document.querySelectorAll('button[type=submit][data-label]').forEach((b) => {
      b.disabled = false; b.textContent = b.dataset.label;
    });
  });

  /* ---------- Show / Hide password ---------- */
  function resetToggle(btn) {
    const input = document.getElementById(btn.dataset.target);
    if (input) input.type = 'password';
    btn.textContent = 'Show';
    btn.setAttribute('aria-label', 'Show password');
  }
  document.querySelectorAll('.toggle-pw').forEach((btn) => {
    btn.addEventListener('click', () => {
      const input = document.getElementById(btn.dataset.target);
      const show = input.type === 'password';
      input.type = show ? 'text' : 'password';
      btn.textContent = show ? 'Hide' : 'Show';
      btn.setAttribute('aria-label', show ? 'Hide password' : 'Show password');
      input.focus();
    });
  });

  /* ---------- Security questions: one choice per question ---------- */
  function syncQuestions(scope) {
    const selects = [...scope.querySelectorAll('select[data-sq]')];
    if (!selects.length) return;
    const chosen = selects.map((s) => s.value).filter(Boolean);
    selects.forEach((s) => {
      [...s.options].forEach((o) => {
        o.disabled = !!o.value && o.value !== s.value && chosen.includes(o.value);
      });
    });
  }
  document.querySelectorAll('select[data-sq]').forEach((s) => {
    s.addEventListener('change', () => syncQuestions(s.closest('form')));
  });

  /* ---------- Styled confirmation dialog (logout, delete, ...) ---------- */
  const dialog = document.getElementById('confirm-dialog');
  const ask = (opts) => new Promise((resolve) => {
    if (!dialog || typeof dialog.showModal !== 'function') { resolve(window.confirm(opts.message)); return; }
    const ok = dialog.querySelector('#confirm-ok');
    const cancel = dialog.querySelector('#confirm-cancel');
    dialog.querySelector('#confirm-title').textContent = opts.title || 'Please confirm';
    dialog.querySelector('#confirm-message').textContent = opts.message;
    ok.textContent = opts.label || 'Confirm';
    ok.className = 'btn ' + (opts.danger ? 'btn-danger-solid' : 'btn-primary');
    const finish = (value) => {
      ok.removeEventListener('click', onOk);
      cancel.removeEventListener('click', onCancel);
      dialog.removeEventListener('cancel', onCancel);
      if (dialog.open) dialog.close();
      resolve(value);
    };
    const onOk = () => finish(true);
    const onCancel = (e) => { if (e && e.preventDefault) e.preventDefault(); finish(false); };
    ok.addEventListener('click', onOk);
    cancel.addEventListener('click', onCancel);
    dialog.addEventListener('cancel', onCancel);
    dialog.showModal();
    cancel.focus();
  });
  document.querySelectorAll('form[data-confirm]').forEach((form) => {
    form.addEventListener('submit', (e) => {
      if (e.defaultPrevented || form.dataset.confirmed === '1') return;
      e.preventDefault();
      ask({
        message: form.dataset.confirm, label: form.dataset.confirmLabel,
        title: form.dataset.confirmTitle, danger: form.hasAttribute('data-confirm-danger'),
      }).then((yes) => { if (yes) { form.dataset.confirmed = '1'; form.requestSubmit(); } });
    });
  });

  /* ---------- Print buttons ---------- */
  document.querySelectorAll('[data-print]').forEach((btn) => {
    btn.addEventListener('click', () => window.print());
  });

  /* ---------- Suggested replies: tap a chip to fill the message box ---------- */
  document.querySelectorAll('.chip[data-quick]').forEach((chip) => {
    chip.addEventListener('click', () => {
      const box = document.getElementById(chip.dataset.target);
      if (!box) return;
      const text = chip.dataset.quick;
      const current = box.value.replace(/\s+$/, '');
      box.value = current ? `${current} ${text}` : text;
      box.dispatchEvent(new Event('input', { bubbles: true }));
      box.focus();
    });
  });
})();
