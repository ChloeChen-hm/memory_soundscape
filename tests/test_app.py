"""Authentication, ownership, route, and validation regression tests."""

import io
import json
import sqlite3
from pathlib import Path

import pytest

from app import create_app


@pytest.fixture()
def database(tmp_path: Path) -> Path:
    """Copy the public seed so tests never read actual users or memories."""

    source = Path(__file__).resolve().parents[1] / "database" / "seed.db"
    target = tmp_path / "test.db"

    # Open the seed as an immutable snapshot. This prevents SQLite from
    # creating WAL sidecar files beside the tracked database during tests.
    source_uri = f"file:{source.resolve()}?mode=ro&immutable=1"
    source_connection = sqlite3.connect(source_uri, uri=True)
    target_connection = sqlite3.connect(target)
    source_connection.backup(target_connection)
    source_connection.close()
    target_connection.close()
    return target


@pytest.fixture()
def client(database: Path, tmp_path: Path):
    """Create a client with a disposable database, session key, and uploads."""

    project_root = Path(__file__).resolve().parents[1]
    app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-session-secret",
            "DATABASE": database,
            "SEED_DATABASE": project_root / "database" / "seed.db",
            "PUBLIC_FOLDER": project_root / "public",
            "UPLOAD_FOLDER": tmp_path / "uploads",
        }
    )
    return app.test_client()


def set_session(client, *, user_id: int | None = None) -> str:
    """Set a predictable CSRF token and optional signed-in user for a test."""

    token = "test-csrf-token"
    with client.session_transaction() as session:
        session.clear()
        session["_csrf_token"] = token
        if user_id is not None:
            session["user_id"] = user_id
    return token


def current_csrf(client) -> str:
    """Read the token generated after login or registration resets a session."""

    with client.session_transaction() as session:
        return session["_csrf_token"]


def register_account(
    client,
    *,
    display_name: str,
    email: str,
    password: str = "correct horse battery staple",
):
    """Register and sign in one account through the real HTML endpoint."""

    token = set_session(client)
    return client.post(
        "/register",
        data={
            "csrf_token": token,
            "display_name": display_name,
            "email": email,
            "password": password,
            "password_confirmation": password,
        },
    )


def test_anonymous_visitors_must_log_in(client):
    """Gallery pages redirect while JSON APIs return a clear 401 response."""

    gallery = client.get("/")
    assert gallery.status_code == 302
    assert gallery.headers["Location"].endswith("/login")

    api = client.get("/api/memories")
    assert api.status_code == 401
    assert "sign in" in api.get_json()["error"].lower()


def test_registration_hashes_password_and_starts_empty_gallery(client, database):
    """A new account stores a hash and receives a separate empty gallery."""

    response = register_account(
        client,
        display_name="Chloe",
        email="chloe@example.com",
    )
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/")

    gallery = client.get("/")
    assert gallery.status_code == 200
    assert b"Chloe\xe2\x80\x99s private gallery" in gallery.data
    assert b"No memories saved yet" in gallery.data

    with sqlite3.connect(database) as connection:
        stored = connection.execute(
            "SELECT password_hash FROM users WHERE email = ?",
            ("chloe@example.com",),
        ).fetchone()[0]
    assert stored
    assert stored != "correct horse battery staple"
    assert stored.startswith("scrypt:")


def test_login_and_logout_use_the_account_session(client):
    """Valid credentials sign in, while logout clears the signed session."""

    register_account(
        client,
        display_name="Listener",
        email="listener@example.com",
        password="a secure password",
    )

    logout = client.post(
        "/logout",
        data={"csrf_token": current_csrf(client)},
    )
    assert logout.status_code == 302
    assert logout.headers["Location"].endswith("/login")

    token = set_session(client)
    invalid = client.post(
        "/login",
        data={
            "csrf_token": token,
            "email": "listener@example.com",
            "password": "wrong password",
        },
    )
    assert b"email or password is incorrect" in invalid.data

    valid = client.post(
        "/login",
        data={
            "csrf_token": token,
            "email": "listener@example.com",
            "password": "a secure password",
        },
    )
    assert valid.status_code == 302
    assert valid.headers["Location"].endswith("/")


def test_new_user_gallery_and_create_page_render(client):
    """A registered user can open the empty gallery and creation interface."""

    register_account(
        client,
        display_name="Gallery User",
        email="gallery@example.com",
    )
    gallery = client.get("/")
    assert gallery.status_code == 200
    assert b"Your Memory Gallery" in gallery.data
    assert b"No memories saved yet" in gallery.data

    create_page = client.get("/create")
    assert create_page.status_code == 200
    assert b"Suggest sounds" in create_page.data
    assert b'name="csrf-token"' in create_page.data


def test_new_accounts_cannot_see_each_others_memories(client, database):
    """Ownership is derived from the signed session, never browser input."""

    register_account(
        client,
        display_name="First User",
        email="first@example.com",
    )

    # Use a real catalogue ID so the foreign-key-protected insert succeeds.
    with sqlite3.connect(database) as connection:
        sound_id = connection.execute(
            "SELECT id FROM sound_library ORDER BY id LIMIT 1"
        ).fetchone()[0]

    save = client.post(
        "/api/memories",
        data={
            "csrf_token": current_csrf(client),
            "title": "First User Memory",
            "description": "A private memory owned by the first account.",
            "analysis": json.dumps({"mixDuration": 20}),
            "tracks": json.dumps(
                [
                    {
                        "id": sound_id,
                        "role": "bed",
                        "startTime": 0,
                        "sourceOffset": 0,
                        "playDuration": 10,
                        "volume": 0.2,
                    }
                ]
            ),
            "image": (
                io.BytesIO(b"\x89PNG\r\n\x1a\nprivate-test-image"),
                "private.png",
                "image/png",
            ),
            # A forged value must be ignored by the server.
            "userId": "1",
        },
    )
    assert save.status_code == 201
    saved_result = save.get_json()
    memory_id = saved_result["postId"]
    image_path = saved_result["imagePath"]

    # The owner can retrieve the otherwise unguessable uploaded photograph.
    assert client.get(image_path).status_code == 200

    client.post("/logout", data={"csrf_token": current_csrf(client)})
    register_account(
        client,
        display_name="Second User",
        email="second@example.com",
    )

    gallery = client.get("/")
    assert b"First User Memory" not in gallery.data
    assert client.get(f"/memories/{memory_id}").status_code == 404
    assert client.get(image_path).status_code == 404
    assert client.get("/api/memories").get_json()["memories"] == []


def test_csrf_is_required_for_modifying_requests(client):
    """A signed-in cookie alone cannot authorize a cross-site POST."""

    register_account(
        client,
        display_name="CSRF User",
        email="csrf@example.com",
    )
    response = client.post(
        "/api/analyze",
        data={"description": "A long enough memory."},
    )
    assert response.status_code == 400
    assert "expired" in response.get_json()["error"].lower()


def test_analyze_rejects_missing_image_after_authentication(client):
    """Gemini is not called when an authenticated request lacks its image."""

    register_account(
        client,
        display_name="Analysis User",
        email="analysis@example.com",
    )
    token = current_csrf(client)
    response = client.post(
        "/api/analyze",
        data={
            "csrf_token": token,
            "description": "A long enough memory.",
        },
    )
    assert response.status_code == 400
    assert "photograph" in response.get_json()["error"].lower()


def test_save_rejects_missing_title(client):
    """A malformed memory fails before any image or database write."""

    register_account(
        client,
        display_name="Save User",
        email="save@example.com",
    )
    token = current_csrf(client)
    response = client.post(
        "/api/memories",
        data={
            "csrf_token": token,
            "description": "A memory",
            "image": (io.BytesIO(b"image"), "memory.jpg", "image/jpeg"),
        },
    )
    assert response.status_code == 400


def test_public_demo_audio_is_available_only_after_login(client):
    """The tracked demo catalogue has a real playable file behind its URL."""

    assert client.get("/demo/rain.wav").status_code == 302
    register_account(
        client,
        display_name="Audio User",
        email="audio@example.com",
    )
    response = client.get("/demo/rain.wav")
    assert response.status_code == 200
    assert response.mimetype in {"audio/x-wav", "audio/wav"}
    assert response.data.startswith(b"RIFF")


def test_health_check_does_not_require_a_browser_session(client):
    """Hosting systems can verify SQLite health without signing in."""

    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}


def test_missing_runtime_database_is_bootstrapped_from_public_seed(tmp_path):
    """A fresh clone creates private runtime state without setup commands."""

    project_root = Path(__file__).resolve().parents[1]
    runtime_database = tmp_path / "private" / "runtime.db"
    assert not runtime_database.exists()

    app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-session-secret",
            "DATABASE": runtime_database,
            "SEED_DATABASE": project_root / "database" / "seed.db",
            "PUBLIC_FOLDER": project_root / "public",
            "UPLOAD_FOLDER": tmp_path / "uploads",
        }
    )

    assert runtime_database.exists()
    assert app.test_client().get("/healthz").status_code == 200
    with sqlite3.connect(runtime_database) as connection:
        assert connection.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
        assert (
            connection.execute("SELECT COUNT(*) FROM sound_library").fetchone()[0]
            == 4
        )
