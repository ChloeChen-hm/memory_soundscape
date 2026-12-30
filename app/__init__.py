"""Memory Soundscape application factory."""

from __future__ import annotations

import os

from flask import Flask

from .commands import register_commands
from .config import (
    Config,
    apply_environment_config,
    get_secret_key,
    load_environment,
    prepare_database,
)
from .repository import MemoryRepository, is_postgres
from .routes import register_routes


def create_app(test_config: dict | None = None) -> Flask:
    """Create a configured application for development, tests, or deployment."""

    # Load the Gemini key before any request can reach the analysis service.
    load_environment()

    # Flask automatically finds app/templates and app/static. The custom URL
    # keeps application assets separate from /audio, /music, and /uploads.
    app = Flask(__name__, static_url_path="/assets")
    app.config.from_object(Config)
    apply_environment_config(app)

    # Tests supply an isolated key and should never touch the real instance
    # directory. Normal runs receive an environment or persistent local key.
    supplied_test_key = (test_config or {}).get("SECRET_KEY")
    app.config["SECRET_KEY"] = supplied_test_key or get_secret_key()

    if test_config:
        # Tests point to a temporary database and upload directory.
        app.config.update(test_config)

    # A fresh clone receives a clean schema and small demo catalogue. Runtime
    # accounts and memories are written only to the ignored private database.
    # A hosted PostgreSQL database is prepared by scripts/publish_online.py.
    hosted = is_postgres(app.config["DATABASE"])
    if os.environ.get("VERCEL") and not (
        hosted and app.config["SUPABASE_URL"] and app.config["SUPABASE_SERVICE_ROLE_KEY"]
    ):
        # Vercel deletes local files, so accounts and photographs would vanish.
        raise RuntimeError("Vercel needs DATABASE_URL and the SUPABASE_* settings.")
    if not hosted:
        prepare_database(app.config["DATABASE"], app.config["SEED_DATABASE"])

    # Apply the small, idempotent account migration before routes query users.
    repository = MemoryRepository(app.config["DATABASE"])
    repository.initialize_schema()

    # Templates call format_date directly when rendering gallery cards.
    app.add_template_global(MemoryRepository.format_date, "format_date")

    # Routes are kept outside the factory so configuration remains readable.
    register_routes(app)
    register_commands(app)
    return app
