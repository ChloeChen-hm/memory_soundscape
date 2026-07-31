"""Memory Soundscape application factory."""

from __future__ import annotations

from flask import Flask

from .commands import register_commands
from .config import (
    Config,
    apply_environment_config,
    get_secret_key,
    load_environment,
    prepare_database,
)
from .repository import MemoryRepository
from .routes import register_routes


def create_app(test_config: dict | None = None) -> Flask:
    """Create a configured application for development, tests, or deployment."""

    # Load the Gemini key.
    load_environment()

    # Finds app/templates and app/static. 
    app = Flask(__name__, static_url_path="/assets")
    app.config.from_object(Config)
    apply_environment_config(app)

    # Tests supply an isolated key
    supplied_test_key = (test_config or {}).get("SECRET_KEY")
    app.config["SECRET_KEY"] = supplied_test_key or get_secret_key()

    if test_config:
        # Tests point to a temporary database and upload directory.
        app.config.update(test_config)

    prepare_database(
        app.config["DATABASE"],
        app.config["SEED_DATABASE"],
    )

    # Apply account migration before routes query users.
    repository = MemoryRepository(app.config["DATABASE"])
    repository.initialize_schema()

    # Templates call format_date directly when rendering gallery cards.
    app.add_template_global(MemoryRepository.format_date, "format_date")

    # Routes are kept outside the factory so configuration remains readable.
    register_routes(app)
    register_commands(app)
    return app
