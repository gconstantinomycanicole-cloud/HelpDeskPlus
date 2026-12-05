"""Sends HelpDesk+ emails through the Brevo web API.

Required settings (environment variables):
       BREVO_API_KEY=xkeysib-...
       MAIL_FROM=your-verified-sender@gmail.com
       MAIL_FROM_NAME=HelpDesk+           (optional)

It talks over normal HTTPS (port 443), which hosting services never block.

If nothing is configured and allow_console=True (debug mode), the email is
printed in the terminal instead, which is handy while developing.
"""
import html
import json
import logging
import os
import urllib.error
import urllib.request

log = logging.getLogger(__name__)

NAVY = "#0c2456"
GOLD = "#f2b705"

_last_error = {"text": ""}


def last_error():
    """Plain-language reason the most recent email failed ('' when it worked)."""
    return _last_error["text"]


def _explain(exc):
    if isinstance(exc, urllib.error.HTTPError):
        detail = ""
        try:
            detail = json.loads(exc.read().decode("utf-8", "ignore")).get("message", "")
        except Exception:
            pass
        if exc.code in (401, 403):
            return ("Brevo refused the API key. Copy a fresh key from Brevo > SMTP & API > API keys "
                    "into BREVO_API_KEY (no spaces).")
        if exc.code == 400 and "sender" in detail.lower():
            return ("Brevo says the sender address is not verified. In Brevo open Senders, domains & dedicated IPs, "
                    "add the address used in MAIL_FROM and click the link Brevo emails you.")
        return f"Brevo error {exc.code}: {detail[:160] or exc.reason}"
    if isinstance(exc, (urllib.error.URLError, ConnectionError, TimeoutError)):
        return "Could not reach api.brevo.com. Check the server's internet connection."
    return f"{type(exc).__name__}: {str(exc)[:160]}"


def backend():
    """'brevo' or 'none'."""
    if os.getenv("BREVO_API_KEY", "").strip():
        return "brevo"
    return "none"


def backend_label():
    return "Brevo (web API)" if backend() == "brevo" else ""


def sender_address():
    return os.getenv("MAIL_FROM", "").strip()


def is_configured():
    return backend() != "none"


def _send_brevo(to, subject, text, html_body):
    payload = {
        "sender": {"name": os.getenv("MAIL_FROM_NAME", "HelpDesk+ MPC"), "email": sender_address()},
        "to": [{"email": to}], "subject": subject,
        "htmlContent": html_body, "textContent": text,
    }
    request = urllib.request.Request(
        "https://api.brevo.com/v3/smtp/email", data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"api-key": os.getenv("BREVO_API_KEY", "").strip(), "accept": "application/json",
                 "content-type": "application/json"})
    with urllib.request.urlopen(request, timeout=15) as response:
        if not 200 <= response.status < 300:
            raise RuntimeError(f"Brevo answered {response.status}")


def send_email(to, subject, text, html_body, allow_console=False):
    """Returns "sent", "console" or "failed"."""
    if backend() == "none":
        if allow_console:
            print(
                "\n" + "=" * 70
                + f"\n[EMAIL not sent: email is not set up]\nTo: {to}\n"
                f"Subject: {subject}\n\n{text}\n" + "=" * 70 + "\n"
            )
            return "console"
        _last_error["text"] = "Email is not set up. Set BREVO_API_KEY and MAIL_FROM on the server."
        log.error("Email is not configured; could not email %s", to)
        return "failed"

    if not sender_address():
        _last_error["text"] = "MAIL_FROM is empty. Put your verified sender address in MAIL_FROM."
        return "failed"
    try:
        _send_brevo(to, subject, text, html_body)
        _last_error["text"] = ""
        return "sent"
    except Exception as exc:
        _last_error["text"] = _explain(exc)
        log.exception("Could not send email to %s", to)
        return "failed"


def _wrap(heading, body_html, button_label=None, button_url=None):
    button = ""
    if button_label and button_url:
        button = (
            f'<p style="margin:26px 0"><a href="{html.escape(button_url)}" '
            f'style="background:{NAVY};color:#ffffff;text-decoration:none;'
            f'padding:13px 24px;border-radius:8px;font-weight:600;'
            f'display:inline-block">{html.escape(button_label)}</a></p>'
        )
    return f"""\
<!DOCTYPE html>
<html><body style="margin:0;background:#f4f6fb;font-family:Segoe UI,Arial,sans-serif;color:#15203b">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="padding:24px 12px">
<tr><td align="center">
  <table role="presentation" width="560" cellpadding="0" cellspacing="0" style="max-width:560px;background:#ffffff;border-radius:12px;overflow:hidden">
    <tr><td style="background:{NAVY};padding:22px 28px;border-bottom:4px solid {GOLD}">
      <div style="color:#ffffff;font-size:22px;font-weight:700">HelpDesk+</div>
      <div style="color:#b9c5e3;font-size:13px">Marikina Polytechnic College</div>
    </td></tr>
    <tr><td style="padding:28px;line-height:1.6;font-size:15px">
      <h2 style="margin:0 0 14px;font-size:22px;color:{NAVY}">{html.escape(heading)}</h2>
      {body_html}{button}
    </td></tr>
    <tr><td style="padding:16px 28px;background:#f7f9fd;color:#5b6785;font-size:12.5px">
      This is an automated message from HelpDesk+. Please do not reply.
    </td></tr>
  </table>
</td></tr></table></body></html>"""


def send_reset_code(to, code, minutes):
    text = (
        f"Your HelpDesk+ password reset code is {code}. "
        f"It expires in {minutes} minutes and can only be used once. "
        "If you did not request a reset, you can ignore this email."
    )
    page = _wrap(
        "Reset your password",
        f"<p>Your password reset code is <strong>{code}</strong>.</p>"
        f"<p>It expires in {minutes} minutes and can only be used once.</p>"
        "<p>If you did not request a reset, you can ignore this email.</p>",
    )
    return send_email(to, "Your HelpDesk+ password reset code", text, page)

def send_reset_link(to, name, link, minutes, allow_console=False):
    text = (
        f"Hello {name},\n\n"
        "We received a request to reset the password for your HelpDesk+ account.\n"
        f"Open this link to choose a new password (valid for {minutes} minutes):\n\n"
        f"{link}\n\n"
        "If you did not request this, you can ignore this email. "
        "Your password will not change.\n\n- HelpDesk+, Marikina Polytechnic College"
    )
    body = (
        f"<p>Hello {html.escape(name)},</p>"
        "<p>We received a request to reset the password for your HelpDesk+ account. "
        f"This link is valid for <strong>{minutes} minutes</strong> and can be used once.</p>"
    )
    after = (
        '<p style="color:#5b6785;font-size:13.5px">Button not working? Copy this address into your browser:<br>'
        f'<span style="word-break:break-all">{html.escape(link)}</span></p>'
        "<p>If you did not request this, you can safely ignore this email. "
        "Your password will not change.</p>"
    )
    page = _wrap("Reset your password", body, "Choose a new password", link)
    page = page.replace("</td></tr>\n    <tr><td style=\"padding:16px 28px", after + "</td></tr>\n    <tr><td style=\"padding:16px 28px", 1)
    return send_email(to, "Reset your HelpDesk+ password", text, page, allow_console)


def send_password_changed(to, name, when, method, recovery_url, allow_console=False):
    text = (
        f"Hello {name},\n\n"
        f"The password for your HelpDesk+ account was changed on {when}, "
        f"using {method}.\n\n"
        "If you made this change, no further action is needed.\n"
        "If you did NOT make this change, reset your password immediately"
        + (f" here:\n{recovery_url}\nand" if recovery_url else " and")
        + " contact the ICT Office.\n\n- HelpDesk+, Marikina Polytechnic College"
    )
    body = (
        f"<p>Hello {html.escape(name)},</p>"
        f"<p>The password for your HelpDesk+ account was changed on <strong>{html.escape(when)}</strong>, "
        f"using {html.escape(method)}.</p>"
        "<p>If you made this change, no further action is needed.</p>"
        '<p style="background:#fdecea;color:#b4231b;padding:12px 14px;border-radius:8px">'
        "Didn't make this change? Reset your password right away and contact the ICT Office.</p>"
    )
    page = _wrap("Your password was updated", body,
                 "Reset my password" if recovery_url else None, recovery_url or None)
    return send_email(to, "Your HelpDesk+ password was updated", text, page, allow_console)


def send_notice(to, subject, heading, name, message, link="", allow_console=False):
    """General notification (ticket updates, account approved, ...).
    Plain, short and link-only: no attachments, nothing to download."""
    text = f"Hello {name},\n\n{message}\n"
    if link:
        text += f"\nOpen it here: {link}\n"
    text += "\n- HelpDesk+, Marikina Polytechnic College"
    body = f"<p>Hello {html.escape(name)},</p><p>{html.escape(message)}</p>"
    page = _wrap(heading, body, "Open in HelpDesk+" if link else None, link or None)
    return send_email(to, subject, text, page, allow_console)


def send_change_confirmation(to, name, link, minutes, allow_console=False):
    """Sent when a signed-in user asks to change their password."""
    text = (
        f"Hello {name},\n\n"
        "You asked to change the password of your HelpDesk+ account.\n"
        f"Confirm it is you by opening this link (valid for {minutes} minutes, one use):\n\n"
        f"{link}\n\n"
        "If you did not ask for this, do not open the link and contact the ICT office. "
        "Your password will not change.\n\n- HelpDesk+, Marikina Polytechnic College"
    )
    body = (
        f"<p>Hello {html.escape(name)},</p>"
        "<p>You asked to change the password of your HelpDesk+ account. "
        f"Confirm it is you with the button below. The link is valid for <strong>{minutes} minutes</strong> "
        "and works once.</p>"
    )
    page = _wrap("Confirm your password change", body, "Confirm and choose a new password", link)
    return send_email(to, "Confirm your HelpDesk+ password change", text, page, allow_console)
