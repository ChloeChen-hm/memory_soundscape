"""SQLite persistence helpers shared by the routes and Gemini service."""

from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path


def is_postgres(database) -> bool:
    """Return whether a database setting is a PostgreSQL address."""

    return str(database).startswith(("postgresql://", "postgres://"))


class MemoryRepository:
    """Read and write memories without coupling SQL to Flask request objects."""

    def __init__(self, database_path: Path):
        # Store an explicit path so tests can substitute a temporary database.
        self.database_url = str(database_path) if is_postgres(database_path) else None
        self.database_path = None if self.database_url else Path(database_path)

    def connect(self) -> sqlite3.Connection:
        """Open a connection configured for named columns and foreign keys."""

        if self.database_url:
            from .database import PostgresConnection

            return PostgresConnection(self.database_url)
        connection = sqlite3.connect(self.database_path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def initialize_schema(self) -> None:
        """Add account fields to older databases without deleting any data.

        The original prototype already had a ``users`` table, but it did not
        store password hashes. SQLite supports adding the nullable column in
        place, so existing users and their memories remain untouched.
        PostgreSQL uses the files in database/migrations instead.
        """

        if self.database_url:
            return

        with self.connect() as connection:
            columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(users)").fetchall()
            }
            if "password_hash" not in columns:
                connection.execute(
                    "ALTER TABLE users ADD COLUMN password_hash TEXT"
                )
            # Raising this number ends every session that began before it.
            if "session_version" not in columns:
                connection.execute(
                    "ALTER TABLE users ADD COLUMN session_version INTEGER NOT NULL DEFAULT 0"
                )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS account_tokens (
                  digest TEXT PRIMARY KEY,
                  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                  purpose TEXT NOT NULL,
                  expires REAL NOT NULL
                )
                """
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS pending_file_deletions (filename TEXT PRIMARY KEY)"
            )
            # Credits, silence before the sound, and whether search may use it.
            # Hidden sounds stay in the table because saved memories need them.
            sound_columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(sound_library)")
            }
            for name, definition in (
                ("title", "TEXT"),
                ("author", "TEXT"),
                ("license", "TEXT"),
                ("license_url", "TEXT"),
                ("source_url", "TEXT"),
                ("lead_in", "REAL NOT NULL DEFAULT 0"),
                ("active", "INTEGER NOT NULL DEFAULT 1"),
                # What Gemini heard; see scripts/describe_music.py.
                ("description", "TEXT"),
                ("energy", "REAL"),
            ):
                if name not in sound_columns:
                    connection.execute(
                        f"ALTER TABLE sound_library ADD COLUMN {name} {definition}"
                    )
            # One opinion per person and sound: 1 for liked, -1 for disliked.
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS sound_ratings (
                  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                  sound_id TEXT NOT NULL REFERENCES sound_library(id) ON DELETE CASCADE,
                  rating INTEGER NOT NULL CHECK (rating IN (-1, 1)),
                  PRIMARY KEY (user_id, sound_id)
                )
                """
            )
            # Stored in SQLite so the limits hold across server processes.
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS rate_events (
                  bucket TEXT NOT NULL,
                  created_at REAL NOT NULL
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_rate_events "
                "ON rate_events(bucket, created_at)"
            )
            connection.commit()

    def count_recent_events(self, bucket: str, window_seconds: int) -> int:
        """Count the events recorded for a bucket inside the time window."""

        with self.connect() as connection:
            return connection.execute(
                "SELECT COUNT(*) FROM rate_events WHERE bucket = ? AND created_at > ?",
                (bucket, time.time() - window_seconds),
            ).fetchone()[0]

    def record_event(self, bucket: str) -> None:
        """Record one event and discard those older than a day."""

        now = time.time()
        with self.connect() as connection:
            connection.execute(
                "DELETE FROM rate_events WHERE created_at < ?", (now - 86400,)
            )
            connection.execute(
                "INSERT INTO rate_events (bucket, created_at) VALUES (?, ?)",
                (bucket, now),
            )

    def clear_events(self, bucket: str) -> None:
        """Forget a bucket's events, for example after a successful login."""

        with self.connect() as connection:
            connection.execute("DELETE FROM rate_events WHERE bucket = ?", (bucket,))

    def rate_sound(self, user_id: int, sound_id: str, rating: int) -> bool:
        """Save an opinion, or remove it with 0. False means an unknown sound."""

        with self.connect() as connection:
            if not connection.execute(
                "SELECT 1 FROM sound_library WHERE id = ?", (sound_id,)
            ).fetchone():
                return False
            if rating:
                connection.execute(
                    "INSERT INTO sound_ratings (user_id, sound_id, rating) "
                    "VALUES (?, ?, ?) "
                    "ON CONFLICT (user_id, sound_id) DO UPDATE SET rating = excluded.rating",
                    (user_id, sound_id, rating),
                )
            else:
                connection.execute(
                    "DELETE FROM sound_ratings WHERE user_id = ? AND sound_id = ?",
                    (user_id, sound_id),
                )
        return True

    def get_ratings(self, user_id: int) -> dict[str, int]:
        """Return one person's opinions by sound ID."""

        with self.connect() as connection:
            return dict(
                connection.execute(
                    "SELECT sound_id, rating FROM sound_ratings WHERE user_id = ?",
                    (user_id,),
                ).fetchall()
            )

    @staticmethod
    def _user_from_row(row: sqlite3.Row | None) -> dict | None:
        """Convert a user row into the small shape stored in request context."""

        if row is None:
            return None
        return {
            "id": int(row["id"]),
            "displayName": row["display_name"],
            "email": row["email"],
            "passwordHash": row["password_hash"],
            "createdAt": row["created_at"],
            "sessionVersion": int(row["session_version"]),
        }

    def get_user(self, user_id: int) -> dict | None:
        """Return one account by ID, or None for a stale session."""

        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT id, display_name, email, password_hash, created_at, session_version
                FROM users
                WHERE id = ?
                """,
                (user_id,),
            ).fetchone()
            return self._user_from_row(row)

    def get_user_by_email(self, email: str) -> dict | None:
        """Look up an account using a case-insensitive normalized email."""

        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT id, display_name, email, password_hash, created_at, session_version
                FROM users
                WHERE lower(email) = ?
                """,
                (email.strip().lower(),),
            ).fetchone()
            return self._user_from_row(row)

    def create_user(
        self,
        *,
        display_name: str,
        email: str,
        password_hash: str,
    ) -> dict:
        """Create a new account and return its session-safe representation."""

        normalized_email = email.strip().lower()
        with self.connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO users (display_name, email, password_hash)
                VALUES (?, ?, ?)
                RETURNING id
                """,
                (display_name.strip(), normalized_email, password_hash),
            )
            user_id = int(cursor.fetchone()["id"])
            connection.commit()

        # Reading through the normal mapper keeps one user shape everywhere.
        return self.get_user(user_id)

    def update_user_password(self, email: str, password_hash: str) -> bool:
        """Replace one account's password hash from a trusted local command."""

        with self.connect() as connection:
            cursor = connection.execute(
                """
                UPDATE users
                SET password_hash = ?, session_version = session_version + 1
                WHERE lower(email) = ?
                """,
                (password_hash, email.strip().lower()),
            )
            connection.commit()
            return cursor.rowcount == 1

    def save_reset_token(self, user_id: int, digest: str, expires: float) -> None:
        """Store a password reset token. It replaces the person's earlier ones."""

        with self.connect() as connection:
            connection.execute(
                "DELETE FROM account_tokens WHERE purpose = 'reset' AND (user_id = ? OR expires < ?)",
                (user_id, time.time()),
            )
            connection.execute(
                "INSERT INTO account_tokens (digest, user_id, purpose, expires) "
                "VALUES (?, ?, 'reset', ?)",
                (digest, user_id, expires),
            )

    def reset_token_user(self, digest: str) -> int | None:
        """Return whose password a valid token may reset."""

        with self.connect() as connection:
            row = connection.execute(
                "SELECT user_id FROM account_tokens "
                "WHERE digest = ? AND purpose = 'reset' AND expires > ?",
                (digest, time.time()),
            ).fetchone()
        return int(row["user_id"]) if row else None

    def use_reset_token(self, digest: str, password_hash: str) -> bool:
        """Change the password and end all sessions, once for each token."""

        with self.connect() as connection:
            # Deleting first means that two simultaneous uses cannot both succeed.
            row = connection.execute(
                "DELETE FROM account_tokens "
                "WHERE digest = ? AND purpose = 'reset' AND expires > ? RETURNING user_id",
                (digest, time.time()),
            ).fetchone()
            if row is None:
                return False
            connection.execute(
                "UPDATE users SET password_hash = ?, session_version = session_version + 1 "
                "WHERE id = ?",
                (password_hash, row["user_id"]),
            )
        return True

    def delete_user(self, user_id: int) -> None:
        """Delete an account with its memories, and queue its photographs."""

        with self.connect() as connection:
            photos = connection.execute(
                "SELECT image_path FROM posts WHERE user_id = ? AND image_path LIKE ?",
                (user_id, "/uploads/%"),
            ).fetchall()
            for photo in photos:
                connection.execute(
                    "INSERT INTO pending_file_deletions (filename) VALUES (?) "
                    "ON CONFLICT DO NOTHING",
                    (photo["image_path"].rsplit("/", 1)[-1],),
                )
            if self.database_url:
                # Records of the first online version, from before the person signed in.
                for table in ("events", "consent_records"):
                    connection.execute(
                        f"DELETE FROM {table} WHERE visitor_id IN "
                        "(SELECT id FROM visitors WHERE user_id = ?)",
                        (user_id,),
                    )
            connection.execute("DELETE FROM posts WHERE user_id = ?", (user_id,))
            # Ratings, tokens, and older activity records go with the account.
            connection.execute("DELETE FROM users WHERE id = ?", (user_id,))

    def queued_photos(self) -> list[str]:
        """Return photographs that still have to be deleted from storage."""

        with self.connect() as connection:
            return [
                row["filename"]
                for row in connection.execute(
                    "SELECT filename FROM pending_file_deletions"
                ).fetchall()
            ]

    def forget_queued_photo(self, filename: str) -> None:
        with self.connect() as connection:
            connection.execute(
                "DELETE FROM pending_file_deletions WHERE filename = ?", (filename,)
            )

    @staticmethod
    def format_date(value: str | None, include_time: bool = False) -> str:
        """Convert SQLite timestamps into readable gallery/detail dates."""

        if not value:
            return ""
        try:
            parsed = datetime.fromisoformat(value.replace(" ", "T"))
            parsed = parsed.replace(tzinfo=timezone.utc)
            if include_time:
                return parsed.strftime("%B %-d, %Y at %-I:%M %p")
            return parsed.strftime("%b %-d, %Y")
        except (TypeError, ValueError):
            # If older data uses an unusual format, display it unchanged.
            return value

    @staticmethod
    def _number(value, fallback=None):
        """Convert nullable SQLite values to finite Python numbers."""

        if value is None:
            return fallback
        try:
            return float(value)
        except (TypeError, ValueError):
            return fallback

    def _track_from_row(self, row: sqlite3.Row) -> dict:
        """Translate one joined track row into the browser's camelCase shape."""

        return {
            "id": str(row["sound_id"]),
            "file": row["file_path"],
            "duration": self._number(row["sound_duration"], 0),
            "bpm": self._number(row["bpm"], 0),
            "beatOffset": self._number(row["beat_offset"], 0),
            "loudnessLufs": self._number(row["loudness_lufs"]),
            "category": row["category"] or "other",
            "title": row["sound_title"],
            "author": row["author"],
            "license": row["license"],
            "sourceUrl": row["source_url"],
            "loopable": bool(row["library_loopable"]),
            "role": row["role"] or "texture",
            "startTime": self._number(row["start_time"], 0),
            "sourceOffset": self._number(row["source_offset"], 0),
            "playDuration": self._number(row["play_duration"], 1),
            "volume": self._number(row["volume"], 0.2),
            "requestedVolume": self._number(row["requested_volume"]),
            "fadeIn": self._number(row["fade_in"], 0),
            "fadeOut": self._number(row["fade_out"], 0),
            "loop": bool(row["loop"]),
            "syncToBeat": bool(row["sync_to_beat"]),
            "reason": row["reason"] or "",
            "trackOrder": int(row["track_order"] or 0),
        }

    def _tracks_for_memory(self, connection: sqlite3.Connection, memory_id: int) -> list[dict]:
        """Load tracks in their saved mixer order, including audio metadata."""

        rows = connection.execute(
            """
            SELECT
              post_tracks.*,
              sound_library.file_path,
              sound_library.duration AS sound_duration,
              sound_library.bpm,
              sound_library.beat_offset,
              sound_library.loudness_lufs,
              sound_library.category,
              sound_library.loopable AS library_loopable,
              sound_library.title AS sound_title,
              sound_library.author,
              sound_library.license,
              sound_library.source_url
            FROM post_tracks
            JOIN sound_library ON sound_library.id = post_tracks.sound_id
            WHERE post_tracks.post_id = ?
            ORDER BY post_tracks.track_order ASC, post_tracks.id ASC
            """,
            (memory_id,),
        ).fetchall()
        return [self._track_from_row(row) for row in rows]

    def _memory_from_row(self, row: sqlite3.Row, tracks: list[dict]) -> dict:
        """Translate a post row into the object consumed by Jinja and JSON."""

        return {
            "id": int(row["id"]),
            "userId": row["user_id"],
            "displayName": row["display_name"] or "Prototype User",
            "title": row["title"] or "Untitled Memory",
            "description": row["description"] or "",
            "imagePath": row["image_path"],
            "summary": row["ai_summary"] or "",
            "mood": row["mood"],
            "energy": self._number(row["energy"]),
            "mixDuration": self._number(row["mix_duration"], 30),
            "referenceTrackId": (
                str(row["reference_track_id"]) if row["reference_track_id"] else None
            ),
            "referenceBpm": self._number(row["reference_bpm"]),
            "referenceBeatOrigin": self._number(row["reference_beat_origin"], 0),
            "mixNotes": row["mix_notes"] or "",
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
            "tracks": tracks,
        }

    def get_all_memories(self, user_id: int) -> list[dict]:
        """Return only one account's memories, newest first."""

        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT posts.*, users.display_name
                FROM posts
                LEFT JOIN users ON users.id = posts.user_id
                WHERE posts.user_id = ?
                ORDER BY posts.created_at DESC, posts.id DESC
                """,
                (user_id,),
            ).fetchall()
            return [
                self._memory_from_row(row, self._tracks_for_memory(connection, row["id"]))
                for row in rows
            ]

    def get_memory(self, memory_id: int, user_id: int) -> dict | None:
        """Return a memory only when it belongs to the requested account."""

        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT posts.*, users.display_name
                FROM posts
                LEFT JOIN users ON users.id = posts.user_id
                WHERE posts.id = ? AND posts.user_id = ?
                """,
                (memory_id, user_id),
            ).fetchone()
            if row is None:
                return None
            tracks = self._tracks_for_memory(connection, memory_id)
        ratings = self.get_ratings(user_id)
        for track in tracks:
            track["rating"] = ratings.get(track["id"], 0)
        return self._memory_from_row(row, tracks)

    def user_owns_media(self, user_id: int, asset_path: str) -> bool:
        """Check whether an uploaded photograph belongs to the current user."""

        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT 1
                FROM posts
                WHERE user_id = ? AND image_path = ?
                LIMIT 1
                """,
                (user_id, asset_path),
            ).fetchone()
            return row is not None

    def get_sound_catalog(self, user_id: int | None = None) -> list[dict]:
        """Load the sounds that search may use.

        With a user ID, sounds that person dislikes are left out and the ones
        they like are marked.
        """

        ratings = self.get_ratings(user_id) if user_id is not None else {}

        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM sound_library WHERE active = 1 ORDER BY id"
            ).fetchall()

        catalog = []
        import json

        for row in rows:
            if ratings.get(str(row["id"])) == -1:
                continue
            # Catalogue arrays are stored as JSON text in SQLite.
            try:
                tags = json.loads(row["tags_json"] or "[]")
            except json.JSONDecodeError:
                tags = []
            try:
                beats = json.loads(row["beat_times_json"] or "[]")
            except json.JSONDecodeError:
                beats = []
            has_beats = bool(row["has_beat_data"])
            has_loudness = bool(row["has_loudness_data"])

            # Placeholder BPM/loudness values are omitted unless the import
            # process marked the corresponding analysis as trustworthy.
            catalog.append(
                {
                    "id": str(row["id"]),
                    "assetType": row["asset_type"] or "sfx",
                    "genre": row["genre"],
                    "duration": float(row["duration"]),
                    "tags": tags if isinstance(tags, list) else [],
                    "bpm": float(row["bpm"]) if has_beats else None,
                    "beatOffset": float(row["beat_offset"]) if has_beats else 0,
                    "beatTimes": [float(beat) for beat in beats] if has_beats else [],
                    "loudnessLufs": (
                        float(row["loudness_lufs"]) if has_loudness else None
                    ),
                    "category": row["category"] or "other",
                    "loopable": bool(row["loopable"]),
                    "hasBeatData": has_beats,
                    "hasLoudnessData": has_loudness,
                    "file": row["file_path"],
                    "title": row["title"],
                    "author": row["author"],
                    "license": row["license"],
                    "sourceUrl": row["source_url"],
                    "leadIn": float(row["lead_in"] or 0),
                    "description": row["description"],
                    "energy": row["energy"],
                    "rating": ratings.get(str(row["id"]), 0),
                }
            )
        return catalog

    def save_memory(
        self,
        *,
        user_id: int,
        title: str,
        description: str | None,
        image_path: str | None,
        analysis: dict,
        tracks: list[dict],
    ) -> int:
        """Insert a memory and its tracks atomically in one transaction."""

        with self.connect() as connection:
            # Insert the parent post before its post_tracks children.
            cursor = connection.execute(
                """
                INSERT INTO posts (
                  user_id, title, description, image_path, ai_summary, mood,
                  energy, mix_duration, reference_track_id, reference_bpm,
                  reference_beat_origin, mix_notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING id
                """,
                (
                    user_id,
                    title,
                    description,
                    image_path,
                    analysis.get("summary"),
                    analysis.get("mood"),
                    analysis.get("energy"),
                    analysis.get("mixDuration") or 30,
                    analysis.get("referenceTrackId"),
                    analysis.get("referenceBpm"),
                    analysis.get("referenceBeatOrigin") or 0,
                    analysis.get("mixNotes"),
                ),
            )
            memory_id = int(cursor.fetchone()["id"])

            for index, track in enumerate(tracks):
                # Persist the user's current mixer settings, not merely the
                # original Gemini suggestion.
                connection.execute(
                    """
                    INSERT INTO post_tracks (
                      post_id, sound_id, role, start_time, source_offset,
                      play_duration, volume, requested_volume, fade_in, fade_out,
                      loop, sync_to_beat, reason, track_order
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        memory_id,
                        str(track.get("id")),
                        track.get("role") or "texture",
                        float(track.get("startTime") or 0),
                        float(track.get("sourceOffset") or 0),
                        float(track.get("playDuration") or 1),
                        float(track.get("volume") or 0.2),
                        track.get("requestedVolume"),
                        float(track.get("fadeIn") or 0),
                        float(track.get("fadeOut") or 0),
                        int(bool(track.get("loop"))),
                        int(bool(track.get("syncToBeat"))),
                        track.get("reason"),
                        index,
                    ),
                )
            # Committing only after every track succeeds prevents partial data.
            connection.commit()
            return memory_id
