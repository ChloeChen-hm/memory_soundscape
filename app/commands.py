"""Trusted local administration commands for account maintenance."""

from __future__ import annotations

from pathlib import Path

import click
from flask import Flask
from werkzeug.security import generate_password_hash

from .repository import MemoryRepository


def register_commands(app: Flask) -> None:
    """Register commands that must never be exposed as public web routes."""
    # Set password and other commands 
    @app.cli.command("set-password")
    @click.argument("email")
    @click.password_option(
        confirmation_prompt=True,
        help="New password for the existing account.",
    )
    def set_password(email: str, password: str) -> None:
        """Set or replace the password for an existing account EMAIL."""
        # Must be greater than 8 and less than 128
        if len(password) < 8:
            raise click.ClickException(
                "The password must contain at least 8 characters."
            )
        if len(password) > 128:
            raise click.ClickException(
                "The password must contain no more than 128 characters."
            )
        # Update database with new password hash
        repository = MemoryRepository(Path(app.config["DATABASE"]))
        updated = repository.update_user_password(
            email,
            generate_password_hash(password),
        )
        # Check if account exists
        if not updated:
            raise click.ClickException("No account was found for that email.")
    
        click.echo(f"Password updated for {email.strip().lower()}.")
