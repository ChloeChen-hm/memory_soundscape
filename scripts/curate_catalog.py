"""Improve the original catalogue without deleting anything.

    export FREESOUND_API_KEY=your-key
    python scripts/curate_catalog.py instance/memory_soundscape.db ../raw_tracks.csv

- Hides sounds that do not suit a memory (active = 0). Saved memories that use
  them still play. To restore one: UPDATE sound_library SET active = 1 WHERE id = ...
- Gives the remaining original effects a useful category.
- Adds mood tags to music, plus titles, authors, and licenses.

Start the app once first, so the database has the needed columns.
"""

from __future__ import annotations

import csv
import json
import os
import sqlite3
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ORIGINAL_EFFECTS = Path(__file__).resolve().parents[1] / "data" / "sounds.csv"

# The original effects worth keeping. The rest are synth hits, horror drones,
# drum loops, and near-silent clips.
KEPT_EFFECTS = {
    "ambience": ["37228", "29558", "27693", "35488", "37336", "52413", "30835"],
    "texture": ["34690", "36900", "36899", "36898", "45388", "33521", "33520", "26922", "31772"],
    "accent": ["29691", "29690", "36340"],
}

# Genres that compete with a gentle soundscape or are not music at all.
HIDDEN_GENRES = {
    "noise", "rap", "hip-hop", "nerdcore", "alternative hip-hop", "punk", "hardcore",
    "post-punk", "metal", "black-metal", "death-metal", "grindcore", "thrash", "sludge",
    "no wave", "power-pop", "garage", "psych-rock", "loud-rock", "noise-rock", "industrial",
    "breakcore", "breakbeat", "audio collage", "sound collage", "sound poetry", "sound art",
    "musique concrete", "electroacoustic", "field recordings", "unclassifiable",
    "avant-garde", "experimental", "improv", "drone", "novelty", "holiday", "spoken",
    "spoken word", "spoken weird", "comedy", "radio", "radio art", "poetry", "interview",
    "chiptune", "chip music", "glitch", "goth", "deep funk",
}
# These stay even when a hidden genre is also listed.
ALWAYS_KEPT_GENRES = {"ambient", "new age", "soundtrack", "minimalism"}

GENRE_MOODS = {
    "ambient": "calm peaceful dreamy atmosphere reflective",
    "new age": "calm peaceful relaxing gentle",
    "soundtrack": "cinematic emotional reflective atmosphere",
    "instrumental": "instrumental reflective",
    "minimalism": "calm minimal reflective",
    "folk": "warm acoustic gentle nostalgic guitar",
    "singer-songwriter": "warm acoustic intimate",
    "freak-folk": "acoustic playful",
    "classical": "elegant emotional orchestra",
    "chamber music": "elegant strings gentle",
    "piano": "piano gentle reflective",
    "jazz": "warm cafe evening city",
    "blues": "warm evening nostalgic guitar",
    "country": "warm acoustic countryside",
    "international": "travel world",
    "latin": "warm travel happy dance",
    "latin america": "warm travel happy",
    "balkan": "travel lively celebration",
    "europe": "travel world",
    "asia-far east": "travel world",
    "kid-friendly": "playful childhood happy",
    "post-rock": "cinematic dreamy emotional",
    "shoegaze": "dreamy",
    "pop": "happy bright upbeat",
    "synth pop": "bright upbeat nostalgic night",
    "electronic": "modern night city",
    "techno": "dance party energetic night",
    "house": "dance party energetic night",
    "dance": "dance party happy energetic",
    "disco": "dance party happy",
    "hip-hop beats": "groove city urban",
    "downtempo": "calm evening groove",
    "trip-hop": "night groove city",
    "chill-out": "calm relaxing evening",
    "lo-fi": "nostalgic warm",
    "rock": "energetic",
    "indie-rock": "energetic youthful",
    "surf": "beach summer sunny",
    "reggae - dub": "summer warm relaxed",
}


def music_tags(genre: str, instrumental: bool, bpm: float | None, loudness: float) -> list[str]:
    """Combine genres with moods and measured energy."""

    genres = [part.strip().lower() for part in genre.split(",") if part.strip()]
    tags = ["music"]
    for name in genres:
        tags.append(name.replace(" - ", "-").replace(" ", "-"))
        tags.extend(GENRE_MOODS.get(name, "").split())
    if instrumental:
        tags.append("instrumental")
    if bpm:
        tags.append("slow" if bpm < 90 else "fast" if bpm > 130 else "medium-tempo")
    if loudness < -18:
        tags.extend(["quiet", "soft"])
    elif loudness > -10:
        tags.append("energetic")
    return list(dict.fromkeys(tags))


def freesound_credits(ids: list[str]) -> dict[str, dict]:
    """Look up the title, author, and license of the original effects."""

    credits = {}
    for start in range(0, len(ids), 40):
        parameters = {
            "query": "",
            "filter": f"id:({' OR '.join(ids[start:start + 40])})",
            "page_size": 50,
            "fields": "id,name,username,license,url",
        }
        request = urllib.request.Request(
            "https://freesound.org/apiv2/search/?" + urllib.parse.urlencode(parameters),
            headers={"Authorization": f"Token {os.environ['FREESOUND_API_KEY']}"},
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            for item in json.load(response)["results"]:
                credits[str(item["id"])] = item
    return credits


def license_name(url: str) -> str:
    """Turn a Creative Commons address into a short name."""

    if "/zero/" in url or "publicdomain" in url:
        return "CC0" if "/zero/" in url else "Public Domain"
    parts = url.rstrip("/").split("/licenses/")
    if len(parts) == 2:
        fields = parts[1].split("/")
        return f"CC {fields[0].upper()} {fields[1] if len(fields) > 1 else ''}".strip()
    return "Sampling+" if "sampling" in url else "See source"


def main(database: str, tracks_csv: str) -> None:
    connection = sqlite3.connect(f"file:{database}?mode=rw", uri=True)
    connection.row_factory = sqlite3.Row
    kept = {sound_id: role for role, ids in KEPT_EFFECTS.items() for sound_id in ids}
    # The first import is listed in this file, unlike later additions.
    with open(ORIGINAL_EFFECTS, encoding="utf-8-sig") as file:
        originals = [row["id"] for row in csv.DictReader(file)]
    credits = freesound_credits(originals)
    csv.field_size_limit(10**9)
    with open(tracks_csv, encoding="utf-8") as file:
        tracks = {row["track_id"]: row for row in csv.DictReader(file)}

    with connection:
        for sound_id in originals:
            item = credits.get(sound_id)
            connection.execute(
                """
                UPDATE sound_library SET active = ?, category = COALESCE(?, category),
                  loopable = CASE WHEN ? = 'ambience' THEN 1 ELSE loopable END,
                  title = ?, author = ?, license = ?, license_url = ?, source_url = ?
                WHERE id = ?
                """,
                (
                    int(sound_id in kept), kept.get(sound_id), kept.get(sound_id),
                    *((item["name"], item["username"], license_name(item["license"]),
                       item["license"], item["url"]) if item else (None,) * 5),
                    sound_id,
                ),
            )
        for row in connection.execute(
            "SELECT * FROM sound_library WHERE asset_type = 'music' AND id LIKE 'music:%'"
        ).fetchall():
            track = tracks[row["id"].split(":")[1]]
            genres = {part.strip().lower() for part in (row["genre"] or "").split(",")}
            hidden = (
                bool(genres & HIDDEN_GENRES) and not genres & ALWAYS_KEPT_GENRES
            ) or track["track_explicit"] in {"Radio-Unsafe", "Adults-Only"}
            instrumental = track["track_instrumental"] == "1" or "instrumental" in genres
            tags = music_tags(
                row["genre"] or "", instrumental,
                row["bpm"] if row["has_beat_data"] else None, row["loudness_lufs"],
            )
            connection.execute(
                """
                UPDATE sound_library SET active = ?, tags_json = ?, title = ?, author = ?,
                  license = ?, license_url = ?, source_url = ? WHERE id = ?
                """,
                (
                    int(not hidden), json.dumps(tags), track["track_title"],
                    track["artist_name"], license_name(track["license_url"]),
                    track["license_url"], track["track_url"], row["id"],
                ),
            )
    for row in connection.execute(
        "SELECT asset_type, category, active, COUNT(*) AS total FROM sound_library "
        "WHERE category IN ('ambience', 'texture', 'accent', 'music') "
        "GROUP BY 1, 2, 3 ORDER BY 3 DESC, 1, 2"
    ):
        print(dict(row))
    connection.close()


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2])
