"""Tests of the online database.

They run only when TEST_DATABASE_URL names a disposable PostgreSQL database.
Never use the address of the real site: these tests delete its tables.
"""

import importlib.util
import io
import json
import os
import sqlite3
from pathlib import Path

import pytest
from PIL import Image

from app import create_app
from app.database import PostgresConnection

ROOT = Path(__file__).resolve().parents[1]
URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL is not set")


class FakeBucket:
    """Keep photographs in memory instead of Supabase."""

    def __init__(self):
        self.files = {}

    def upload(self, name, data, file_options=None):
        self.files[name] = data

    def download(self, name):
        return self.files[name]

    def remove(self, names):
        for name in names:
            self.files.pop(name, None)


@pytest.fixture()
def publisher(tmp_path, monkeypatch):
    path = ROOT / "scripts" / "publish_online.py"
    location = importlib.util.spec_from_file_location("publish_online", path)
    script = importlib.util.module_from_spec(location)
    location.loader.exec_module(script)
    # Backups of the test database belong in the temporary folder.
    (tmp_path / "database").symlink_to(ROOT / "database")
    monkeypatch.setattr(script, "PROJECT_ROOT", tmp_path)
    monkeypatch.setenv("DATABASE_URL", URL)
    monkeypatch.setenv("SUPABASE_URL", "https://project.supabase.co")
    return script


@pytest.fixture()
def library(tmp_path):
    """Build a local library with one hidden and three active sounds."""

    path = tmp_path / "library.db"
    with sqlite3.connect(f"file:{ROOT / 'database' / 'seed.db'}?mode=ro&immutable=1", uri=True) as seed:
        with sqlite3.connect(path) as target:
            seed.backup(target)
    create_app({"SECRET_KEY": "test", "DATABASE": path})
    with sqlite3.connect(path) as target:
        target.execute("UPDATE sound_library SET id = 'new-' || id, file_path = '/audio/' || id")
        target.execute("UPDATE sound_library SET active = 0 WHERE id = 'new-demo-chime'")
    return path


@pytest.fixture()
def old_site(publisher):
    """Recreate the first online version with one account and one memory."""

    with PostgresConnection(URL) as database:
        names = ", ".join(f'"{name}"' for name in publisher.table_names(database))
        if names:
            database.execute(f"DROP TABLE {names} CASCADE")
        database.executescript((ROOT / "database/migrations/001_postgres.sql").read_text())
        with sqlite3.connect(f"file:{ROOT / 'database' / 'seed.db'}?mode=ro&immutable=1", uri=True) as seed:
            seed.row_factory = sqlite3.Row
            for row in seed.execute("SELECT * FROM sound_library"):
                database.execute(
                    f"INSERT INTO sound_library ({', '.join(row.keys())}) "
                    f"VALUES ({', '.join('?' for _ in row.keys())})", tuple(row),
                )
        database.execute(
            "INSERT INTO users (display_name, email, password_hash) VALUES (?, ?, ?)",
            ("Early User", "early@example.com", "unused"),
        )
        database.execute(
            "INSERT INTO posts (user_id, title, description) VALUES (1, 'Old memory', 'Rain')"
        )
        database.execute(
            "INSERT INTO post_tracks (post_id, sound_id, role, play_duration, volume) "
            "VALUES (1, 'demo-rain', 'bed', 10, 0.2)"
        )


def test_update_keeps_accounts_and_the_new_site_works(
    publisher, library, old_site, tmp_path, monkeypatch
):
    # Repeating the update must be safe.
    publisher.update_database(library)
    publisher.update_database(library)
    backups = sorted((tmp_path / "instance" / "backups").glob("online-*.json"))
    assert json.loads(backups[0].read_text())["posts"][0]["title"] == "Old memory"
    assert backups[0].stat().st_mode & 0o077 == 0

    bucket = FakeBucket()
    monkeypatch.setattr("app.storage.bucket", lambda app: bucket)
    app = create_app({
        "TESTING": True, "SECRET_KEY": "test", "DATABASE": URL,
        "SUPABASE_URL": "https://project.supabase.co", "LOGIN_FAILURE_LIMIT": 2,
    })
    client = app.test_client()
    assert client.get("/healthz").get_json() == {"status": "ok"}

    def token():
        with client.session_transaction() as session:
            return session.setdefault("_csrf_token", "token")

    # The earlier account still has its memory and its original sound.
    with client.session_transaction() as session:
        session["user_id"] = 1
    old = client.get("/api/memories").get_json()["memories"][0]
    assert old["title"] == "Old memory" and old["tracks"][0]["file"] == "/demo/rain.wav"
    assert client.get("/memories/1").status_code == 200
    client.post("/logout", data={"csrf_token": token()})

    account = {
        "display_name": "New User", "email": "new@example.com",
        "password": "a long password", "password_confirmation": "a long password",
    }
    assert client.post("/register", data=account | {"csrf_token": token()}).status_code == 302
    headers = {"X-CSRF-Token": token()}
    swap = client.post("/api/alternatives", headers=headers, json={
        "track": {"id": "new-demo-rain", "role": "bed", "volume": 0.2}, "mixDuration": 20,
    }).get_json()["tracks"]
    assert [track["id"] for track in swap] == ["new-demo-waves"]
    assert swap[0]["file"].startswith(
        "https://project.supabase.co/storage/v1/object/public/sounds/audio/"
    )
    for rating in (1, -1):
        assert client.post(
            "/api/ratings", headers=headers, json={"id": "new-demo-waves", "rating": rating}
        ).status_code == 200

    image = io.BytesIO()
    Image.new("RGB", (8, 6)).save(image, "PNG")
    image.seek(0)
    saved = client.post("/api/memories", data={
        "csrf_token": token(), "title": "100% rain?", "description": "Rain",
        "analysis": json.dumps({"mixDuration": 20}), "tracks": json.dumps(swap),
        "image": (image, "photo.png", "image/png"),
    })
    assert saved.status_code == 201, saved.get_json()
    result = saved.get_json()
    memory = client.get("/api/memories").get_json()["memories"][0]
    assert memory["title"] == "100% rain?" and len(bucket.files) == 1
    page = client.get(f"/memories/{result['postId']}")
    assert page.status_code == 200 and '"rating": -1' in page.get_data(as_text=True)
    assert client.get(result["imagePath"]).mimetype == "image/jpeg"

    # Another account can open neither the memory nor its photograph.
    client.post("/logout", data={"csrf_token": token()})
    with client.session_transaction() as session:
        session["user_id"] = 1
    assert client.get(f"/memories/{result['postId']}").status_code == 404
    assert client.get(result["imagePath"]).status_code == 404
    client.post("/logout", data={"csrf_token": token()})

    codes = [client.post("/login", data={
        "csrf_token": token(), "email": "new@example.com", "password": "wrong password",
    }).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
