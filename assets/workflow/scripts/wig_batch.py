#!/usr/bin/env python3
"""Config-driven batch workflow: each input wig video is edited independently."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path
from typing import Any


VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".mkv", ".webm"}
REVIEW_KEYS = (
    "transcript_approved", "claims_approved", "hook_approved",
    "voiceover_approved", "timeline_approved", "subtitle_safe_area_approved",
    "product_color_approved", "final_video_approved",
)
HOOK_TAGS = {"before-after", "final-look", "product-closeup", "dynamic", "talking-head"}
ROLE_TAGS = {
    "product": {"product-closeup", "lace", "hairline", "density", "texture", "unboxing"},
    "install": {"install", "process", "lace-cut", "glueless", "adjustment", "styling"},
    "final": {"final-look", "dynamic", "front", "side", "back", "before-after"},
}


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", "utf-8")


def load_json(path: Path) -> Any:
    return json.loads(path.read_text("utf-8"))


def run(command: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    cache = Path(tempfile.gettempdir()) / "wig-batch-font-cache"
    cache.mkdir(parents=True, exist_ok=True)
    environment.setdefault("XDG_CACHE_HOME", str(cache))
    result = subprocess.run(command, text=True, capture_output=True, env=environment)
    if check and result.returncode:
        message = result.stderr.strip() or result.stdout.strip() or "unknown command failure"
        raise RuntimeError(f"Command failed ({Path(command[0]).name}): {message[-1600:]}")
    return result


def run_bytes(command: list[str], *, check: bool = True) -> subprocess.CompletedProcess[bytes]:
    environment = os.environ.copy()
    cache = Path(tempfile.gettempdir()) / "wig-batch-font-cache"
    cache.mkdir(parents=True, exist_ok=True)
    environment.setdefault("XDG_CACHE_HOME", str(cache))
    result = subprocess.run(command, capture_output=True, env=environment)
    if check and result.returncode:
        message = result.stderr.decode("utf-8", errors="replace").strip() or "unknown command failure"
        raise RuntimeError(f"Command failed ({Path(command[0]).name}): {message[-1600:]}")
    return result


def resolve_tool(name: str) -> str | None:
    env_value = os.environ.get(name.upper())
    if env_value and Path(env_value).is_file():
        return env_value
    system = shutil.which(name)
    if system:
        return system
    plugin_cache = Path.home() / ".codex/plugins/cache/personal/wig-video-workflow"
    matches = sorted(plugin_cache.glob(f"*/bin/{name}"), reverse=True)
    if matches:
        return str(matches[0])
    return None


def require_media_tools() -> tuple[str, str]:
    ffmpeg, ffprobe = resolve_tool("ffmpeg"), resolve_tool("ffprobe")
    missing = [n for n, p in (("ffmpeg", ffmpeg), ("ffprobe", ffprobe)) if not p]
    if missing:
        raise RuntimeError("Missing " + ", ".join(missing) + ". Set FFMPEG/FFPROBE or install FFmpeg.")
    return str(ffmpeg), str(ffprobe)


def project_root(value: str | None) -> Path:
    return Path(value).expanduser().resolve() if value else Path(__file__).resolve().parents[1]


def load_config(root: Path, value: str | None) -> dict[str, Any]:
    path = Path(value).expanduser().resolve() if value else root / "config/project.json"
    if not path.exists():
        path = root / "config/project.example.json"
    return load_json(path)


def init_project(root: Path) -> None:
    for relative in (
        "input/videos", "work/audio", "work/transcripts", "work/thumbnails", "work/proxies",
        "work/jobs", "outputs/previews", "outputs/final", "outputs/subtitles", "outputs/reports", "logs",
    ):
        (root / relative).mkdir(parents=True, exist_ok=True)
    pairs = (
        (root / "config/project.example.json", root / "config/project.json"),
        (root / "config/review.example.json", root / "config/review.json"),
    )
    for source, target in pairs:
        if source.exists() and not target.exists():
            shutil.copyfile(source, target)


def discover_videos(path: Path) -> list[Path]:
    if path.is_file() and path.suffix.lower() in VIDEO_EXTENSIONS:
        return [path.resolve()]
    if not path.exists():
        return []
    return sorted(p.resolve() for p in path.rglob("*") if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS)


def fraction(value: str | None) -> float:
    if not value or value == "0/0":
        return 0.0
    if "/" in value:
        left, right = value.split("/", 1)
        return float(left) / float(right) if float(right) else 0.0
    return float(value)


def probe(path: Path, ffprobe: str) -> dict[str, Any]:
    result = run([ffprobe, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)])
    data = json.loads(result.stdout)
    video = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    audio = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), None)
    subtitle_stream = next((s for s in data.get("streams", []) if s.get("codec_type") == "subtitle"), None)
    if not video:
        raise RuntimeError(f"No video stream: {path}")
    duration = float(data.get("format", {}).get("duration") or video.get("duration") or 0.0)
    return {
        "path": str(path), "filename": path.name, "duration": round(duration, 4),
        "width": int(video.get("width") or 0), "height": int(video.get("height") or 0),
        "fps": round(fraction(video.get("r_frame_rate") or video.get("avg_frame_rate")), 3),
        "video_codec": video.get("codec_name"), "has_audio": bool(audio),
        "audio_codec": audio.get("codec_name") if audio else None,
        "has_subtitle_stream": bool(subtitle_stream),
        "orientation": "portrait" if int(video.get("height") or 0) >= int(video.get("width") or 0) else "landscape",
    }


def media_duration(path: Path, ffprobe: str) -> float:
    result = run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)])
    return float(result.stdout.strip() or 0.0)


def frame_fingerprint(path: Path, timestamp: float, ffmpeg: str, *, size: int = 16) -> str:
    result = run_bytes([
        ffmpeg, "-v", "error", "-ss", f"{max(0.0, timestamp):.4f}", "-i", str(path),
        "-frames:v", "1", "-vf", f"scale={size}:{size}:flags=area,format=gray",
        "-f", "rawvideo", "-pix_fmt", "gray", "-",
    ])
    expected = size * size
    if len(result.stdout) < expected:
        return ""
    return result.stdout[:expected].hex()


def fingerprint_distance(left: str, right: str) -> float:
    if not left or not right:
        return 1.0
    a, b = bytes.fromhex(left), bytes.fromhex(right)
    if len(a) != len(b) or not a:
        return 1.0
    return sum(abs(x - y) for x, y in zip(a, b)) / (255.0 * len(a))


def visual_samples(path: Path, duration: float, ffmpeg: str, count: int = 12) -> list[dict[str, Any]]:
    if duration <= 0:
        return []
    values = []
    for index in range(count):
        timestamp = duration * (index + 0.5) / count
        values.append({"time": round(timestamp, 4), "fingerprint": frame_fingerprint(path, timestamp, ffmpeg)})
    return values


def visual_cluster_count(samples: list[dict[str, Any]], threshold: float) -> int:
    representatives: list[str] = []
    for item in samples:
        fingerprint = str(item.get("fingerprint") or "")
        if fingerprint and all(fingerprint_distance(fingerprint, known) >= threshold for known in representatives):
            representatives.append(fingerprint)
    return len(representatives)


def detect_bottom_text(path: Path, duration: float, ffmpeg: str, config: dict[str, Any]) -> dict[str, Any]:
    settings = config.get("subtitles", {}).get("bottom_text_detection", {})
    sample_count = max(4, int(settings.get("sample_count", 10)))
    width, height = 160, 48
    threshold = float(settings.get("contrast_threshold", 0.006))
    interval = max(0.2, duration / sample_count)
    vf = (
        f"fps=1/{interval:.6f},crop=iw*0.76:ih*0.22:iw*0.12:ih*0.66,"
        f"scale={width}:{height}:flags=area,format=gray"
    )
    result = run_bytes([
        ffmpeg, "-v", "error", "-i", str(path), "-vf", vf, "-frames:v", str(sample_count),
        "-f", "rawvideo", "-pix_fmt", "gray", "-",
    ], check=False)
    frame_size = width * height
    frames = [result.stdout[offset : offset + frame_size] for offset in range(0, len(result.stdout), frame_size)]
    frames = [frame for frame in frames if len(frame) == frame_size][:sample_count]
    scores: list[float] = []
    for frame in frames:
        contrasted = 0
        checked = 0
        for y in range(1, height - 1):
            row = y * width
            for x in range(1, width - 1):
                index = row + x
                value = frame[index]
                neighbors = (frame[index - 1], frame[index + 1], frame[index - width], frame[index + width])
                if (value >= 190 and min(neighbors) <= 85) or (value <= 70 and max(neighbors) >= 205):
                    contrasted += 1
                checked += 1
        scores.append(contrasted / max(1, checked))
    positives = sum(score >= threshold for score in scores)
    required = max(1, math.ceil(len(scores) * float(settings.get("positive_sample_ratio", 0.10)))) if scores else 1
    present = positives >= required
    confidence = min(1.0, (positives / max(1, required)) * (sum(scores) / max(1, len(scores)) / max(threshold, 1e-6))) if present else min(0.99, positives / max(1, required))
    return {
        "present": present,
        "confidence": round(confidence, 3),
        "method": "lower-center high-contrast text heuristic",
        "sample_count": len(scores),
        "positive_samples": positives,
        "required_positive_samples": required,
        "contrast_threshold": threshold,
        "scores": [round(score, 5) for score in scores],
        "crop": "x=12%-88%, y=66%-88%",
        "manual_override_file": "subtitle-review.json",
    }


def safe_id(path: Path) -> str:
    stem = re.sub(r"[^a-zA-Z0-9_-]+", "-", path.stem).strip("-").lower() or "video"
    digest = hashlib.sha1(str(path).encode("utf-8")).hexdigest()[:8]
    return f"{stem}-{digest}"


def scan(root: Path) -> dict[str, Any]:
    _, ffprobe = require_media_tools()
    videos = discover_videos(root / "input/videos")
    items = []
    for video in videos:
        item = probe(video, ffprobe)
        item["id"] = safe_id(video)
        items.append(item)
    result = {"schema_version": 1, "count": len(items), "videos": items}
    write_json(root / "work/source-index.json", result)
    return result


def detect_times(path: Path, ffmpeg: str, vf: str, pattern: str) -> list[float]:
    result = run([ffmpeg, "-hide_banner", "-nostats", "-i", str(path), "-vf", vf, "-f", "null", "-"], check=False)
    return sorted({round(float(v), 3) for v in re.findall(pattern, result.stderr)})


def detect_ranges(path: Path, ffmpeg: str, filter_name: str, start_pattern: str, end_pattern: str, *, audio: bool = False) -> list[dict[str, float]]:
    flag = "-af" if audio else "-vf"
    result = run([ffmpeg, "-hide_banner", "-nostats", "-i", str(path), flag, filter_name, "-f", "null", "-"], check=False)
    starts = [float(v) for v in re.findall(start_pattern, result.stderr)]
    ends = [float(v) for v in re.findall(end_pattern, result.stderr)]
    return [{"start": round(s, 3), "end": round(ends[i], 3)} for i, s in enumerate(starts) if i < len(ends)]


def make_contact_sheet(path: Path, output: Path, duration: float, ffmpeg: str) -> None:
    interval = max(0.25, duration / 12.0)
    vf = f"fps=1/{interval:.6f},scale=270:480:force_original_aspect_ratio=decrease,pad=270:480:(ow-iw)/2:(oh-ih)/2:black,tile=4x3"
    output.parent.mkdir(parents=True, exist_ok=True)
    run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(path), "-vf", vf, "-frames:v", "1", str(output)])


def extract_audio(path: Path, output: Path, ffmpeg: str) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(output)])


def transcript_template(path: Path, source: dict[str, Any], config: dict[str, Any]) -> None:
    if path.exists():
        return
    provider = config["transcription"].get("provider", "manual")
    write_json(path, {
        "status": "needs_review", "provider": provider, "language": config["transcription"].get("language", "en"),
        "segments": [],
        "instructions": "Paste complete English sentences with source start/end timecodes. Do not cut a sentence mid-word.",
        "source_duration": source["duration"],
    })


def maybe_local_transcribe(path: Path, audio: Path, source: dict[str, Any], config: dict[str, Any]) -> None:
    """Run faster-whisper only when explicitly configured with a local model path."""
    settings = config["transcription"]
    if settings.get("provider") != "faster-whisper":
        transcript_template(path, source, config)
        return
    if not source.get("has_audio") or not audio.exists():
        write_json(path, {
            "status": "no_audio", "provider": "faster-whisper", "language": settings.get("language", "en"),
            "segments": [], "source_duration": source["duration"],
        })
        return
    model_value = str(settings.get("whisper_model") or "").strip()
    model_path = Path(model_value).expanduser()
    if not model_path.exists() and os.environ.get("WIG_ALLOW_MODEL_DOWNLOAD") != "1":
        write_json(path, {
            "status": "backend_unavailable", "provider": "faster-whisper", "language": settings.get("language", "en"),
            "segments": [], "error": "Set whisper_model to a local model path, or explicitly set WIG_ALLOW_MODEL_DOWNLOAD=1.",
            "source_duration": source["duration"],
        })
        return
    try:
        from faster_whisper import WhisperModel  # type: ignore
        model = WhisperModel(model_value, device="cpu", compute_type="int8")
        segments, info = model.transcribe(str(audio), language=settings.get("language", "en"), vad_filter=True)
        items = [{"start": round(float(s.start), 3), "end": round(float(s.end), 3), "text": s.text.strip()} for s in segments if s.text.strip()]
        write_json(path, {"status": "needs_review", "provider": "faster-whisper", "language": info.language, "segments": items})
    except Exception as exc:
        write_json(path, {
            "status": "backend_unavailable", "provider": "faster-whisper", "language": settings.get("language", "en"),
            "segments": [], "error": str(exc), "source_duration": source["duration"],
        })


def default_shots(path: Path, source: dict[str, Any], scenes: list[float]) -> None:
    if path.exists():
        return
    points = [0.0] + [v for v in scenes if 0.0 < v < source["duration"]] + [source["duration"]]
    shots = []
    for left, right in zip(points, points[1:]):
        if right - left >= 0.4:
            shots.append({"start": round(left, 3), "end": round(right, 3), "tags": [], "quality": 0.5})
    write_json(path, {
        "reviewed": False, "shots": shots,
        "allowed_tags": sorted(HOOK_TAGS | set().union(*ROLE_TAGS.values()) | {"talking-head", "invalid", "blurred", "blocked", "burned-subtitle"}),
        "instructions": "Inspect contact-sheet.jpg and add evidence-based tags. Mark invalid/blurred/blocked shots before planning.",
    })


def enrich_shot_fingerprints(path: Path, source_path: Path, ffmpeg: str) -> None:
    data = load_json(path)
    changed = False
    for shot in data.get("shots", []):
        if not shot.get("fingerprint"):
            midpoint = (float(shot["start"]) + float(shot["end"])) / 2.0
            shot["fingerprint"] = frame_fingerprint(source_path, midpoint, ffmpeg)
            changed = True
    if changed:
        write_json(path, data)


def analyze_one(root: Path, source: dict[str, Any], config: dict[str, Any]) -> Path:
    ffmpeg, _ = require_media_tools()
    video = Path(source["path"])
    job = root / "work/jobs" / source["id"]
    job.mkdir(parents=True, exist_ok=True)
    scenes = detect_times(video, ffmpeg, "select='gt(scene,0.28)',showinfo", r"pts_time:([0-9.]+)")
    freezes = detect_ranges(video, ffmpeg, "freezedetect=n=-60dB:d=0.6", r"freeze_start: ([0-9.]+)", r"freeze_end: ([0-9.]+)")
    blacks = detect_ranges(video, ffmpeg, "blackdetect=d=0.3:pix_th=0.10", r"black_start:([0-9.]+)", r"black_end:([0-9.]+)")
    silences = []
    if source.get("has_audio"):
        silences = detect_ranges(video, ffmpeg, "silencedetect=noise=-35dB:d=0.35", r"silence_start: ([0-9.]+)", r"silence_end: ([0-9.]+)", audio=True)
        extract_audio(video, job / "audio.wav", ffmpeg)
    sheet = job / "contact-sheet.jpg"
    make_contact_sheet(video, sheet, source["duration"], ffmpeg)
    samples = visual_samples(video, float(source["duration"]), ffmpeg)
    bottom_text = detect_bottom_text(video, float(source["duration"]), ffmpeg, config)
    manifest = {
        "schema_version": 1, "source": source, "scene_changes": scenes, "silences": silences,
        "freezes": freezes, "black_ranges": blacks, "contact_sheet": str(sheet), "review_required": True,
        "visual_samples": samples,
        "visual_cluster_count": visual_cluster_count(samples, float(config.get("editing", {}).get("min_visual_distance", 0.075))),
        "bottom_text_detection": bottom_text,
    }
    write_json(job / "manifest.json", manifest)
    default_shots(job / "manual-shots.json", source, scenes)
    enrich_shot_fingerprints(job / "manual-shots.json", video, ffmpeg)
    subtitle_review = job / "subtitle-review.json"
    if not subtitle_review.exists():
        write_json(subtitle_review, {
            "source_has_bottom_subtitles": None,
            "automatic_detection": bottom_text,
            "instructions": "Set source_has_bottom_subtitles to true or false to override automatic lower-caption detection.",
        })
    else:
        review = load_json(subtitle_review)
        review["automatic_detection"] = bottom_text
        write_json(subtitle_review, review)
    maybe_local_transcribe(job / "transcript.json", job / "audio.wav", source, config)
    review_source = root / "config/review.example.json"
    if review_source.exists() and not (job / "review.json").exists():
        shutil.copyfile(review_source, job / "review.json")
    return job


def analyze_all(root: Path, config: dict[str, Any]) -> list[Path]:
    index = scan(root)
    return [analyze_one(root, source, config) for source in index["videos"]]


def usable_shots(job: Path, duration: float) -> list[dict[str, Any]]:
    data = load_json(job / "manual-shots.json")
    shots = []
    for item in data.get("shots", []):
        tags = set(item.get("tags") or [])
        start, end = max(0.0, float(item["start"])), min(duration, float(item["end"]))
        if end - start >= 0.4 and not tags.intersection({"invalid", "blurred", "blocked"}):
            shots.append({**item, "start": start, "end": end, "tags": sorted(tags)})
    return shots


def copy_pack(tags: set[str]) -> dict[str, Any]:
    candidates = []
    if "glueless" in tags:
        candidates.append("No glue? This install just got easier.")
    if "before-after" in tags:
        candidates.append("Wait for this before-and-after.")
    if "lace" in tags or "hairline" in tags:
        candidates.append("Look how natural this hairline looks.")
    if "install" in tags or "process" in tags:
        candidates.append("Watch this install come together.")
    if "final-look" in tags:
        candidates.append("The final look says everything.")
    for fallback in ("Watch this wig transformation.", "Would you wear this look?", "Save this for your next install."):
        if fallback not in candidates:
            candidates.append(fallback)
    hooks = candidates[:5]
    return {
        "status": "needs_claim_review", "hook_candidates_en": hooks,
        "hook_candidates_zh": ["看看这次假发造型变化。", "你会尝试这个造型吗？", "保存下来，下次安装时参考。"],
        "selected_hook": hooks[0], "cta_candidates": ["Would you wear this look?", "Save this for your next install.", "Check the link for details."],
        "tiktok_title": "A closer look at this wig transformation",
        "description": "From the product details to the finished look.",
        "hashtags": ["#WigInstall", "#WigTransformation", "#HairTok", "#GluelessWig"],
        "voiceover_script_en": "", "voiceover_script_zh": "",
        "warning": "Only keep claims supported by the source video and product documentation.",
    }


def overlaps(start: float, end: float, ranges: list[dict[str, float]]) -> bool:
    return any(start < float(r["end"]) and end > float(r["start"]) for r in ranges)


def subtitle_settings_for_job(job: Path, config: dict[str, Any]) -> dict[str, Any]:
    settings = dict(config.get("subtitles", {}))
    manifest = load_json(job / "manifest.json")
    automatic = bool(manifest.get("bottom_text_detection", {}).get("present", False))
    manual: bool | None = None
    review_path = job / "subtitle-review.json"
    if review_path.exists():
        value = load_json(review_path).get("source_has_bottom_subtitles")
        if isinstance(value, bool):
            manual = value
    shots = load_json(job / "manual-shots.json")
    tag_detected = any("burned-subtitle" in set(shot.get("tags") or []) for shot in shots.get("shots", []))
    detected = manual if manual is not None else (tag_detected or automatic)
    conditional = bool(settings.get("auto_skip_if_source_bottom_text", True))
    settings["source_bottom_text_detected"] = detected
    settings["source_bottom_text_detection_source"] = "manual" if manual is not None else ("shot-tag" if tag_detected else "automatic")
    settings["burn_in"] = bool(settings.get("enabled", True)) and not (conditional and detected)
    settings["decision"] = "skip_source_bottom_text" if not settings["burn_in"] and detected else "burn_voiceover_bottom"
    return settings


def adaptive_target(manifest: dict[str, Any], config: dict[str, Any], shot_count: int) -> tuple[float, dict[str, Any]]:
    duration = float(manifest["source"]["duration"])
    output = config["output"]
    base = float(output["short_source_target"] if duration < 20.0 else output["normal_target"])
    source_cap = max(0.6, duration - min(0.15, duration * 0.03))
    distance_threshold = float(config.get("editing", {}).get("min_visual_distance", 0.12))
    clusters = visual_cluster_count(manifest.get("visual_samples", []), distance_threshold)
    if duration <= 4.0:
        diversity_cap = source_cap
    elif clusters <= 1:
        diversity_cap = 6.0
    elif clusters <= 3:
        diversity_cap = 8.0
    elif clusters <= 5 or shot_count <= 2:
        diversity_cap = 10.0
    elif shot_count <= 4:
        diversity_cap = 12.0
    else:
        diversity_cap = base
    target = min(float(output["max_duration"]), base, source_cap, diversity_cap)
    return target, {
        "source_duration": round(duration, 4), "base_target": round(base, 4),
        "source_cap": round(source_cap, 4), "diversity_cap": round(diversity_cap, 4),
        "scene_shot_count": shot_count, "visual_cluster_count": clusters,
        "minimum_visual_distance": distance_threshold,
        "rule": "never extend or repeat footage to reach a duration target",
    }


def role_sequence(target: float, rng: random.Random) -> list[str]:
    if target < 4.0:
        return ["hook", "final"]
    if target < 7.0:
        return ["hook", "install", "final"]
    if target < 10.0:
        return ["hook", "product", "install", "final"]
    roles = ["hook", "product", "install", "final", "final"]
    if target >= 13.0:
        roles.insert(3, rng.choice(["product", "install", "final"]))
    return roles


def candidate_windows(manifest: dict[str, Any], shots: list[dict[str, Any]], desired_length: float) -> list[dict[str, Any]]:
    duration = float(manifest["source"]["duration"])
    candidates = []
    for sample in manifest.get("visual_samples", []):
        center = float(sample["time"])
        containing = next((shot for shot in shots if float(shot["start"]) <= center <= float(shot["end"])), None)
        left = float(containing["start"]) if containing else 0.0
        right = float(containing["end"]) if containing else duration
        length = min(desired_length, right - left, duration)
        if length < 0.4:
            continue
        start = max(left, min(right - length, center - length / 2.0))
        candidates.append({
            "start": start, "end": start + length, "tags": list(containing.get("tags", [])) if containing else [],
            "quality": float(containing.get("quality", 0.5)) if containing else 0.5,
            "fingerprint": sample.get("fingerprint", ""), "center": center,
        })
    if not candidates:
        for shot in shots:
            length = min(desired_length, float(shot["end"]) - float(shot["start"]))
            center = (float(shot["start"]) + float(shot["end"])) / 2.0
            candidates.append({
                "start": max(float(shot["start"]), center - length / 2.0), "end": min(float(shot["end"]), center + length / 2.0),
                "tags": shot.get("tags", []), "quality": float(shot.get("quality", 0.5)),
                "fingerprint": shot.get("fingerprint", ""), "center": center,
            })
    unique = {}
    for candidate in candidates:
        unique[(round(float(candidate["start"]), 2), round(float(candidate["end"]), 2))] = candidate
    return list(unique.values())


def choose_window(
    candidates: list[dict[str, Any]], role: str, duration: float, rng: random.Random,
    used_ranges: list[tuple[float, float]], used_fingerprints: list[str], blocked: list[dict[str, float]],
    min_visual_distance: float,
) -> dict[str, Any] | None:
    desired = HOOK_TAGS if role == "hook" else ROLE_TAGS.get(role, set())
    preferred_fraction = {"hook": 0.80, "product": 0.18, "install": 0.48, "final": 0.88}.get(role, 0.50)
    pool = []
    for candidate in candidates:
        start, end = float(candidate["start"]), float(candidate["end"])
        if any(start < used_end + 0.08 and end > used_start - 0.08 for used_start, used_end in used_ranges):
            continue
        if overlaps(start, end, blocked):
            continue
        fingerprint = str(candidate.get("fingerprint") or "")
        if fingerprint and any(fingerprint_distance(fingerprint, known) < min_visual_distance for known in used_fingerprints):
            continue
        tag_match = bool(set(candidate.get("tags") or []).intersection(desired))
        position_score = 1.0 - abs(float(candidate.get("center", (start + end) / 2.0)) / max(duration, 0.001) - preferred_fraction)
        score = (2.0 if tag_match else 0.0) + float(candidate.get("quality", 0.5)) + position_score
        pool.append((score, candidate))
    if not pool:
        return None
    pool.sort(key=lambda item: item[0], reverse=True)
    top_score = pool[0][0]
    top = [candidate for score, candidate in pool if score >= top_score - 0.12]
    return rng.choice(top)


def build_plan(job: Path, config: dict[str, Any], seed: int, version: int) -> dict[str, Any]:
    manifest = load_json(job / "manifest.json")
    source = manifest["source"]
    duration = float(source["duration"])
    shots = usable_shots(job, duration)
    transcript = load_json(job / "transcript.json")
    rng = random.Random(seed)
    output = config["output"]
    edit = config["editing"]
    target, target_reason = adaptive_target(manifest, config, len(shots))
    cluster_limit = max(1, int(target_reason.get("visual_cluster_count") or 1))
    roles = role_sequence(target, rng)[: min(int(edit["max_segments"]), cluster_limit)]
    used: list[tuple[float, float]] = []
    used_fingerprints: list[str] = []
    segments: list[dict[str, Any]] = []
    rhythm = (0.82, 1.18, 0.92, 1.10, 0.88, 1.08, 1.0)
    desired_base = target / max(1, len(roles))
    candidate_length = min(float(edit["segment_max"]), max(float(edit["segment_min"]), desired_base * 1.15))
    candidates = candidate_windows(manifest, shots, candidate_length)
    blocked = manifest.get("freezes", []) + manifest.get("black_ranges", [])
    min_visual_distance = float(edit.get("min_visual_distance", 0.075))
    for index, role in enumerate(roles[: int(edit["max_segments"])]):
        selected = choose_window(candidates, role, duration, rng, used, used_fingerprints, blocked, min_visual_distance)
        if selected is None:
            continue
        start, available = float(selected["start"]), float(selected["end"] - selected["start"])
        tags = selected.get("tags", [])
        maximum = float(edit["segment_max"] if len(roles) == 1 else (edit["hook_max"] if role == "hook" else edit["segment_max"]))
        minimum = min(available, float(edit["hook_min"] if role == "hook" else edit["segment_min"]))
        length = min(maximum, available, max(minimum, desired_base * rhythm[index % len(rhythm)]))
        if start + length < float(selected["end"]):
            center = float(selected.get("center", start + available / 2.0))
            start = max(float(selected["start"]), min(float(selected["end"]) - length, center - length / 2.0))
        speed = round(rng.uniform(0.97, 1.03), 4)
        segment = {
            "index": len(segments), "role": role, "source": source["path"], "start": round(start, 4),
            "source_duration": round(length, 4), "output_duration": round(length / speed, 4),
            "speed": speed, "kind": "visual", "tags": tags,
            "zoom": round(rng.uniform(1.03, 1.08), 4), "shift_x": rng.randint(-25, 25), "shift_y": rng.randint(-25, 25),
            "saturation": round(rng.uniform(0.96, 1.05), 4), "brightness": round(rng.uniform(-0.02, 0.02), 4),
            "contrast": round(rng.uniform(0.98, 1.04), 4), "sharpness": round(rng.uniform(0.0, 0.35), 3),
            "transition": "hard-cut",
        }
        for utterance in transcript.get("segments", []):
            if float(utterance["start"]) >= start - 0.05 and float(utterance["end"]) <= start + length + 0.05:
                segment["kind"] = "speech"
                segment["source_duration"] = round(float(utterance["end"]) - float(utterance["start"]), 4)
                segment["start"] = round(float(utterance["start"]), 4)
                segment["output_duration"] = round(segment["source_duration"] / speed, 4)
                break
        used.append((segment["start"], segment["start"] + segment["source_duration"]))
        if selected.get("fingerprint"):
            used_fingerprints.append(str(selected["fingerprint"]))
        segments.append(segment)
    if not segments:
        raise RuntimeError(f"{source['filename']}: no non-overlapping, visually distinct segments remain; review manual-shots.json")
    timeline = 0.0
    for item in segments:
        item["timeline_start"] = round(timeline, 4)
        timeline += float(item["output_duration"])
    all_tags = set(t for shot in shots for t in shot.get("tags", []))
    copy = copy_pack(all_tags)
    selected_lines = []
    for segment in segments:
        left, right = float(segment["start"]), float(segment["start"] + segment["source_duration"])
        for utterance in transcript.get("segments", []):
            if float(utterance["start"]) >= left - 0.08 and float(utterance["end"]) <= right + 0.08:
                text = str(utterance.get("text") or "").strip()
                if text and text not in selected_lines:
                    selected_lines.append(text)
    if not selected_lines:
        selected_lines = [str(item.get("text") or "").strip() for item in transcript.get("segments", []) if str(item.get("text") or "").strip()][:2]
    copy["voiceover_script_en"] = " ".join(selected_lines)
    copy["voiceover_script_zh"] = "待人工根据已审核英文脚本翻译"
    subtitles = subtitle_settings_for_job(job, config)
    warnings = []
    if not load_json(job / "manual-shots.json").get("reviewed"):
        warnings.append("Manual shot tags are not approved.")
    base_target = float(output["short_source_target"] if duration < 20.0 else output["normal_target"])
    if target < base_target:
        warnings.append("Adaptive target shortened for source length or low visual diversity; footage was not repeated to fill time.")
    if len(segments) < len(roles):
        warnings.append("Plan stopped early because no additional non-overlapping, visually distinct shot was available.")
    if subtitles.get("decision") == "skip_source_bottom_text":
        warnings.append("Voiceover subtitles skipped because source bottom text was detected; confirm subtitle-review.json.")
    plan = {
        "schema_version": 1, "workflow": "wig-single-video-batch", "seed": seed, "version": version,
        "source_id": source["id"], "source": source["path"], "output_profile": output,
        "audio": config["audio"], "subtitles": subtitles, "segments": segments,
        "estimated_duration": round(timeline, 4), "copy": copy,
        "adaptive_target": target_reason,
        "visual_deduplication": {"minimum_fingerprint_distance": min_visual_distance, "selected_fingerprint_count": len(used_fingerprints)},
        "warnings": warnings,
    }
    return plan


def plan_job(job: Path, config: dict[str, Any]) -> list[Path]:
    output = job / "plans"
    output.mkdir(parents=True, exist_ok=True)
    paths = []
    opening_signatures: set[tuple[float, float]] = set()
    for index in range(int(config["versions_per_video"])):
        base_seed = int(config["seed"]) + index * 9973
        plan = None
        seed = base_seed
        for attempt in range(12):
            seed = base_seed + attempt * 101
            candidate = build_plan(job, config, seed, index + 1)
            opening = candidate["segments"][0]
            signature = (round(float(opening["start"]), 1), round(float(opening["source_duration"]), 1))
            if signature not in opening_signatures:
                plan = candidate
                opening_signatures.add(signature)
                break
        if plan is None:
            plan = candidate
            plan["warnings"].append("Could not find a fully distinct opening range; manual timeline review required.")
        path = output / f"v{index + 1:02}_s{seed}.plan.json"
        write_json(path, plan)
        write_json(output / f"v{index + 1:02}_s{seed}.copy.json", plan["copy"])
        paths.append(path)
    return paths


def srt_timestamp(seconds: float) -> str:
    millis = max(0, int(round(seconds * 1000)))
    hours, rem = divmod(millis, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02}:{minutes:02}:{secs:02},{ms:03}"


def wrap_caption(text: str, limit: int) -> str:
    words, lines, current = text.strip().split(), [], []
    for word in words:
        candidate = " ".join(current + [word])
        if current and len(candidate) > limit:
            lines.append(" ".join(current)); current = [word]
        else:
            current.append(word)
    if current:
        lines.append(" ".join(current))
    return "\n".join(lines[:2])


def tiktok_title_from_script(script: str, script_title: str = "") -> str:
    text = f"{script_title} {script}".lower()
    rules = (
        (("sleep", "flattened"), "Slept on My Curls… Then THIS Happened 😳✨"),
        (("loose", "shapeless"), "Brushed Out My Curls—Here’s How I Brought Them Back 👀"),
        (("low-maintenance", "maintenance routine"), "The Low-Maintenance Curl Routine I Needed 💦"),
        (("two looks", "different looks"), "ONE Wig, TWO Completely Different Looks 😍"),
        (("morning", "get out the door"), "This Quick Curl Refresh Saved My Morning ⏰"),
        (("put on and take off", "removing glue"), "Glue Who This Wig Goes On—and Off—in Minutes 🙌"),
        (("baby hairs", "recreating"), "I’m Never Redoing My Baby Hairs Again 😮‍💨"),
        (("wet or fluffy", "fluffy volume"), "Wet & Defined or BIG & Fluffy—Which Look Wins 👀"),
        (("natural hairline", "blend into the scalp"), "This Hairline Had Me Looking Twice 😳"),
        (("five minutes", "about five minutes"), "No Plucking. No Bleaching. Ready in 5 Minutes ⏱️"),
    )
    for needles, title in rules:
        if all(needle in text for needle in needles):
            return title
    if "glueless" in text:
        return "No Glue, No Stress—Look at This Install 😳"
    if "curls" in text or "curly" in text:
        return "Wait Until You See These Curls Come Back to Life ✨"
    if script_title.strip():
        return f"{script_title.strip()}—Wait for the Final Look 👀"
    return "This Wig Transformation Had Me Looking Twice 👀"


def safe_title_filename(title: str, version: int = 1) -> str:
    value = unicodedata.normalize("NFKC", title).replace("/", " ").replace(":", " ").replace("\x00", " ")
    value = re.sub(r"\s+", " ", value).strip(" .")
    value = value[:120].rstrip(" .") or "TikTok Wig Transformation"
    return f"{value} (v{version:02})" if version > 1 else value


def caption_chunks(text: str, limit: int) -> list[str]:
    words = text.strip().split()
    chunks, current = [], []
    for word in words:
        candidate = " ".join(current + [word])
        if current and (len(candidate) > limit * 2 or len(current) >= 8):
            chunks.append(" ".join(current)); current = [word]
        else:
            current.append(word)
    if current:
        chunks.append(" ".join(current))
    return chunks


def build_srt(job: Path, plan: dict[str, Any], destination: Path, voiceover_duration: float | None = None) -> None:
    transcript = load_json(job / "transcript.json")
    cues = []
    limit = int(plan["subtitles"].get("max_chars_per_line", 28))
    script = str(plan.get("copy", {}).get("voiceover_script_en") or "").strip()
    if script and voiceover_duration and voiceover_duration > 0:
        chunks = caption_chunks(script, limit)
        counts = [max(1, len(chunk.split())) for chunk in chunks]
        total_words = sum(counts)
        cursor = 0.0
        duration = min(float(plan.get("estimated_duration") or voiceover_duration), voiceover_duration)
        for chunk, count in zip(chunks, counts):
            cue_duration = duration * count / max(1, total_words)
            cues.append((cursor, min(duration, cursor + cue_duration), wrap_caption(chunk, limit)))
            cursor += cue_duration
    else:
        for segment in plan["segments"]:
            left, right = float(segment["start"]), float(segment["start"] + segment["source_duration"])
            for utterance in transcript.get("segments", []):
                u_start, u_end = float(utterance["start"]), float(utterance["end"])
                if u_start >= left - 0.08 and u_end <= right + 0.08:
                    start = float(segment["timeline_start"]) + max(0.0, u_start - left) / float(segment["speed"])
                    end = min(float(segment["timeline_start"]) + float(segment["output_duration"]), start + (u_end - u_start) / float(segment["speed"]))
                    cues.append((start, end, wrap_caption(str(utterance["text"]), limit)))
    lines = []
    for index, (start, end, text) in enumerate(cues, 1):
        lines.extend([str(index), f"{srt_timestamp(start)} --> {srt_timestamp(end)}", text, ""])
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text("\n".join(lines), "utf-8")


def filter_escape(path: Path) -> str:
    return str(path.resolve()).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def normalize_segment(segment: dict[str, Any], output: Path, config: dict[str, Any], preview: bool, ffmpeg: str, has_audio: bool) -> None:
    profile = config["output"]
    width, height = (540, 960) if preview else (int(profile["width"]), int(profile["height"]))
    fps = 30 if preview else int(profile["fps"])
    zoom = float(segment["zoom"])
    shift_x = int(segment["shift_x"] * width / int(profile["width"]))
    shift_y = int(segment["shift_y"] * height / int(profile["height"]))
    vf = (
        f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,crop={width}:{height},"
        f"scale='trunc(iw*{zoom:.4f}/2)*2':'trunc(ih*{zoom:.4f}/2)*2':flags=lanczos,"
        f"crop={width}:{height}:max(0\\,min(iw-ow\\,(iw-ow)/2+{shift_x})):max(0\\,min(ih-oh\\,(ih-oh)/2+{shift_y})),"
        f"eq=brightness={float(segment['brightness']):.4f}:contrast={float(segment['contrast']):.4f}:saturation={float(segment['saturation']):.4f},"
        f"unsharp=5:5:{float(segment['sharpness']):.3f}:5:5:0,setpts=PTS/{float(segment['speed']):.6f},fps={fps},setsar=1,format=yuv420p"
    )
    command = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{float(segment['start']):.4f}", "-t", f"{float(segment['source_duration']):.4f}", "-i", str(segment["source"])]
    audio_mode = config["audio"].get("mode", "original")
    audio_index = "0:a:0"
    if not has_audio or audio_mode == "ai":
        command.extend(["-f", "lavfi", "-t", f"{float(segment['source_duration']):.4f}", "-i", "anullsrc=r=48000:cl=stereo"])
        audio_index = "1:a:0"
    af = f"aresample=48000,atempo={float(segment['speed']):.6f},loudnorm=I=-16:LRA=11:TP=-1.5"
    command.extend([
        "-map", "0:v:0", "-map", audio_index, "-vf", vf, "-af", af,
        "-c:v", profile["video_codec"], "-preset", "veryfast" if preview else profile["preset"], "-crf", "28" if preview else str(profile["crf"]),
        "-c:a", profile["audio_codec"], "-b:a", "128k" if preview else "192k", "-ar", "48000", "-ac", "2", "-shortest", str(output),
    ])
    run(command)


def render_plan(job: Path, plan_path: Path, config: dict[str, Any], root: Path, preview: bool) -> Path:
    ffmpeg, ffprobe = require_media_tools()
    plan = load_json(plan_path)
    source_info = load_json(job / "manifest.json")["source"]
    script = str(plan.get("copy", {}).get("voiceover_script_en") or "").strip()
    title = str(plan.get("copy", {}).get("tiktok_title") or "").strip()
    if not title or (title == "A closer look at this wig transformation" and script):
        title = tiktok_title_from_script(script, str(plan.get("copy", {}).get("script_title") or ""))
        plan["copy"]["tiktok_title"] = title
    stem = safe_title_filename(title, int(plan["version"]) if int(config.get("versions_per_video", 1)) > 1 else 1)
    directory_key = "preview_directory" if preview else "final_directory"
    directory_default = "outputs/previews" if preview else "outputs/final"
    directory_value = Path(str(config["output"].get(directory_key, directory_default)))
    out_dir = directory_value if directory_value.is_absolute() else root / directory_value
    destination = out_dir / f"{stem}.mp4"
    destination.parent.mkdir(parents=True, exist_ok=True)
    subtitle_directory = Path(str(config["output"].get("subtitle_directory", "outputs/subtitles")))
    subtitle_dir = subtitle_directory if subtitle_directory.is_absolute() else root / subtitle_directory
    subtitle = subtitle_dir / f"{stem}.srt"
    voice_path: Path | None = None
    voice_duration: float | None = None
    voice_tempo = 1.0
    effective_voice_duration: float | None = None
    if config["audio"].get("mode") == "ai":
        voice = str(config["audio"].get("voiceover_audio_path") or "").strip()
        request = {
            "status": "audio_required", "provider": config["audio"].get("tts_provider", "placeholder"),
            "script": plan["copy"].get("voiceover_script_en", ""), "commercial_use_confirmation_required": True,
            "voice_cloning_allowed": False,
            "default_voice_profile": config["audio"].get("default_voice_profile", ""),
            "default_voice_generator": config["audio"].get("default_voice_generator", ""),
            "default_voice_python": config["audio"].get("default_voice_python", ""),
            "default_voice_locked": bool(config["audio"].get("default_voice_locked", False)),
            "expected_output": str(job / f"voiceover-v{plan['version']:02}.wav"),
        }
        write_json(job / f"tts-request-v{plan['version']:02}.json", request)
        if not voice or not Path(voice).expanduser().exists():
            raise RuntimeError(f"AI voice mode needs an approved audio file. Request written to {job}")
        voice_path = Path(voice).expanduser().resolve()
        voice_duration = media_duration(voice_path, ffprobe)
        visual_duration = sum(float(segment["output_duration"]) for segment in plan["segments"])
        if visual_duration <= 0:
            raise RuntimeError("Visual timeline is empty")
        required_tempo = voice_duration / visual_duration
        maximum_tempo = float(config.get("editing", {}).get("max_speech_speed", 1.3))
        if required_tempo > maximum_tempo + 0.01:
            raise RuntimeError(
                f"Voiceover is {voice_duration:.2f}s but the distinct visual timeline is {visual_duration:.2f}s. "
                f"Shorten and regenerate the script; footage will not be repeated to fill time. Maximum voice tempo is {maximum_tempo:.2f}x."
            )
        voice_tempo = max(1.0, required_tempo)
        effective_voice_duration = voice_duration / voice_tempo
    build_srt(job, plan, subtitle, effective_voice_duration)
    plan["render_metadata"] = {
        "output_title": title, "output_filename": destination.name,
        "voiceover_duration": round(voice_duration, 4) if voice_duration is not None else None,
        "voiceover_tempo": round(voice_tempo, 5),
        "subtitle_decision": plan.get("subtitles", {}).get("decision", "configured"),
    }
    write_json(plan_path, plan)
    music_path: Path | None = None
    music = str(config["audio"].get("music_path") or "").strip()
    if music:
        candidate = Path(music).expanduser()
        if not candidate.exists():
            raise RuntimeError(f"Configured music file does not exist: {candidate}")
        music_path = candidate.resolve()
    with tempfile.TemporaryDirectory(prefix="wig-batch-", dir=str(root / "work")) as temp_value:
        temp = Path(temp_value)
        clips = []
        for index, segment in enumerate(plan["segments"]):
            clip = temp / f"clip-{index:03}.mp4"
            normalize_segment(segment, clip, config, preview, ffmpeg, bool(source_info.get("has_audio")))
            clips.append(clip)
        command = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error"]
        for clip in clips:
            command.extend(["-i", str(clip)])
        inputs = "".join(f"[{i}:v][{i}:a]" for i in range(len(clips)))
        filters = [f"{inputs}concat=n={len(clips)}:v=1:a=1[vcat][acat]"]
        video_label = "vcat"
        subtitle_settings = plan.get("subtitles", config.get("subtitles", {}))
        if subtitle_settings.get("enabled") and subtitle_settings.get("burn_in") and subtitle.stat().st_size:
            style = subtitle_settings
            # libass scales ASS style units to the render frame automatically. Keep the
            # same values for preview and final so the caption occupies the same visual
            # proportion at 540x960 and 1080x1920.
            font_size = int(style.get("font_size", 11))
            margin_v = int(style.get("margin_v", 22))
            margin_h = int(style.get("margin_h", 12))
            outline = float(style.get("outline_width", 1.5))
            shadow = float(style.get("shadow_depth", 0.0))
            force = f"FontName={style['font']},FontSize={font_size},Bold=1,PrimaryColour={style['primary_color']},OutlineColour={style['outline_color']},BorderStyle=1,Outline={outline:g},Shadow={shadow:g},Alignment=2,MarginV={margin_v},MarginL={margin_h},MarginR={margin_h}"
            filters.append(f"[{video_label}]subtitles='{filter_escape(subtitle)}':force_style='{force}'[vsub]")
            video_label = "vsub"
        profile = config["output"]
        joined = temp / "joined.mp4" if (voice_path or music_path) else destination
        command.extend([
            "-filter_complex", ";".join(filters), "-map", f"[{video_label}]", "-map", "[acat]",
            "-c:v", profile["video_codec"], "-preset", "veryfast" if preview else profile["preset"], "-crf", "28" if preview else str(profile["crf"]),
            "-c:a", profile["audio_codec"], "-b:a", "128k" if preview else "192k", "-movflags", "+faststart", str(joined),
        ])
        run(command)
        audio_bitrate = "128k" if preview else "192k"
        voice_filter = f"atempo={voice_tempo:.8f},loudnorm=I=-16:LRA=11:TP=-1.5" if voice_tempo > 1.0001 else "loudnorm=I=-16:LRA=11:TP=-1.5"
        if voice_path and music_path:
            music_volume = float(config["audio"].get("music_volume", 0.10))
            run([
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(joined), "-i", str(voice_path),
                "-stream_loop", "-1", "-i", str(music_path),
                "-filter_complex", f"[1:a]{voice_filter}[voice];[2:a]volume={music_volume:.4f}[music];[voice][music]amix=inputs=2:duration=first:dropout_transition=2[aout]",
                "-map", "0:v:0", "-map", "[aout]", "-c:v", "copy", "-c:a", profile["audio_codec"], "-b:a", audio_bitrate,
                "-shortest", "-movflags", "+faststart", str(destination),
            ])
        elif voice_path:
            run([
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(joined), "-i", str(voice_path),
                "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", profile["audio_codec"],
                "-b:a", audio_bitrate, "-af", voice_filter,
                "-shortest", "-movflags", "+faststart", str(destination),
            ])
        elif music_path:
            music_volume = float(config["audio"].get("music_volume", 0.10))
            run([
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(joined),
                "-stream_loop", "-1", "-i", str(music_path),
                "-filter_complex", f"[0:a]loudnorm=I=-16:LRA=11:TP=-1.5[voice];[1:a]volume={music_volume:.4f}[music];[voice][music]amix=inputs=2:duration=first:dropout_transition=2[aout]",
                "-map", "0:v:0", "-map", "[aout]", "-c:v", "copy", "-c:a", profile["audio_codec"], "-b:a", audio_bitrate,
                "-shortest", "-movflags", "+faststart", str(destination),
            ])
    return destination


def review_ok(job: Path) -> tuple[bool, list[str]]:
    review = load_json(job / "review.json")
    missing = [key for key in REVIEW_KEYS if review.get(key) is not True]
    return not missing, missing


def verify_video(path: Path, config: dict[str, Any], preview: bool = False) -> dict[str, Any]:
    ffmpeg, ffprobe = require_media_tools()
    info = probe(path, ffprobe)
    expected_w, expected_h = ((540, 960) if preview else (int(config["output"]["width"]), int(config["output"]["height"])))
    expected_fps = 30 if preview else int(config["output"]["fps"])
    failures = []
    if (info["width"], info["height"]) != (expected_w, expected_h): failures.append("resolution")
    if info["fps"] < expected_fps - 0.5: failures.append("fps")
    if not info["has_audio"]: failures.append("missing_audio")
    if info["duration"] > float(config["output"]["max_duration"]) + 0.5: failures.append("too_long")
    freezes = detect_ranges(path, ffmpeg, "freezedetect=n=-60dB:d=0.6", r"freeze_start: ([0-9.]+)", r"freeze_end: ([0-9.]+)")
    blacks = detect_ranges(path, ffmpeg, "blackdetect=d=0.3:pix_th=0.10", r"black_start:([0-9.]+)", r"black_end:([0-9.]+)")
    if freezes: failures.append("freeze_over_0.6s")
    if blacks: failures.append("black_frames")
    return {
        "file": str(path), "ok": not failures, "failures": failures, "metadata": info,
        "freeze_ranges": freezes, "black_ranges": blacks,
        "manual_checks": ["opening claim within 3 seconds", "subtitle safe area", "face/hairline visibility", "product color", "music licensing", "complete sentence endings"],
    }


def jobs(root: Path) -> list[Path]:
    base = root / "work/jobs"
    return sorted(p.parent for p in base.glob("*/manifest.json")) if base.exists() else []


def command_doctor(args: argparse.Namespace) -> int:
    root = project_root(args.root)
    report: dict[str, Any] = {"python": sys.executable, "python_version": sys.version.split()[0], "project_root": str(root)}
    try:
        ffmpeg, ffprobe = require_media_tools()
        filters = run([ffmpeg, "-hide_banner", "-filters"], check=False).stdout
        report.update({"ffmpeg": ffmpeg, "ffprobe": ffprobe, "filters": {name: name in filters for name in ("subtitles", "freezedetect", "blackdetect")}})
        report["ok"] = all(report["filters"].values())
    except RuntimeError as exc:
        report.update({"ok": False, "error": str(exc)})
    write_json(root / "outputs/reports/doctor.json", report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 2


def command_init(args: argparse.Namespace) -> int:
    root = project_root(args.root); init_project(root); print(root); return 0


def command_scan(args: argparse.Namespace) -> int:
    root = project_root(args.root); init_project(root); result = scan(root); print(root / "work/source-index.json"); return 0 if result["count"] else 3


def command_analyze(args: argparse.Namespace) -> int:
    root = project_root(args.root); init_project(root); config = load_config(root, args.config)
    paths = analyze_all(root, config)
    for path in paths: print(path)
    return 0 if paths else 3


def command_plan(args: argparse.Namespace) -> int:
    root = project_root(args.root); config = load_config(root, args.config)
    selected = [Path(args.job).resolve()] if args.job else jobs(root)
    for job in selected:
        for path in plan_job(job, config): print(path)
    return 0 if selected else 3


def command_render(args: argparse.Namespace) -> int:
    root = project_root(args.root); config = load_config(root, args.config)
    selected = [Path(args.job).resolve()] if args.job else jobs(root)
    rendered = []
    for job in selected:
        for plan in sorted((job / "plans").glob("*.plan.json")):
            rendered.append(render_plan(job, plan, config, root, preview=True))
    for path in rendered: print(path)
    return 0 if rendered else 3


def command_finalize(args: argparse.Namespace) -> int:
    root = project_root(args.root); config = load_config(root, args.config); job = Path(args.job).resolve()
    ok, missing = review_ok(job)
    if not ok: raise RuntimeError("Final export blocked. Review fields still false: " + ", ".join(missing))
    plans = [Path(args.plan).resolve()] if args.plan else sorted((job / "plans").glob("*.plan.json"))
    for plan in plans: print(render_plan(job, plan, config, root, preview=False))
    return 0


def command_verify(args: argparse.Namespace) -> int:
    root = project_root(args.root); config = load_config(root, args.config); target = Path(args.input).resolve()
    videos = discover_videos(target)
    reports = [verify_video(video, config, preview=args.preview) for video in videos]
    output = root / "outputs/reports/verification.json"; write_json(output, {"all_ok": bool(reports) and all(r["ok"] for r in reports), "results": reports}); print(output)
    return 0 if reports and all(r["ok"] for r in reports) else 2


def command_batch(args: argparse.Namespace) -> int:
    root = project_root(args.root); init_project(root); config = load_config(root, args.config)
    found = analyze_all(root, config)
    if not found: print("No videos found in input/videos", file=sys.stderr); return 3
    for job in found:
        plans = plan_job(job, config)
        if args.preview:
            for plan in plans: render_plan(job, plan, config, root, preview=True)
    print(root / "outputs/previews" if args.preview else root / "work/jobs")
    return 0


def command_demo(args: argparse.Namespace) -> int:
    root = project_root(args.root); init_project(root); config = load_config(root, args.config)
    demo = root / "work/demo"
    demo.mkdir(parents=True, exist_ok=True)
    for source, name in (
        (root / "examples/mock_manifest.json", "manifest.json"),
        (root / "examples/manual_shots.example.json", "manual-shots.json"),
        (root / "examples/transcript.example.json", "transcript.json"),
    ):
        shutil.copyfile(source, demo / name)
    plan = build_plan(demo, config, int(config["seed"]), 1)
    output = root / "outputs/reports/demo-plan.json"
    write_json(output, plan)
    print(output)
    return 0


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description="Batch-process independent wig videos into reviewable TikTok edit variants")
    root.add_argument("--root", help="Project root; defaults to the folder containing this script")
    root.add_argument("--config", help="Project JSON; defaults to config/project.json")
    sub = root.add_subparsers(dest="command", required=True)
    for name, help_text, func in (
        ("doctor", "Check Python, FFmpeg and required filters", command_doctor),
        ("init", "Create project folders and editable config", command_init),
        ("scan", "Index input/videos", command_scan),
        ("analyze", "Analyze all videos and create review files", command_analyze),
        ("demo", "Generate a plan from clearly marked mock metadata", command_demo),
    ):
        item = sub.add_parser(name, help=help_text); item.set_defaults(func=func)
    plan = sub.add_parser("plan", help="Create deterministic edit plans"); plan.add_argument("--job"); plan.set_defaults(func=command_plan)
    render = sub.add_parser("render", help="Render low-bitrate previews"); render.add_argument("--job"); render.set_defaults(func=command_render)
    final = sub.add_parser("finalize", help="Render 1080x1920 60fps final after review"); final.add_argument("--job", required=True); final.add_argument("--plan"); final.set_defaults(func=command_finalize)
    verify = sub.add_parser("verify", help="Run technical QC on a video or directory"); verify.add_argument("--input", required=True); verify.add_argument("--preview", action="store_true"); verify.set_defaults(func=command_verify)
    batch = sub.add_parser("batch", help="Analyze and plan every input video independently"); batch.add_argument("--preview", action="store_true"); batch.set_defaults(func=command_batch)
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        return int(args.func(args))
    except (RuntimeError, ValueError, FileNotFoundError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
