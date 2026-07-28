"""Slice-test voice cloning on an existing job: enroll (or reuse) cloned voices
for the top speakers and synthesize a short sample from the first minutes.

Usage (venv python, from repo root):
    .venv/Scripts/python tools/clone_slice_test.py <job_id> [--mode qwen|local] [--seconds 300] [--max-segments 12]

Data root defaults to %LOCALAPPDATA%\\PodcastDubber (override with PODCAST_DUBBER_ROOT).
The DashScope key is read from the app's own secret store (DPAPI/Keychain).
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from podcast_dubber.core import JobPaths, read_json, run_command  # noqa: E402
from podcast_dubber.pipeline import enroll_qwen_voice, _synthesize_qwen_vc  # noqa: E402
from podcast_dubber.settings import SettingsStore  # noqa: E402
from podcast_dubber.voices import (  # noqa: E402
    LOCAL_TTS_SERVER,
    SpeakerVoiceStore,
    build_speaker_reference,
    feed_key_for,
    sanitize_voice_prefix,
    synthesize_local_clone,
)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("job_id")
    parser.add_argument("--mode", choices=("qwen", "local"), default="qwen")
    parser.add_argument("--seconds", type=float, default=300)
    parser.add_argument("--max-segments", type=int, default=12)
    parser.add_argument("--speakers", type=int, default=2, help="top-N speakers by segment count")
    args = parser.parse_args()

    root = Path(os.environ.get("PODCAST_DUBBER_ROOT") or Path(os.environ["LOCALAPPDATA"]) / "PodcastDubber")
    paths = JobPaths(root, args.job_id)
    manifest = read_json(paths.manifest)
    podcast = manifest.get("podcast", {})
    feed_title = str(podcast.get("title", ""))
    feed_key = feed_key_for(str(podcast.get("feed_url", "")), feed_title)
    print(f"job={args.job_id} feed={feed_title} key={feed_key}")

    settings = SettingsStore(root)
    key = settings.get_key("qwen")
    if args.mode == "qwen" and not key:
        print("ERROR: no qwen key in the app secret store")
        return 2
    if key:
        os.environ["DASHSCOPE_API_KEY"] = key
        os.environ.setdefault("DASHSCOPE_BASE_URL", "https://dashscope.aliyuncs.com/api/v1")

    translation = read_json(paths.translation)
    segments = [s for s in translation["segments"] if float(s["start"]) < args.seconds]
    counts: dict[str, int] = {}
    for seg in translation["segments"]:
        counts[seg["speaker"]] = counts.get(seg["speaker"], 0) + 1
    top_speakers = sorted(counts, key=lambda s: -counts[s])[: args.speakers]
    print(f"slice <{args.seconds}s: {len(segments)} segments; top speakers: {top_speakers}")

    store = SpeakerVoiceStore(root)
    out_dir = paths.work / "clone-slice" / args.mode
    out_dir.mkdir(parents=True, exist_ok=True)
    parts = []
    made = 0
    for seg in segments:
        if made >= args.max_segments:
            break
        speaker = seg["speaker"]
        if speaker not in top_speakers:
            continue
        text = str(seg.get("zh_text", "")).strip()
        if len(text) < 4:
            continue
        entry = store.speaker_entry(feed_key, speaker)
        if entry is None or entry.get("kind") != ("qwen-clone" if args.mode == "qwen" else "local-clone"):
            ref = build_speaker_reference(paths, speaker)
            print(f"  ref built for {speaker}: {ref.name}")
            if args.mode == "qwen":
                voice_id = enroll_qwen_voice(ref, sanitize_voice_prefix(feed_title, top_speakers.index(speaker)))
                entry = {"kind": "qwen-clone", "voice": voice_id, "ref_audio": str(ref), "label": f"cloud clone {speaker}"}
            else:
                entry = {"kind": "local-clone", "voice": "", "ref_audio": str(ref), "label": f"local clone {speaker}"}
            store.set_speaker_entry(feed_key, feed_title, speaker, entry)
            print(f"  enrolled {speaker}: kind={entry['kind']} voice={entry.get('voice', '')}")
        destination = out_dir / f"{seg['id']}.wav"
        if args.mode == "qwen":
            _synthesize_qwen_vc(text, str(entry["voice"]), destination)
        else:
            synthesize_local_clone(text, Path(entry["ref_audio"]), destination, server=LOCAL_TTS_SERVER)
        parts.append(destination)
        made += 1
        print(f"  [{made}/{args.max_segments}] {seg['id']} {speaker}: {text[:30]}...")

    if not parts:
        print("ERROR: nothing synthesized")
        return 2
    sample = out_dir / f"sample-{args.mode}.mp3"
    list_file = out_dir / ".concat.txt"
    list_file.write_text("".join(f"file '{p.name}'\n" for p in parts), encoding="utf-8")
    run_command([
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "concat", "-safe", "0", "-i", str(list_file),
        "-c:a", "libmp3lame", "-b:a", "128k", str(sample),
    ])
    list_file.unlink(missing_ok=True)
    print(f"sample: {sample}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
