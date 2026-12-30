"""Trusted local administration commands for account maintenance."""

from __future__ import annotations

import click
from flask import Flask
from werkzeug.security import generate_password_hash

from .accounts import delete_queued_photos
from .repository import MemoryRepository


def register_commands(app: Flask) -> None:
    """Register commands that must never be exposed as public web routes."""

    @app.cli.command("set-password")
    @click.argument("email")
    @click.password_option(
        confirmation_prompt=True,
        help="New password for the existing account.",
    )
    def set_password(email: str, password: str) -> None:
        """Set or replace the password for an existing account EMAIL."""

        if len(password) < 8:
            raise click.ClickException(
                "The password must contain at least 8 characters."
            )
        if len(password) > 128:
            raise click.ClickException(
                "The password must contain no more than 128 characters."
            )

        repository = MemoryRepository(app.config["DATABASE"])
        updated = repository.update_user_password(
            email,
            generate_password_hash(password),
        )
        if not updated:
            raise click.ClickException("No account was found for that email.")

        click.echo(f"Password updated for {email.strip().lower()}.")

    @app.cli.command("delete-queued-photos")
    def delete_queued():
        """Retry photographs that could not be deleted with their account."""

        waiting = delete_queued_photos(app, MemoryRepository(app.config["DATABASE"]))
        click.echo(f"{waiting} photographs are still waiting." if waiting else "Done.")
