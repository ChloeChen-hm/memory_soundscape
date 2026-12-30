"""Password reset by email and permanent account deletion."""

from __future__ import annotations

import hashlib
import secrets
import smtplib
import ssl
import time
from email.message import EmailMessage
from pathlib import Path

from flask import abort, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from .storage import delete_photo

RESET_LINK_SECONDS = 60 * 60
HOUR = 60 * 60


def mail_ready(app) -> bool:
    """Return whether reset emails can be sent with a trustworthy link."""

    return bool(
        app.config["SMTP_HOST"] and app.config["MAIL_FROM"] and app.config["PUBLIC_BASE_URL"]
    )


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _send_reset_email(app, repository, user: dict) -> None:
    """Email a link that works once. Only the token's digest is stored."""

    token = secrets.token_urlsafe(32)
    repository.save_reset_token(user["id"], _digest(token), time.time() + RESET_LINK_SECONDS)
    # The address comes from the settings, because visitors control the Host header.
    link = f"{app.config['PUBLIC_BASE_URL'].rstrip('/')}/reset-password/{token}"
    message = EmailMessage()
    message["Subject"] = "Reset your Memory Soundscape password"
    message["From"] = app.config["MAIL_FROM"]
    message["To"] = user["email"]
    message.set_content(
        "Someone asked to reset the password of your Memory Soundscape account.\n\n"
        f"Open this link within one hour to choose a new one:\n{link}\n\n"
        "If this was not you, ignore this email. Your password stays the same."
    )
    try:
        with smtplib.SMTP(app.config["SMTP_HOST"], app.config["SMTP_PORT"], timeout=15) as smtp:
            smtp.starttls(context=ssl.create_default_context())
            if app.config["SMTP_USERNAME"]:
                smtp.login(app.config["SMTP_USERNAME"], app.config["SMTP_PASSWORD"])
            smtp.send_message(message)
    except (OSError, smtplib.SMTPException, ValueError) as error:
        # Never log the link, the recipient, or the provider's reply.
        app.logger.error("A password reset email was not sent (%s)", type(error).__name__)


def delete_queued_photos(app, repository) -> int:
    """Delete photographs of removed accounts. Failed ones stay queued."""

    waiting = 0
    for name in repository.queued_photos():
        try:
            delete_photo(app, name)
        except Exception as error:
            waiting += 1
            app.logger.error("A photograph still has to be deleted (%s)", type(error).__name__)
        else:
            repository.forget_queued_photo(name)
    return waiting


def password_error(password: str, confirmation: str) -> str | None:
    """Return why a new password is not acceptable, or None."""

    if len(password) < 8:
        return "Your password must contain at least 8 characters."
    if len(password) > 128:
        return "Your password must contain no more than 128 characters."
    if password != confirmation:
        return "The two passwords do not match."
    return None


def register_accounts(app, repository, *, require_csrf, login_required, client_address) -> None:
    """Attach the account, password reset, and account deletion pages."""

    def too_many(bucket: str, limit: int) -> bool:
        """Count this attempt and return whether the hourly limit was reached."""

        if repository.count_recent_events(bucket, HOUR) >= limit:
            return True
        repository.record_event(bucket)
        return False

    @app.context_processor
    def inject_mail_state():
        return {"password_reset_available": mail_ready(app)}

    @app.route("/forgot-password", methods=["GET", "POST"])
    def forgot_password():
        """Send a reset link without revealing whether the account exists."""

        if not mail_ready(app):
            return render_template(
                "error.html", message="Password reset is not available at the moment."
            ), 503
        if request.method == "GET":
            return render_template("forgot_password.html", sent=False, error=None)

        require_csrf()
        email = request.form.get("email", "").strip().lower()[:254]
        if too_many(f"reset-from:{client_address()}", 10):
            error = "Too many requests. Try again in an hour."
            return render_template("forgot_password.html", sent=False, error=error), 429
        user = repository.get_user_by_email(email)
        # A silent limit protects the owner's inbox and gives nothing away.
        if user and not too_many(f"reset-to:{user['id']}", 3):
            _send_reset_email(app, repository, user)
        return render_template("forgot_password.html", sent=True, error=None)

    @app.route("/reset-password/<token>", methods=["GET", "POST"])
    def reset_password(token: str):
        """Let the holder of a valid link choose a new password."""

        digest = _digest(token)
        if not repository.reset_token_user(digest):
            abort(400, description="This reset link is invalid or has expired.")
        error = None
        if request.method == "POST":
            require_csrf()
            password = request.form.get("password", "")
            error = password_error(password, request.form.get("password_confirmation", ""))
            if error is None:
                if not repository.use_reset_token(digest, generate_password_hash(password)):
                    abort(400, description="This reset link is invalid or has expired.")
                session.clear()
                return redirect(url_for("login", notice="password-changed"))
        page = app.make_response(render_template("reset_password.html", error=error))
        # The address contains the secret link, so keep it out of caches and referrers.
        page.headers["Referrer-Policy"] = "no-referrer"
        page.headers["Cache-Control"] = "no-store"
        return page

    @app.get("/account")
    @login_required
    def account():
        return render_template("account.html", error=None)

    @app.post("/account/delete")
    @login_required
    def delete_account():
        """Delete the account and everything in it after a password check."""

        require_csrf()
        error = None
        status = 400
        if request.form.get("confirmation", "").strip() != "DELETE":
            error = "Type DELETE in capital letters to confirm."
        elif too_many(f"delete-account:{g.user['id']}", 5):
            error, status = "Too many attempts. Try again in an hour.", 429
        elif not check_password_hash(
            g.user["passwordHash"] or "", request.form.get("password", "")
        ):
            error = "The password is incorrect."
        if error:
            return render_template("account.html", error=error), status
        repository.delete_user(g.user["id"])
        delete_queued_photos(app, repository)
        session.clear()
        return redirect(url_for("login", notice="account-deleted"))
