/* Dark / light mode. The initial theme is set by a tiny inline script in
   <head> (so there is no flash); this file wires up the toggle buttons. */
(() => {
  const KEY = 'hd-theme';
  const root = document.documentElement;

  const apply = (theme) => {
    root.setAttribute('data-theme', theme);
    document.querySelectorAll('[data-theme-toggle]').forEach((btn) => {
      const label = theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode';
      btn.setAttribute('aria-label', label);
      btn.setAttribute('aria-pressed', theme === 'dark' ? 'true' : 'false');
      btn.title = label;
    });
  };

  apply(root.getAttribute('data-theme') || 'light');

  document.querySelectorAll('[data-theme-toggle]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const next = root.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
      try { localStorage.setItem(KEY, next); } catch (e) { /* storage blocked */ }
      apply(next);
    });
  });

  // Follow the system setting until the user picks a theme themselves.
  const media = window.matchMedia('(prefers-color-scheme: dark)');
  const onSystemChange = (e) => {
    let saved = null;
    try { saved = localStorage.getItem(KEY); } catch (err) { /* ignore */ }
    if (!saved) apply(e.matches ? 'dark' : 'light');
  };
  if (media.addEventListener) media.addEventListener('change', onSystemChange);
})();
