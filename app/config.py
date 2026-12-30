"""Application paths, upload limits, and local environment loading."""

from __future__ import annotations

import os
import secrets
import shutil
from datetime import timedelta
from pathlib import Path


# The package lives at <project>/app, so its parent is the project root.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
INSTANCE_ROOT = PROJECT_ROOT / "instance"

# Vercel rejects requests above 4.5 MB. The browser shrinks larger photographs.
MAX_IMAGE_SIZE = 4 * 1024 * 1024
ACCEPTED_IMAGE_TYPES = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
}


def load_environment() -> None:
    """Load .env.local or .env without replacing explicit shell variables."""

    # Prefer the existing .env.local file, while supporting conventional .env.
    for filename in (".env.local", ".env"):
        env_path = PROJECT_ROOT / filename
        if not env_path.exists():
            continue

        # The project needs only basic KEY=value parsing, so no extra package is
        # required. Blank lines and comments are ignored.
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip("\"'")
            if key:
                os.environ.setdefault(key, value)
        return


def get_secret_key() -> str:
    """Return an environment secret or create one for this local installation.

    Production deployments should set ``SECRET_KEY`` explicitly. For local
    development, persisting a random key in ``instance/`` keeps sessions valid
    across restarts without committing the secret to source control.
    """

    configured = os.environ.get("SECRET_KEY")
    if configured:
        return configured

    if os.environ.get("VERCEL"):
        raise RuntimeError("Set a stable SECRET_KEY in Vercel before deploying.")

    secret_path = INSTANCE_ROOT / "secret_key"
    if secret_path.exists():
        return secret_path.read_text(encoding="utf-8").strip()

    INSTANCE_ROOT.mkdir(parents=True, exist_ok=True)
    generated = secrets.token_hex(32)
    secret_path.write_text(generated, encoding="utf-8")
    secret_path.chmod(0o600)
    return generated


def prepare_database(database_path: Path, seed_path: Path) -> None:
    """Create a private runtime database from the distributable seed.

    Git tracks only ``database/seed.db``. User accounts and memories live in
    ``instance/`` (or DATABASE_PATH), which prevents a future ``git add .``
    from publishing personal data.
    """

    database_path = Path(database_path)
    if database_path.exists():
        return
    if not seed_path.exists():
        raise FileNotFoundError(
            f"Database seed is missing: {seed_path}. "
            "Run scripts/build_seed_database.py."
        )

    database_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(seed_path, database_path)


def environment_path(name: str, fallback: Path) -> Path:
    """Read an optional absolute/relative path from the environment."""

    value = os.environ.get(name)
    if not value:
        return fallback
    path = Path(value).expanduser()
    return path if path.is_absolute() else PROJECT_ROOT / path


class Config:
    """Default configuration shared by local runs and production servers."""

    PROJECT_ROOT = PROJECT_ROOT
    INSTANCE_ROOT = INSTANCE_ROOT
    SEED_DATABASE = PROJECT_ROOT / "database" / "seed.db"
    DATABASE = INSTANCE_ROOT / "memory_soundscape.db"
    PUBLIC_FOLDER = PROJECT_ROOT / "public"
    UPLOAD_FOLDER = INSTANCE_ROOT / "uploads"

    # Private photograph storage for hosts without a permanent disk.
    SUPABASE_URL = ""
    SUPABASE_SERVICE_ROLE_KEY = ""
    SUPABASE_STORAGE_BUCKET = "memory-photos"

    # Outgoing email for password resets. Without it, resets are switched off.
    PUBLIC_BASE_URL = ""
    SMTP_HOST = ""
    SMTP_PORT = 587
    SMTP_USERNAME = ""
    SMTP_PASSWORD = ""
    MAIL_FROM = ""

    # Multipart overhead needs a little space beyond the image itself.
    MAX_CONTENT_LENGTH = MAX_IMAGE_SIZE + 256 * 1024

    # Flask's signed session cookie stores only a user ID and CSRF token.
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = False
    PERMANENT_SESSION_LIFETIME = timedelta(days=7)

    # Failed sign-ins allowed per address and email in 15 minutes.
    LOGIN_FAILURE_LIMIT = 10
    # Analyses call the paid Gemini API, so limit each account and the whole
    # site. The site limit matters because anyone can register accounts.
    ANALYZE_HOURLY_LIMIT = 20
    ANALYZE_DAILY_SITE_LIMIT = 200


def apply_environment_config(app) -> None:
    """Apply deployment-specific paths and HTTPS cookie behavior."""

    for name in (
        "SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_STORAGE_BUCKET",
        "PUBLIC_BASE_URL", "SMTP_HOST", "SMTP_USERNAME", "SMTP_PASSWORD", "MAIL_FROM",
    ):
        if os.environ.get(name):
            app.config[name] = os.environ[name].strip()
    app.config["SMTP_PORT"] = int(os.environ.get("SMTP_PORT") or Config.SMTP_PORT)
    if os.environ.get("TRUSTED_HOSTS"):
        app.config["TRUSTED_HOSTS"] = [
            host.strip() for host in os.environ["TRUSTED_HOSTS"].split(",")
        ]
        # Vercel names each deployment's own address, which test versions use.
        if os.environ.get("VERCEL_URL"):
            app.config["TRUSTED_HOSTS"].append(os.environ["VERCEL_URL"])
    on_vercel = bool(os.environ.get("VERCEL"))
    app.config.update(
        # A PostgreSQL address wins over the local SQLite file.
        DATABASE=os.environ.get("DATABASE_URL")
        or environment_path("DATABASE_PATH", Config.DATABASE),
        UPLOAD_FOLDER=environment_path("UPLOAD_FOLDER", Config.UPLOAD_FOLDER),
        SESSION_COOKIE_SECURE=os.environ.get("SESSION_COOKIE_SECURE", "").lower()
        in {"1", "true", "yes"}
        or on_vercel,
        ANALYZE_HOURLY_LIMIT=int(
            os.environ.get("ANALYZE_HOURLY_LIMIT") or Config.ANALYZE_HOURLY_LIMIT
        ),
        ANALYZE_DAILY_SITE_LIMIT=int(
            os.environ.get("ANALYZE_DAILY_SITE_LIMIT")
            or Config.ANALYZE_DAILY_SITE_LIMIT
        ),
    )
