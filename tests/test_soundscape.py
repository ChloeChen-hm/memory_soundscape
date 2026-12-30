"""Tests for candidate search, fallback planning, and mix validation."""

import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest

from app.soundscape import (
    fallback_plan,
    find_alternatives,
    is_music,
    search_candidates,
    validate_mix_plan,
)


def sound(sound_id, *, kind="sfx", duration=20.0, beats=None, bpm=None, **extra):
    """Build one catalogue entry with only the interesting fields."""

    return {
        "id": sound_id,
        "file": f"/audio/{sound_id}.mp3",
        "assetType": kind,
        "genre": None,
        "duration": duration,
        "tags": ["music", "folk"] if kind == "music" else ["wind"],
        "bpm": bpm,
        "beatOffset": beats[0] if beats else 0,
        "beatTimes": beats or [],
        "loudnessLufs": None,
        "category": "music" if kind == "music" else "wind",
        "loopable": False,
        "hasBeatData": bool(beats),
        "hasLoudnessData": False,
    } | extra


def validate(plan, catalog, target=30):
    return validate_mix_plan(
        plan, full_catalog=catalog, candidates=catalog, target_duration=target
    )


def test_music_request_still_returns_mostly_sound_effects():
    catalog = [sound(f"m{i}", kind="music") for i in range(100)]
    catalog += [sound(f"s{i}") for i in range(30)]
    found = search_candidates(
        catalog, search_tags=["folk"], preferred_categories=["music"],
        target_duration=30, target_bpm=0,
    )
    assert len(found) == 24
    assert sum(is_music(item) for item in found) == 8


@pytest.mark.parametrize("plan", [None, {}, {"tracks": "bad"}, {"tracks": [None, {"id": "x"}]}])
def test_unusable_plans_become_a_complete_mix(plan):
    catalog = [sound("m1", kind="music"), sound("m2", kind="music")]
    catalog += [sound(f"s{i}") for i in range(3)]
    tracks = validate(plan, catalog)["tracks"]
    assert len(tracks) == 3
    assert sum(track["role"] == "music" for track in tracks) == 1


def test_music_only_candidates_do_not_recurse_forever():
    catalog = [sound(f"m{i}", kind="music") for i in range(24)]
    result = validate(fallback_plan(catalog, 30), catalog)
    assert [track["role"] for track in result["tracks"]] == ["music"]


def test_mislabelled_second_music_track_is_dropped():
    catalog = [sound("m1", kind="music"), sound("m2", kind="music")]
    catalog += [sound("s1"), sound("s2")]
    plan = {"tracks": [
        {"id": "m1", "role": "bed"}, {"id": "m2", "role": "texture"},
        {"id": "s1", "role": "bed"}, {"id": "s2", "role": "texture"},
    ]}
    assert [track["id"] for track in validate(plan, catalog)["tracks"]] == ["m1", "s1", "s2"]


def test_synchronized_layers_share_the_reference_beat_grid():
    catalog = [
        sound("m1", kind="music", bpm=120, beats=[0.2 + i * 0.5 for i in range(38)]),
        sound("s1", bpm=100, beats=[0.1 + i * 0.6 for i in range(30)]),
        sound("s2"),
    ]
    plan = {"mixDuration": 30, "referenceTrackId": "m1", "tracks": [
        {"id": "m1", "role": "music", "startTime": 1.3, "sourceOffset": 0.9, "syncToBeat": True},
        {"id": "s1", "role": "accent", "startTime": 5.1, "sourceOffset": 0, "syncToBeat": True},
        {"id": "s2", "role": "bed", "startTime": 0.37, "syncToBeat": True},
    ]}
    result = validate(plan, catalog)
    music, accent, bed = result["tracks"]
    assert music["startTime"] == 1.3
    assert music["sourceOffset"] == 0.7
    assert accent["sourceOffset"] == 0.1
    # A whole number of 0.5-second music beats separates the two layers.
    assert (accent["startTime"] - 1.3) / 0.5 == pytest.approx(8)
    # Sounds without beat data keep their requested start.
    assert bed["startTime"] == 0.37 and not bed["syncToBeat"]
    assert result["referenceTrackId"] == "m1" and result["referenceBpm"] == 120


def test_mix_ends_with_the_last_audible_layer():
    catalog = [sound(f"s{i}", duration=20) for i in range(3)]
    plan = {"mixDuration": 60, "tracks": [
        {"id": f"s{i}", "role": "bed", "startTime": i, "playDuration": 60} for i in range(3)
    ]}
    assert validate(plan, catalog)["mixDuration"] == 22


def test_looping_ambience_fills_the_whole_mix_as_the_bed():
    catalog = [sound("a1", duration=20, category="ambience", loopable=True), sound("s1"), sound("s2")]
    plan = {"mixDuration": 45, "tracks": [
        {"id": "a1", "role": "accent", "startTime": 0, "playDuration": 5, "loop": False},
        {"id": "s1", "role": "texture"}, {"id": "s2", "role": "texture"},
    ]}
    bed = validate(plan, catalog)["tracks"][0]
    assert (bed["role"], bed["loop"], bed["playDuration"]) == ("bed", True, 45)


def test_silence_at_the_start_of_a_file_is_skipped():
    catalog = [sound("a1", duration=3, category="accent", leadIn=1.2), sound("s1"), sound("s2")]
    plan = {"tracks": [{"id": item["id"], "role": "accent", "sourceOffset": 0} for item in catalog]}
    accent = validate(plan, catalog)["tracks"][0]
    assert accent["sourceOffset"] == pytest.approx(1.18)
    assert accent["playDuration"] <= 3 - 1.18 + 0.001


def test_scene_energy_prefers_matching_music():
    catalog = [
        sound("quiet", kind="music", loudnessLufs=-25), sound("loud", kind="music", loudnessLufs=-8),
    ]
    for energy, first in ((0.1, "quiet"), (0.95, "loud")):
        found = search_candidates(
            catalog, search_tags=["folk"], preferred_categories=["music"],
            target_duration=30, target_bpm=0, target_energy=energy,
        )
        assert found[0]["id"] == first


def test_scenes_that_match_only_effects_still_offer_music():
    catalog = [sound(f"m{i}", kind="music") for i in range(5)]
    catalog += [sound(f"s{i}") for i in range(40)]
    found = search_candidates(
        catalog, search_tags=["wind"], preferred_categories=["wind"],
        target_duration=20, target_bpm=0,
    )
    assert len(found) == 24
    assert sum(is_music(item) for item in found) == 3


def test_liked_sounds_and_instrumentals_rank_higher():
    plain, liked = sound("m1", kind="music"), sound("m2", kind="music", rating=1)
    sung = sound("m3", kind="music", tags=["music", "folk", "vocals"])
    found = search_candidates(
        [sung, plain, liked], search_tags=["folk"], preferred_categories=["music"],
        target_duration=30, target_bpm=0,
    )
    assert [item["id"] for item in found] == ["m2", "m1", "m3"]


def test_described_music_is_applied_and_poor_fits_are_hidden(tmp_path, monkeypatch):
    path = Path(__file__).resolve().parents[1] / "scripts" / "describe_music.py"
    location = importlib.util.spec_from_file_location("describe_music", path)
    script = importlib.util.module_from_spec(location)
    location.loader.exec_module(script)
    answer = {"description": "Soft piano.", "tags": ["Soft Piano", "instrumental"],
              "energy": 0.2, "vocals": True, "suitability": 4}
    answers = tmp_path / "answers.json"
    answers.write_text(json.dumps({
        "a": answer, "b": answer | {"suitability": 1}, "effect": answer,
    }))
    monkeypatch.setattr(script, "OUTPUT_FILE", answers)
    database = tmp_path / "library.db"
    with sqlite3.connect(database) as connection:
        connection.execute(
            "CREATE TABLE sound_library (id, genre, asset_type, description, energy, "
            "tags_json, active DEFAULT 1)"
        )
        connection.executemany(
            "INSERT INTO sound_library (id, genre, asset_type) VALUES (?, ?, ?)",
            [("a", "Folk, Pop", "music"), ("b", None, "music"), ("effect", None, "sfx")],
        )
    script.apply(database)
    with sqlite3.connect(database) as connection:
        rows = connection.execute(
            "SELECT tags_json, energy, active FROM sound_library ORDER BY id"
        ).fetchall()
    assert json.loads(rows[0][0]) == ["music", "soft-piano", "folk", "pop", "vocals"]
    assert rows[0][1:] == (0.2, 1)
    assert rows[1][2] == 0
    assert rows[2] == (None, None, 1)


def test_music_swaps_offer_different_artists():
    catalog = [
        sound(f"m{i}", kind="music", author=author, leadIn=0)
        for i, author in enumerate(["Ann", "Ann", "Ben", "Ben", None, "Cat"])
    ]
    found = find_alternatives(
        catalog, track={"role": "music", "startTime": 5, "volume": 0.1},
        previous=catalog[0], search_tags=["folk"], exclude={"m0"},
        energy=None, mix_duration=30,
    )
    assert sorted(str(track["author"]) for track in found) == ["Ben", "Cat", "None"]
    assert all(track["startTime"] == 5 and not track["loop"] for track in found)
