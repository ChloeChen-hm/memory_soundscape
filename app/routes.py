"""Authentication, HTML pages, JSON APIs, uploads, and media delivery."""

from __future__ import annotations

import hmac
import json
import mimetypes
import re
import secrets
import sqlite3
import uuid
from functools import wraps
from pathlib import Path

from flask import (
    Flask,
    abort,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.security import check_password_hash, generate_password_hash

from .config import ACCEPTED_IMAGE_TYPES
from .gemini_service import GeminiServiceError, analyze_memory
from .repository import MemoryRepository


# Regex pattern catches common typing mistakes
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _json_field(name: str, fallback):
    """Parse a JSON-encoded multipart field, returning a safe fallback."""

    value = request.form.get(name)
    if value is None:
        return fallback
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return fallback


def _validate_image(image, *, required: bool):
    """Return a user-facing error string, or None for a valid image."""

    if image is None or not image.filename:
        if required:
            return "Please provide a photograph."
        return None

    if image.mimetype not in ACCEPTED_IMAGE_TYPES:
        return "Only JPG, PNG, and WebP photographs are supported."

    return None


def _csrf_token() -> str:
    """Return the session's unpredictable cross-site request forgery token."""

    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


def _require_csrf() -> None:
    """Reject a modifying request whose token is missing or incorrect."""

    expected = session.get("_csrf_token")
    provided = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")
    if not expected or not provided or not hmac.compare_digest(expected, provided):
        abort(400, description="The form expired. Refresh the page and try again.")


def login_required(view):
    """Require a valid account, returning JSON for APIs and redirects for pages."""

    @wraps(view)
    def wrapped_view(*args, **kwargs):
        if g.user is None:
            if request.path.startswith("/api/"):
                return jsonify(error="Please sign in to continue."), 401
            return redirect(url_for("login"))
        return view(*args, **kwargs)

    return wrapped_view


def register_routes(app: Flask) -> None:
    """Attach accounts, pages, APIs, error handlers, and media routes."""

    # Repository lifetime is application-wide; each method opens a short
    # connection, so concurrent requests never share SQLite connection state.
    repository = MemoryRepository(Path(app.config["DATABASE"]))

    @app.before_request
    def load_logged_in_user() -> None:
        """Resolve the signed session user once for the current request."""

        user_id = session.get("user_id")
        g.user = repository.get_user(user_id) if user_id else None

        # Clear stale cookies after an account disappears from the database.
        if user_id and g.user is None:
            session.clear()

    @app.context_processor
    def inject_account_context():
        """Expose the signed-in user and CSRF helper to every template."""

        return {
            "current_user": g.get("user"),
            "csrf_token": _csrf_token,
        }

    @app.errorhandler(RequestEntityTooLarge)
    def image_too_large(_error):
        """Return JSON for API requests and HTML for normal browser pages."""

        if request.path.startswith("/api/"):
            return jsonify(error="The photograph must be smaller than 5 MB."), 413
        return (
            render_template(
                "error.html",
                message="The photograph must be smaller than 5 MB.",
            ),
            413,
        )

    @app.errorhandler(400)
    def bad_request(error):
        """Render CSRF and malformed-request failures without a debug page."""

        if request.path.startswith("/api/"):
            return jsonify(error=error.description or "Invalid request."), 400
        return render_template(
            "error.html",
            message=error.description or "That request was invalid.",
        ), 400

    @app.route("/register", methods=["GET", "POST"])
    def register():
        """Create an account and begin its signed-in session."""

        if g.user is not None:
            return redirect(url_for("gallery"))

        error = None
        values = {
            "display_name": request.form.get("display_name", "").strip(),
            "email": request.form.get("email", "").strip().lower(),
        }

        if request.method == "POST":
            _require_csrf()
            password = request.form.get("password", "")
            confirmation = request.form.get("password_confirmation", "")
            # Validity of user infomation in POST Form
            if not 2 <= len(values["display_name"]) <= 80:
                error = "Your display name must contain between 2 and 80 characters."
            elif len(values["email"]) > 254 or not EMAIL_PATTERN.fullmatch(
                values["email"]
            ):
                error = "Enter a valid email address."
            elif len(password) < 8:
                error = "Your password must contain at least 8 characters."
            elif len(password) > 128:
                error = "Your password must contain no more than 128 characters."
            elif password != confirmation:
                error = "The two passwords do not match."
            elif repository.get_user_by_email(values["email"]):
                error = "An account already exists for that email address."
            else:
                try:
                    # Werkzeug's current default uses a salted scrypt hash; the
                    # plaintext password is never written to SQLite.
                    user = repository.create_user(
                        display_name=values["display_name"],
                        email=values["email"],
                        password_hash=generate_password_hash(password),
                    )
                except sqlite3.IntegrityError:
                    # The unique database constraint closes race conditions
                    # between the lookup above and the insert.
                    error = "An account already exists for that email address."
                else:
                    session.clear()
                    session["user_id"] = user["id"]
                    session.permanent = True
                    _csrf_token()
                    return redirect(url_for("gallery"))

        return render_template("register.html", error=error, values=values)

    @app.route("/login", methods=["GET", "POST"])
    def login():
        """Verify an email/password pair and create a signed session."""

        if g.user is not None:
            return redirect(url_for("gallery"))

        error = None
        email = request.form.get("email", "").strip().lower()
        if request.method == "POST":
            _require_csrf()
            password = request.form.get("password", "")
            user = repository.get_user_by_email(email)

            # A single generic error avoids revealing whether an email exists.
            if (
                user is None
                or not user["passwordHash"]
                or not check_password_hash(user["passwordHash"], password)
            ):
                error = "The email or password is incorrect."
            else:
                # Clearing first prevents session-fixation attacks and removes
                # any anonymous-session data.
                session.clear()
                session["user_id"] = user["id"]
                session.permanent = True
                _csrf_token()
                return redirect(url_for("gallery"))

        return render_template("login.html", error=error, email=email)

    @app.post("/logout")
    @login_required
    def logout():
        """End the current session through a CSRF-protected POST request."""

        _require_csrf()
        session.clear()
        return redirect(url_for("login"))

    @app.get("/")
    @login_required
    def gallery():
        """Render only the memories owned by the signed-in account."""

        return render_template(
            "index.html",
            memories=repository.get_all_memories(g.user["id"]),
        )

    @app.get("/create")
    @login_required
    def create_memory_page():
        """Render the photograph and soundscape creation page."""

        return render_template("create.html")

    @app.get("/memories/<int:memory_id>")
    @login_required
    def memory_page(memory_id: int):
        """Render a memory only when it belongs to the signed-in user."""

        memory = repository.get_memory(memory_id, g.user["id"])
        if memory is None:
            # A 404 hides whether another account owns the requested ID.
            abort(404)
        return render_template("memory.html", memory=memory)

    @app.errorhandler(404)
    def not_found(_error):
        """Render a friendly response for missing or unauthorized memories."""

        return render_template(
            "error.html",
            message="That memory could not be found.",
        ), 404

    @app.get("/api/memories")
    @login_required
    def memories_api():
        """Return only the signed-in account's memories as JSON."""

        return jsonify(memories=repository.get_all_memories(g.user["id"]))

    @app.post("/api/analyze")
    @login_required
    def analyze_api():
        """Validate and analyze a photograph plus its written description."""

        _require_csrf()

        # Reject invalid input.
        image = request.files.get("image")
        image_error = _validate_image(image, required=True)
        if image_error:
            return jsonify(error=image_error), 400

        description = request.form.get("description", "").strip()
        # Check description length after trimming whitespace
        if not 10 <= len(description) <= 500:
            return jsonify(
                error=(
                    "The memory description must contain between "
                    "10 and 500 characters."
                )
            ), 400

        try:
            result = analyze_memory(
                repository=repository,
                image_bytes=image.read(),
                mime_type=image.mimetype,
                description=description,
            )
            return jsonify(result)
        except GeminiServiceError as error:
            # Expected Gemini errors retain their useful HTTP status codes.
            return jsonify(error=str(error)), error.status_code
        except Exception:
            # Log internal details without exposing secrets to the browser.
            app.logger.exception("Memory analysis failed")
            return jsonify(
                error=(
                    "Gemini could not analyze this memory. "
                    "Check the server console for details."
                )
            ), 500

    @app.post("/api/memories")
    @login_required
    def save_memory_api():
        """Save a new memory under the signed-in account."""

        _require_csrf()

        title = request.form.get("title", "").strip()
        description = request.form.get("description", "").strip()
        analysis = _json_field("analysis", None)
        tracks = _json_field("tracks", [])
        image = request.files.get("image")

        if not title:
            return jsonify(error="The memory title is required."), 400

        image_error = _validate_image(image, required=not bool(description))
        if image_error:
            return jsonify(error=image_error), 400

        if not isinstance(tracks, list) or not tracks:
            return jsonify(error="Select at least one sound before saving."), 400

        saved_path = None
        saved_file = None
        try:
            if image and image.filename:
                # UUID names avoid collisions and prevent path traversal.
                extension = ACCEPTED_IMAGE_TYPES[image.mimetype]
                filename = f"{uuid.uuid4()}.{extension}"
                upload_folder = Path(app.config["UPLOAD_FOLDER"])
                upload_folder.mkdir(parents=True, exist_ok=True)
                saved_file = upload_folder / filename
                image.save(saved_file)
                saved_path = f"/uploads/{filename}"

            memory_id = repository.save_memory(
                # Never accept userId from the browser; ownership comes only
                # from the cryptographically signed session.
                user_id=g.user["id"],
                title=title,
                description=description or None,
                image_path=saved_path,
                analysis=analysis if isinstance(analysis, dict) else {},
                tracks=tracks,
            )
            return jsonify(
                success=True,
                postId=memory_id,
                imagePath=saved_path,
            ), 201
        except Exception:
            # Remove the new image if the database transaction does not finish.
            app.logger.exception("Could not save memory")
            if saved_file and saved_file.exists():
                saved_file.unlink()
            return jsonify(error="The memory could not be saved."), 500

    @app.get("/<path:asset_path>")
    @login_required
    def public_asset(asset_path: str):
        """Serve catalogue audio and account-owned uploaded photographs."""

        first_segment = asset_path.split("/", 1)[0]
        if first_segment not in {"audio", "music", "demo", "uploads"}:
            abort(404)

        # UUID upload paths are private to the account that owns the post.
        if first_segment == "uploads" and not repository.user_owns_media(
            g.user["id"],
            f"/{asset_path}",
        ):
            abort(404)

        if first_segment == "uploads":
            # Uploads live outside Git-tracked public assets. Strip the URL
            # prefix before resolving the file inside the private directory.
            media_root = Path(app.config["UPLOAD_FOLDER"])
            relative_path = asset_path.split("/", 1)[1]
        else:
            media_root = Path(app.config["PUBLIC_FOLDER"])
            relative_path = asset_path

        guessed_type = mimetypes.guess_type(asset_path)[0]
        return send_from_directory(
            media_root,
            relative_path,
            mimetype=guessed_type,
        )

    @app.get("/healthz")
    def health_check():
        """Provide a small unauthenticated liveness check for hosting systems."""

        try:
            with repository.connect() as connection:
                connection.execute("SELECT 1").fetchone()
        except sqlite3.Error:
            return jsonify(status="unhealthy"), 503
        return jsonify(status="ok")
