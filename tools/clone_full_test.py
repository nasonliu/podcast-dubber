"""Full-pipeline clone test: clone an existing completed job and re-run the
voice stages (synthesize -> align -> normalize -> mix) with cloned voices.

Reuses the job's transcript/translation, so no ASR/translation cost; only TTS.

Usage (venv python, from repo root):
    .venv/Scripts/python tools/clone_full_test.py <source_job_id> --mode qwen|local
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from podcast_dubber.core import JobPaths, atomic_write_json, read_json  # noqa: E402
from podcast_dubber.pipeline import (  # noqa: E402
    align,
    mix,
    normalize_dialogue,
    recommend_qwen_voices,
    synthesize,
)
from podcast_dubber.settings import SettingsStore  # noqa: E402
from podcast_dubber.webapp import JobRegistry  # noqa: E402

DOWNSTREAM = (
    "tts",
    "aligned",
    "dialogue.zh-CN.wav",
    "dialogue.zh-CN.loudnorm.wav",
    "original-duck-envelope.wav",
)
STATUS_KEYS = ("synthesized_at", "aligned_at", "loudness_normalized_at", "completed_at")
MANIFEST_KEYS = ("alignment", "tts", "mix", "outputs")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("source_job_id")
    parser.add_argument("--mode", choices=("qwen", "local"), required=True)
    args = parser.parse_args()

    root = Path(os.environ.get("PODCAST_DUBBER_ROOT") or Path(os.environ["LOCALAPPDATA"]) / "PodcastDubber")
    source = JobPaths(root, args.source_job_id)
    manifest = read_json(source.manifest)
    title_slug = str(manifest.get("source", {}).get("title", "episode"))[:24]
    slug = "".join(c.lower() if c.isalnum() else "-" for c in title_slug).strip("-") or "episode"
    new_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{slug}-clone-{args.mode}"[:64]
    dest = JobPaths(root, new_id)
    print(f"cloning job dir -> {new_id}")
    shutil.copytree(source.work, dest.work)
    for name in DOWNSTREAM:
        target = dest.work / name
        if target.is_dir():
            shutil.rmtree(target)
        elif target.exists():
            target.unlink()
    manifest = read_json(dest.manifest)
    manifest["job_id"] = new_id
    for key in STATUS_KEYS:
        manifest.get("status", {}).pop(key, None)
    for key in MANIFEST_KEYS:
        manifest.pop(key, None)
    atomic_write_json(dest.manifest, manifest)
    output_dir = dest.output
    if output_dir.exists():
        shutil.rmtree(output_dir)

    config = dict(manifest.get("requested_config", {}))
    config["voice_clone_mode"] = args.mode
    config["voice_clone_authorized"] = True
    config.setdefault("voice_ids", ["auto"])

    settings = SettingsStore(root)
    key = settings.get_key("qwen")
    if key:
        os.environ["DASHSCOPE_API_KEY"] = key
        os.environ.setdefault("DASHSCOPE_BASE_URL", "https://dashscope.aliyuncs.com/api/v1")

    registry = JobRegistry(root, settings)
    registry._jobs[new_id] = {"events": [], "progress": 0, "message": "", "updated_at": time.time()}

    def progress(update: dict) -> None:
        print(f"  [{update.get('stage')}] {update.get('current')}/{update.get('total')} {update.get('detail', '')}", flush=True)

    recommended = recommend_qwen_voices(dest)
    fallback = list(recommended)
    speaker_voices, clone_voices = registry._assign_speaker_voices(new_id, dest, config, fallback)
    print("speaker_voices:", speaker_voices)
    print("clone_voices:", {k: v.get("kind") for k, v in clone_voices.items()})

    started = time.time()
    count = synthesize(
        dest,
        "qwen",
        fallback,
        speech_rate=float(config.get("tts_speech_rate", 1.0)),
        speaker_voices=speaker_voices,
        clone_voices=clone_voices,
        progress_callback=progress,
    )
    print(f"synthesize done: {count} segments in {(time.time() - started) / 60:.1f} min")
    align(dest, preserve_speed=bool(config.get("preserve_tts_speed", True)), progress_callback=progress)
    print("align done")
    normalize_dialogue(
        dest,
        enabled=bool(config.get("voice_loudness_enabled", True)),
        target_lufs=float(config.get("voice_target_lufs", -18.0)),
        true_peak_db=float(config.get("voice_true_peak_db", -1.5)),
        progress_callback=progress,
    )
    print("normalize done")
    wav, mp3 = mix(
        dest,
        background_volume=float(config.get("background_volume", 1.0)),
        voice_volume=float(config.get("voice_volume", 1.10)),
        limiter=float(config.get("limiter", 0.85)),
        original_ducking_level=float(config.get("original_ducking_level", 0.10)),
        duck_fade_seconds=float(config.get("duck_fade_seconds", 0.35)),
        progress_callback=progress,
    )
    print(f"mix done: {mp3}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
