"""Add well-rated, openly licensed scene sounds from Freesound.

    export FREESOUND_API_KEY=your-key
    python -m pip install -r requirements-audio.txt
    python scripts/import_freesound.py search     # choose sounds
    python scripts/import_freesound.py download   # fetch and measure them
    python scripts/import_freesound.py apply instance/memory_soundscape.db

Only CC0 and CC BY sounds are chosen. CC BY requires credit, so the author,
license, and source page are stored with every sound and shown in the mixer.
Downloading can be repeated: files that already exist are kept.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import time
import urllib.parse
import urllib.request
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

from analyze_music import integrated_loudness

PROJECT_ROOT = Path(__file__).resolve().parents[1]
AUDIO_FOLDER = PROJECT_ROOT / "public" / "audio"
SELECTION_FILE = PROJECT_ROOT / "data" / "freesound_sounds.json"

# Each entry is a Freesound query and the search tags to store with its results.
SCENES = {
    # Long recordings that carry the background of a mix.
    "ambience": [
        ("ocean waves beach", "ocean sea waves beach water coast summer calm"),
        ("gentle waves shore", "ocean sea waves shore water calm peaceful"),
        ("harbor boats", "harbor boats sea water port travel"),
        ("lake shore lapping", "lake water shore nature calm peaceful"),
        ("river stream", "river stream water nature forest calm"),
        ("waterfall", "waterfall water nature mountain"),
        ("forest birds", "forest birds woods trees nature spring morning"),
        ("birdsong morning garden", "garden birds morning spring nature home"),
        ("crickets night", "night crickets insects summer evening nature countryside"),
        ("jungle rainforest", "jungle rainforest tropical birds insects nature"),
        ("cicadas summer", "summer cicadas insects heat nature"),
        ("frogs pond night", "pond frogs night water nature"),
        ("countryside farm", "farm countryside animals rural village"),
        ("wind trees leaves", "wind trees leaves autumn nature forest"),
        ("wind field grass", "wind field grass meadow nature countryside"),
        ("winter wind snow", "winter wind snow cold storm mountain"),
        ("rain window", "rain rainfall window indoor cozy weather calm"),
        ("rain leaves", "rain rainfall forest leaves nature weather"),
        ("rain city street", "rain city street urban weather traffic"),
        ("thunderstorm rain", "thunder storm rain weather dramatic"),
        ("fireplace crackling", "fire fireplace crackling cozy warm winter home indoor"),
        ("campfire", "campfire fire night camping outdoor warm friends"),
        ("cafe ambience", "cafe coffee people indoor room chatter"),
        ("restaurant ambience", "restaurant dinner people indoor chatter dishes"),
        ("crowd murmur indoor", "crowd people indoor event chatter party"),
        ("party crowd", "party crowd people celebration friends happy"),
        ("street market", "market street people crowd city travel"),
        ("city street ambience", "city street urban traffic people"),
        ("city night distant traffic", "city night traffic distant urban quiet"),
        ("city park", "park city people birds outdoor walk"),
        ("playground children", "playground children play happy park childhood"),
        ("school hallway", "school children hallway students childhood"),
        ("train interior", "train travel journey interior railway"),
        ("train station", "station train travel people announcement"),
        ("subway metro station", "subway metro station city travel underground"),
        ("airport terminal", "airport terminal travel people journey"),
        ("airplane cabin", "airplane plane cabin travel flight"),
        ("car interior driving", "car driving road travel journey interior"),
        ("bus interior", "bus travel city road interior"),
        ("library quiet room", "library quiet indoor room study calm"),
        ("room tone house", "home house room quiet indoor calm"),
        ("kitchen cooking", "kitchen cooking food home family indoor"),
        ("church interior", "church cathedral indoor reverb quiet wedding"),
        ("museum hall", "museum hall indoor people quiet reverb"),
        ("stadium crowd", "stadium sports crowd cheering event excited"),
        ("swimming pool", "pool swimming water children summer"),
        ("amusement park fair", "fair carnival amusement park people fun childhood"),
        ("desert wind", "desert wind dry open lonely"),
        ("temple bells ambience", "temple bells peaceful travel spiritual"),
        ("underwater", "underwater water deep ocean dreamy"),
    ],
    # Quieter detail that sits on top of the background.
    "texture": [
        ("seagulls", "seagulls birds beach sea ocean coast"),
        ("water lapping boat", "water boat lake sea calm"),
        ("footsteps gravel", "footsteps walking gravel path walk outdoor"),
        ("footsteps snow", "footsteps snow walking winter cold"),
        ("footsteps leaves", "footsteps leaves autumn forest walking"),
        ("footsteps sand", "footsteps sand beach walking summer"),
        ("leaves rustling", "leaves rustling trees wind autumn nature"),
        ("rain drops dripping", "rain drops dripping water quiet"),
        ("distant thunder", "thunder distant storm weather"),
        ("wind chimes", "chimes wind garden gentle calm home"),
        ("church bells distant", "bells church distant village wedding town"),
        ("bicycle riding", "bicycle bike riding road childhood outdoor"),
        ("dishes cutlery", "dishes cutlery dinner kitchen restaurant family"),
        ("coffee machine", "coffee cafe machine kitchen morning"),
        ("pages turning book", "book pages reading paper library quiet"),
        ("writing pencil paper", "writing pencil paper study school quiet"),
        ("clock ticking", "clock ticking time quiet home room nostalgic"),
        ("vinyl crackle", "vinyl record crackle nostalgic old warm music"),
        ("film projector", "projector film old nostalgic cinema memory"),
        ("cat purring", "cat purring pet home cozy warm"),
        ("dog panting walking", "dog pet walk home friend"),
        ("horse walking", "horse hooves farm countryside animal"),
        ("bees buzzing", "bees insects summer garden flowers nature"),
        ("children laughing", "children laughing happy childhood play family"),
        ("sizzling pan", "cooking sizzling pan food kitchen family"),
        ("fireworks distant", "fireworks celebration festival night new-year"),
        ("applause", "applause clapping celebration graduation concert event"),
        ("train passing", "train passing railway travel"),
    ],
    # Short single events.
    "accent": [
        ("single bird call", "bird call nature morning forest"),
        ("owl hoot", "owl night forest nature"),
        ("bicycle bell", "bicycle bell street childhood city"),
        ("camera shutter", "camera shutter photo memory travel"),
        ("wine glass clink", "glass clink toast celebration dinner party friends"),
        ("champagne cork pop", "champagne cork celebration party wedding new-year"),
        ("door open close", "door home room arrival"),
        ("shop door bell", "bell door shop cafe town"),
        ("dog bark distant", "dog bark distant pet village"),
        ("rooster", "rooster farm morning countryside village"),
        ("ship horn", "ship horn harbor sea travel"),
        ("train whistle", "train whistle travel railway journey"),
        ("singing bowl", "bowl bell calm meditation peaceful spiritual"),
        ("soft chime", "chime bell gentle magical bright dreamy"),
        ("water splash", "splash water swimming summer play"),
        ("match strike", "match fire candle birthday cozy"),
        ("music box", "music-box childhood nostalgic gentle lullaby"),
        ("school bell", "school bell childhood students"),
        ("wave crash", "wave ocean sea beach crash"),
        ("harp glissando", "harp dreamy magical bright gentle"),
    ],
}
# Fainter recordings are mostly hiss once they are loud enough to hear.
QUIETEST_USABLE = -45.5
LEVEL_TARGET = -24
# Reviewed by title and rejected: these match a query only by name.
REJECTED = set("""
555134 407182 194733 761486 513527 764130 707871
261505 255419 263680 530384 482933 264469 465911
89590 478658 851185 848208 796566 610703 878598
""".split())
DURATIONS = {"ambience": (20, 60), "texture": (5, 30), "accent": (0.8, 8)}
PER_SCENE = {"ambience": 3, "texture": 2, "accent": 2}
# Reject designed, musical, or unpleasant results that match only by name.
UNWANTED = {
    "horror", "scary", "creepy", "scream", "screaming", "gun", "gunshot", "explosion",
    "war", "zombie", "monster", "sci-fi", "spaceship", "glitch", "distortion", "techno",
    "drum", "drums", "beat", "song", "remix", "8-bit", "game-over", "alarm", "siren",
    "toilet", "vomit", "fart", "burp", "dubstep", "ai-generated", "text-to-speech",
}


def api_search(query: str, low: float, high: float) -> list[dict]:
    """Return the best-rated openly licensed matches."""

    parameters = {
        "query": query,
        "filter": (
            f'duration:[{low} TO {high}] license:("Creative Commons 0" OR "Attribution") '
            "num_ratings:[3 TO *] avg_rating:[3.8 TO *]"
        ),
        # Relevance first; the filter already guarantees good ratings.
        "sort": "score",
        "page_size": 25,
        "fields": "id,name,username,license,url,duration,tags,previews,avg_rating,num_ratings,loudness",
    }
    request = urllib.request.Request(
        "https://freesound.org/apiv2/search/?" + urllib.parse.urlencode(parameters),
        headers={"Authorization": f"Token {os.environ['FREESOUND_API_KEY']}"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)["results"]


def open_license(url: str) -> str | None:
    """Name an accepted license, or return None for any other."""

    if "/publicdomain/zero/" in url:
        return "CC0"
    match = re.search(r"/licenses/by/([\d.]+)", url)
    return f"CC BY {match[1]}" if match else None


def search() -> None:
    """Choose varied sounds for every scene and save the list."""

    chosen, authors = {}, Counter()
    for role, scenes in SCENES.items():
        for query, scene_tags in scenes:
            picked, scene_authors = 0, set()
            for item in api_search(query, *DURATIONS[role]):
                tags = {re.sub(r"[^a-z0-9-]", "", tag.lower()) for tag in item["tags"]}
                license_name = open_license(item["license"])
                loudness = item.get("loudness")
                if (
                    not license_name
                    or str(item["id"]) in chosen
                    or str(item["id"]) in REJECTED
                    or tags & UNWANTED
                    or item["username"] in scene_authors
                    or authors[item["username"]] >= 12
                    # Boosting very quiet recordings mostly raises their noise.
                    or (loudness is not None and loudness < (-50 if role == "ambience" else -45))
                ):
                    continue
                chosen[str(item["id"])] = {
                    "title": item["name"], "author": item["username"],
                    "license": license_name, "licenseUrl": item["license"],
                    "sourceUrl": item["url"], "category": role, "scene": query,
                    # Scene tags come first and make the search dependable.
                    "tags": list(dict.fromkeys(
                        scene_tags.split() + sorted(tag for tag in tags if 2 < len(tag) < 25)
                    ))[:30],
                    "preview": item["previews"]["preview-hq-mp3"],
                }
                scene_authors.add(item["username"])
                authors[item["username"]] += 1
                picked += 1
                if picked == PER_SCENE[role]:
                    break
            if picked < PER_SCENE[role]:
                print(f"Only {picked} for {role}: {query}")
            time.sleep(0.2)
    SELECTION_FILE.write_text(json.dumps(chosen, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"Chose {len(chosen)} sounds:", dict(Counter(item["category"] for item in chosen.values())))


def fetch(sound_id: str, item: dict) -> str | None:
    """Download one preview; return an error message or None."""

    target = AUDIO_FOLDER / f"{sound_id}.mp3"
    if target.exists():
        return None
    partial = target.with_suffix(".part")
    for attempt in range(4):
        try:
            with urllib.request.urlopen(item["preview"], timeout=30) as response:
                data = response.read()
            if len(data) != int(response.headers["Content-Length"]):
                raise OSError("incomplete download")
            partial.write_bytes(data)
            partial.rename(target)
            return None
        except OSError as error:
            message = str(error)
            time.sleep(1 + attempt)
    return f"{sound_id}: {message}"


def level(sound_id: str) -> None:
    """Raise a quiet recording to a normal level without clipping it.

    The mixer can only double the volume, which is too little for many field
    recordings. The result is saved over the downloaded copy.
    """

    import numpy as np
    import soundfile

    path = AUDIO_FOLDER / f"{sound_id}.mp3"
    samples, rate = soundfile.read(path, dtype="float32", always_2d=True)
    if len(samples) < rate // 2:
        return
    loudness = integrated_loudness(samples, rate)
    peak = float(np.abs(samples).max())
    if loudness is None or loudness < QUIETEST_USABLE or not peak:
        return
    gain = min(10 ** ((LEVEL_TARGET - loudness) / 20), 0.89 / peak)
    if gain > 1.25:
        soundfile.write(
            path, samples * gain, rate, format="MP3", subtype="MPEG_LAYER_III",
            compression_level=0.0, bitrate_mode="VARIABLE",
        )


def measure(sound_id: str) -> dict:
    """Measure the downloaded audio rather than trusting its description."""

    import numpy as np
    import soundfile

    samples, rate = soundfile.read(
        AUDIO_FOLDER / f"{sound_id}.mp3", dtype="float32", always_2d=True
    )
    level = np.abs(samples).max(axis=1)
    audible = np.flatnonzero(level > 0.003)
    loudness = integrated_loudness(samples, rate) if len(samples) >= rate // 2 else None
    return {
        "duration": round(len(samples) / rate, 3),
        "loudnessLufs": None if loudness is None else round(loudness, 2),
        # Where sound really begins, so an accent is not delayed by silence.
        "leadIn": round(float(audible[0]) / rate, 3) if len(audible) else None,
        "clipped": round(float((level >= 0.999).mean()), 5),
    }


def level_and_measure(sound_id: str) -> dict:
    """Level one file and return its measurements before and after."""

    original = measure(sound_id)["loudnessLufs"]
    level(sound_id)
    return {**measure(sound_id), "originalLufs": original}


def download() -> None:
    """Fetch all chosen sounds, then record their measurements."""

    chosen = json.loads(SELECTION_FILE.read_text(encoding="utf-8"))
    with ThreadPoolExecutor(8) as pool:
        errors = [error for error in pool.map(fetch, chosen, chosen.values()) if error]
    print("\n".join(errors) or "All downloads finished.")
    waiting = [
        sound_id for sound_id, item in chosen.items()
        if "duration" not in item and (AUDIO_FOLDER / f"{sound_id}.mp3").exists()
    ]
    with ProcessPoolExecutor(4) as pool:
        for sound_id, values in zip(waiting, pool.map(level_and_measure, waiting)):
            chosen[sound_id].update(values)
    SELECTION_FILE.write_text(json.dumps(chosen, indent=1, ensure_ascii=False), encoding="utf-8")


def apply(database: Path) -> None:
    """Insert or update every measured sound in one existing database."""

    if not database.is_file():
        raise SystemExit(f"Database not found: {database}")
    chosen = json.loads(SELECTION_FILE.read_text(encoding="utf-8"))
    connection = sqlite3.connect(database)
    added = 0
    with connection:
        for sound_id, item in chosen.items():
            # Skip silent, very faint, and badly distorted recordings.
            faint = item.get("originalLufs") is not None and item["originalLufs"] < QUIETEST_USABLE
            if item.get("leadIn") is None or faint or item["clipped"] > 0.002:
                continue
            connection.execute(
                """
                INSERT INTO sound_library (
                  id, duration, tags_json, bpm, beat_offset, beat_times_json,
                  loudness_lufs, category, loopable, file_path, asset_type,
                  has_beat_data, has_loudness_data,
                  title, author, license, license_url, source_url, lead_in, active
                ) VALUES (?, ?, ?, 120, 0, '[]', ?, ?, ?, ?, 'sfx', 0, ?, ?, ?, ?, ?, ?, ?, 1)
                ON CONFLICT(id) DO UPDATE SET
                  duration = excluded.duration, tags_json = excluded.tags_json,
                  loudness_lufs = excluded.loudness_lufs, category = excluded.category,
                  loopable = excluded.loopable, has_loudness_data = excluded.has_loudness_data,
                  title = excluded.title, author = excluded.author, license = excluded.license,
                  license_url = excluded.license_url, source_url = excluded.source_url,
                  lead_in = excluded.lead_in
                """,
                (
                    sound_id, item["duration"], json.dumps(item["tags"]),
                    item["loudnessLufs"] if item["loudnessLufs"] is not None else -24,
                    item["category"],
                    # The mixer crossfades loops, so any long background can repeat.
                    int(item["category"] == "ambience"),
                    f"/audio/{sound_id}.mp3", int(item["loudnessLufs"] is not None),
                    item["title"], item["author"], item["license"], item["licenseUrl"],
                    item["sourceUrl"], item["leadIn"],
                ),
            )
            added += 1
    connection.close()
    print(f"Added or updated {added} sounds in {database}.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("search")
    commands.add_parser("download")
    commands.add_parser("apply").add_argument("database", type=Path)
    arguments = parser.parse_args()
    if arguments.command == "apply":
        apply(arguments.database)
    else:
        {"search": search, "download": download}[arguments.command]()
