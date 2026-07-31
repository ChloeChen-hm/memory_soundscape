"""Build the clean SQLite seed distributed with the Flask application.

The seed contains only schema and demo-audio metadata. It deliberately contains
no accounts, password hashes, memories, API keys, or uploaded photographs.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = PROJECT_ROOT / "database" / "seed.db"

# Keeping schema creation in one explicit script makes the public seed
# reproducible and reviewable. Runtime migrations remain in app/repository.py
# for compatibility with databases created by older local versions.
SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE users (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  display_name TEXT NOT NULL,
  email TEXT UNIQUE,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  password_hash TEXT
);

CREATE TABLE posts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER,
  title TEXT NOT NULL,
  description TEXT,
  image_path TEXT,
  ai_summary TEXT,
  mood TEXT,
  energy REAL,
  mix_duration REAL NOT NULL DEFAULT 30,
  reference_track_id TEXT,
  reference_bpm REAL,
  reference_beat_origin REAL DEFAULT 0,
  mix_notes TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL,
  CHECK (
    image_path IS NOT NULL
    OR (description IS NOT NULL AND length(trim(description)) > 0)
  ),
  CHECK (energy IS NULL OR (energy >= 0 AND energy <= 1)),
  CHECK (mix_duration >= 1 AND mix_duration <= 60)
);

CREATE TABLE sound_library (
  id TEXT PRIMARY KEY,
  duration REAL NOT NULL,
  tags_json TEXT NOT NULL,
  bpm REAL NOT NULL,
  beat_offset REAL NOT NULL,
  beat_times_json TEXT NOT NULL,
  loudness_lufs REAL NOT NULL,
  category TEXT NOT NULL,
  loopable INTEGER NOT NULL DEFAULT 0,
  file_path TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  asset_type TEXT NOT NULL DEFAULT 'sfx',
  genre TEXT,
  has_beat_data INTEGER NOT NULL DEFAULT 1,
  has_loudness_data INTEGER NOT NULL DEFAULT 1,
  CHECK (duration > 0),
  CHECK (bpm > 0),
  CHECK (beat_offset >= 0),
  CHECK (loopable IN (0, 1)),
  CHECK (has_beat_data IN (0, 1)),
  CHECK (has_loudness_data IN (0, 1))
);

CREATE TABLE post_tracks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  post_id INTEGER NOT NULL,
  sound_id TEXT NOT NULL,
  role TEXT NOT NULL,
  start_time REAL NOT NULL DEFAULT 0,
  source_offset REAL NOT NULL DEFAULT 0,
  play_duration REAL NOT NULL,
  volume REAL NOT NULL,
  requested_volume REAL,
  fade_in REAL NOT NULL DEFAULT 0,
  fade_out REAL NOT NULL DEFAULT 0,
  loop INTEGER NOT NULL DEFAULT 0,
  sync_to_beat INTEGER NOT NULL DEFAULT 0,
  reason TEXT,
  track_order INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (post_id) REFERENCES posts(id) ON DELETE CASCADE,
  FOREIGN KEY (sound_id) REFERENCES sound_library(id) ON DELETE RESTRICT,
  UNIQUE (post_id, sound_id),
  CHECK (role IN ('bed', 'texture', 'music', 'accent')),
  CHECK (start_time >= 0),
  CHECK (source_offset >= 0),
  CHECK (play_duration > 0),
  CHECK (volume >= 0 AND volume <= 1),
  CHECK (fade_in >= 0),
  CHECK (fade_out >= 0),
  CHECK (loop IN (0, 1)),
  CHECK (sync_to_beat IN (0, 1))
);

CREATE INDEX idx_posts_user_id ON posts(user_id);
CREATE INDEX idx_posts_created_at ON posts(created_at DESC);
CREATE INDEX idx_post_tracks_post_id ON post_tracks(post_id);
CREATE INDEX idx_post_tracks_sound_id ON post_tracks(sound_id);
CREATE INDEX idx_sound_library_category ON sound_library(category);
CREATE INDEX idx_sound_library_asset_type ON sound_library(asset_type);
CREATE INDEX idx_sound_library_genre ON sound_library(genre);
"""

# Placeholder BPM and loudness numbers satisfy the original table constraints.
# The corresponding flags are false where the values have not been measured, so
# the application does not treat placeholders as analyzed metadata.
DEMO_SOUNDS = (
    {
        "id": "demo-rain",
        "duration": 8.0,
        "tags": ["rain", "rainfall", "weather", "water", "soft", "calm"],
        "bpm": 60.0,
        "loudness_lufs": -24.0,
        "category": "ambience",
        "loopable": 1,
        "file_path": "/demo/rain.wav",
        "asset_type": "sfx",
        "genre": None,
        "has_beat_data": 0,
        "has_loudness_data": 0,
    },
    {
        "id": "demo-waves",
        "duration": 10.0,
        "tags": ["ocean", "sea", "waves", "water", "beach", "nature"],
        "bpm": 60.0,
        "loudness_lufs": -24.0,
        "category": "ambience",
        "loopable": 1,
        "file_path": "/demo/waves.wav",
        "asset_type": "sfx",
        "genre": None,
        "has_beat_data": 0,
        "has_loudness_data": 0,
    },
    {
        "id": "demo-tone",
        "duration": 12.0,
        "tags": ["music", "warm", "reflective", "peaceful", "soft", "pad"],
        "bpm": 60.0,
        "loudness_lufs": -27.0,
        "category": "music",
        "loopable": 1,
        "file_path": "/demo/tone.wav",
        "asset_type": "music",
        "genre": "ambient",
        "has_beat_data": 0,
        "has_loudness_data": 1,
    },
    {
        "id": "demo-chime",
        "duration": 6.0,
        "tags": ["chime", "bell", "bright", "gentle", "accent", "memory"],
        "bpm": 60.0,
        "loudness_lufs": -22.0,
        "category": "accent",
        "loopable": 0,
        "file_path": "/demo/chime.wav",
        "asset_type": "sfx",
        "genre": None,
        "has_beat_data": 0,
        "has_loudness_data": 1,
    },
)


def build_database(output_path: Path, *, force: bool = False) -> None:
    """Create the schema and insert only the four public demo records."""

    output_path = output_path.resolve()
    if output_path.exists():
        if not force:
            raise FileExistsError(f"Refusing to replace existing database: {output_path}")
        output_path.unlink()

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(output_path) as connection:
        connection.executescript(SCHEMA)
        for sound in DEMO_SOUNDS:
            connection.execute(
                """
                INSERT INTO sound_library (
                  id, duration, tags_json, bpm, beat_offset, beat_times_json,
                  loudness_lufs, category, loopable, file_path, asset_type,
                  genre, has_beat_data, has_loudness_data
                ) VALUES (?, ?, ?, ?, 0, '[]', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sound["id"],
                    sound["duration"],
                    json.dumps(sound["tags"]),
                    sound["bpm"],
                    sound["loudness_lufs"],
                    sound["category"],
                    sound["loopable"],
                    sound["file_path"],
                    sound["asset_type"],
                    sound["genre"],
                    sound["has_beat_data"],
                    sound["has_loudness_data"],
                ),
            )
        connection.commit()


def main() -> None:
    """Parse command-line options and produce the distributable seed."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="Path for the new SQLite seed.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Replace an existing seed database.",
    )
    arguments = parser.parse_args()
    build_database(arguments.output, force=arguments.force)
    print(f"Created clean seed database at {arguments.output}")


if __name__ == "__main__":
    main()
