"""Development entry point for Memory Soundscape."""

from app import create_app


# Flask's CLI imports this application object when it starts the server.
app = create_app()


# Direct execution is supported as a convenient alternative to the Flask CLI.
# Debug mode is intended only for local development.
if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=True)
