"""SQLite persistence helpers shared by the routes and Gemini service."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path


class MemoryRepository:
    """Read and write memories without coupling SQL to Flask request objects."""

    def __init__(self, database_path: Path):
        # Store an explicit path so tests can substitute a temporary database.
        self.database_path = Path(database_path)

    def connect(self) -> sqlite3.Connection:
        """Open a connection configured for named columns and foreign keys."""

        connection = sqlite3.connect(self.database_path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def initialize_schema(self) -> None:
        """Add account fields to older databases without deleting any data.
        """

        with self.connect() as connection:
            columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(users)").fetchall()
            }
            if "password_hash" not in columns:
                connection.execute(
                    "ALTER TABLE users ADD COLUMN password_hash TEXT"
                )
            connection.commit()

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
        }

    def get_user(self, user_id: int) -> dict | None:
        """Return one account by ID, or None for a stale session."""

        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT id, display_name, email, password_hash, created_at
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
                SELECT id, display_name, email, password_hash, created_at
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
                """,
                (display_name.strip(), normalized_email, password_hash),
            )
            connection.commit()
            user_id = int(cursor.lastrowid)

        # Reading through the normal mapper keeps one user shape everywhere.
        return self.get_user(user_id)

    def update_user_password(self, email: str, password_hash: str) -> bool:
        """Replace one account's password hash from a trusted local command."""

        with self.connect() as connection:
            cursor = connection.execute(
                """
                UPDATE users
                SET password_hash = ?
                WHERE lower(email) = ?
                """,
                (password_hash, email.strip().lower()),
            )
            connection.commit()
            return cursor.rowcount == 1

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
              sound_library.loopable AS library_loopable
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
            return self._memory_from_row(
                row, self._tracks_for_memory(connection, memory_id)
            )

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

    def get_sound_catalog(self) -> list[dict]:
        """Load and normalize the full sound library for candidate search."""

        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM sound_library ORDER BY id"
            ).fetchall()

        catalog = []
        import json

        for row in rows:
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
            memory_id = int(cursor.lastrowid)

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
