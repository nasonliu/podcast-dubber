"""Per-show speaker voice assignments and voice-cloning helpers.

The store keeps one stable speaker -> voice mapping per podcast feed so every
episode of the same show sounds consistent. A mapping entry is either a system
Qwen voice or a cloned voice (cloud qwen3-tts-vc or local IndexTTS2).
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .core import (
    JobPaths,
    WorkflowError,
    atomic_write_json,
    probe_audio,
    read_json,
    run_command,
)

CLONE_MODES = {"off", "qwen", "local"}
LOCAL_TTS_SERVER = "http://127.0.0.1:9880"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def feed_key_for(feed_url: str, feed_title: str) -> str:
    basis = feed_url.strip().lower() or feed_title.strip().lower()
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]


def sanitize_voice_prefix(feed_title: str, index: int) -> str:
    prefix = re.sub(r"[^A-Za-z0-9]", "", feed_title)[:10].lower()
    if not prefix:
        prefix = "podcast"
    return f"{prefix}spk{index + 1}"[:20]


class SpeakerVoiceStore:
    """Keeps one stable speaker -> voice assignment per podcast feed."""

    def __init__(self, root: Path):
        self.path = root.resolve() / "work" / "speaker-voices.json"
        self._lock = threading.RLock()

    def _load(self) -> dict[str, Any]:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return value if isinstance(value, dict) else {}

    def feeds(self) -> dict[str, Any]:
        with self._lock:
            return self._load()

    def speaker_entry(self, feed_key: str, speaker: str) -> dict[str, Any] | None:
        with self._lock:
            entry = self._load().get(feed_key, {}).get("speakers", {}).get(speaker)
            return dict(entry) if isinstance(entry, dict) and entry.get("kind") else None

    def set_speaker_entry(
        self,
        feed_key: str,
        feed_title: str,
        speaker: str,
        entry: dict[str, Any],
    ) -> None:
        if entry.get("kind") not in {"system", "qwen-clone", "local-clone"}:
            raise WorkflowError("无效的声线条目类型")
        with self._lock:
            data = self._load()
            feed = data.setdefault(feed_key, {"feed_title": feed_title, "speakers": {}})
            feed["feed_title"] = feed_title or feed.get("feed_title", "")
            record = {
                "kind": entry["kind"],
                "voice": str(entry.get("voice", "")),
                "label": str(entry.get("label", "")),
                "updated_at": _now_iso(),
            }
            if entry.get("ref_audio"):
                record["ref_audio"] = str(entry["ref_audio"])
            feed.setdefault("speakers", {})[speaker] = record
            atomic_write_json(self.path, data)


def build_speaker_reference(
    paths: JobPaths,
    speaker: str,
    *,
    target_seconds: float = 15.0,
    max_seconds: float = 20.0,
) -> Path:
    """Cut a clean mono 24 kHz reference clip for one speaker from the dialogue track."""
    transcript = read_json(paths.transcript)
    segments = [
        item
        for item in transcript.get("segments", [])
        if isinstance(item, dict)
        and item.get("speaker") == speaker
        and float(item.get("end", 0)) - float(item.get("start", 0)) >= 1.0
        and str(item.get("text", "")).strip()
    ]
    if not segments:
        raise WorkflowError(f"说话人 {speaker} 没有可用于克隆参考的片段")
    if not paths.dialogue_reference.is_file():
        raise WorkflowError("缺少分离后的人声轨，无法构建克隆参考音频")
    out_dir = paths.work / "voice-ref"
    out_dir.mkdir(parents=True, exist_ok=True)
    destination = out_dir / f"{speaker}.wav"
    if destination.is_file():
        return destination
    parts: list[Path] = []
    collected = 0.0
    try:
        for index, segment in enumerate(segments):
            start = max(0.0, float(segment["start"]))
            end = float(segment["end"])
            remaining = target_seconds - collected
            if remaining <= 0:
                break
            duration = min(end - start, remaining, max_seconds)
            if duration < 1.0:
                continue
            part = out_dir / f".{speaker}-part-{index:03d}.wav"
            run_command(
                [
                    "ffmpeg",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-ss",
                    f"{start:.3f}",
                    "-i",
                    str(paths.dialogue_reference),
                    "-t",
                    f"{duration:.3f}",
                    "-ar",
                    "24000",
                    "-ac",
                    "1",
                    "-c:a",
                    "pcm_s16le",
                    str(part),
                ]
            )
            parts.append(part)
            collected += duration
            if collected >= target_seconds:
                break
        if collected < 3.0:
            raise WorkflowError(f"说话人 {speaker} 的有效人声不足 3 秒，无法克隆")
        if len(parts) == 1:
            parts[0].replace(destination)
            parts.clear()
        else:
            list_file = out_dir / f".{speaker}.concat.txt"
            list_file.write_text(
                "".join(f"file '{part.name}'\n" for part in parts), encoding="utf-8"
            )
            temporary = destination.with_suffix(".tmp.wav")
            if temporary.exists():
                temporary.unlink()
            try:
                run_command(
                    [
                        "ffmpeg",
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-y",
                        "-f",
                        "concat",
                        "-safe",
                        "0",
                        "-i",
                        str(list_file),
                        "-c",
                        "copy",
                        str(temporary),
                    ]
                )
                temporary.replace(destination)
            finally:
                list_file.unlink(missing_ok=True)
                if temporary.exists():
                    temporary.unlink()
    finally:
        for part in parts:
            part.unlink(missing_ok=True)
    probe_audio(destination)
    return destination


def synthesize_local_clone(
    text: str,
    ref_audio: Path,
    destination: Path,
    *,
    server: str = LOCAL_TTS_SERVER,
    timeout: float = 300,
) -> None:
    """Ask the local IndexTTS2 server to synthesize one cloned segment."""
    payload = json.dumps(
        {
            "text": text,
            "ref_audio": str(ref_audio),
            "out_path": str(destination),
        },
        ensure_ascii=False,
    ).encode("utf-8")
    request = urllib.request.Request(
        f"{server}/synthesize",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = json.loads(exc.read().decode("utf-8")).get("error", "")
        except Exception:
            pass
        raise WorkflowError(f"本机克隆合成失败：{detail or f'HTTP {exc.code}'}") from exc
    except urllib.error.URLError as exc:
        raise WorkflowError(
            "本机声音克隆服务未启动。请先在克隆环境运行："
            ".venv-tts\\Scripts\\python tools\\local_tts_server.py"
        ) from exc
    if isinstance(body, dict) and body.get("error"):
        raise WorkflowError(f"本机克隆合成失败：{body['error']}")
    if not destination.is_file():
        raise WorkflowError("本机克隆合成失败：服务没有生成音频文件")
