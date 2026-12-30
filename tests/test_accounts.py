"""Tests of password reset and account deletion on both databases."""

import io
import json
import os
import re
import sqlite3
from pathlib import Path

import pytest
from PIL import Image

from app import create_app
from app.database import PostgresConnection
from app.repository import MemoryRepository

ROOT = Path(__file__).resolve().parents[1]
POSTGRES = os.environ.get("TEST_DATABASE_URL")
PASSWORD = "a long password"
SEED = f"file:{ROOT / 'database' / 'seed.db'}?mode=ro&immutable=1"


def fresh_postgres():
    with PostgresConnection(POSTGRES) as database:
        database.execute("DROP SCHEMA public CASCADE")
        database.execute("CREATE SCHEMA public")
        for name in ("001_postgres.sql", "002_sound_library.sql"):
            database.executescript((ROOT / "database/migrations" / name).read_text())
        with sqlite3.connect(SEED, uri=True) as seed:
            seed.row_factory = sqlite3.Row
            for row in seed.execute("SELECT * FROM sound_library"):
                database.execute(
                    f"INSERT INTO sound_library ({', '.join(row.keys())}) "
                    f"VALUES ({', '.join('?' for _ in row.keys())})", tuple(row),
                )
    return POSTGRES


class FakeMail:
    """Collect emails instead of sending them."""

    sent = []
    fail = False

    def __init__(self, host, port, timeout):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def starttls(self, context):
        self.secure = True

    def login(self, username, password):
        assert self.secure

    def send_message(self, message):
        if FakeMail.fail:
            raise OSError("offline")
        FakeMail.sent.append(message)


@pytest.fixture(params=["sqlite", "postgres"])
def site(request, tmp_path, monkeypatch):
    if request.param == "postgres" and not POSTGRES:
        pytest.skip("TEST_DATABASE_URL is not set")
    monkeypatch.setattr("app.accounts.smtplib.SMTP", FakeMail)
    FakeMail.sent, FakeMail.fail = [], False
    return create_app({
        "TESTING": True, "SECRET_KEY": "test", "UPLOAD_FOLDER": tmp_path / "uploads",
        "DATABASE": fresh_postgres() if request.param == "postgres" else tmp_path / "test.db",
        "PUBLIC_BASE_URL": "https://site.example/", "SMTP_HOST": "mail.example",
        "SMTP_USERNAME": "robot", "MAIL_FROM": "robot@site.example",
    })


def post(client, path, **data):
    client.get("/login")
    with client.session_transaction() as session:
        token = session.setdefault("_csrf_token", "token")
    return client.post(path, data=data | {"csrf_token": token})


def join(site, name):
    client = site.test_client()
    assert post(
        client, "/register", display_name=name, email=f"{name}@example.com",
        password=PASSWORD, password_confirmation=PASSWORD,
    ).status_code == 302
    return client


def log_in(client, name, password=PASSWORD):
    return post(client, "/login", email=f"{name}@example.com", password=password).status_code


def save_memory(client):
    image = io.BytesIO()
    Image.new("RGB", (8, 6)).save(image, "JPEG")
    image.seek(0)
    response = post(
        client, "/api/memories", title="Rain", description="Rain",
        analysis=json.dumps({"mixDuration": 20}), image=(image, "p.jpg", "image/jpeg"),
        tracks=json.dumps([{"id": "demo-rain", "role": "bed", "playDuration": 5}]),
    )
    assert response.status_code == 201
    return response.get_json()


def reset_path():
    """Read the link from the latest email."""

    text = FakeMail.sent[-1].get_content()
    return re.search(r"https://site\.example(/reset-password/\S+)", text).group(1)


def test_reset_link_works_once_and_ends_other_sessions(site):
    phone, visitor = join(site, "ann"), site.test_client()
    other = join(site, "ben")
    # The answer must not reveal which addresses have an account.
    known = post(visitor, "/forgot-password", email=" ANN@example.com ")
    unknown = post(visitor, "/forgot-password", email="nobody@example.com")
    assert known.status_code == unknown.status_code == 200
    assert known.data == unknown.data
    assert [message["To"] for message in FakeMail.sent] == ["ann@example.com"]

    path = reset_path()
    with MemoryRepository(site.config["DATABASE"]).connect() as database:
        stored = database.execute("SELECT digest FROM account_tokens").fetchone()["digest"]
    assert stored not in path and path.rsplit("/", 1)[-1] not in stored

    page = visitor.get(path)
    assert page.status_code == 200 and page.headers["Referrer-Policy"] == "no-referrer"
    assert page.headers["Cache-Control"] == "no-store"
    new = "another password"
    assert visitor.post(path, data={"password": new}).status_code == 400
    assert b"do not match" in post(
        visitor, path, password=new, password_confirmation="different one"
    ).data
    assert phone.get("/account").status_code == 200
    assert post(visitor, path, password=new, password_confirmation=new).status_code == 302

    assert phone.get("/account").status_code == 302
    assert other.get("/account").status_code == 200
    assert visitor.get(path).status_code == 400
    assert log_in(visitor, "ann") == 200
    assert log_in(visitor, "ann", new) == 302
    assert visitor.get("/account").status_code == 200


def test_reset_links_expire_are_replaced_and_are_limited(site, monkeypatch):
    join(site, "ann")
    visitor = site.test_client()
    post(visitor, "/forgot-password", email="ann@example.com")
    first = reset_path()
    post(visitor, "/forgot-password", email="ann@example.com")
    second = reset_path()
    assert visitor.get(first).status_code == 400
    assert visitor.get(second).status_code == 200
    with MemoryRepository(site.config["DATABASE"]).connect() as database:
        database.execute("UPDATE account_tokens SET expires = 1")
    assert visitor.get(second).status_code == 400

    for _ in range(3):
        assert post(visitor, "/forgot-password", email="ann@example.com").status_code == 200
    assert len(FakeMail.sent) == 3
    codes = [
        post(visitor, "/forgot-password", email="x@example.com").status_code for _ in range(6)
    ]
    assert codes == [200] * 5 + [429]


def test_failed_email_stays_private_and_missing_settings_switch_resets_off(site, caplog):
    join(site, "ann")
    visitor = site.test_client()
    FakeMail.fail = True
    assert post(visitor, "/forgot-password", email="ann@example.com").status_code == 200
    assert "not sent" in caplog.text and "ann@example.com" not in caplog.text
    assert b"Forgot your password?" in visitor.get("/login").data
    site.config["SMTP_HOST"] = ""
    assert visitor.get("/forgot-password").status_code == 503
    assert b"Forgot your password?" not in visitor.get("/login").data


def test_deleting_an_account_removes_only_its_own_data(site, monkeypatch):
    ann, ben = join(site, "ann"), join(site, "ben")
    tablet = site.test_client()
    assert log_in(tablet, "ann") == 302
    mine, theirs = save_memory(ann), save_memory(ben)
    for client in (ann, ben):
        with client.session_transaction() as session:
            headers = {"X-CSRF-Token": session["_csrf_token"]}
        assert client.post(
            "/api/ratings", headers=headers, json={"id": "demo-rain", "rating": 1}
        ).status_code == 200
    photos = Path(site.config["UPLOAD_FOLDER"])

    assert ann.post("/account/delete", data={"password": PASSWORD}).status_code == 400
    wrong = post(ann, "/account/delete", password="wrong password", confirmation="DELETE")
    assert wrong.status_code == 400 and b"password is incorrect" in wrong.data
    assert post(
        ann, "/account/delete", password=PASSWORD, confirmation="delete"
    ).status_code == 400
    assert ann.get(f"/memories/{mine['postId']}").status_code == 200

    # A storage failure must not stop the deletion, and is retried later.
    def offline(app, name):
        raise OSError("offline")

    with monkeypatch.context() as broken:
        broken.setattr("app.accounts.delete_photo", offline)
        done = post(ann, "/account/delete", password=PASSWORD, confirmation="DELETE")
    assert done.status_code == 302 and "account-deleted" in done.location
    assert len(list(photos.iterdir())) == 2
    result = site.test_cli_runner().invoke(args=["delete-queued-photos"])
    assert "Done" in result.output
    assert [photo.name for photo in photos.iterdir()] == [theirs["imagePath"].split("/")[-1]]

    assert ann.get("/account").status_code == 302
    assert tablet.get("/account").status_code == 302
    assert log_in(site.test_client(), "ann") == 200
    assert ben.get(f"/memories/{theirs['postId']}").status_code == 200
    assert ben.get(theirs["imagePath"]).status_code == 200
    with MemoryRepository(site.config["DATABASE"]).connect() as database:
        for table in ("users", "posts", "post_tracks", "sound_ratings"):
            assert database.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 1
        assert database.execute("SELECT count(*) FROM sound_library").fetchone()[0] == 4


def test_password_guessing_on_the_delete_form_is_limited(site):
    ann = join(site, "ann")
    codes = [
        post(ann, "/account/delete", password="wrong", confirmation="DELETE").status_code
        for _ in range(6)
    ]
    assert codes == [400] * 5 + [429]
    assert ann.get("/account").status_code == 200
