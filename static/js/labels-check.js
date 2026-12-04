/* Equipment list: warn on the page when "Print QR labels for the selected" is clicked with nothing selected. */
(function () {
    var form = document.querySelector('form[data-need-selection]');
    if (!form) return;
    var warning = document.getElementById('pick-warning');

    form.addEventListener('submit', function (event) {
        if (form.querySelector('input[name="id"]:checked')) {
            if (warning) warning.hidden = true;
            return;
        }
        event.preventDefault();            // nothing ticked: do not open a new tab
        if (warning) {
            warning.hidden = false;
            warning.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
        }
    });

    form.addEventListener('change', function () {
        if (warning && form.querySelector('input[name="id"]:checked')) warning.hidden = true;
    });
})();
