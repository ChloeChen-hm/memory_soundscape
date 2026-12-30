"""Measure the real duration, loudness, and beats of the local music files.

The original import copied full-song durations from a CSV although the MP3s are
30-second clips, and it stored placeholder tempo and loudness. This tool
measures the files instead.

    python -m pip install -r requirements-audio.txt
    python scripts/analyze_music.py measure
    python scripts/analyze_music.py apply instance/memory_soundscape.db

``measure`` writes data/music_analysis.json. ``apply`` copies those values into
a database and can be repeated safely. Back up the database first.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sqlite3
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
MUSIC_FOLDER = PROJECT_ROOT / "public" / "music"
ANALYSIS_FILE = PROJECT_ROOT / "data" / "music_analysis.json"


def integrated_loudness(samples, rate: int) -> float | None:
    """Return LUFS following ITU-R BS.1770-4, or None for silence.

    ``samples`` has one column per channel. The two K-weighting filters are
    applied in the frequency domain.
    """

    import numpy as np

    def response(b, a, z):
        return (b[0] + b[1] * z + b[2] * z**2) / (a[0] + a[1] * z + a[2] * z**2)

    size = len(samples)
    # A power of two keeps the transform fast. The extra second of silence
    # stops the end of the clip from wrapping around to its start.
    padded = 2 ** math.ceil(math.log2(size + rate))
    z = np.exp(-2j * np.pi * np.fft.rfftfreq(padded))

    # High shelf that models the effect of the head.
    gain, q, frequency = 3.999843853973347, 0.7071752369554196, 1681.974450955533
    k = math.tan(math.pi * frequency / rate)
    high = 10 ** (gain / 20)
    band = high**0.4996667741545416
    shelf = response(
        (high + band * k / q + k * k, 2 * (k * k - high), high - band * k / q + k * k),
        (1 + k / q + k * k, 2 * (k * k - 1), 1 - k / q + k * k),
        z,
    )
    # High pass that removes inaudible low frequencies.
    q, frequency = 0.5003270373238773, 38.13547087602444
    k = math.tan(math.pi * frequency / rate)
    high_pass = response((1, -2, 1), (1 + k / q + k * k, 2 * (k * k - 1), 1 - k / q + k * k), z)

    weighted = np.fft.irfft(
        np.fft.rfft(samples, padded, axis=0) * (shelf * high_pass)[:, None],
        padded,
        axis=0,
    )[:size]
    # Average the energy of overlapping 400 ms blocks, then skip quiet blocks.
    total = np.concatenate([[0.0], np.cumsum((weighted**2).sum(axis=1))])
    block, step = int(0.4 * rate), int(0.1 * rate)
    starts = np.arange(0, size - block + 1, step)
    energy = (total[starts + block] - total[starts]) / block
    energy = energy[energy > 10 ** ((-70 + 0.691) / 10)]
    if not len(energy):
        return None
    energy = energy[energy > energy.mean() * 0.1]
    return float(-0.691 + 10 * np.log10(energy.mean()))


def onset_envelope(mono, rate: int):
    """Return how strongly new sounds begin, and the envelope's frame rate."""

    import numpy as np

    hop, window = rate // 100, 2048
    frames = np.lib.stride_tricks.sliding_window_view(mono, window)[::hop]
    spectrum = np.log1p(100 * np.abs(np.fft.rfft(frames * np.hanning(window), axis=1)))
    flux = np.maximum(0, np.diff(spectrum, axis=0)).mean(axis=1)
    # Subtract the local average so gradual changes are not counted as beats.
    local = np.convolve(np.pad(flux, 50, mode="edge"), np.ones(101) / 101, "valid")
    return np.maximum(0, flux - local), rate / hop


@lru_cache(maxsize=3)
def tempo_waves(length: int, frame_rate: float):
    """Return the tempos to test and one wave per tempo and harmonic."""

    import numpy as np

    tempos = np.arange(70, 160, 0.1)
    times = np.arange(length) / frame_rate
    waves = [
        np.exp(-2j * np.pi * harmonic * tempos[:, None] / 60 * times).astype("complex64")
        for harmonic in (1, 2, 4)
    ]
    return tempos, waves


def find_tempo(envelope, frame_rate: float) -> float:
    """Return the steady tempo, from 70 to 160 BPM, that best fits the onsets."""

    import numpy as np

    tempos, waves = tempo_waves(len(envelope), frame_rate)
    onsets = envelope.astype("complex64")
    return float(tempos[np.argmax(sum(np.abs(wave @ onsets) for wave in waves))])


def find_beats(mono, rate: int) -> tuple[float | None, list[float]]:
    """Return a tempo and beat times, or nothing when the pulse is uncertain."""

    import numpy as np

    envelope, frame_rate = onset_envelope(mono, rate)
    # Whole seconds let clips of nearly equal length share cached waves.
    envelope = envelope[: len(envelope) // 100 * 100]
    if len(envelope) < 10 * frame_rate or not envelope.any():
        return None, []
    tempo = find_tempo(envelope, frame_rate)
    # Require both halves to agree. Ambient or free-tempo music rarely passes,
    # and guessing a pulse there would misalign the other layers.
    # A tempo at the edge of the range means the real one is probably outside.
    if not 70.5 < tempo < 159.5:
        return None, []
    middle = len(envelope) // 2
    for half in (envelope[:middle], envelope[-middle:]):
        if not half.any() or abs(find_tempo(half, frame_rate) - tempo) > 1:
            return None, []

    # Slide a steady beat grid along the clip to find its best position.
    period = 60 / tempo * frame_rate
    count = int((len(envelope) - 1) / period)
    grid = np.arange(count) * period
    positions = np.arange(int(period))
    scores = [envelope[np.round(grid + position).astype(int)].mean() for position in positions]
    best = int(np.argmax(scores))
    if scores[best] < 2.5 * envelope.mean():
        return None, []
    # A frame difference marks an onset near the middle of its later window.
    start = (best + 1) / frame_rate + 1024 / rate
    beats = start + np.arange(count) * 60 / tempo
    return round(tempo, 2), [round(float(beat), 3) for beat in beats]


def measure_file(path: Path) -> tuple[str, dict]:
    """Return the catalogue ID and measurements for one MP3."""

    import soundfile

    samples, rate = soundfile.read(path, dtype="float32", always_2d=True)
    loudness = integrated_loudness(samples, rate)
    tempo, beats = find_beats(samples.mean(axis=1), rate)
    return f"music:{int(path.stem)}", {
        "duration": round(len(samples) / rate, 3),
        "loudnessLufs": None if loudness is None else round(loudness, 2),
        "bpm": tempo,
        "beatTimes": beats,
    }


def measure() -> None:
    """Measure every local music file, leaving some CPU cores free."""

    # Each process handles one file, so keep the math library single-threaded.
    os.environ.setdefault("OMP_NUM_THREADS", "1")
    os.environ.setdefault("VECLIB_MAXIMUM_THREADS", "1")
    files = sorted(MUSIC_FOLDER.glob("*.mp3"))
    # Four workers keep memory use low; each needs a few hundred megabytes.
    workers = min(4, os.cpu_count() or 1)
    with ProcessPoolExecutor(workers) as pool:
        analysis = dict(pool.map(measure_file, files, chunksize=8))
    ANALYSIS_FILE.write_text(json.dumps(analysis, separators=(",", ":")), encoding="utf-8")
    print(f"Measured {len(analysis)} files.")


def apply(database: Path) -> None:
    """Copy the saved measurements into one existing database."""

    if not database.is_file():
        raise SystemExit(f"Database not found: {database}")
    analysis = json.loads(ANALYSIS_FILE.read_text(encoding="utf-8"))
    updated = 0
    connection = sqlite3.connect(database)
    with connection:
        for sound_id, item in analysis.items():
            beats = item["beatTimes"]
            has_loudness = item["loudnessLufs"] is not None
            # The table forbids empty tempo and loudness, so unknown values keep
            # the importer's placeholders and are marked as not measured.
            updated += connection.execute(
                """
                UPDATE sound_library
                SET duration = ?, bpm = ?, beat_offset = ?, beat_times_json = ?,
                    has_beat_data = ?, loudness_lufs = ?, has_loudness_data = ?
                WHERE id = ? AND asset_type = 'music'
                """,
                (
                    item["duration"],
                    item["bpm"] or 120,
                    beats[0] if beats else 0,
                    json.dumps(beats),
                    int(bool(beats)),
                    item["loudnessLufs"] if has_loudness else -18,
                    int(has_loudness),
                    sound_id,
                ),
            ).rowcount
    connection.close()
    print(f"Updated {updated} music tracks in {database}.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("measure")
    commands.add_parser("apply").add_argument("database", type=Path)
    arguments = parser.parse_args()
    measure() if arguments.command == "measure" else apply(arguments.database)
