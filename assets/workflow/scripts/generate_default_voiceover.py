#!/usr/bin/env python3
"""Generate the workflow's locked af_heart clear-emotional voice profile."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf
from kokoro import pipeline as kokoro_pipeline


STAGE_ORDER = ("hook", "pain", "solution", "payoff")


def disable_espeak_fallback(*_args, **_kwargs):
    raise RuntimeError("eSpeak fallback disabled; use Misaki English G2P")


def trim_edges(audio: np.ndarray, sample_rate: int, threshold_db: float = -45.0) -> np.ndarray:
    threshold = 10 ** (threshold_db / 20)
    active = np.flatnonzero(np.abs(audio) >= threshold)
    if active.size == 0:
        return audio
    pad = int(round(0.04 * sample_rate))
    start = max(0, int(active[0]) - pad)
    end = min(len(audio), int(active[-1]) + pad + 1)
    return audio[start:end]


def find_ffmpeg(explicit: str) -> str:
    if explicit:
        return explicit
    system = shutil.which("ffmpeg")
    if system:
        return system
    candidates = sorted(
        (Path.home() / ".codex/plugins/cache/personal/wig-video-workflow").glob("*/bin/ffmpeg"),
        reverse=True,
    )
    if candidates:
        return str(candidates[0])
    raise RuntimeError("FFmpeg not found; pass --ffmpeg /absolute/path/to/ffmpeg")


def load_segments(path: Path) -> dict[str, str]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    missing = [stage for stage in STAGE_ORDER if not str(payload.get(stage, "")).strip()]
    if missing:
        raise ValueError(f"segments JSON is missing non-empty stages: {', '.join(missing)}")
    return {stage: str(payload[stage]).strip() for stage in STAGE_ORDER}


def render(profile: dict, segments: dict[str, str], output: Path, ffmpeg: str) -> dict:
    sample_rate = int(profile["sample_rate_hz"])
    kokoro_pipeline.espeak.EspeakFallback = disable_espeak_fallback
    pipeline = kokoro_pipeline.KPipeline(lang_code=profile["language_code"])

    rendered = []
    durations = {}
    for stage in STAGE_ORDER:
        settings = profile["stages"][stage]
        chunks = []
        for _, _, audio in pipeline(
            segments[stage],
            voice=profile["voice"],
            speed=float(settings["speed"]),
            split_pattern=r"\n+",
        ):
            chunks.append(np.asarray(audio, dtype=np.float32))
        if not chunks:
            raise RuntimeError(f"Kokoro returned no audio for {stage}")
        part = trim_edges(np.concatenate(chunks), sample_rate)
        part = np.clip(part * float(settings["gain"]), -1.0, 1.0)
        rendered.append(part)
        durations[stage] = round(len(part) / sample_rate, 6)

    combined = []
    pauses = profile["pause_seconds"]
    for index, part in enumerate(rendered):
        combined.append(part)
        if index < len(pauses):
            combined.append(np.zeros(int(round(float(pauses[index]) * sample_rate)), dtype=np.float32))

    post = profile["post_processing"]
    if post.get("pitch_shift_enabled") or float(profile.get("pitch_shift_ratio", 1.0)) != 1.0:
        raise ValueError("locked profile forbids post-synthesis pitch shifting")

    output = output.expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="single-voice-") as temp_dir:
        raw = Path(temp_dir) / "raw.wav"
        sf.write(raw, np.concatenate(combined), sample_rate, subtype="PCM_16")
        audio_filter = (
            f"highpass=f={post['highpass_hz']},"
            f"equalizer=f={post['presence_frequency_hz']}:t=q:w=1.2:g={post['presence_gain_db']},"
            f"acompressor=threshold={post['compressor_threshold_db']}dB:ratio={post['compressor_ratio']}:"
            f"attack={post['compressor_attack_ms']}:release={post['compressor_release_ms']}:"
            f"makeup={post['compressor_makeup']},"
            f"loudnorm=I={post['loudness_lufs']}:LRA={post['loudness_range_lu']}:TP={post['true_peak_db']},"
            f"aresample={post['output_sample_rate_hz']}"
        )
        command = [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(raw),
            "-af",
            audio_filter,
            "-ar",
            str(post["output_sample_rate_hz"]),
            "-ac",
            str(post["output_channels"]),
            "-c:a",
            "pcm_s16le",
            str(output),
        ]
        subprocess.run(command, check=True)

    final_audio, final_rate = sf.read(output, dtype="float32")
    duration = len(final_audio) / final_rate
    return {
        "output": str(output),
        "profile_id": profile["profile_id"],
        "voice": profile["voice"],
        "voice_cloning": False,
        "voice_blending": False,
        "pitch_shift_ratio": 1.0,
        "stage_durations_seconds": durations,
        "duration_seconds": round(duration, 6),
        "sample_rate_hz": final_rate,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    default_profile = Path(__file__).resolve().parents[1] / "config" / "voice_profile.af_heart_clear_emotional.json"
    parser.add_argument("--profile", type=Path, default=default_profile)
    parser.add_argument("--segments-json", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--ffmpeg", default="")
    args = parser.parse_args()

    profile = json.loads(args.profile.read_text(encoding="utf-8"))
    result = render(profile, load_segments(args.segments_json), args.output, find_ffmpeg(args.ffmpeg))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
