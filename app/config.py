"""Application paths, upload limits, and local environment loading."""

from __future__ import annotations

import os
import secrets
import shutil
from datetime import timedelta
from pathlib import Path


# Parent is project root
PROJECT_ROOT = Path(__file__).resolve().parents[1]
INSTANCE_ROOT = PROJECT_ROOT / "instance"

# Specifications for user file upload 
MAX_IMAGE_SIZE = 5 * 1024 * 1024
ACCEPTED_IMAGE_TYPES = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
}


def load_environment() -> None:
    """Load .env.local or .env """

    # Prefer the existing .env.local file, while supporting conventional .env.
    for filename in (".env.local", ".env"):
        env_path = PROJECT_ROOT / filename
        if not env_path.exists():
            continue

        # Blank lines and comments are ignored.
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
    """Return an environment secret or create one"""
    
    # Check if Secret Key is already set in the environment
    configured = os.environ.get("SECRET_KEY")
    if configured:
        return configured
    # Check if a secret key file exists in the instance directory
    secret_path = INSTANCE_ROOT / "secret_key"
    if secret_path.exists():
        return secret_path.read_text(encoding="utf-8").strip()
    # Create a new secret key and save it to the instance directory
    INSTANCE_ROOT.mkdir(parents=True, exist_ok=True)
    generated = secrets.token_hex(32)
    secret_path.write_text(generated, encoding="utf-8")
    secret_path.chmod(0o600)
    return generated


def prepare_database(database_path: Path, seed_path: Path) -> None:
    """Create a private runtime database from the distributable seed.

    """
    # Check if database already exists
    database_path = Path(database_path)
    if database_path.exists():
        return
    # If not found, raise error and suggest instructions to build it
    if not seed_path.exists():
        raise FileNotFoundError(
            f"Database seed is missing: {seed_path}. "
            "Run scripts/build_seed_database.py."
        )

    database_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(seed_path, database_path)


def environment_path(name: str, fallback: Path) -> Path:
    """Read an optional absolute/relative path from the environment."""
    # If not set, return fallback path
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

    # Overhead for large images and audio 
    MAX_CONTENT_LENGTH = MAX_IMAGE_SIZE + 1024 * 1024

    # Flask's signed session cookie stores only a user ID and CSRF token.
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = False
    PERMANENT_SESSION_LIFETIME = timedelta(days=7)


def apply_environment_config(app) -> None:
    """Apply deployment-specific paths and HTTPS cookie behavior."""
    app.config.update(
        DATABASE=environment_path("DATABASE_PATH", Config.DATABASE),
        UPLOAD_FOLDER=environment_path("UPLOAD_FOLDER", Config.UPLOAD_FOLDER),
        SESSION_COOKIE_SECURE=os.environ.get("SESSION_COOKIE_SECURE", "").lower()
        in {"1", "true", "yes"},
    )
