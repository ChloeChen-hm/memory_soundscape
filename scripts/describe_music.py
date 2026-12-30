"""Have Gemini listen to the active music and describe what it hears.

    python scripts/describe_music.py listen instance/memory_soundscape.db
    python scripts/describe_music.py apply instance/memory_soundscape.db

Genres say little about mood, so ``listen`` sends a small mono copy of each
track to Gemini and saves its answers in data/music_descriptions.json. It uses
your Gemini quota, at a pace that fits the free tier. It can be stopped and
repeated: described tracks are skipped. ``apply`` stores the results and hides
unsuitable tracks. Back up the database first.

Only music is sent. In a trial, gemini-3.1-flash-lite described music well but
often misheard short effects (a seagull as a goose), so effects keep the tags
written by people.

Needs requirements-audio.txt and GEMINI_API_KEY in the environment or .env.local.
"""

from __future__ import annotations

import argparse
import base64
import importlib.util
import io
import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
OUTPUT_FILE = PROJECT_ROOT / "data" / "music_descriptions.json"
# Several tracks in one request made Gemini blur similar ones together.
BATCH_SIZE = 1
# Interviews and adverts are in the music collection, but are not music.
SPEECH = re.compile(r"\b(speaks?|speaking|speech|talks|talking|interview|monologue|spoken|podcast|narrat\w+|tells a story)\b", re.I)
SAMPLE_RATE = 16000
SECONDS_BETWEEN_REQUESTS = 4.5

PROMPT = """You are cataloguing sounds for an app that turns personal memories into gentle
soundscapes. Listen to each numbered recording and describe only what you hear.
- description: one sentence of at most 20 words.
- tags: 6 to 12 lowercase words for the sound sources, place, instruments, and mood.
- energy: 0 (very calm) to 1 (very intense).
- vocals: true if singing, rapping, or clearly understandable speech is prominent.
- suitability: 1 to 5. 5 is pleasant and clearly evokes a place or mood. 3 is usable.
  1 is harsh, badly recorded, disturbing, or would spoil a personal memory."""

SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {
            "number": {"type": "INTEGER"},
            "description": {"type": "STRING"},
            "tags": {"type": "ARRAY", "items": {"type": "STRING"}},
            "energy": {"type": "NUMBER"},
            "vocals": {"type": "BOOLEAN"},
            "suitability": {"type": "INTEGER"},
        },
        "required": ["number", "description", "tags", "energy", "vocals", "suitability"],
    },
}


class QuotaReached(RuntimeError):
    """Gemini refused more requests, so the remaining work must wait."""


def small_copy(path: Path) -> str:
    """Return up to 30 seconds as a small mono MP3 in base64."""

    import numpy as np
    import soundfile

    samples, rate = soundfile.read(path, dtype="float32", always_2d=True, frames=30 * 48000)
    mono = samples.mean(axis=1)[: 30 * rate]
    # Pad to whole seconds so that both transform lengths are exact.
    seconds = -(-len(mono) // rate)
    spectrum = np.fft.rfft(np.pad(mono, (0, seconds * rate - len(mono))))
    length = seconds * SAMPLE_RATE
    small = np.fft.irfft(spectrum[: length // 2 + 1], length) * (length / (seconds * rate))
    buffer = io.BytesIO()
    soundfile.write(buffer, small.clip(-1, 1), SAMPLE_RATE, format="MP3", subtype="MPEG_LAYER_III")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def describe(batch: list[tuple[str, str]]) -> dict[str, dict]:
    """Ask Gemini about one small batch of (sound ID, file path) pairs."""

    parts = [{"text": PROMPT}]
    for number, (_, file) in enumerate(batch, 1):
        parts.append({"text": f"Recording {number}:"})
        parts.append({"inline_data": {
            "mime_type": "audio/mp3", "data": small_copy(PROJECT_ROOT / "public" / file.lstrip("/")),
        }})
    model = os.environ.get("GEMINI_MODEL") or "gemini-3.1-flash-lite"
    request = urllib.request.Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        data=json.dumps({
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "responseMimeType": "application/json", "responseSchema": SCHEMA, "temperature": 0.2,
            },
        }).encode(),
        headers={"Content-Type": "application/json", "x-goog-api-key": os.environ["GEMINI_API_KEY"]},
    )
    for attempt in range(5):
        try:
            with urllib.request.urlopen(request, timeout=90) as response:
                reply = json.load(response)
            text = "".join(p.get("text", "") for p in reply["candidates"][0]["content"]["parts"])
            answers = {item["number"]: item for item in json.loads(text)}
            # Accept a batch only when every recording has its own answer.
            if set(answers) != set(range(1, len(batch) + 1)):
                raise ValueError("incomplete answer")
            return {
                sound_id: {key: value for key, value in answers[number].items() if key != "number"}
                for number, (sound_id, _) in enumerate(batch, 1)
            }
        except urllib.error.HTTPError as error:
            message = error.read().decode(errors="replace")
            if error.code == 429 and ("PerDay" in message or attempt == 4):
                raise QuotaReached(message[:400]) from error
            if error.code not in {429, 500, 502, 503, 504}:
                raise RuntimeError(f"Gemini error {error.code}: {message[:300]}") from error
            time.sleep(15 if error.code == 429 else 3 * (attempt + 1))
        except (OSError, ValueError, KeyError, IndexError):
            time.sleep(2 * (attempt + 1))
    return {}


def listen(database: Path, limit: int | None) -> None:
    """Describe every active track that has no saved description yet."""

    # Load this one file directly, because importing the app needs Flask.
    location = importlib.util.spec_from_file_location("config", PROJECT_ROOT / "app" / "config.py")
    config = importlib.util.module_from_spec(location)
    location.loader.exec_module(config)
    config.load_environment()
    done = json.loads(OUTPUT_FILE.read_text(encoding="utf-8")) if OUTPUT_FILE.exists() else {}
    connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    waiting = [
        (row[0], row[1]) for row in connection.execute(
            "SELECT id, file_path FROM sound_library "
            "WHERE active = 1 AND asset_type = 'music' ORDER BY id"
        ) if row[0] not in done
    ][:limit]
    connection.close()
    batches = [waiting[i:i + BATCH_SIZE] for i in range(0, len(waiting), BATCH_SIZE)]
    lock, stopped = threading.Lock(), threading.Event()
    pace, next_start = threading.Lock(), [time.monotonic()]

    def work(batch) -> None:
        with pace:
            time.sleep(max(0, next_start[0] - time.monotonic()))
            next_start[0] = time.monotonic() + SECONDS_BETWEEN_REQUESTS
        if stopped.is_set():
            return
        try:
            answers = describe(batch)
        except RuntimeError as error:
            if not stopped.is_set():
                print(f"Stopped: {error}")
            stopped.set()
            return
        with lock:
            done.update(answers)
            partial = OUTPUT_FILE.with_suffix(".tmp")
            partial.write_text(json.dumps(done, indent=1, ensure_ascii=False), encoding="utf-8")
            partial.replace(OUTPUT_FILE)

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(work, batches))
    print(f"Described {sum(sound_id in done for sound_id, _ in waiting)} of {len(waiting)} tracks.")


def apply(database: Path) -> None:
    """Replace guessed moods with what Gemini heard and hide poor fits."""

    if not database.is_file():
        raise SystemExit(f"Database not found: {database}")
    answers = json.loads(OUTPUT_FILE.read_text(encoding="utf-8"))
    connection = sqlite3.connect(database)
    columns = {row[1] for row in connection.execute("PRAGMA table_info(sound_library)")}
    if not {"description", "energy", "active"} <= columns:
        raise SystemExit("Start the app once to upgrade this database, then try again.")
    hidden = 0
    with connection:
        for sound_id, item in answers.items():
            row = connection.execute(
                "SELECT genre FROM sound_library WHERE id = ? AND asset_type = 'music'",
                (sound_id,),
            ).fetchone()
            if not row:
                continue
            heard = [
                re.sub(r"[^a-z0-9]+", "-", tag.lower()).strip("-") for tag in item["tags"]
            ]
            genres = [
                re.sub(r"[^a-z0-9]+", "-", part.lower()).strip("-")
                for part in (row[0] or "").split(",")
            ]
            # The recording decides this, because the original data is unreliable.
            singing = "vocals" if item["vocals"] else "instrumental"
            tags = [
                tag for tag in dict.fromkeys(["music", *heard, *genres])
                if tag and tag not in {"vocals", "instrumental"}
            ] + [singing]
            suitable = item["suitability"] >= 3 and not (
                item["vocals"] and SPEECH.search(item["description"])
            )
            hidden += not suitable
            connection.execute(
                "UPDATE sound_library SET description = ?, energy = ?, tags_json = ?, active = ? "
                "WHERE id = ?",
                (
                    item["description"].strip()[:200], min(1, max(0, float(item["energy"]))),
                    json.dumps(tags), int(suitable), sound_id,
                ),
            )
    connection.close()
    print(f"Updated {len(answers)} tracks and hid {hidden} of them.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    listen_parser = commands.add_parser("listen")
    listen_parser.add_argument("database", type=Path)
    listen_parser.add_argument("--limit", type=int, help="Describe at most this many tracks.")
    commands.add_parser("apply").add_argument("database", type=Path)
    arguments = parser.parse_args()
    if arguments.command == "apply":
        apply(arguments.database)
    else:
        listen(arguments.database, arguments.limit)
