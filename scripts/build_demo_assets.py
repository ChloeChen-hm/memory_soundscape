"""Generate the small, redistributable WAV demo library.

The project's original MP3 collection is intentionally not committed because
its licensing must be checked by whoever publishes the repository. These
sounds are synthesized from mathematical waveforms and deterministic noise, so
a fresh clone still has a complete audio path to exercise.
"""

from __future__ import annotations

import argparse
import math
import random
import struct
import wave
from collections.abc import Callable
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = PROJECT_ROOT / "public" / "demo"
SAMPLE_RATE = 22_050
PEAK = 32_767


def clamp_sample(value: float) -> int:
    """Convert a normalized floating-point sample into signed 16-bit audio."""

    return int(max(-1.0, min(1.0, value)) * PEAK)


def write_wave(
    path: Path,
    duration: float,
    sample_function: Callable[[float], float],
) -> None:
    """Write one mono PCM WAV by evaluating ``sample_function`` over time."""

    frame_count = int(duration * SAMPLE_RATE)
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(SAMPLE_RATE)

        # Writing chunks avoids retaining an entire sound in memory.
        chunk = bytearray()
        for index in range(frame_count):
            time = index / SAMPLE_RATE
            chunk.extend(struct.pack("<h", clamp_sample(sample_function(time))))
            if len(chunk) >= 32_768:
                output.writeframesraw(chunk)
                chunk.clear()
        if chunk:
            output.writeframesraw(chunk)


def rain_source(seed: int = 104) -> Callable[[float], float]:
    """Return soft filtered noise with sparse droplets."""

    random_source = random.Random(seed)
    previous = 0.0

    def sample(time: float) -> float:
        nonlocal previous
        # Blend adjacent random values to soften harsh white noise.
        current = random_source.uniform(-1, 1)
        previous = previous * 0.76 + current * 0.24
        # A slow envelope keeps the short file from sounding mechanically flat.
        movement = 0.72 + 0.18 * math.sin(2 * math.pi * 0.17 * time)
        return previous * 0.24 * movement

    return sample


def waves_source(seed: int = 205) -> Callable[[float], float]:
    """Return low-passed noise that rises and falls like a gentle shoreline."""

    random_source = random.Random(seed)
    previous = 0.0

    def sample(time: float) -> float:
        nonlocal previous
        current = random_source.uniform(-1, 1)
        previous = previous * 0.92 + current * 0.08
        swell = 0.17 + 0.18 * (0.5 + 0.5 * math.sin(2 * math.pi * 0.12 * time))
        low_tone = math.sin(2 * math.pi * 72 * time) * 0.025
        return previous * swell + low_tone

    return sample


def tone_source(time: float) -> float:
    """Create a quiet three-note pad with slow amplitude movement."""

    frequencies = (220.0, 277.18, 329.63)
    chord = sum(math.sin(2 * math.pi * frequency * time) for frequency in frequencies)
    pulse = 0.72 + 0.18 * math.sin(2 * math.pi * 0.08 * time)
    return chord / len(frequencies) * 0.16 * pulse


def chime_source(time: float) -> float:
    """Create repeating bell-like accents from decaying sine partials."""

    position = time % 2.0
    decay = math.exp(-3.4 * position)
    fundamental = math.sin(2 * math.pi * 660 * position)
    overtone = math.sin(2 * math.pi * 990 * position) * 0.45
    return (fundamental + overtone) * decay * 0.24


def build_assets(output_directory: Path, *, force: bool = False) -> None:
    """Generate every demo file, refusing accidental replacement by default."""

    output_directory.mkdir(parents=True, exist_ok=True)
    sounds = {
        "rain.wav": (8.0, rain_source()),
        "waves.wav": (10.0, waves_source()),
        "tone.wav": (12.0, tone_source),
        "chime.wav": (6.0, chime_source),
    }
    existing = [output_directory / name for name in sounds if (output_directory / name).exists()]
    if existing and not force:
        names = ", ".join(path.name for path in existing)
        raise FileExistsError(f"Refusing to replace existing demo assets: {names}")

    for filename, (duration, source) in sounds.items():
        write_wave(output_directory / filename, duration, source)


def main() -> None:
    """Parse command-line options and build the deterministic demo library."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="Directory that will receive the generated WAV files.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Replace demo assets that already exist.",
    )
    arguments = parser.parse_args()
    build_assets(arguments.output, force=arguments.force)
    print(f"Created demo audio in {arguments.output}")


if __name__ == "__main__":
    main()
