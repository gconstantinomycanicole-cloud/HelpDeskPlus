/* Ticket form helpers: suggests Help Center articles while typing and warns when
   others already reported the same problem in the same place. */
(() => {
  const root = document.querySelector('[data-ticket-form]');
  if (!root) return;
  const title = document.getElementById('title');
  const category = document.getElementById('category_id');
  const place = document.getElementById('location');
  const box = document.getElementById('kb-suggest');
  const list = document.getElementById('kb-suggest-list');
  const note = document.getElementById('similar-note');
  let timer = null;

  const debounce = (fn) => () => { clearTimeout(timer); timer = setTimeout(fn, 450); };

  const getJson = (url) => fetch(url, { credentials: 'same-origin', headers: { Accept: 'application/json' } })
    .then((r) => (r.ok ? r.json() : null)).catch(() => null);

  const suggest = () => {
    const q = (title.value || '').trim();
    if (q.length < 8) { box.hidden = true; return; }
    const url = `${root.dataset.suggestUrl}?q=${encodeURIComponent(q)}&category=${encodeURIComponent(category.value || '')}`;
    getJson(url).then((data) => {
      list.textContent = '';
      if (!data || !data.items.length) { box.hidden = true; return; }
      data.items.forEach((item) => {
        const li = document.createElement('li');
        const a = document.createElement('a');
        a.href = item.url; a.target = '_blank'; a.rel = 'noopener'; a.textContent = item.title;
        li.appendChild(a); list.appendChild(li);
      });
      box.hidden = false;
    });
  };

  const similar = () => {
    const where = (place.value || '').trim();
    if (!category.value || where.length < 2) { note.hidden = true; return; }
    const url = `${root.dataset.similarUrl}?category=${encodeURIComponent(category.value)}&location=${encodeURIComponent(where)}`;
    getJson(url).then((data) => {
      if (!data || !data.count) { note.hidden = true; return; }
      note.textContent = `${data.count} other ${data.count === 1 ? 'person has' : 'people have'} already reported this kind of problem here in the last 24 hours. The ICT team is probably already aware. You can still submit your ticket.`;
      note.hidden = false;
    });
  };

  title.addEventListener('input', debounce(suggest));
  category.addEventListener('change', () => { suggest(); similar(); });
  place.addEventListener('input', debounce(similar));
  if (title.value) suggest();
  similar();
})();
