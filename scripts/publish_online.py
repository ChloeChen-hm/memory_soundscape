"""Prepare the online database and sound library for the hosted site.

    python scripts/publish_online.py check
    python scripts/publish_online.py backup
    python scripts/publish_online.py sounds
    python scripts/publish_online.py database

Put DATABASE_URL, SUPABASE_URL, and SUPABASE_SERVICE_ROLE_KEY in the private
file .env.online first. The normal app never reads that file, so running it
locally cannot change the online site.

``check`` only reads. ``backup`` copies every online table into
instance/backups. ``sounds`` uploads the active sounds to a PUBLIC storage
bucket and can be repeated. ``database`` makes a backup, adds the new columns
and tables, and copies the sound catalogue. It never changes accounts or
memories. Run ``sounds`` before ``database``.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from app.database import PostgresConnection  # noqa: E402

SOUND_BUCKET = "sounds"
LIBRARY = PROJECT_ROOT / "instance" / "memory_soundscape.db"
MIGRATIONS = {1: "001_postgres.sql", 2: "002_sound_library.sql"}


def load_settings() -> None:
    """Read .env.online without replacing explicit shell variables."""

    path = PROJECT_ROOT / ".env.online"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            key, separator, value = line.strip().partition("=")
            if separator and not key.startswith("#"):
                os.environ.setdefault(key.strip(), value.strip().strip("\"'"))
    missing = [
        name for name in ("DATABASE_URL", "SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY")
        if not os.environ.get(name)
    ]
    if missing:
        raise SystemExit(f"Add these to .env.online first: {', '.join(missing)}")


def active_sounds(library: Path) -> list[dict]:
    """Return the sounds that search may use."""

    with sqlite3.connect(f"file:{library}?mode=ro", uri=True) as connection:
        connection.row_factory = sqlite3.Row
        return [dict(row) for row in connection.execute(
            "SELECT * FROM sound_library WHERE active = 1 ORDER BY id"
        )]


def public_url(file_path: str) -> str:
    base = os.environ["SUPABASE_URL"].rstrip("/")
    return f"{base}/storage/v1/object/public/{SOUND_BUCKET}/{file_path.lstrip('/')}"


def table_names(database) -> list[str]:
    return [row["table_name"] for row in database.execute(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema = current_schema() AND table_type = 'BASE TABLE' ORDER BY 1"
    ).fetchall()]


def versions(database) -> set[int]:
    if "schema_migrations" not in table_names(database):
        return set()
    return {row["version"] for row in database.execute(
        "SELECT version FROM schema_migrations"
    ).fetchall()}


def check() -> None:
    """Show what is online now. This changes nothing."""

    with PostgresConnection(os.environ["DATABASE_URL"]) as database:
        print("Database versions:", sorted(versions(database)) or "none")
        for name in table_names(database):
            count = database.execute(f'SELECT count(*) AS n FROM "{name}"').fetchone()["n"]
            print(f"  {name}: {count}")
    for bucket in storage().list_buckets():
        print(f"Storage bucket {bucket.name}: {'public' if bucket.public else 'private'}")


def backup() -> Path:
    """Save every online table as JSON in the private instance folder."""

    folder = PROJECT_ROOT / "instance" / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"online-{datetime.now():%Y%m%d-%H%M%S-%f}.json"
    with PostgresConnection(os.environ["DATABASE_URL"]) as database:
        # One snapshot keeps the tables consistent with each other.
        database.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        content = {
            name: [dict(row.items()) for row in database.execute(
                f'SELECT * FROM "{name}"'
            ).fetchall()]
            for name in table_names(database)
        }
    # The file holds password hashes, so only this Mac account may read it.
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
        json.dump(content, file, ensure_ascii=False, default=str)
    print(f"Saved {sum(map(len, content.values()))} rows to {path.relative_to(PROJECT_ROOT)}")
    return path


def storage():
    from supabase import create_client

    return create_client(
        os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_ROLE_KEY"]
    ).storage


def upload_sounds(library: Path) -> None:
    """Upload every active sound that is not online yet."""

    client = storage()
    buckets = {bucket.name: bucket for bucket in client.list_buckets()}
    if SOUND_BUCKET not in buckets:
        client.create_bucket(SOUND_BUCKET, options={"public": True})
    elif not buckets[SOUND_BUCKET].public:
        raise SystemExit(f"The bucket {SOUND_BUCKET!r} exists but is private.")
    bucket = client.from_(SOUND_BUCKET)
    files = [sound["file_path"].lstrip("/") for sound in active_sounds(library)]
    online = {}
    for folder in sorted({file.rpartition("/")[0] for file in files}):
        offset = 0
        while page := bucket.list(folder, {"limit": 1000, "offset": offset}):
            for item in page:
                online[f"{folder}/{item['name']}"] = (item.get("metadata") or {}).get("size")
            offset += len(page)
    waiting = [
        file for file in files
        if online.get(file) != (PROJECT_ROOT / "public" / file).stat().st_size
    ]
    print(f"{len(files) - len(waiting)} already online, {len(waiting)} to upload.", flush=True)

    local = threading.local()

    def upload(file: str) -> str | None:
        for attempt in range(5):
            try:
                # Uploads that share one connection all fail when it is dropped.
                if not hasattr(local, "bucket"):
                    local.bucket = storage().from_(SOUND_BUCKET)
                local.bucket.upload(
                    file, (PROJECT_ROOT / "public" / file).read_bytes(),
                    {
                        "content-type": mimetypes.guess_type(file)[0] or "audio/mpeg",
                        "cache-control": "31536000", "upsert": "true",
                    },
                )
                return None
            except Exception as error:  # Any failure is retried, then reported.
                message = f"{file}: {error}"
                if hasattr(local, "bucket"):
                    del local.bucket
                time.sleep(2 * (attempt + 1))
        return message

    failed = []
    with ThreadPoolExecutor(4) as pool:
        for number, message in enumerate(pool.map(upload, waiting), 1):
            if message:
                failed.append(message)
            if number % 50 == 0:
                print(f"  {number} of {len(waiting)}", flush=True)
    if failed:
        raise SystemExit("Not uploaded; run this again:\n" + "\n".join(failed[:10]))
    print("All sounds are online.")


def update_database(library: Path) -> None:
    """Apply missing migrations and publish the catalogue in one transaction."""

    sounds = active_sounds(library)
    if not sounds:
        raise SystemExit("The local library has no active sounds.")
    backup()
    with PostgresConnection(os.environ["DATABASE_URL"]) as database:
        database.execute("SELECT pg_advisory_xact_lock(704251)")
        applied = versions(database)
        for version, name in MIGRATIONS.items():
            if version not in applied:
                database.executescript(
                    (PROJECT_ROOT / "database" / "migrations" / name).read_text(encoding="utf-8")
                )
        # Older sounds stay for the memories that use them, but are not suggested.
        database.execute("UPDATE sound_library SET active = 0")
        columns = [name for name in sounds[0] if name != "created_at"]
        updates = ", ".join(f"{name} = excluded.{name}" for name in columns if name != "id")
        statement = (
            f"INSERT INTO sound_library ({', '.join(columns)}) "
            f"VALUES ({', '.join('?' for _ in columns)}) "
            f"ON CONFLICT (id) DO UPDATE SET {updates}"
        )
        for sound in sounds:
            sound["file_path"] = public_url(sound["file_path"])
            database.execute(statement, tuple(sound[name] for name in columns))
    print(f"The online catalogue now offers {len(sounds)} sounds.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["check", "backup", "sounds", "database"])
    parser.add_argument("--library", type=Path, default=LIBRARY)
    arguments = parser.parse_args()
    load_settings()
    if arguments.command == "check":
        check()
    elif arguments.command == "backup":
        backup()
    elif arguments.command == "sounds":
        upload_sounds(arguments.library)
    else:
        update_database(arguments.library)
