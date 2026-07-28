from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence


class WorkflowError(RuntimeError):
    """An actionable workflow error suitable for CLI display."""


def validate_job_id(value: str) -> str:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", value):
        raise WorkflowError(
            "job id must start with a lowercase letter or digit and contain only "
            "lowercase letters, digits, '_' or '-' (maximum 64 characters)"
        )
    return value


@dataclass(frozen=True)
class JobPaths:
    root: Path
    job_id: str

    @property
    def work(self) -> Path:
        return self.root / "work" / self.job_id

    @property
    def output(self) -> Path:
        return self.root / "outputs" / self.job_id

    @property
    def manifest(self) -> Path:
        return self.work / "job.json"

    @property
    def source_dir(self) -> Path:
        return self.work / "source"

    @property
    def normalized(self) -> Path:
        return self.work / "normalized.wav"

    @property
    def background(self) -> Path:
        return self.work / "background.wav"

    @property
    def dialogue_reference(self) -> Path:
        return self.work / "dialogue-reference.wav"

    @property
    def transcript(self) -> Path:
        return self.work / "transcript.json"

    @property
    def asr_raw(self) -> Path:
        return self.work / "asr.qwen.raw.json"

    @property
    def asr_audit(self) -> Path:
        return self.work / "asr.qwen.audit.json"

    @property
    def translation(self) -> Path:
        return self.work / "translation.zh-CN.json"

    @property
    def tts_dir(self) -> Path:
        return self.work / "tts"

    @property
    def aligned_dir(self) -> Path:
        return self.work / "aligned"

    @property
    def dialogue_mix(self) -> Path:
        return self.work / "dialogue.zh-CN.wav"

    @property
    def dialogue_normalized(self) -> Path:
        return self.work / "dialogue.zh-CN.loudnorm.wav"

    @property
    def duck_envelope(self) -> Path:
        return self.work / "original-duck-envelope.wav"

    @property
    def final_wav(self) -> Path:
        return self.output / "dub.zh-CN.wav"

    @property
    def final_mp3(self) -> Path:
        return self.output / "dub.zh-CN.mp3"


def atomic_write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=str(path.parent), delete=False
    )
    tmp = Path(handle.name)
    try:
        with handle:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(str(tmp), str(path))
    finally:
        if tmp.exists():
            tmp.unlink()


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise WorkflowError(f"required file does not exist: {path}") from exc
    except json.JSONDecodeError as exc:
        raise WorkflowError(f"invalid JSON in {path}: {exc}") from exc


def load_manifest(paths: JobPaths) -> dict[str, Any]:
    value = read_json(paths.manifest)
    if not isinstance(value, dict):
        raise WorkflowError(f"job manifest must be a JSON object: {paths.manifest}")
    return value


def update_manifest(paths: JobPaths, **changes: Any) -> dict[str, Any]:
    manifest = load_manifest(paths)
    manifest.update(changes)
    atomic_write_json(paths.manifest, manifest)
    return manifest


def command_exists(name: str) -> bool:
    return shutil.which(name) is not None


def require_command(name: str) -> None:
    if not command_exists(name):
        raise WorkflowError(f"required command is not installed or not on PATH: {name}")


def run_command(
    args: Sequence[str],
    *,
    cwd: Path | None = None,
    capture: bool = False,
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            [str(value) for value in args],
            cwd=str(cwd) if cwd else None,
            check=True,
            text=True,
            stdout=subprocess.PIPE if capture else None,
            stderr=subprocess.PIPE if capture else None,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
    except FileNotFoundError as exc:
        if getattr(exc, "winerror", 2) != 2:
            raise WorkflowError(f"command failed to start ({exc}): {' '.join(str(a) for a in args[:3])}…") from exc
        raise WorkflowError(f"command not found: {args[0]}") from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "").strip()
        suffix = f"\n{detail[-3000:]}" if detail else ""
        raise WorkflowError(f"command failed ({exc.returncode}): {' '.join(args)}{suffix}") from exc


def probe_audio(path: Path) -> dict[str, Any]:
    require_command("ffprobe")
    result = run_command(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=index,codec_type,codec_name,sample_rate,channels,channel_layout",
            "-of",
            "json",
            str(path),
        ],
        capture=True,
    )
    data = json.loads(result.stdout)
    streams = [s for s in data.get("streams", []) if s.get("codec_type") == "audio"]
    if not streams:
        raise WorkflowError(f"no audio stream found in {path}")
    duration = float(data.get("format", {}).get("duration") or 0)
    if duration <= 0:
        raise WorkflowError(f"could not determine a positive duration for {path}")
    return {"duration": duration, "audio_stream": streams[0]}


def atempo_filter(factor: float) -> str:
    if not math.isfinite(factor) or factor <= 0:
        raise WorkflowError(f"invalid tempo factor: {factor}")
    factors: list[float] = []
    remaining = factor
    while remaining > 2.0:
        factors.append(2.0)
        remaining /= 2.0
    while remaining < 0.5:
        factors.append(0.5)
        remaining /= 0.5
    factors.append(remaining)
    return ",".join(f"atempo={value:.8f}" for value in factors)


def require_dashscope_key() -> None:
    if not os.environ.get("DASHSCOPE_API_KEY"):
        raise WorkflowError(
            "DASHSCOPE_API_KEY is not set. Create a Model Studio key in the Alibaba Cloud "
            "Bailian console and export it locally; never paste it into a job file or chat."
        )


def require_deepseek_key() -> None:
    if not os.environ.get("DEEPSEEK_API_KEY"):
        raise WorkflowError(
            "DEEPSEEK_API_KEY is not set. Enter it for this run or export it locally; "
            "never store it in a job file."
        )


def ensure_segment_list(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, dict):
        value = value.get("segments")
    if not isinstance(value, list) or not value:
        raise WorkflowError("timeline must contain a non-empty 'segments' array")
    normalized: list[dict[str, Any]] = []
    previous_start = -1.0
    speaker_ends: dict[str, float] = {}
    segment_ids: set[str] = set()
    for index, raw in enumerate(value):
        if not isinstance(raw, Mapping):
            raise WorkflowError(f"segment {index} must be an object")
        start = float(raw.get("start", 0))
        end = float(raw.get("end", 0))
        text = str(raw.get("text", "")).strip()
        speaker = str(raw.get("speaker") or "speaker-1")
        segment_id = str(raw.get("id") or f"seg-{index + 1:04d}")
        if start < 0 or end <= start:
            raise WorkflowError(f"segment {index} has invalid interval {start}..{end}")
        if start < previous_start:
            raise WorkflowError(f"segment {index} starts before an earlier timeline item")
        if start + 0.02 < speaker_ends.get(speaker, 0.0):
            raise WorkflowError(f"segment {index} overlaps another segment for speaker {speaker}")
        if segment_id in segment_ids:
            raise WorkflowError(f"duplicate segment id: {segment_id}")
        if not text:
            raise WorkflowError(f"segment {index} has empty text")
        normalized.append(
            {
                "id": segment_id,
                "speaker": speaker,
                "start": round(start, 3),
                "end": round(end, 3),
                "text": text,
                **({"prosody": raw["prosody"]} if "prosody" in raw else {}),
            }
        )
        previous_start = start
        speaker_ends[speaker] = end
        segment_ids.add(segment_id)
    return normalized


def write_concat_file(path: Path, files: Iterable[Path]) -> None:
    lines = []
    for item in files:
        escaped = str(item.resolve()).replace("'", "'\\''")
        lines.append(f"file '{escaped}'")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
