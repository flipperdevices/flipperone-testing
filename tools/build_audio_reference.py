#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Generate synthetic signals or verify ready WAV files; Python standard library only."""
import argparse
import array
import hashlib
import io
import math
from pathlib import Path
import random
import sys
import wave

PACK = Path(__file__).resolve().parents[1] / "test-data" / "audio"
RATE = 48_000
FREQUENCIES = (20, 30, 40, 50, 63, 80, 100, 125, 160, 200, 250, 315, 400,
               500, 630, 800, 1000, 1250, 1600, 2000, 2500, 3150, 4000, 5000,
               6300, 8000, 10000, 12500, 16000, 18000, 20000)
SWEEPS = ((20, 20000), (100, 10000))
VOICES = {"en_male_low_p254": 342265, "en_male_high_p272": 351763,
          "en_female_low_p225": 364231, "en_female_high_p236": 295103}
MUSIC = ("lull", "coalescence", "juggernaut",
         "techno_sun", "rock_pure_rock_n_roll", "heavy_metal")
# Fingerprint of sorted relative WAV names and their SHA-256 digests.
AUDIO_SHA256 = "bbb2ee6e0fc3e4dcd0addc356ed22ba86fb8c52d5cbf7d3a26907b361d43ee91"


def write_signal(name, samples):
    fade = round(0.05 * RATE)
    for i in range(fade):
        samples[i] *= i / fade
        samples[-1 - i] *= i / fade
    pcm = array.array("h", (max(-32767, min(32767, round(x * 32767))) for x in samples))
    if sys.byteorder != "little":
        pcm.byteswap()
    directory = PACK / "signals"
    directory.mkdir(parents=True, exist_ok=True)
    with wave.open(str(directory / name), "wb") as stream:
        stream.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        stream.writeframes(pcm.tobytes())


def build_signals():
    count = round(RATE * 0.8)
    amplitude = 10 ** (-18 / 20)
    for frequency in FREQUENCIES:
        samples = array.array("f", (amplitude * math.sin(2 * math.pi * frequency * i / RATE)
                                   for i in range(count)))
        write_signal(f"tone_{frequency:05d}Hz_0p8s.wav", samples)
    for start, end in SWEEPS:
        rate = math.log(end / start) / 0.8
        samples = array.array("f", (amplitude * math.sin(2 * math.pi * start * math.expm1(rate * i / RATE) / rate)
                                   for i in range(count)))
        write_signal(f"sweep_{start}Hz-{end}Hz_0p8s.wav", samples)
    for kind in ("white", "pink"):
        rng = random.Random(20261223)
        rows = [rng.uniform(-1, 1) for _ in range(16)]
        total = sum(rows)
        samples = array.array("f")
        for i in range(count):
            if kind == "white":
                value = rng.uniform(-1, 1)
            else:
                counter = i + 1
                row = min((counter & -counter).bit_length() - 1, len(rows) - 1)
                replacement = rng.uniform(-1, 1)
                total += replacement - rows[row]
                rows[row] = replacement
                value = total + rng.uniform(-1, 1)
            samples.append(value)
        mean = sum(samples) / len(samples)
        samples = array.array("f", (x - mean for x in samples))
        rms = math.sqrt(sum(x * x for x in samples) / len(samples))
        gain = min(10 ** (-24 / 20) / rms, 10 ** (-6 / 20) / max(map(abs, samples)))
        write_signal(f"noise_{kind}_0p8s.wav", array.array("f", (x * gain for x in samples)))
    write_signal("silence_0p8s.wav", array.array("f", [0]) * count)
    print("Generated 36 signals")


def expected_files():
    signal_frames = round(RATE * 0.8)
    expected = {f"signals/tone_{f:05d}Hz_0p8s.wav": signal_frames for f in FREQUENCIES}
    expected.update({f"signals/sweep_{start}Hz-{end}Hz_0p8s.wav": signal_frames for start, end in SWEEPS})
    expected.update({f"signals/{name}_0p8s.wav": signal_frames for name in ("noise_white", "noise_pink", "silence")})
    expected.update({f"speech/{name}_{quality}.wav": frames
                     for name, frames in VOICES.items() for quality in ("hq", "lq_gsm")})
    expected.update({f"music/{name}_30s.wav": 30 * RATE for name in MUSIC})
    return expected


def verify():
    expected = expected_files()
    actual = {p.relative_to(PACK).as_posix() for p in PACK.rglob("*.wav")}
    if set(expected) != actual:
        raise ValueError(f"Audio inventory differs: missing={sorted(set(expected)-actual)}, extra={sorted(actual-set(expected))}")
    digest = hashlib.sha256()
    size = 0
    for relative, frames in sorted(expected.items()):
        raw = (PACK / relative).read_bytes()
        with wave.open(io.BytesIO(raw), "rb") as stream:
            if stream.getparams()[:4] != (1, 2, RATE, frames) or stream.getcomptype() != "NONE":
                raise ValueError(f"Unexpected WAV format or duration: {relative}")
            data = stream.readframes(frames)
        if len(data) != frames * 2:
            raise ValueError(f"Truncated WAV: {relative}")
        pcm = array.array("h")
        pcm.frombytes(data)
        if sys.byteorder != "little":
            pcm.byteswap()
        peak = max(map(abs, pcm))
        if peak >= 32767 or pcm[0] != 0 or pcm[-1] != 0:
            raise ValueError(f"Clipping or nonzero boundary samples: {relative}")
        if not relative.startswith("signals/") and not 0 < peak <= 32768 * 10 ** (-2.9 / 20):
            raise ValueError(f"Unexpected audio level: {relative}")
        digest.update(relative.encode("utf-8") + b"\0" + hashlib.sha256(raw).digest())
        size += len(raw)
    if digest.hexdigest() != AUDIO_SHA256:
        raise ValueError("WAV contents differ from the reference pack")
    print(f"OK: {len(expected)} WAV files, {size / 1024**2:.2f} MiB; PCM mono 48 kHz/16-bit; content, levels and durations verified")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--signals-only", action="store_true", help="regenerate the 36 synthetic signals")
    mode.add_argument("--verify", action="store_true", help="verify the complete pack without modifying files")
    args = parser.parse_args()
    if args.verify:
        verify()
    else:
        build_signals()


if __name__ == "__main__":
    main()
