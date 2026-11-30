/* "Email confirmed" page: Supabase sends the result in the address after the #.
   If it reports an error (for example an expired link), show the error message. */
(function () {
  var hash = window.location.hash || "";
  if (/(^|[#&])(error|error_code|error_description)=/.test(hash)) {
    var ok = document.getElementById("confirm-ok");
    var bad = document.getElementById("confirm-bad");
    if (ok) ok.hidden = true;
    if (bad) bad.hidden = false;
  }
  // Remove the technical part from the address bar (it can contain sign-in tokens).
  if (hash && window.history && window.history.replaceState) {
    window.history.replaceState(null, "", window.location.pathname);
  }
})();