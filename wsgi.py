"""Production WSGI entry point used by Gunicorn and hosting platforms."""

from app import create_app


# The application factory performs configuration, seed setup, and route
# registration once when a production worker imports this module.
app = create_app()
