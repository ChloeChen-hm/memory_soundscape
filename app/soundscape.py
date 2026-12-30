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
    target_energy: float | None = None,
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
        if is_music(sound):
            # Quiet masters suit calm scenes and loud ones lively scenes.
            lufs = sound.get("loudnessLufs")
            energy = sound.get("energy")
            if energy is None and lufs is not None:
                energy = clamp((float(lufs) + 26) / 18, 0, 1)
            if target_energy is not None and energy is not None:
                score += 12 * (1 - abs(energy - target_energy))
            # Singing competes with the memory's own sounds.
            if "instrumental" in sound_tags:
                score += 6
            if "vocals" in sound_tags:
                score -= 12
        # Favour sounds this person liked, without overriding the scene.
        if sound.get("rating") == 1:
            score += 8
        # A tiny random tie-breaker avoids returning the same equivalent asset
        # on every request while preserving score order.
        scored.append((score, random.random(), sound))

    # Music outnumbers sound effects about ten to one, so cap it. Otherwise a
    # genre-like request returns only music and no ambience can be arranged.
    scored.sort(key=lambda item: (-item[0], item[1]))
    music_limit = max(1, limit // 3)
    selected, overflow, music_count = [], [], 0
    for _, _, sound in scored:
        if is_music(sound):
            if music_count >= music_limit:
                overflow.append(sound)
                continue
            music_count += 1
        selected.append(sound)
        if len(selected) >= limit:
            break
    # Always offer some music, even when effects match the scene better.
    if music_count < min(3, music_limit):
        extra = [sound for _, _, sound in scored if is_music(sound) and sound not in selected]
        extra = extra[: min(3, music_limit) - music_count]
        selected = selected[: limit - len(extra)] + extra
    # A catalogue with few sound effects may still use its remaining music.
    selected.extend(overflow[: limit - len(selected)])
    return [gemini_candidate(sound) for sound in selected]


def is_music(sound: dict) -> bool:
    """Identify music by its catalogue data, not by an AI-assigned role."""

    return (
        sound.get("assetType") == "music"
        or "music" in str(sound.get("category") or "").lower()
    )


def gemini_candidate(sound: dict) -> dict:
    """Remove large/private fields before including a sound in the AI prompt."""

    return {
        key: sound.get(key)
        for key in (
            "id",
            "title",
            "description",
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

    # Use one sound that can carry the background, one music track, and then
    # the best remaining sound effects.
    effects = [item for item in candidates if not is_music(item)]
    music = [item for item in candidates if is_music(item)]
    bed = (
        next((item for item in effects if item.get("category") == "ambience"), None)
        or next(
            (
                item
                for item in effects
                if item.get("loopable") or float(item.get("duration") or 0) >= 10
            ),
            None,
        )
        or (effects[0] if effects else None)
    )
    selected = [bed] if bed else []
    selected.extend(music[:1])
    # Prefer foreground detail over stacking several full backgrounds.
    others = [item for item in effects if item is not bed]
    selected.extend(sorted(others, key=lambda item: item.get("category") == "ambience"))
    selected = selected[:4]

    tracks = []
    for index, item in enumerate(selected):
        # Infer a sensible role and stagger entrances across the timeline.
        category = str(item.get("category", "")).lower()
        role = (
            "music"
            if is_music(item)
            else "bed"
            if item is bed
            else "accent"
            if "accent" in category or "instrument" in category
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


def loudness_factor(sound: dict, role: str) -> float:
    """Return the gain that brings a file close to its role's usual loudness.

    Differently mastered files then sit at the balance that was requested.
    """

    lufs = sound.get("loudnessLufs")
    if lufs is None:
        return 1
    return clamp(10 ** ((ROLE_DEFAULTS[role]["targetLufs"] - float(lufs)) / 20), 0.35, 2)


def find_alternatives(
    catalog: list[dict],
    *,
    track: dict,
    previous: dict | None,
    search_tags: list,
    exclude: set[str],
    energy: float | None,
    mix_duration: float,
    limit: int = 6,
) -> list[dict]:
    """Return ready-to-play replacements for one layer of a mix.

    ``track`` holds the layer's current settings and ``previous`` its catalogue
    entry. A replacement keeps the layer's place, role, and relative volume.
    """

    role = track["role"]
    category = "ambience" if role == "bed" else role
    pool = [
        sound for sound in catalog
        if sound["id"] not in exclude
        and (is_music(sound) if role == "music" else sound.get("category") == category)
    ]
    # Match the scene, and for effects also the sound that is being replaced.
    # Someone who swaps music usually wants something different.
    own_tags = [] if role == "music" else (previous or {}).get("tags", [])[:4]
    ranked = search_candidates(
        pool,
        search_tags=[*search_tags, *own_tags],
        preferred_categories=[category],
        target_duration=mix_duration,
        target_bpm=0,
        target_energy=energy,
        limit=200 if role == "music" else limit,
    )
    by_id = {sound["id"]: sound for sound in pool}
    if role == "music":
        # Offer one track per artist, because one album often sounds alike.
        artists = {(previous or {}).get("author") or ""}
        varied = []
        for item in ranked:
            artist = by_id[item["id"]].get("author") or item["id"]
            if artist not in artists:
                artists.add(artist)
                varied.append(item)
        ranked = varied[:limit]
    balance = track["volume"] / (loudness_factor(previous, role) if previous else 1)
    results = []
    for item in ranked:
        sound = by_id[item["id"]]
        lead_in = min(max(0, sound["leadIn"] - 0.02), max(0, sound["duration"] - 0.25))
        loop = bool(sound["loopable"] and role in {"bed", "texture"})
        remaining = max(0.25, mix_duration - track["startTime"])
        # Non-repeating layers may run longer than the sound they replace.
        duration = remaining if loop and role == "bed" else min(
            remaining, sound["duration"] - lead_in
        )
        results.append(
            {
                **{key: sound.get(key) for key in (
                    "id", "file", "assetType", "genre", "duration", "bpm",
                    "beatOffset", "loudnessLufs", "category", "loopable",
                    "title", "author", "license", "sourceUrl", "rating"
                )},
                "role": role,
                "startTime": track["startTime"],
                "sourceOffset": round(lead_in, 3),
                "playDuration": round(duration, 3),
                "volume": round(clamp(balance * loudness_factor(sound, role), 0.02, 0.75), 3),
                "fadeIn": round(min(ROLE_DEFAULTS[role]["fadeIn"], duration / 2), 3),
                "fadeOut": round(min(ROLE_DEFAULTS[role]["fadeOut"], duration / 2), 3),
                "loop": loop and role == "bed",
                "syncToBeat": False,
                "reason": sound.get("description") or "Chosen by you as a replacement.",
            }
        )
    return results


def _usable_beats(sound: dict | None) -> bool:
    """Report whether a sound has real beat analysis."""

    return bool(
        sound and sound.get("hasBeatData") and sound.get("bpm") and sound.get("beatTimes")
    )


def _nearest_beat(offset: float, beats: list[float], maximum: float) -> float:
    """Move a source position to the closest beat that leaves audio to play."""

    usable = [beat for beat in beats if 0 <= beat <= maximum]
    return min(usable, key=lambda beat: abs(beat - offset)) if usable else offset


def _apply_beat_sync(tracks: list[dict], by_id: dict, reference_id: str) -> dict | None:
    """Line synchronized tracks up with one reference track's beat grid.

    Every synchronized source starts on one of its own beats, and that start is
    placed on a beat of the reference track. Returns the reference track.
    """

    eligible = [
        track for track in tracks
        if track["syncToBeat"] and _usable_beats(by_id[track["id"]])
    ]
    if not eligible:
        return None
    reference = next(
        (track for track in eligible if track["id"] == reference_id),
        next((track for track in eligible if track["role"] == "music"), eligible[0]),
    )
    for track in eligible:
        sound = by_id[track["id"]]
        track["sourceOffset"] = _nearest_beat(
            track["sourceOffset"], sound["beatTimes"], max(0, sound["duration"] - 0.5)
        )
    seconds_per_beat = 60 / by_id[reference["id"]]["bpm"]
    origin = reference["startTime"]
    for track in eligible:
        beats = round((track["startTime"] - origin) / seconds_per_beat)
        # Stay on the grid when rounding would land before the mix begins.
        beats = max(beats, math.ceil(-origin / seconds_per_beat))
        track["startTime"] = max(0, origin + beats * seconds_per_beat)
    return reference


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
    if not isinstance(raw_plan, dict):
        raw_plan = {}
    requested = raw_plan.get("tracks")
    if not isinstance(requested, list):
        requested = []

    # Keep the final experience short enough for an interactive preview.
    mix_duration = clamp(raw_plan.get("mixDuration") or target_duration, 15, 60)

    results = []
    used = set()
    has_music = False
    warnings = []

    def add(item) -> None:
        """Validate one requested layer and keep it when it is usable."""

        nonlocal has_music
        if not isinstance(item, dict):
            return
        # Drop unknown and duplicate catalogue IDs.
        sound_id = str(item.get("id") or "")
        sound = by_id.get(sound_id)
        if sound_id not in allowed or not sound or sound_id in used:
            return
        role = str(item.get("role") or "").lower()
        if is_music(sound):
            role = "music"
        elif sound.get("category") in {"ambience", "accent"}:
            # These catalogue categories were assigned by a person. A long
            # recording as an accent, or a click as a bed, would not work.
            role = "accent" if sound["category"] == "accent" else (
                role if role in {"bed", "texture"} else "bed"
            )
        elif role not in VALID_ROLES:
            role = "texture" if results else "bed"
        if role == "music":
            # Background music should support the soundscape, not stack.
            if has_music:
                return
            has_music = True

        defaults = ROLE_DEFAULTS[role]
        source_duration = max(0.25, float(sound.get("duration") or 1))
        requested_volume = clamp(item.get("volume", defaults["volume"]), 0.02, 0.7)
        volume = requested_volume * loudness_factor(sound, role)

        results.append(
            {
                **{key: sound.get(key) for key in (
                    "id", "file", "assetType", "genre", "duration", "bpm",
                    "beatOffset", "loudnessLufs", "category", "loopable",
                    "hasBeatData", "hasLoudnessData",
                    "title", "author", "license", "sourceUrl", "rating"
                )},
                "role": role,
                "startTime": clamp(item.get("startTime"), 0, mix_duration - 0.25),
                # Skip silence at the start of the file, keeping a tiny margin.
                "sourceOffset": clamp(
                    item.get("sourceOffset"),
                    min(max(0, float(sound.get("leadIn") or 0) - 0.02), source_duration - 0.25),
                    max(0, source_duration - 0.5),
                ),
                "playDuration": item.get("playDuration"),
                "volume": clamp(volume, 0.02, 0.75),
                "requestedVolume": round(requested_volume, 3),
                "fadeIn": item.get("fadeIn", defaults["fadeIn"]),
                "fadeOut": item.get("fadeOut", defaults["fadeOut"]),
                # A bed must last for the whole mix, so it repeats when it can.
                "loop": bool(
                    (item.get("loop") or role == "bed")
                    and sound.get("loopable")
                    and role != "accent"
                ),
                "syncToBeat": bool(item.get("syncToBeat") and _usable_beats(sound)),
                "reason": str(item.get("reason") or "Suggested as an editable part of the memory soundscape.")[:220],
            }
        )
        used.add(sound_id)

    for item in requested:
        if len(results) >= 4:
            break
        add(item)

    if len(results) < 3:
        # Keep the valid AI layers and top up from the local plan. One pass is
        # enough: the plan offers at most one music track.
        for item in fallback_plan(candidates, mix_duration)["tracks"]:
            if len(results) >= 3:
                break
            before = len(results)
            add(item)
            if len(results) > before:
                warnings.append(f"Added sound {item['id']} to complete the mix.")
    if not results:
        raise ValueError("No valid audio tracks were available for the mix.")

    reference = _apply_beat_sync(
        results, by_id, str(raw_plan.get("referenceTrackId") or "")
    )

    # Timing limits come after beat alignment because it can move a layer.
    for track in results:
        start = clamp(track["startTime"], 0, mix_duration - 0.25)
        remaining = mix_duration - start
        if track["role"] == "bed" and track["loop"]:
            track["playDuration"] = remaining
        if not track["loop"]:
            source_duration = max(0.25, float(track["duration"] or 1))
            remaining = min(remaining, source_duration - track["sourceOffset"])
        requested_duration = track["playDuration"]
        if requested_duration is None:
            requested_duration = remaining
        duration = clamp(requested_duration, min(0.25, remaining), remaining)
        track["startTime"] = round(start, 3)
        track["sourceOffset"] = round(track["sourceOffset"], 3)
        track["playDuration"] = round(duration, 3)
        track["fadeIn"] = round(clamp(track["fadeIn"], 0, duration / 2), 3)
        track["fadeOut"] = round(clamp(track["fadeOut"], 0, duration / 2), 3)
        track["volume"] = round(track["volume"], 3)

    # End with the last audible layer instead of leaving a silent tail.
    last_sound = max(track["startTime"] + track["playDuration"] for track in results)
    mix_duration = round(clamp(last_sound, 15, mix_duration), 3)

    # Avoid clipping when several layers are active at the same time.
    total_volume = sum(track["volume"] for track in results)
    if total_volume > 1.25:
        scale = 1.25 / total_volume
        for track in results:
            track["volume"] = round(track["volume"] * scale, 3)

    return {
        "mixDuration": mix_duration,
        "referenceTrackId": reference["id"] if reference else None,
        "referenceBpm": by_id[reference["id"]]["bpm"] if reference else None,
        "referenceBeatOrigin": reference["startTime"] if reference else 0,
        "tracks": results,
        "warnings": warnings,
    }
