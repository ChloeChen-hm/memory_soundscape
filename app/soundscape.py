"""Local sound search, fallback planning, and server-side mix validation."""

from __future__ import annotations

import math
import random
import re


# Aliases make short user-facing concepts match more catalogue vocabulary.
TAG_ALIASES = {
    "ocean": ["sea", "waves", "water", "beach"],
    "sea": ["ocean", "waves", "water", "beach"],
    "lake": ["water", "shore", "nature", "ambience"],
    "rain": ["rainfall", "storm", "weather", "water"],
    "city": ["urban", "street", "traffic", "crowd"],
    "cafe": ["coffee", "indoor", "people", "room"],
    "forest": ["woods", "trees", "birds", "nature"],
    "peaceful": ["calm", "soft", "gentle", "relaxing"],
    "happy": ["bright", "uplifting", "warm", "joyful"],
    "sad": ["melancholy", "somber", "emotional", "dark"],
    "eerie": ["ominous", "dark", "tense", "mysterious"],
    "cinematic": ["orchestra", "strings", "synth", "soundscape"],
}
# Roles control arrangement behavior and default mixing levels.
VALID_ROLES = {"bed", "texture", "music", "accent"}
ROLE_DEFAULTS = {
    "bed": {"volume": 0.28, "targetLufs": -25, "fadeIn": 2, "fadeOut": 3},
    "texture": {"volume": 0.18, "targetLufs": -28, "fadeIn": 1.5, "fadeOut": 2},
    "music": {"volume": 0.20, "targetLufs": -27, "fadeIn": 2.5, "fadeOut": 3},
    "accent": {"volume": 0.24, "targetLufs": -22, "fadeIn": 0.05, "fadeOut": 0.4},
}


def clamp(value, minimum, maximum):
    """Convert an arbitrary value to a finite number inside a safe range."""

    try:
        number = float(value)
    except (TypeError, ValueError):
        return minimum
    if not math.isfinite(number):
        return minimum
    return min(maximum, max(minimum, number))


def _token(value) -> str:
    """Normalize a tag or category into a comparable database token."""

    return re.sub(r"[^a-z0-9-]", "", str(value or "").strip().lower().replace("_", "-"))


def search_candidates(
    catalog: list[dict],
    *,
    search_tags: list,
    preferred_categories: list,
    target_duration: float,
    target_bpm: float,
    limit: int = 24,
) -> list[dict]:
    """Rank catalogue sounds against Gemini's scene-search description."""

    # Expand the requested tags to improve recall without sending the entire
    # 986-item catalogue back to Gemini.
    tags = {_token(tag) for tag in search_tags if _token(tag)}
    for tag in list(tags):
        tags.update(TAG_ALIASES.get(tag, []))
    categories = {_token(category) for category in preferred_categories}

    scored = []
    for sound in catalog:
        # Exact tag matches are strongest; partial word matches are weaker.
        sound_tags = {_token(tag) for tag in sound.get("tags", [])}
        exact = len(tags & sound_tags)
        partial = sum(
            1
            for requested in tags
            if len(requested) >= 4
            and any(
                len(candidate) >= 4
                and (requested in candidate or candidate in requested)
                for candidate in sound_tags
            )
        )
        score = exact * 12 + partial * 4
        # Category, duration, and tempo provide useful secondary signals.
        if _token(sound.get("category")) in categories:
            score += 8
        if sound.get("loopable") and sound.get("category") == "ambience":
            score += 3
        duration = float(sound.get("duration") or 0)
        difference = abs(duration - float(target_duration or 30))
        score += 5 if difference <= 3 else 3 if difference <= 8 else 1 if difference <= 15 else 0
        bpm = sound.get("bpm")
        if bpm and target_bpm:
            tempo_difference = abs(float(bpm) - float(target_bpm))
            score += 5 if tempo_difference <= 5 else 3 if tempo_difference <= 12 else 0
        # A tiny random tie-breaker avoids returning the same equivalent asset
        # on every request while preserving score order.
        scored.append((score, random.random(), sound))

    # Prefer strong matches, then fill remaining candidate slots with the best
    # available sounds so Gemini always has enough options to arrange a mix.
    scored.sort(key=lambda item: (-item[0], item[1]))
    selected = [sound for score, _, sound in scored if score >= 25][:limit]
    if len(selected) < limit:
        used = {sound["id"] for sound in selected}
        selected.extend(
            sound for _, _, sound in scored if sound["id"] not in used
        )
    return [gemini_candidate(sound) for sound in selected[:limit]]


def gemini_candidate(sound: dict) -> dict:
    """Remove large/private fields before including a sound in the AI prompt."""

    return {
        key: sound.get(key)
        for key in (
            "id",
            "assetType",
            "genre",
            "duration",
            "tags",
            "bpm",
            "beatOffset",
            "loudnessLufs",
            "category",
            "loopable",
            "hasBeatData",
            "hasLoudnessData",
        )
    } | {"beatCount": len(sound.get("beatTimes") or [])}


def fallback_plan(candidates: list[dict], target_duration: float) -> dict:
    """Build a usable local arrangement if Gemini's planning stage fails."""

    # Try to create variety across ambience, music, and foreground accents.
    selected = []
    used = set()
    for category in ("ambience", "music", "accent", "instrument"):
        match = next(
            (
                item
                for item in candidates
                if item["id"] not in used
                and category in str(item.get("category", "")).lower()
            ),
            None,
        )
        if match:
            selected.append(match)
            used.add(match["id"])
    for item in candidates:
        if len(selected) >= 3:
            break
        if item["id"] not in used:
            selected.append(item)
            used.add(item["id"])

    tracks = []
    for index, item in enumerate(selected[:4]):
        # Infer a sensible role and stagger entrances across the timeline.
        category = str(item.get("category", "")).lower()
        role = (
            "music"
            if "music" in category
            else "accent"
            if "accent" in category or "instrument" in category
            else "bed"
            if index == 0
            else "texture"
        )
        start = min(8 + index * 2, target_duration - 1) if role == "accent" else index * 1.5
        tracks.append(
            {
                "id": item["id"],
                "role": role,
                "startTime": start,
                "sourceOffset": item.get("beatOffset") or 0,
                "playDuration": max(1, target_duration - start)
                if item.get("loopable")
                else min(item.get("duration") or 1, max(1, target_duration - start)),
                "volume": {"bed": 0.28, "music": 0.18, "accent": 0.22}.get(role, 0.16),
                "fadeIn": 0.05 if role == "accent" else 1.5,
                "fadeOut": 0.4 if role == "accent" else 2,
                "loop": bool(item.get("loopable") and role != "accent"),
                "syncToBeat": role in {"music", "accent"},
                "reason": "Selected by the local fallback from the strongest tag matches.",
            }
        )
    return {
        "mixDuration": target_duration,
        "referenceTrackId": next(
            (track["id"] for track in tracks if track["role"] == "music"),
            tracks[0]["id"] if tracks else None,
        ),
        "referenceBeatOrigin": 0,
        "mixNotes": "Gemini mix planning was unavailable, so the server created a safe fallback arrangement.",
        "tracks": tracks,
    }


def validate_mix_plan(
    raw_plan: dict,
    *,
    full_catalog: list[dict],
    candidates: list[dict],
    target_duration: float,
) -> dict:
    """Enforce catalogue, duration, role, and loudness rules on an AI plan."""

    # The AI may reference only IDs from the short candidate list.
    by_id = {sound["id"]: sound for sound in full_catalog}
    allowed = {item["id"] for item in candidates}
    requested = raw_plan.get("tracks") if isinstance(raw_plan, dict) else []
    if not isinstance(requested, list):
        requested = []

    # Keep the final experience short enough for an interactive preview.
    mix_duration = clamp(raw_plan.get("mixDuration"), 15, 60)
    if not mix_duration:
        mix_duration = clamp(target_duration, 15, 60)
    reference_id = str(raw_plan.get("referenceTrackId") or "")
    reference = by_id.get(reference_id)
    reference_bpm = reference.get("bpm") if reference and reference.get("hasBeatData") else None
    reference_origin = clamp(raw_plan.get("referenceBeatOrigin"), 0, mix_duration)

    results = []
    used = set()
    music_count = 0
    for index, item in enumerate(requested):
        # Drop unknown and duplicate catalogue IDs.
        sound_id = str(item.get("id") or "")
        sound = by_id.get(sound_id)
        if sound_id not in allowed or not sound or sound_id in used:
            continue
        role = str(item.get("role") or "").lower()
        if role not in VALID_ROLES:
            role = "music" if "music" in sound["category"].lower() else ("bed" if index == 0 else "texture")
        if role == "music":
            # Background music should support the soundscape, not stack.
            if music_count:
                continue
            music_count += 1

        # Clamp timing to both the final timeline and the source file length.
        start = clamp(item.get("startTime"), 0, max(0, mix_duration - 0.25))
        source_duration = max(0.25, float(sound.get("duration") or 1))
        source_offset = clamp(item.get("sourceOffset"), 0, max(0, source_duration - 0.25))
        loop = bool(item.get("loop") and sound.get("loopable") and role != "accent")
        maximum = mix_duration - start if loop else min(mix_duration - start, source_duration - source_offset)
        duration = clamp(item.get("playDuration"), min(0.25, maximum), max(0.25, maximum))
        defaults = ROLE_DEFAULTS[role]
        requested_volume = clamp(item.get("volume", defaults["volume"]), 0.02, 0.7)
        volume = requested_volume
        # LUFS compensation makes differently mastered source files feel closer
        # in perceived loudness while preserving the requested balance.
        lufs = sound.get("loudnessLufs")
        if lufs is not None:
            volume *= clamp(10 ** ((defaults["targetLufs"] - float(lufs)) / 20), 0.35, 2)
        volume = clamp(volume, 0.02, 0.75)

        results.append(
            {
                **{key: sound.get(key) for key in (
                    "id", "file", "assetType", "genre", "duration", "bpm",
                    "beatOffset", "loudnessLufs", "category", "loopable",
                    "hasBeatData", "hasLoudnessData"
                )},
                "role": role,
                "startTime": round(start, 3),
                "sourceOffset": round(source_offset, 3),
                "playDuration": round(duration, 3),
                "volume": round(volume, 3),
                "requestedVolume": round(requested_volume, 3),
                "fadeIn": round(clamp(item.get("fadeIn", defaults["fadeIn"]), 0, duration / 2), 3),
                "fadeOut": round(clamp(item.get("fadeOut", defaults["fadeOut"]), 0, duration / 2), 3),
                "loop": loop,
                "syncToBeat": bool(item.get("syncToBeat") and sound.get("hasBeatData")),
                "reason": str(item.get("reason") or "Suggested as an editable part of the memory soundscape.")[:220],
            }
        )
        used.add(sound_id)
        if len(results) >= 4:
            break

    if len(results) < 3:
        # Recursively validate a deterministic local plan when an AI response
        # is incomplete. Valid candidates guarantee this branch terminates.
        fallback = fallback_plan(candidates, mix_duration)
        return validate_mix_plan(
            fallback,
            full_catalog=full_catalog,
            candidates=candidates,
            target_duration=mix_duration,
        )

    # Avoid clipping when several layers are active at the same time.
    total_volume = sum(track["volume"] for track in results)
    if total_volume > 1.25:
        scale = 1.25 / total_volume
        for track in results:
            track["volume"] = round(track["volume"] * scale, 3)

    return {
        "mixDuration": mix_duration,
        "referenceTrackId": reference_id or results[0]["id"],
        "referenceBpm": reference_bpm,
        "referenceBeatOrigin": reference_origin,
        "tracks": results,
        "warnings": [],
    }
