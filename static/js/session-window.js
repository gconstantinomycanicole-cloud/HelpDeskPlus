(() => {
  const { session: id, new: first, token, events, logout } = document.currentScript.dataset;
  const key = 'helpdesk-window';
  const page = crypto.randomUUID();
  const mobile = navigator.userAgentData?.mobile || /Android|iPhone|iPad|Mobile/i.test(navigator.userAgent)
    || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  let leaving = false;
  const payload = (fields = {}) => new URLSearchParams({ csrf_token: token, page, ...fields });
  const signOut = () => {
    document.documentElement.style.visibility = 'hidden';
    sessionStorage.removeItem(key);
    navigator.sendBeacon(logout, payload());
    // Retry when the browser resumes after a suspended or offline beacon.
    const finish = () => fetch(logout, { method: 'POST', body: payload(), keepalive: true })
      .then(() => location.replace('/login')).catch(() => window.addEventListener('online', finish, { once: true }));
    if (document.visibilityState === 'visible') finish();
    else document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible') finish();
    });
  };
  const open = () => fetch(events, { method: 'POST', body: payload({ event: 'open' }) })
    .then((r) => { if (r.status !== 204) location.replace('/login'); }).catch(() => {});
  const peers = typeof BroadcastChannel === 'function' ? new BroadcastChannel('helpdesk-' + id) : null;
  let joined = false;
  const join = () => {
    if (joined) return;
    joined = true;
    sessionStorage.setItem(key, id);
    open();
  };
  if (peers) peers.onmessage = ({ data }) => {
    if (leaving) return;
    if (data === 'joining' && joined) peers.postMessage('present');
    if (data === 'present' && !joined) join();
    if (data === 'leaving' && joined) open();
  };
  if (first === '1' || sessionStorage.getItem(key) === id) join();
  else {
    peers?.postMessage('joining');
    setTimeout(() => { if (!joined) signOut(); }, 500);
  }
  setInterval(() => { if (!leaving && (!mobile || document.visibilityState === "visible")) open(); }, 60000);
  window.addEventListener('pagehide', () => {
    leaving = true;
    peers?.postMessage('leaving');
    navigator.sendBeacon(events, payload({ event: 'close' }));
  });
  window.addEventListener('pageshow', (event) => {
    leaving = false;
    if (event.persisted) location.reload();
  });
  document.addEventListener('visibilitychange', () => {
    if (mobile && !leaving && document.visibilityState === 'hidden') signOut();
  });
})();
