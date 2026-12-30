"""Validate browser-controlled files and mix settings before persistence."""

import io
import math
import warnings

from PIL import Image, UnidentifiedImageError

from .config import MAX_IMAGE_SIZE


def clean_image(upload):
    data = upload.read(MAX_IMAGE_SIZE + 1)
    upload.stream.seek(0)
    if len(data) > MAX_IMAGE_SIZE:
        raise ValueError("The photograph must be smaller than 4 MB.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as image:
                if (
                    image.format not in {"JPEG", "PNG", "WEBP"}
                    or image.width * image.height > 20_000_000
                ):
                    raise ValueError(
                        "Use a JPG, PNG, or WebP image under 20 megapixels."
                    )
                image.load()
                from PIL import ImageOps

                image = ImageOps.exif_transpose(image).convert("RGB")
                output = io.BytesIO()
                image.save(output, format="JPEG", quality=90)
    except (
        UnidentifiedImageError,
        OSError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ) as error:
        raise ValueError("The uploaded file is not a valid supported image.") from error
    if output.tell() > MAX_IMAGE_SIZE:
        raise ValueError("Please upload a smaller photograph.")
    # Re-encoding removes EXIF location and other embedded metadata.
    upload.stream = io.BytesIO(output.getvalue())
    upload.headers["Content-Type"] = "image/jpeg"


def validate_saved_mix(analysis, tracks, catalog):
    if (
        not isinstance(analysis, dict)
        or not isinstance(tracks, list)
        or not 1 <= len(tracks) <= 4
    ):
        raise ValueError("Choose between one and four sounds.")

    def number(value, low, high):
        if isinstance(value, bool):
            raise ValueError("Invalid mix setting.")
        try:
            value = float(value)
        except (TypeError, ValueError):
            raise ValueError("Invalid mix setting.")
        if not math.isfinite(value) or not low <= value <= high:
            raise ValueError("A mix setting is outside the allowed range.")
        return value

    duration = number(analysis.get("mixDuration", 30), 1, 60)
    by_id = {s["id"]: s for s in catalog}
    used = set()
    cleaned = []
    for item in tracks:
        if not isinstance(item, dict):
            raise ValueError("Invalid sound.")
        sid = str(item.get("id", ""))
        sound = by_id.get(sid)
        if not sound or sid in used:
            raise ValueError("Unknown or duplicate sound.")
        used.add(sid)
        role = item.get("role", "texture")
        if role not in {"bed", "texture", "music", "accent"}:
            raise ValueError("Invalid sound role.")
        start = number(item.get("startTime", 0), 0, duration - 0.01)
        offset = number(
            item.get("sourceOffset", 0), 0, max(0, sound["duration"] - 0.01)
        )
        play = number(item.get("playDuration", 1), 0.01, 60)
        loop = item.get("loop", False)
        if type(loop) is not bool or (loop and not sound["loopable"]):
            raise ValueError("Invalid loop.")
        # Editing the entrance can shorten the effective audible duration.
        play = min(play, duration - start, 60 if loop else sound["duration"] - offset)
        cleaned.append(
            dict(
                id=sid,
                role=role,
                startTime=start,
                sourceOffset=offset,
                playDuration=play,
                volume=number(item.get("volume", 0.2), 0, 0.75),
                requestedVolume=number(
                    item.get("requestedVolume", item.get("volume", 0.2)), 0, 0.75
                ),
                fadeIn=min(number(item.get("fadeIn", 0), 0, 60), play / 2),
                fadeOut=min(number(item.get("fadeOut", 0), 0, 60), play / 2),
                loop=loop,
                syncToBeat=bool(item.get("syncToBeat", False)),
                reason=str(item.get("reason", ""))[:220],
            )
        )
    reference = analysis.get("referenceTrackId")
    if reference is not None and str(reference) not in by_id:
        raise ValueError("Unknown reference sound.")
    return dict(
        summary=str(analysis.get("summary", ""))[:320],
        mood=str(analysis.get("mood", ""))[:50],
        energy=number(analysis.get("energy", 0.3), 0, 1),
        mixDuration=duration,
        referenceTrackId=reference,
        referenceBpm=number(analysis["referenceBpm"], 0, 300)
        if analysis.get("referenceBpm") is not None
        else None,
        referenceBeatOrigin=number(analysis.get("referenceBeatOrigin", 0), 0, 60),
        mixNotes=str(analysis.get("mixNotes", ""))[:300],
    ), cleaned
