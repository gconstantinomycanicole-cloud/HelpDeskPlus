/* "Online now": while a signed-in page is open AND visible, tell the server every minute.
   Hidden tabs stop reporting, so a person who left is shown as offline within a few minutes. */
(function () {
  var URL = "/presence/ping";
  var timer = null;

  function ping() {
    if (document.visibilityState !== "visible") return;
    fetch(URL, { credentials: "same-origin", cache: "no-store" })
      .then(function (r) { if (r.status === 401) stop(); })
      .catch(function () { /* offline or server busy: try again next time */ });
  }
  function start() { if (!timer) timer = setInterval(ping, 60000); }
  function stop() { if (timer) { clearInterval(timer); timer = null; } }

  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "visible") { ping(); start(); }
  });
  ping();
  start();
})();
