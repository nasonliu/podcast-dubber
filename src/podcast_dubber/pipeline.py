from __future__ import annotations

import array
import base64
import importlib.util
import json
import math
import os
import re
import shutil
import sys
import time
import urllib.parse
import urllib.error
import urllib.request
import wave
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from .catalog import publish_mp3_to_library
from .core import (
    JobPaths,
    WorkflowError,
    atempo_filter,
    atomic_write_json,
    command_exists,
    ensure_segment_list,
    load_manifest,
    probe_audio,
    read_json,
    require_dashscope_key,
    require_deepseek_key,
    require_command,
    run_command,
    update_manifest,
    validate_job_id,
)
from .rss import fetch_feed
from .voices import synthesize_local_clone


QWEN_VOICES = ("longanlingxin", "longanlufeng")
QWEN_VOICE_CATALOG = (
    {"id": "longanlingxin", "label": "温暖亲和女声", "profile": "女声 · 约25岁 · 温暖共情"},
    {"id": "longanlufeng", "label": "明亮开朗男声", "profile": "男声 · 约25岁 · 明亮开朗"},
    {
        "id": "qwen-audio-3.0-tts-plus-longrongzhihe",
        "label": "质感电台女声",
        "profile": "女声 · 约24岁 · 电台质感",
    },
    {
        "id": "qwen-audio-3.0-tts-plus-longyixuanjun",
        "label": "成熟从容女声",
        "profile": "女声 · 约36岁 · 成熟从容",
    },
    {
        "id": "qwen-audio-3.0-tts-plus-longhongfuxiu",
        "label": "专业广播女声",
        "profile": "女声 · 约42岁 · 标准播音",
    },
    {
        "id": "qwen-audio-3.0-tts-plus-longxinruixuan",
        "label": "自然温暖男声",
        "profile": "男声 · 约24岁 · 自然温暖",
    },
    {
        "id": "qwen-audio-3.0-tts-plus-longluliuche",
        "label": "专业广播男声",
        "profile": "男声 · 约34岁 · 标准播音",
    },
    {
        "id": "qwen-audio-3.0-tts-plus-longliannirong",
        "label": "沉稳陈述男声",
        "profile": "男声 · 约42岁 · 沉稳陈述",
    },
    {
        "id": "qwen-audio-3.0-tts-plus-longsonglinwang",
        "label": "深夜电台男声",
        "profile": "男声 · 约36岁 · 温暖磁性",
    },
    {
        "id": "qwen-audio-3.0-tts-plus-longxianshuohui",
        "label": "资深朗诵男声",
        "profile": "男声 · 约68岁 · 热情朗诵",
    },
)
MACOS_VOICES = ("Tingting", "Flo (中文（中国大陆）)", "Reed (中文（中国大陆）)")
ProgressCallback = Callable[[dict[str, Any]], None]


class _ASRTaskFailure(Exception):
    def __init__(self, state: str, code: str, detail: str = ""):
        super().__init__(code)
        self.state = state
        self.code = code
        self.detail = detail


def _emit_progress(
    callback: ProgressCallback | None,
    stage: str,
    current: int,
    total: int | None,
    detail: str,
    **extra: Any,
) -> None:
    if callback is not None:
        callback(
            {
                "stage": stage,
                "current": current,
                "total": total,
                "detail": detail,
                **extra,
            }
        )


def _dashscope_base_url() -> str:
    return os.environ.get("DASHSCOPE_BASE_URL", "https://dashscope.aliyuncs.com/api/v1").rstrip("/")


def _deepseek_base_url() -> str:
    return os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")


def _secure_artifact_url(url: str) -> str:
    """Upgrade Alibaba-signed artifact links to HTTPS without changing the signature."""
    parsed = urllib.parse.urlsplit(url)
    hostname = (parsed.hostname or "").lower()
    if parsed.scheme == "http" and hostname.endswith(".aliyuncs.com"):
        return urllib.parse.urlunsplit(("https", parsed.netloc, parsed.path, parsed.query, parsed.fragment))
    return url


def _resolve_public_audio_url(url: str) -> str:
    """Resolve tracking redirects so cloud ASR receives the actual public media URL."""
    request = urllib.request.Request(url, headers={"User-Agent": "podcast-dubber/0.1"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            resolved = response.geturl()
            response.read(1)
    except Exception:
        return url
    if urllib.parse.urlsplit(resolved).scheme not in {"http", "https"}:
        return url
    return resolved


def _refresh_episode_audio_url(manifest: Mapping[str, Any], fallback: str) -> str:
    """Refresh an RSS enclosure without persisting or logging temporary media URLs."""
    rss = manifest.get("rss")
    if not isinstance(rss, Mapping):
        return fallback
    feed_url = str(rss.get("feed_url", "")).strip()
    episode_id = str(rss.get("episode_id", "")).strip()
    if urllib.parse.urlparse(feed_url).scheme not in {"http", "https"} or not episode_id:
        return fallback
    try:
        feed = fetch_feed(feed_url)
    except Exception:
        return fallback
    episodes = feed.get("episodes") if isinstance(feed, Mapping) else None
    if not isinstance(episodes, list):
        return fallback
    for episode in episodes:
        if not isinstance(episode, Mapping) or str(episode.get("id", "")) != episode_id:
            continue
        refreshed = str(episode.get("audio_url", "")).strip()
        if urllib.parse.urlparse(refreshed).scheme in {"http", "https"}:
            return refreshed
    return fallback


def _asr_family(model: str) -> str:
    if model == "fun-asr" or model.startswith("fun-asr-") or model.startswith("fun-asr-mtl"):
        return "fun-asr"
    if model == "qwen3-asr-flash-filetrans" or model.startswith(
        "qwen3-asr-flash-filetrans-"
    ):
        return "qwen-filetrans"
    raise WorkflowError(f"unsupported ASR model: {model}")


def _run_asr_task(
    source_url: str,
    model: str,
    *,
    attempt: int,
    max_attempts: int,
    diarization_enabled: bool,
    speaker_count: int | None,
    progress_callback: ProgressCallback | None,
) -> dict[str, Any]:
    family = _asr_family(model)
    label = "Fun-ASR 说话人转写" if family == "fun-asr" else "千问英文转写"
    _emit_progress(
        progress_callback,
        "transcribe",
        0,
        None,
        f"正在提交{label}（第 {attempt}/{max_attempts} 次）",
        attempt=attempt,
        max_attempts=max_attempts,
        event=True,
    )
    if family == "fun-asr":
        parameters: dict[str, Any] = {
            "channel_id": [0],
            "language_hints": ["en"],
            "diarization_enabled": diarization_enabled,
        }
        if diarization_enabled and speaker_count is not None:
            parameters["speaker_count"] = speaker_count
        input_payload: dict[str, Any] = {"file_urls": [source_url]}
    else:
        parameters = {
            "channel_id": [0],
            "enable_itn": True,
            "enable_words": True,
            "language": "en",
        }
        input_payload = {"file_url": source_url}
    task = _http_json(
        "POST",
        f"{_dashscope_base_url()}/services/audio/asr/transcription",
        payload={
            "model": model,
            "input": input_payload,
            "parameters": parameters,
        },
        extra_headers={"X-DashScope-Async": "enable"},
    )
    task_id = task.get("output", {}).get("task_id")
    if not task_id:
        raise WorkflowError("阿里转写服务没有返回任务编号")
    deadline = time.monotonic() + 3600
    result: dict[str, Any] = {}
    while time.monotonic() < deadline:
        result = _http_json("GET", f"{_dashscope_base_url()}/tasks/{task_id}")
        output = result.get("output", {})
        state = str(output.get("task_status", "")).upper()
        _emit_progress(
            progress_callback,
            "transcribe",
            0,
            None,
            f"{label}处理中 · 第 {attempt}/{max_attempts} 次 · {state or '等待调度'}",
            attempt=attempt,
            max_attempts=max_attempts,
            heartbeat=True,
        )
        if state == "SUCCEEDED":
            break
        if state in {"FAILED", "CANCELED", "UNKNOWN"}:
            code = str(output.get("code", state)).upper()
            detail = str(output.get("message", "")).strip()
            raise _ASRTaskFailure(state, code, detail)
        time.sleep(3)
    else:
        raise WorkflowError("阿里转写任务等待超过一小时")
    output = result.get("output", {})
    if family == "fun-asr":
        results = output.get("results")
        if not isinstance(results, list) or len(results) != 1 or not isinstance(results[0], Mapping):
            raise WorkflowError("Fun-ASR task did not return exactly one file result")
        file_result = results[0]
        subtask_state = str(file_result.get("subtask_status", "")).upper()
        if subtask_state != "SUCCEEDED":
            code = str(file_result.get("code", subtask_state or "FAILED")).upper()
            detail = str(file_result.get("message", "")).strip()
            raise _ASRTaskFailure(subtask_state or "FAILED", code, detail)
        result_url = file_result.get("transcription_url")
    else:
        result_url = output.get("result", {}).get("transcription_url")
    if not result_url:
        raise WorkflowError("阿里转写任务缺少结果地址")
    recognition = _http_json("GET", str(result_url), authenticated=False)
    if not isinstance(recognition, dict):
        raise WorkflowError("阿里转写结果不是有效的 JSON 对象")
    return recognition


def _http_json(
    method: str,
    url: str,
    *,
    payload: dict[str, Any] | None = None,
    authenticated: bool = True,
    extra_headers: dict[str, str] | None = None,
    timeout: float = 90,
) -> dict[str, Any]:
    if not authenticated:
        url = _secure_artifact_url(url)
    headers: dict[str, str] = {}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    if authenticated:
        require_dashscope_key()
        headers["Authorization"] = f"Bearer {os.environ['DASHSCOPE_API_KEY']}"
    if extra_headers:
        headers.update(extra_headers)
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise WorkflowError(
                "DashScope authentication failed (401). Check that DASHSCOPE_API_KEY is a valid "
                "Alibaba Cloud Model Studio key for the endpoint region, and set the matching "
                "DASHSCOPE_BASE_URL when using a workspace-specific domain."
            ) from exc
        raise WorkflowError(f"DashScope returned HTTP {exc.code}") from exc
    except Exception as exc:
        raise WorkflowError("DashScope request failed") from exc


def _download_to(url: str, destination: Path) -> None:
    url = _secure_artifact_url(url)
    request = urllib.request.Request(url, headers={"User-Agent": "podcast-dubber/0.1"})
    temporary = destination.with_suffix(destination.suffix + ".download")
    if temporary.exists():
        temporary.unlink()
    try:
        with urllib.request.urlopen(request, timeout=120) as response, temporary.open("wb") as handle:
            shutil.copyfileobj(response, handle)
        os.replace(temporary, destination)
    except Exception as exc:
        raise WorkflowError(f"failed to download generated artifact: {exc}") from exc
    finally:
        if temporary.exists():
            temporary.unlink()


def _deepseek_json(payload: dict[str, Any], timeout: float = 180) -> dict[str, Any]:
    require_deepseek_key()
    url = f"{_deepseek_base_url()}/chat/completions"
    request = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {os.environ['DEEPSEEK_API_KEY']}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            body = json.loads(exc.read().decode("utf-8"))
            detail = str(body.get("error", {}).get("message", ""))
        except Exception:
            pass
        suffix = f": {detail}" if detail else ""
        raise WorkflowError(f"DeepSeek returned HTTP {exc.code}{suffix}") from exc
    except Exception as exc:
        raise WorkflowError(f"DeepSeek request failed: {exc}") from exc


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def init_job(
    root: Path,
    job_id: str,
    source: str,
    *,
    title: str,
    license_name: str,
    license_url: str,
    attribution: str,
    allow_derivatives: bool,
) -> JobPaths:
    validate_job_id(job_id)
    paths = JobPaths(root.resolve(), job_id)
    if paths.manifest.exists():
        raise WorkflowError(f"job already exists: {paths.manifest}")
    if not allow_derivatives:
        raise WorkflowError(
            "dubbing is a derivative work. Re-run with --allow-derivatives only after "
            "confirming that you own the recording or its license permits adaptation."
        )
    paths.work.mkdir(parents=True, exist_ok=False)
    paths.output.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema_version": 1,
        "job_id": job_id,
        "created_at": now_iso(),
        "source": {
            "uri": source,
            "title": title,
            "license_name": license_name,
            "license_url": license_url,
            "attribution": attribution,
            "derivative_rights_confirmed": True,
        },
        "languages": {"source": "en", "target": "zh-CN"},
        "disclosure": "本节目中文人声由 AI 合成；未克隆或冒充原主播声纹。",
        "status": {"initialized_at": now_iso()},
    }
    atomic_write_json(paths.manifest, manifest)
    return paths


def _download(source: str, destination_dir: Path) -> Path:
    destination_dir.mkdir(parents=True, exist_ok=True)
    parsed = urllib.parse.urlparse(source)
    suffix = Path(parsed.path).suffix.lower()
    if not suffix or len(suffix) > 8:
        suffix = ".audio"
    destination = destination_dir / f"original{suffix}"
    request = urllib.request.Request(source, headers={"User-Agent": "podcast-dubber/0.1"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response, destination.open("wb") as out:
            shutil.copyfileobj(response, out)
    except Exception as exc:
        if destination.exists():
            destination.unlink()
        raise WorkflowError(f"failed to download source audio: {exc}") from exc
    if destination.stat().st_size == 0:
        destination.unlink()
        raise WorkflowError("downloaded source audio is empty")
    return destination


def prepare(paths: JobPaths) -> dict[str, Any]:
    require_command("ffmpeg")
    manifest = load_manifest(paths)
    source = str(manifest["source"]["uri"])
    parsed = urllib.parse.urlparse(source)
    if parsed.scheme in {"http", "https"}:
        original = _download(source, paths.source_dir)
    elif parsed.scheme == "file":
        original = Path(urllib.request.url2pathname(parsed.path)).expanduser().resolve()
    else:
        original = Path(source).expanduser().resolve()
    if not original.exists() or not original.is_file():
        raise WorkflowError(f"source audio does not exist: {original}")
    paths.normalized.parent.mkdir(parents=True, exist_ok=True)
    run_command(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(original),
            "-vn",
            "-ac",
            "2",
            "-ar",
            "48000",
            "-c:a",
            "pcm_s16le",
            str(paths.normalized),
        ]
    )
    info = probe_audio(paths.normalized)
    manifest["media"] = {
        "original_path": str(original),
        "normalized_path": str(paths.normalized),
        **info,
    }
    manifest.setdefault("status", {})["prepared_at"] = now_iso()
    atomic_write_json(paths.manifest, manifest)
    return info


def _silence(destination: Path, duration: float) -> None:
    run_command(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=48000:cl=stereo",
            "-t",
            f"{duration:.6f}",
            "-c:a",
            "pcm_s16le",
            str(destination),
        ]
    )


def separate(paths: JobPaths, mode: str = "auto", allow_original_speech: bool = False) -> str:
    if not paths.normalized.exists():
        raise WorkflowError("prepare the job before separating stems")
    require_command("ffmpeg")
    info = probe_audio(paths.normalized)
    channels = int(info["audio_stream"].get("channels") or 0)
    if mode == "auto":
        mode = "demucs" if importlib.util.find_spec("demucs") else "center-cancel"
    if mode == "demucs":
        if importlib.util.find_spec("demucs") is None:
            raise WorkflowError(
                "Demucs is not installed. Install the optional 'separation' dependencies "
                "or use --mode center-cancel for a lower-quality stereo fallback."
            )
        stems_root = paths.work / "demucs"
        run_command(
            [
                sys.executable,
                "-m",
                "demucs",
                "--two-stems=vocals",
                "-n",
                "htdemucs",
                "-o",
                str(stems_root),
                str(paths.normalized),
            ]
        )
        stem_dir = stems_root / "htdemucs" / paths.normalized.stem
        shutil.copy2(stem_dir / "no_vocals.wav", paths.background)
        shutil.copy2(stem_dir / "vocals.wav", paths.dialogue_reference)
    elif mode == "center-cancel":
        if channels < 2:
            _silence(paths.background, info["duration"])
            shutil.copy2(paths.normalized, paths.dialogue_reference)
            mode = "silence-background-mono-safety"
        else:
            run_command(
                [
                    "ffmpeg",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-i",
                    str(paths.normalized),
                    "-af",
                    "pan=stereo|c0=0.5*c0-0.5*c1|c1=0.5*c1-0.5*c0",
                    "-c:a",
                    "pcm_s16le",
                    str(paths.background),
                ]
            )
            run_command(
                [
                    "ffmpeg",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-i",
                    str(paths.normalized),
                    "-af",
                    "pan=stereo|c0=0.5*c0+0.5*c1|c1=0.5*c0+0.5*c1",
                    "-c:a",
                    "pcm_s16le",
                    str(paths.dialogue_reference),
                ]
            )
    elif mode == "frequency-gate":
        # Conservative mono-compatible fallback: retain sub-bass rumble and high-frequency
        # ambience/effects while removing most of the speech-dominant mid band. This is not
        # source separation; publication still requires a leakage check.
        run_command(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(paths.normalized),
                "-filter_complex",
                (
                    "[0:a]asplit=2[lo][hi];[lo]lowpass=f=120[lo2];"
                    "[hi]highpass=f=6000[hi2];[lo2][hi2]amix=inputs=2:normalize=0,"
                    "volume=1.2,alimiter=limit=0.85[out]"
                ),
                "-map",
                "[out]",
                "-c:a",
                "pcm_s16le",
                str(paths.background),
            ]
        )
        shutil.copy2(paths.normalized, paths.dialogue_reference)
    elif mode == "silence":
        _silence(paths.background, info["duration"])
        shutil.copy2(paths.normalized, paths.dialogue_reference)
    elif mode == "passthrough":
        if not allow_original_speech:
            raise WorkflowError(
                "passthrough may retain the original English dialogue. Add "
                "--allow-original-speech only when that is explicitly acceptable."
            )
        shutil.copy2(paths.normalized, paths.background)
        shutil.copy2(paths.normalized, paths.dialogue_reference)
    else:
        raise WorkflowError(f"unknown separation mode: {mode}")
    manifest = load_manifest(paths)
    manifest["separation"] = {
        "mode": mode,
        "background_path": str(paths.background),
        "dialogue_reference_path": str(paths.dialogue_reference),
        "quality_note": (
            "Demucs two-stem separation" if mode == "demucs" else
            "Fallback filtering; inspect for speech leakage and effect loss before publication"
        ),
    }
    manifest.setdefault("status", {})["separated_at"] = now_iso()
    atomic_write_json(paths.manifest, manifest)
    return mode


def _asr_candidates(
    recognition: Mapping[str, Any],
    *,
    diarization_expected: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Normalize provider-owned sentence data before applying the strict timeline contract."""
    accepted: list[tuple[int, dict[str, Any]]] = []
    dropped: list[dict[str, Any]] = []
    source_index = 0
    missing_speaker_count = 0

    transcripts = recognition.get("transcripts", [])
    if not isinstance(transcripts, list):
        transcripts = []
    for transcript in transcripts:
        sentences = transcript.get("sentences", []) if isinstance(transcript, Mapping) else []
        if not isinstance(sentences, list):
            continue
        for sentence in sentences:
            index = source_index
            source_index += 1
            if not isinstance(sentence, Mapping):
                dropped.append({"source_index": index, "reason": "sentence_not_object"})
                continue
            try:
                start = float(sentence.get("begin_time")) / 1000
                end = float(sentence.get("end_time")) / 1000
            except (TypeError, ValueError):
                dropped.append({"source_index": index, "reason": "invalid_timestamp"})
                continue
            text = str(sentence.get("text", "")).strip()
            if not math.isfinite(start) or not math.isfinite(end):
                dropped.append({"source_index": index, "reason": "non_finite_timestamp"})
                continue
            if start < 0 or end <= start:
                dropped.append(
                    {
                        "source_index": index,
                        "reason": "non_positive_interval",
                        "start": start,
                        "end": end,
                        "text": text[:160],
                    }
                )
                continue
            if not text:
                dropped.append(
                    {"source_index": index, "reason": "empty_text", "start": start, "end": end}
                )
                continue
            raw_speaker = sentence.get("speaker_id")
            try:
                speaker_id = int(raw_speaker)
                if speaker_id < 0:
                    raise ValueError("negative speaker id")
                speaker = f"speaker-{speaker_id + 1}"
            except (TypeError, ValueError):
                missing_speaker_count += 1
                speaker = "speaker-unknown" if diarization_expected else "speaker-1"
            prosody: dict[str, Any] = {}
            if sentence.get("emotion"):
                prosody["emotion_hint"] = sentence.get("emotion")
            accepted.append(
                (
                    index,
                    {
                        "speaker": speaker,
                        "start": start,
                        "end": end,
                        "text": text,
                        "prosody": prosody,
                    },
                )
            )

    accepted.sort(key=lambda item: (item[1]["start"], item[1]["end"], item[0]))
    timeline: list[dict[str, Any]] = []
    speaker_ends: dict[str, float] = {}
    for index, item in accepted:
        speaker = item["speaker"]
        previous_end = speaker_ends.get(speaker, 0.0)
        if item["start"] + 0.02 < previous_end:
            dropped.append(
                {
                    "source_index": index,
                    "reason": "same_speaker_overlap",
                    "start": item["start"],
                    "end": item["end"],
                    "text": item["text"][:160],
                }
            )
            continue
        timeline.append(item)
        speaker_ends[speaker] = item["end"]

    audit = {
        "schema_version": 1,
        "source_sentence_count": source_index,
        "accepted_count": len(timeline),
        "dropped_count": len(dropped),
        "dropped": sorted(dropped, key=lambda item: int(item["source_index"])),
        "speaker_count": len({item["speaker"] for item in timeline}),
        "missing_speaker_count": missing_speaker_count,
        "diarization_expected": diarization_expected,
    }
    return timeline, audit


def _store_asr_recognition(
    paths: JobPaths,
    manifest: dict[str, Any],
    recognition: Mapping[str, Any],
    model: str,
    *,
    diarization_expected: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    atomic_write_json(paths.asr_raw, recognition)
    candidate, audit = _asr_candidates(
        recognition,
        diarization_expected=diarization_expected,
    )
    atomic_write_json(paths.asr_audit, audit)
    manifest["asr"] = {
        "provider": "alibaba-fun-asr" if _asr_family(model) == "fun-asr" else "alibaba-qwen",
        "model": model,
        "raw_path": str(paths.asr_raw),
        "audit_path": str(paths.asr_audit),
        "accepted_count": audit["accepted_count"],
        "dropped_count": audit["dropped_count"],
        "speaker_count": audit["speaker_count"],
        "missing_speaker_count": audit["missing_speaker_count"],
        "diarization_enabled": diarization_expected,
    }
    atomic_write_json(paths.manifest, manifest)
    return ensure_segment_list(candidate), audit


def transcribe(
    paths: JobPaths,
    manual_timeline: Path | None = None,
    *,
    model: str | None = None,
    diarization_enabled: bool = False,
    speaker_count: int | None = None,
    progress_callback: ProgressCallback | None = None,
) -> int:
    if manual_timeline:
        segments = ensure_segment_list(read_json(manual_timeline))
        provider = "manual-import"
        _emit_progress(
            progress_callback,
            "transcribe",
            len(segments),
            len(segments),
            f"已导入 {len(segments)} 段英文时间线",
        )
    else:
        manifest = load_manifest(paths)
        model = str(
            model
            or manifest.get("asr", {}).get("model")
            or os.environ.get("PODCAST_TRANSCRIBE_MODEL", "qwen3-asr-flash-filetrans")
        )
        family = _asr_family(model)
        if diarization_enabled and family != "fun-asr":
            raise WorkflowError("说话人分离必须使用阿里 Fun-ASR 模型")
        if speaker_count is not None and not 2 <= int(speaker_count) <= 100:
            raise WorkflowError("预计说话人数必须在 2 到 100 之间")
        if paths.asr_raw.is_file():
            recognition = read_json(paths.asr_raw)
            if not isinstance(recognition, Mapping):
                raise WorkflowError("saved ASR response is not a JSON object")
            segments, audit = _store_asr_recognition(
                paths,
                manifest,
                recognition,
                model,
                diarization_expected=diarization_enabled,
            )
        else:
            require_dashscope_key()
            source_url = str(manifest["source"]["uri"])
            if urllib.parse.urlparse(source_url).scheme not in {"http", "https"}:
                raise WorkflowError(
                    "阿里云端转写需要可公开访问的音频 URL。请把本地音频上传到阿里云 OSS、"
                    "更新 source.uri，或使用 --manual-timeline。"
                )
            max_attempts = 2
            recognition: dict[str, Any] | None = None
            for attempt in range(1, max_attempts + 1):
                resolved_url = _resolve_public_audio_url(source_url)
                try:
                    recognition = _run_asr_task(
                        resolved_url,
                        model,
                        attempt=attempt,
                        max_attempts=max_attempts,
                        diarization_enabled=diarization_enabled,
                        speaker_count=speaker_count,
                        progress_callback=progress_callback,
                    )
                    break
                except _ASRTaskFailure as exc:
                    retryable = exc.state == "FAILED" and exc.code == "FILE_DOWNLOAD_FAILED"
                    if not retryable:
                        raise WorkflowError(
                            f"ASR ended in state {exc.state} ({exc.code})"
                        ) from exc
                    if attempt >= max_attempts:
                        raise WorkflowError(
                            "阿里转写连续两次无法下载节目音频（FILE_DOWNLOAD_FAILED）。"
                            "本机下载和分离结果已保留；可稍后点击“继续制作”重试，"
                            "若反复失败请改用同地域阿里云 OSS 公网地址。"
                        ) from exc
                    _emit_progress(
                        progress_callback,
                        "transcribe",
                        0,
                        None,
                        "第 1/2 次未能读取音频，正在刷新节目地址并仅重试一次",
                        attempt=attempt,
                        max_attempts=max_attempts,
                        event=True,
                        retrying=True,
                    )
                    source_url = _refresh_episode_audio_url(manifest, source_url)
            if recognition is None:
                raise WorkflowError("阿里转写服务没有返回识别结果")
            segments, audit = _store_asr_recognition(
                paths,
                manifest,
                recognition,
                model,
                diarization_expected=diarization_enabled,
            )
        recognized_speakers = int(audit.get("speaker_count", 1))
        _emit_progress(
            progress_callback,
            "transcribe",
            len(segments),
            len(segments),
            f"英文转写完成 · {len(segments)} 段 · {recognized_speakers} 名说话人",
            dropped=int(audit.get("dropped_count", 0)),
            speaker_count=recognized_speakers,
        )
        provider = (
            f"alibaba-fun-asr:{model}" if family == "fun-asr" else f"alibaba-qwen:{model}"
        )
    if paths.normalized.exists():
        media_duration = probe_audio(paths.normalized)["duration"]
        if max(item["end"] for item in segments) > media_duration + 0.1:
            raise WorkflowError(
                f"timeline extends beyond the normalized audio duration ({media_duration:.3f}s)"
            )
    atomic_write_json(
        paths.transcript,
        {"schema_version": 1, "language": "en", "provider": provider, "segments": segments},
    )
    manifest = load_manifest(paths)
    manifest.setdefault("status", {})["transcribed_at"] = now_iso()
    atomic_write_json(paths.manifest, manifest)
    return len(segments)


def _segment_pcm_stats(path: Path, start: float, end: float) -> tuple[float, int]:
    with wave.open(str(path), "rb") as handle:
        channels = handle.getnchannels()
        width = handle.getsampwidth()
        rate = handle.getframerate()
        if width != 2:
            raise WorkflowError("prosody analysis expects 16-bit PCM normalized WAV")
        first = max(0, int(start * rate))
        count = max(1, int((end - start) * rate))
        handle.setpos(min(first, handle.getnframes()))
        payload = handle.readframes(count)
    samples = array.array("h")
    samples.frombytes(payload)
    if sys.byteorder != "little":
        samples.byteswap()
    if channels > 1:
        values = samples[::channels]
    else:
        values = samples
    if not values:
        return 0.0, 0
    square_sum = sum(int(value) * int(value) for value in values)
    return math.sqrt(square_sum / len(values)), max(abs(int(value)) for value in values)


def _segment_pitch_hz(path: Path, start: float, end: float) -> float | None:
    """Estimate perceived pitch range for voice selection; this is not speaker identity."""
    with wave.open(str(path), "rb") as handle:
        channels = handle.getnchannels()
        width = handle.getsampwidth()
        rate = handle.getframerate()
        if width != 2 or end <= start:
            return None
        frame_seconds = min(0.08, max(0.04, (end - start) / 6))
        starts = [start + (end - start - frame_seconds) * fraction for fraction in (0.12, 0.32, 0.52, 0.72, 0.88)]
        candidates: list[tuple[float, float]] = []
        for frame_start in starts:
            first = max(0, int(frame_start * rate))
            count = max(1, int(frame_seconds * rate))
            handle.setpos(min(first, handle.getnframes()))
            raw = handle.readframes(count)
            samples = array.array("h")
            samples.frombytes(raw)
            if sys.byteorder != "little":
                samples.byteswap()
            mono = [float(value) for value in (samples[::channels] if channels > 1 else samples)]
            step = max(1, rate // 8000)
            mono = mono[::step]
            if len(mono) < 120:
                continue
            mean = sum(mono) / len(mono)
            mono = [value - mean for value in mono]
            energy = sum(value * value for value in mono)
            if energy <= 1e7:
                continue
            sample_rate = rate / step
            min_lag = max(1, int(sample_rate / 330))
            max_lag = min(len(mono) // 2, int(sample_rate / 65))
            best_lag = 0
            best_score = -1.0
            for lag in range(min_lag, max_lag + 1):
                left = mono[:-lag]
                right = mono[lag:]
                numerator = sum(a * b for a, b in zip(left, right))
                denominator = math.sqrt(
                    sum(a * a for a in left) * sum(b * b for b in right)
                )
                score = numerator / denominator if denominator else -1.0
                if score > best_score:
                    best_score = score
                    best_lag = lag
            if best_lag and best_score >= 0.3:
                candidates.append((sample_rate / best_lag, energy))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[1], reverse=True)
    pitches = sorted(item[0] for item in candidates[:3])
    return round(pitches[len(pitches) // 2], 1)


def analyze_prosody(
    paths: JobPaths,
    *,
    progress_callback: ProgressCallback | None = None,
) -> int:
    transcript = read_json(paths.transcript)
    segments = ensure_segment_list(transcript)
    if not paths.normalized.exists():
        raise WorkflowError("normalized audio is missing")
    stats = []
    pitches = []
    pitch_source = paths.dialogue_reference if paths.dialogue_reference.exists() else paths.normalized
    for index, segment in enumerate(segments, start=1):
        stats.append(_segment_pcm_stats(paths.normalized, segment["start"], segment["end"]))
        pitches.append(_segment_pitch_hz(pitch_source, segment["start"], segment["end"]))
        _emit_progress(
            progress_callback,
            "analyze",
            index,
            len(segments),
            f"正在分析第 {index}/{len(segments)} 段的语速、能量和音高",
        )
    nonzero = sorted(value[0] for value in stats if value[0] > 0)
    baseline = nonzero[len(nonzero) // 2] if nonzero else 1.0
    previous_end = 0.0
    enriched = []
    for segment, (rms, peak), pitch in zip(segments, stats, pitches):
        duration = segment["end"] - segment["start"]
        word_rate = len(segment["text"].split()) / max(duration, 0.1)
        relative = rms / baseline
        energy = "low" if relative < 0.7 else "high" if relative > 1.35 else "medium"
        pace = "slow" if word_rate < 1.6 else "brisk" if word_rate > 2.8 else "steady"
        punctuation = segment["text"]
        detected_emotion = segment.get("prosody", {}).get("emotion_hint")
        emotion = detected_emotion or (
            "inquisitive" if "?" in punctuation else "energetic" if "!" in punctuation else "conversational"
        )
        item = dict(segment)
        item["prosody"] = {
            "duration_seconds": round(duration, 3),
            "pause_before_seconds": round(max(0, segment["start"] - previous_end), 3),
            "rms": round(rms, 2),
            "peak": peak,
            "relative_energy": energy,
            "source_pacing": pace,
            "emotion_hint": emotion,
            "perceived_pitch_hz": pitch,
        }
        enriched.append(item)
        previous_end = segment["end"]
    transcript["segments"] = enriched
    transcript["prosody_analysis"] = {
        "method": "segment RMS plus source speaking-rate and punctuation heuristics",
        "limitation": "This estimates delivery; it does not copy a speaker's biometric voice identity.",
    }
    atomic_write_json(paths.transcript, transcript)
    return len(enriched)


def recommend_qwen_voices(paths: JobPaths) -> tuple[str, ...]:
    """Choose distinct system voices from perceived pitch and delivery, not identity claims."""
    transcript = read_json(paths.transcript)
    segments = ensure_segment_list(transcript)
    raw_by_id = {str(item.get("id")): item for item in transcript.get("segments", [])}
    speaker_data: dict[str, list[dict[str, Any]]] = {}
    for segment in segments:
        speaker_data.setdefault(segment["speaker"], []).append(raw_by_id.get(segment["id"], segment))
    recommendations: list[str] = []
    profiles: dict[str, dict[str, Any]] = {}
    used: set[str] = set()
    fallback_pool = [item["id"] for item in QWEN_VOICE_CATALOG]
    for speaker, items in speaker_data.items():
        pitches = sorted(
            float(item.get("prosody", {}).get("perceived_pitch_hz"))
            for item in items
            if item.get("prosody", {}).get("perceived_pitch_hz") is not None
        )
        pitch = pitches[len(pitches) // 2] if pitches else None
        slow_count = sum(item.get("prosody", {}).get("source_pacing") == "slow" for item in items)
        if pitch is None:
            candidates = fallback_pool
            pitch_band = "未知音高"
        elif pitch >= 175:
            candidates = [
                "qwen-audio-3.0-tts-plus-longyixuanjun"
                if slow_count > len(items) / 2
                else "longanlingxin",
                "qwen-audio-3.0-tts-plus-longhongfuxiu",
                "qwen-audio-3.0-tts-plus-longyixuanjun",
                "longanlingxin",
            ]
            pitch_band = "偏高音"
        elif pitch < 135:
            candidates = (
                [
                    "qwen-audio-3.0-tts-plus-longliannirong",
                    "qwen-audio-3.0-tts-plus-longsonglinwang",
                    "qwen-audio-3.0-tts-plus-longluliuche",
                    "qwen-audio-3.0-tts-plus-longxianshuohui",
                    "longanlufeng",
                ]
                if slow_count > len(items) / 2
                else [
                    "longanlufeng",
                    "qwen-audio-3.0-tts-plus-longxinruixuan",
                    "qwen-audio-3.0-tts-plus-longluliuche",
                    "qwen-audio-3.0-tts-plus-longliannirong",
                    "qwen-audio-3.0-tts-plus-longsonglinwang",
                ]
            )
            pitch_band = "偏低音"
        else:
            candidates = [
                "qwen-audio-3.0-tts-plus-longxinruixuan",
                "qwen-audio-3.0-tts-plus-longyixuanjun",
                "longanlufeng",
                "longanlingxin",
                "qwen-audio-3.0-tts-plus-longluliuche",
                "qwen-audio-3.0-tts-plus-longhongfuxiu",
            ]
            pitch_band = "中音"
        candidates = list(dict.fromkeys([*candidates, *fallback_pool]))
        selected = next((candidate for candidate in candidates if candidate not in used), candidates[0])
        used.add(selected)
        recommendations.append(selected)
        profiles[speaker] = {
            "voice": selected,
            "perceived_pitch_hz": pitch,
            "pitch_band": pitch_band,
            "slow_segment_ratio": round(slow_count / len(items), 3) if items else 0,
            "confidence": "medium" if len(pitches) >= 3 else "low",
            "limitation": "系统声线听感匹配，不是对真人性别或年龄的身份判断",
        }
    manifest = load_manifest(paths)
    manifest["voice_recommendation"] = {
        "version": 2,
        "speaker_order": list(speaker_data),
        "profiles": profiles,
    }
    atomic_write_json(paths.manifest, manifest)
    return tuple(recommendations) or QWEN_VOICES


def translate(
    paths: JobPaths,
    manual_translation: Path | None = None,
    *,
    provider: str = "qwen",
    model: str | None = None,
    progress_callback: ProgressCallback | None = None,
) -> int:
    source = read_json(paths.transcript)
    segments = ensure_segment_list(source)
    if manual_translation:
        translated = read_json(manual_translation)
        provider = "manual-import"
        _emit_progress(
            progress_callback,
            "translate",
            len(segments),
            len(segments),
            f"已导入 {len(segments)} 段中文译文",
        )
    else:
        payload = [
            {
                "id": s["id"],
                "speaker": s["speaker"],
                "start": s["start"],
                "end": s["end"],
                "duration_seconds": round(s["end"] - s["start"], 3),
                "english": s["text"],
                "prosody": s.get("prosody", {}),
            }
            for s in segments
        ]
        if provider not in {"qwen", "deepseek"}:
            raise WorkflowError(f"unknown translation provider: {provider}")
        if provider == "qwen":
            require_dashscope_key()
            selected_model = model or os.environ.get("PODCAST_TRANSLATION_MODEL", "qwen-plus")
        else:
            require_deepseek_key()
            selected_model = model or os.environ.get("PODCAST_TRANSLATION_MODEL", "deepseek-v4-flash")
        system_prompt = (
            "你是中文播客译配导演。把 segments 中每个英文片段翻成自然、简洁的简体中文口语，"
            "严格保留含义、人物意图、情绪、上下文和片段 id，并让字数适合给定时长。"
            "context_before 和 context_after 只用于理解上下文，不得输出。必须返回一个 JSON 对象，"
            "顶层只能有 segments 数组。每个元素必须包含 id、zh_text、voice_affect、tone、"
            "pacing、emotion、pauses、emphasis、delivery。后七个字段用简短中文描述给语音"
            "合成器的表演指令。不得声称或模仿特定真人身份。"
        )
        translated_items: list[dict[str, Any]] = []
        batch_size = int(os.environ.get("PODCAST_TRANSLATION_BATCH_SIZE", "50"))
        if batch_size < 1 or batch_size > 100:
            raise WorkflowError("PODCAST_TRANSLATION_BATCH_SIZE must be between 1 and 100")
        for offset in range(0, len(payload), batch_size):
            batch = payload[offset : offset + batch_size]
            context = {
                "context_before": [item["english"] for item in payload[max(0, offset - 2) : offset]],
                "segments": batch,
                "context_after": [item["english"] for item in payload[offset + batch_size : offset + batch_size + 2]],
            }
            messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
            ]
            if provider == "qwen":
                response = _http_json(
                    "POST",
                    f"{_dashscope_base_url()}/services/aigc/text-generation/generation",
                    payload={
                        "model": selected_model,
                        "input": {"messages": messages},
                        "parameters": {
                            "result_format": "message",
                            "response_format": {"type": "json_object"},
                            "temperature": 0.3,
                            "top_p": 0.8,
                        },
                    },
                )
                content = response.get("output", {}).get("choices", [{}])[0].get("message", {}).get("content")
            else:
                response = _deepseek_json(
                    {
                        "model": selected_model,
                        "messages": messages,
                        "response_format": {"type": "json_object"},
                        "thinking": {"type": "disabled"},
                        "temperature": 0.3,
                        "max_tokens": 8192,
                        "stream": False,
                    }
                )
                content = response.get("choices", [{}])[0].get("message", {}).get("content")
            try:
                if isinstance(content, list):
                    content = "".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
                if not isinstance(content, str) or not content.strip():
                    raise TypeError("empty response content")
                batch_result = json.loads(content)
                batch_items = batch_result["segments"]
                if not isinstance(batch_items, list):
                    raise TypeError("segments is not an array")
                translated_items.extend(batch_items)
                completed = min(offset + len(batch), len(payload))
                _emit_progress(
                    progress_callback,
                    "translate",
                    completed,
                    len(payload),
                    f"中文译配已完成 {completed}/{len(payload)} 段",
                    batch_current=offset // batch_size + 1,
                    batch_total=math.ceil(len(payload) / batch_size),
                )
            except (KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
                raise WorkflowError(f"{provider} translation response was not valid JSON") from exc
        translated = {"segments": translated_items}
        provider = f"alibaba-qwen:{selected_model}" if provider == "qwen" else f"deepseek:{selected_model}"
    raw_items = translated.get("segments") if isinstance(translated, dict) else None
    if not isinstance(raw_items, list):
        raise WorkflowError("translation must contain a 'segments' array")
    by_id = {str(item.get("id")): item for item in raw_items if isinstance(item, dict)}
    expected = {item["id"] for item in segments}
    if set(by_id) != expected:
        raise WorkflowError("translation segment ids do not exactly match the transcript")
    merged = []
    for source_item in segments:
        item = by_id[source_item["id"]]
        zh_text = str(item.get("zh_text", "")).strip()
        if not zh_text:
            raise WorkflowError(f"translation for {source_item['id']} is empty")
        merged.append({**source_item, **item, "zh_text": zh_text})
    atomic_write_json(
        paths.translation,
        {"schema_version": 1, "language": "zh-CN", "provider": provider, "segments": merged},
    )
    manifest = load_manifest(paths)
    manifest.setdefault("status", {})["translated_at"] = now_iso()
    atomic_write_json(paths.manifest, manifest)
    return len(merged)


QWEN_VC_MODEL = "qwen3-tts-vc-2026-01-22"


def enroll_qwen_voice(ref_audio: Path, preferred_name: str) -> str:
    """Create a cloned voice via Qwen voice enrollment; returns the voice id."""
    require_dashscope_key()
    if not ref_audio.is_file():
        raise WorkflowError(f"克隆参考音频不存在: {ref_audio}")
    if ref_audio.stat().st_size > 9 * 1024 * 1024:
        raise WorkflowError("克隆参考音频超过 10MB 限制")
    encoded = base64.b64encode(ref_audio.read_bytes()).decode("ascii")
    response = _http_json(
        "POST",
        f"{_dashscope_base_url()}/services/audio/tts/customization",
        payload={
            "model": "qwen-voice-enrollment",
            "input": {
                "action": "create",
                "target_model": QWEN_VC_MODEL,
                "preferred_name": preferred_name,
                "audio": {"data": f"data:audio/wav;base64,{encoded}"},
            },
        },
        timeout=300,
    )
    voice = str(response.get("output", {}).get("voice", "")).strip()
    if not voice:
        raise WorkflowError(f"千问声音复刻没有返回音色 ID: {response}")
    return voice


def _synthesize_qwen_vc(text: str, voice_id: str, destination: Path) -> None:
    """Synthesize one segment with an enrolled (cloned) Qwen voice."""
    response = _http_json(
        "POST",
        f"{_dashscope_base_url()}/services/aigc/multimodal-generation/generation",
        payload={
            "model": QWEN_VC_MODEL,
            "input": {"text": text, "voice": voice_id, "language_type": "Chinese"},
        },
        timeout=180,
    )
    try:
        audio_url = str(response["output"]["audio"]["url"])
    except (KeyError, TypeError) as exc:
        raise WorkflowError(f"Qwen voice-clone TTS response missing audio URL: {response}") from exc
    temporary = destination.with_suffix(".vc-download")
    if temporary.exists():
        temporary.unlink()
    try:
        _download_to(audio_url, temporary)
        run_command(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(temporary),
                "-ar",
                "48000",
                "-ac",
                "2",
                "-c:a",
                "pcm_s16le",
                str(destination),
            ]
        )
    finally:
        if temporary.exists():
            temporary.unlink()


def _speaker_voice_map(segments: list[dict[str, Any]], voices: tuple[str, ...]) -> dict[str, str]:
    result: dict[str, str] = {}
    for segment in segments:
        speaker = segment["speaker"]
        if speaker not in result:
            result[speaker] = voices[len(result) % len(voices)]
    return result


def _valid_qwen_voice(voice: str) -> bool:
    return voice in QWEN_VOICES or bool(
        re.fullmatch(r"qwen-audio-3\.0-tts-plus-[a-z0-9]+", voice)
    )


def _mandarin_speech_units(text: str) -> int:
    return (
        len(re.findall(r"[\u3400-\u9fff]", text))
        + len(re.findall(r"[0-9]", text))
        + len(re.findall(r"[A-Za-z]+", text))
    )


def synthesize(
    paths: JobPaths,
    provider: str = "qwen",
    voice: str | list[str] | tuple[str, ...] | None = None,
    *,
    speech_rate: float = 1.0,
    force: bool = False,
    speaker_voices: dict[str, str] | None = None,
    clone_voices: dict[str, dict[str, Any]] | None = None,
    progress_callback: ProgressCallback | None = None,
) -> int:
    translation = read_json(paths.translation)
    segments = ensure_segment_list(translation)
    raw_by_id = {str(item["id"]): item for item in translation["segments"]}
    paths.tts_dir.mkdir(parents=True, exist_ok=True)
    speech_rate = float(speech_rate)
    if not 0.5 <= speech_rate <= 2:
        raise WorkflowError("TTS speech rate must be between 0.5 and 2")
    if provider == "qwen":
        require_dashscope_key()
        selected_voices = (
            (voice,) if isinstance(voice, str) else tuple(voice) if voice else QWEN_VOICES
        )
        if not selected_voices or any(not _valid_qwen_voice(item) for item in selected_voices):
            raise WorkflowError("unsupported Qwen voice selection")
        voices = speaker_voices or _speaker_voice_map(segments, selected_voices)
        model = os.environ.get("PODCAST_TTS_MODEL", "qwen-audio-3.0-tts-plus")
        reused = 0
        generated = 0
        silent = 0
        for index, segment in enumerate(segments, start=1):
            raw = raw_by_id[segment["id"]]
            instruction = (
                f"普通话播客口吻；音色状态：{raw.get('voice_affect', '自然')}; "
                f"语气：{raw.get('tone', '忠实原意')}; 情绪：{raw.get('emotion', '自然')}; "
                "全片统一使用自然的中等语速，不因情绪、句长或角色改变语速；"
                "句内短停顿、句末自然停顿；"
                f"强调：{raw.get('emphasis', '保留语义重音')}。不模仿特定真人身份。"
            )
            destination = paths.tts_dir / f"{segment['id']}.wav"
            if destination.is_file() and not force:
                try:
                    probe_audio(destination)
                    reused += 1
                    _emit_progress(
                        progress_callback,
                        "synthesize",
                        index,
                        len(segments),
                        f"中文配音 {index}/{len(segments)} · 复用已有片段",
                        reused=reused,
                        generated=generated,
                    )
                    continue
                except WorkflowError:
                    destination.unlink()
            if _mandarin_speech_units(str(raw["zh_text"])) == 0:
                duration = max(0.08, min(0.5, float(segment["end"]) - float(segment["start"])))
                temporary = destination.with_suffix(".silent.wav")
                if temporary.exists():
                    temporary.unlink()
                try:
                    _silence(temporary, duration)
                    os.replace(temporary, destination)
                finally:
                    if temporary.exists():
                        temporary.unlink()
                generated += 1
                silent += 1
                _emit_progress(
                    progress_callback,
                    "synthesize",
                    index,
                    len(segments),
                    f"中文配音已处理 {index}/{len(segments)} 段 · 标点段保留自然停顿",
                    reused=reused,
                    generated=generated,
                    silent=silent,
                )
                continue
            clone = (clone_voices or {}).get(segment["speaker"]) or {}
            if clone.get("kind") == "qwen-clone" and clone.get("voice"):
                _synthesize_qwen_vc(str(raw["zh_text"]), str(clone["voice"]), destination)
                generated += 1
                _emit_progress(
                    progress_callback,
                    "synthesize",
                    index,
                    len(segments),
                    f"中文配音已生成 {index}/{len(segments)} 段 · 云端克隆音色",
                    reused=reused,
                    generated=generated,
                    silent=silent,
                )
                continue
            if clone.get("kind") == "local-clone" and clone.get("ref_audio"):
                synthesize_local_clone(str(raw["zh_text"]), Path(clone["ref_audio"]), destination)
                generated += 1
                _emit_progress(
                    progress_callback,
                    "synthesize",
                    index,
                    len(segments),
                    f"中文配音已生成 {index}/{len(segments)} 段 · 本机克隆音色",
                    reused=reused,
                    generated=generated,
                    silent=silent,
                )
                continue
            response = _http_json(
                "POST",
                f"{_dashscope_base_url()}/services/audio/tts/SpeechSynthesizer",
                payload={
                    "model": model,
                    "input": {
                        "text": str(raw["zh_text"]),
                        "voice": voices[segment["speaker"]],
                        "format": "wav",
                        "sample_rate": 48000,
                        "rate": speech_rate,
                        "language_hints": ["zh"],
                        "instruction": instruction,
                        "enable_aigc_tag": True,
                    },
                },
            )
            try:
                audio_url = response["output"]["audio"]["url"]
            except (KeyError, TypeError) as exc:
                raise WorkflowError(f"Qwen TTS response did not contain an audio URL: {response}") from exc
            _download_to(str(audio_url), destination)
            generated += 1
            _emit_progress(
                progress_callback,
                "synthesize",
                index,
                len(segments),
                f"中文配音已生成 {index}/{len(segments)} 段",
                reused=reused,
                generated=generated,
                silent=silent,
            )
    elif provider == "macos":
        if sys.platform != "darwin" or not command_exists("say"):
            raise WorkflowError("the macOS TTS fallback requires the 'say' command")
        voices = _speaker_voice_map(segments, MACOS_VOICES)
        for index, segment in enumerate(segments, start=1):
            raw = raw_by_id[segment["id"]]
            words_per_minute = max(90, min(360, int(round(200 * speech_rate))))
            aiff = paths.tts_dir / f"{segment['id']}.aiff"
            destination = paths.tts_dir / f"{segment['id']}.wav"
            run_command(
                [
                    "say",
                    "-v",
                    voices[segment["speaker"]],
                    "-r",
                    str(words_per_minute),
                    "-o",
                    str(aiff),
                    str(raw["zh_text"]),
                ]
            )
            run_command(
                [
                    "ffmpeg",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-i",
                    str(aiff),
                    "-ar",
                    "48000",
                    "-ac",
                    "2",
                    "-c:a",
                    "pcm_s16le",
                    str(destination),
                ]
            )
            aiff.unlink()
            _emit_progress(
                progress_callback,
                "synthesize",
                index,
                len(segments),
                f"中文配音已生成 {index}/{len(segments)} 段",
                generated=index,
                reused=0,
            )
    else:
        raise WorkflowError(f"unknown TTS provider: {provider}")
    manifest = load_manifest(paths)
    manifest["tts"] = {
        "provider": provider,
        "speaker_voices": voices,
        "clone_voices": {
            speaker: str(entry.get("kind", "")) for speaker, entry in (clone_voices or {}).items()
        },
        "speech_rate": speech_rate,
        "uniform_speed_instruction": True,
        "ai_generated": True,
    }
    if clone_voices:
        manifest["disclosure"] = (
            "本节目中文人声由 AI 合成；说话人音色经明确授权后克隆，仅供个人使用。"
        )
    manifest.setdefault("status", {})["synthesized_at"] = now_iso()
    atomic_write_json(paths.manifest, manifest)
    return len(segments)


def align(
    paths: JobPaths,
    *,
    preserve_speed: bool = True,
    progress_callback: ProgressCallback | None = None,
) -> int:
    translation = read_json(paths.translation)
    segments = ensure_segment_list(translation)
    raw_by_id = {str(item["id"]): item for item in translation["segments"]}
    total_duration = probe_audio(paths.normalized)["duration"]
    paths.aligned_dir.mkdir(parents=True, exist_ok=True)
    clip_info: list[dict[str, Any]] = []
    observed_rates: list[float] = []
    for segment in segments:
        source = paths.tts_dir / f"{segment['id']}.wav"
        if not source.exists():
            raise WorkflowError(f"missing synthesized clip: {source}")
        source_duration = probe_audio(source)["duration"]
        units = _mandarin_speech_units(str(raw_by_id[segment["id"]].get("zh_text", "")))
        observed_rate = units / source_duration if units >= 4 and source_duration > 0 else None
        if observed_rate is not None:
            observed_rates.append(observed_rate)
        clip_info.append(
            {
                "source": source,
                "source_duration": source_duration,
                "speech_units": units,
                "observed_rate": observed_rate,
            }
        )
    ordered_rates = sorted(observed_rates)
    uniform_target_rate = ordered_rates[len(ordered_rates) // 2] if ordered_rates else 0.0
    for segment, info in zip(segments, clip_info):
        observed_rate = info["observed_rate"]
        info["tempo_factor"] = (
            max(0.85, min(1.15, uniform_target_rate / observed_rate))
            if preserve_speed and observed_rate and uniform_target_rate
            else info["source_duration"] / (segment["end"] - segment["start"])
            if not preserve_speed
            else 1.0
        )

    def render_clip(index: int) -> tuple[int, Path, float]:
        segment = segments[index]
        info = clip_info[index]
        destination = paths.aligned_dir / f"{segment['id']}.wav"
        temporary = destination.with_suffix(".tmp.wav")
        if temporary.exists():
            temporary.unlink()
        if preserve_speed:
            filter_value = (
                f"{atempo_filter(info['tempo_factor'])},aresample=48000,"
                "aformat=sample_fmts=fltp:channel_layouts=stereo,"
                "afade=t=in:st=0:d=0.03,areverse,afade=t=in:st=0:d=0.06,areverse"
            )
        else:
            target_duration = segment["end"] - segment["start"]
            filter_value = (
                f"{atempo_filter(info['tempo_factor'])},apad=whole_dur={target_duration:.6f},"
                f"atrim=duration={target_duration:.6f},asetpts=PTS-STARTPTS"
            )
        try:
            run_command(
                [
                    "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-i", str(info["source"]), "-af", filter_value,
                    "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(temporary),
                ]
            )
            actual_duration = probe_audio(temporary)["duration"]
            os.replace(temporary, destination)
            return index, destination, actual_duration
        finally:
            if temporary.exists():
                temporary.unlink()

    rendered: list[tuple[Path, float] | None] = [None] * len(segments)
    workers = min(6, len(segments))
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [executor.submit(render_clip, index) for index in range(len(segments))]
        completed = 0
        for future in as_completed(futures):
            index, destination, actual_duration = future.result()
            rendered[index] = (destination, actual_duration)
            completed += 1
            _emit_progress(
                progress_callback,
                "align",
                completed,
                len(segments) + 1,
                f"已校正并验证 {completed}/{len(segments)} 段中文对白",
            )

    inputs: list[Path] = []
    placements: list[dict[str, Any]] = []
    cursor = 0.0
    for segment, info, result in zip(segments, clip_info, rendered):
        if result is None:
            raise WorkflowError(f"aligned clip was not rendered: {segment['id']}")
        destination, actual_duration = result
        actual_start = (
            max(float(segment["start"]), cursor + 0.06 if cursor else 0.0)
            if preserve_speed
            else float(segment["start"])
        )
        actual_end = actual_start + actual_duration
        cursor = max(cursor, actual_end)
        inputs.append(destination)
        placements.append(
            {
                "id": segment["id"],
                "requested_start": float(segment["start"]),
                "actual_start": round(actual_start, 3),
                "actual_end": round(actual_end, 3),
                "delay_seconds": round(actual_start - float(segment["start"]), 3),
                "source_duration": round(info["source_duration"], 3),
                "output_duration": round(actual_duration, 3),
                "speech_units": info["speech_units"],
                "observed_units_per_second": (
                    round(info["observed_rate"], 3) if info["observed_rate"] else None
                ),
                "speed_factor": round(info["tempo_factor"], 5),
            }
        )
    script = paths.work / "dialogue-mix.ffscript"
    output_duration = max(total_duration, max(item["actual_end"] for item in placements))
    dialogue_temporary = paths.dialogue_mix.with_suffix(".tmp.wav")
    if dialogue_temporary.exists():
        dialogue_temporary.unlink()

    def _run_merge(merge_inputs: list[Path], merge_filters: list[str], output: Path) -> None:
        script.write_text(";\n".join(merge_filters) + "\n", encoding="utf-8")
        args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
        for item in merge_inputs:
            args.extend(["-i", str(item)])
        args.extend(
            [
                "-filter_complex_script",
                str(script),
                "-map",
                "[mix]",
                "-ar",
                "48000",
                "-ac",
                "2",
                "-c:a",
                "pcm_s16le",
                str(output),
            ]
        )
        run_command(args)

    def _sequence_filters(
        chunk: list[dict[str, Any]], previous_end: float, tail_seconds: float
    ) -> tuple[list[str], float]:
        """Gap/clip concat filters for one chunk of placements (preserve_speed)."""
        chunk_filters: list[str] = []
        labels: list[str] = []
        for offset, placement in enumerate(chunk):
            gap = max(0.0, placement["actual_start"] - previous_end)
            if gap >= 0.001:
                gap_label = f"s{offset}"
                chunk_filters.append(f"anullsrc=r=48000:cl=stereo:d={gap:.6f}[{gap_label}]")
                labels.append(f"[{gap_label}]")
            labels.append(f"[{offset}:a]")
            previous_end = placement["actual_end"]
        if tail_seconds >= 0.001:
            chunk_filters.append(f"anullsrc=r=48000:cl=stereo:d={tail_seconds:.6f}[tail]")
            labels.append("[tail]")
        chunk_filters.append("".join(labels) + f"concat=n={len(labels)}:v=0:a=1[mix]")
        return chunk_filters, previous_end

    merge_batch_size = 64
    try:
        if preserve_speed and len(inputs) > merge_batch_size:
            # Windows caps the command line near 32k chars; long episodes need batched merges.
            parts: list[Path] = []
            previous_end = 0.0
            for batch_start in range(0, len(placements), merge_batch_size):
                chunk = placements[batch_start : batch_start + merge_batch_size]
                chunk_inputs = inputs[batch_start : batch_start + merge_batch_size]
                is_last = batch_start + merge_batch_size >= len(placements)
                chunk_end = float(chunk[-1]["actual_end"])
                tail = max(0.0, output_duration - chunk_end) if is_last else 0.0
                filters, _ = _sequence_filters(chunk, previous_end, tail)
                previous_end = chunk_end
                part = paths.work / f"dialogue-part-{len(parts):04d}.wav"
                _run_merge(chunk_inputs, filters, part)
                parts.append(part)
            list_file = paths.work / "dialogue-parts.concat.txt"
            list_file.write_text(
                "".join(f"file '{part.name}'\n" for part in parts), encoding="utf-8"
            )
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
                    str(dialogue_temporary),
                ]
            )
            for part in parts:
                part.unlink(missing_ok=True)
            list_file.unlink(missing_ok=True)
        else:
            if not preserve_speed and len(inputs) > 200:
                raise WorkflowError("片段过多，旧式窗口对齐暂无法汇总；请使用默认的统一节奏模式")
            filters = []
            labels = []
            if preserve_speed:
                filters, _ = _sequence_filters(
                    placements, 0.0, max(0.0, output_duration - placements[-1]["actual_end"])
                )
            else:
                for index, placement in enumerate(placements):
                    label = f"d{index}"
                    delay = max(0, int(round(placement["actual_start"] * 1000)))
                    filters.append(f"[{index}:a]adelay={delay}|{delay}[{label}]")
                    labels.append(f"[{label}]")
                filters.append(
                    "".join(labels)
                    + f"amix=inputs={len(labels)}:duration=longest:dropout_transition=0,"
                    + f"apad=whole_dur={output_duration:.6f},atrim=duration={output_duration:.6f}[mix]"
                )
            _run_merge(inputs, filters, dialogue_temporary)
        os.replace(dialogue_temporary, paths.dialogue_mix)
    finally:
        if dialogue_temporary.exists():
            dialogue_temporary.unlink()
    _emit_progress(
        progress_callback,
        "align",
        len(segments) + 1,
        len(segments) + 1,
        f"{len(segments)} 段统一节奏中文对白已汇总到时间轴",
    )
    manifest = load_manifest(paths)
    status = manifest.setdefault("status", {})
    status["aligned_at"] = now_iso()
    status.pop("loudness_normalized_at", None)
    manifest["alignment"] = {
        "preserve_tts_speed": preserve_speed,
        "original_duration": round(total_duration, 3),
        "output_duration": round(output_duration, 3),
        "maximum_delay_seconds": round(max(item["delay_seconds"] for item in placements), 3),
        "uniform_target_units_per_second": round(uniform_target_rate, 3),
        "tempo_adjustment_limit": 0.15,
        "placements": placements,
    }
    if paths.dialogue_normalized.exists():
        paths.dialogue_normalized.unlink()
    atomic_write_json(paths.manifest, manifest)
    return len(segments)


def normalize_dialogue(
    paths: JobPaths,
    *,
    enabled: bool = True,
    target_lufs: float = -18.0,
    true_peak_db: float = -1.5,
    progress_callback: ProgressCallback | None = None,
) -> Path:
    """Normalize the aligned Mandarin dialogue with a measured two-pass EBU R128 filter."""
    if not paths.dialogue_mix.exists():
        raise WorkflowError("aligned dialogue mix is missing; run alignment first")
    if not isinstance(enabled, bool):
        raise WorkflowError("voice loudness enabled must be a boolean")
    target_lufs = float(target_lufs)
    true_peak_db = float(true_peak_db)
    if not -30 <= target_lufs <= -12:
        raise WorkflowError("voice target loudness must be between -30 and -12 LUFS")
    if not -9 <= true_peak_db <= 0:
        raise WorkflowError("voice true peak must be between -9 and 0 dBTP")

    values: dict[str, Any] = {
        "enabled": enabled,
        "target_lufs": target_lufs,
        "true_peak_db": true_peak_db,
        "loudness_range": 7.0,
    }
    if not enabled:
        shutil.copy2(paths.dialogue_mix, paths.dialogue_normalized)
        _emit_progress(progress_callback, "normalize", 2, 2, "已按设置跳过人声响度统一")
    else:
        require_command("ffmpeg")
        target = f"I={target_lufs:.1f}:LRA=7.0:TP={true_peak_db:.1f}"
        analysis = run_command(
            [
                "ffmpeg",
                "-hide_banner",
                "-nostats",
                "-i",
                str(paths.dialogue_mix),
                "-af",
                f"loudnorm={target}:print_format=json",
                "-f",
                "null",
                "-",
            ],
            capture=True,
        )
        reports = re.findall(r'\{\s*"input_i".*?\}', analysis.stderr or "", flags=re.DOTALL)
        if not reports:
            raise WorkflowError("FFmpeg 未返回人声响度分析结果")
        try:
            measured = json.loads(reports[-1])
            numeric = {
                key: float(measured[key])
                for key in ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")
            }
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise WorkflowError("无法解析人声响度分析结果；对白音轨可能是静音") from exc
        if not all(math.isfinite(value) for value in numeric.values()):
            raise WorkflowError("无法统一人声响度；对白音轨没有可检测的有效声音")
        values["measured"] = numeric
        _emit_progress(
            progress_callback,
            "normalize",
            1,
            2,
            f"响度分析完成：{numeric['input_i']:.1f} LUFS，正在校准到 {target_lufs:.1f} LUFS",
        )

        second_pass = (
            f"loudnorm={target}:"
            f"measured_I={numeric['input_i']:.2f}:"
            f"measured_TP={numeric['input_tp']:.2f}:"
            f"measured_LRA={numeric['input_lra']:.2f}:"
            f"measured_thresh={numeric['input_thresh']:.2f}:"
            f"offset={numeric['target_offset']:.2f}:linear=true:print_format=summary"
        )
        temporary = paths.dialogue_normalized.with_suffix(".tmp.wav")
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
                    "-i",
                    str(paths.dialogue_mix),
                    "-af",
                    second_pass,
                    "-ar",
                    "48000",
                    "-ac",
                    "2",
                    "-c:a",
                    "pcm_s16le",
                    str(temporary),
                ]
            )
            os.replace(temporary, paths.dialogue_normalized)
        finally:
            if temporary.exists():
                temporary.unlink()
        _emit_progress(
            progress_callback,
            "normalize",
            2,
            2,
            f"中文人声已统一到 {target_lufs:.1f} LUFS / {true_peak_db:.1f} dBTP",
        )

    manifest = load_manifest(paths)
    manifest.setdefault("status", {})["loudness_normalized_at"] = now_iso()
    manifest["voice_loudness"] = values
    atomic_write_json(paths.manifest, manifest)
    return paths.dialogue_normalized


def _build_original_duck_envelope(
    paths: JobPaths,
    *,
    duck_level: float,
    fade_seconds: float,
) -> int:
    manifest = load_manifest(paths)
    alignment = manifest.get("alignment")
    placements = alignment.get("placements") if isinstance(alignment, dict) else None
    if not isinstance(placements, list) or not placements:
        raise WorkflowError("alignment placements are missing; run alignment before mixing")

    intervals = sorted(
        (float(item["actual_start"]), float(item["actual_end"]))
        for item in placements
        if isinstance(item, dict) and float(item.get("actual_end", 0)) > float(item.get("actual_start", 0))
    )
    merge_gap = max(0.15, fade_seconds * 2)
    groups: list[list[float]] = []
    for start, end in intervals:
        if groups and start <= groups[-1][1] + merge_gap:
            groups[-1][1] = max(groups[-1][1], end)
        else:
            groups.append([start, end])

    duration = max(
        probe_audio(paths.normalized)["duration"],
        probe_audio(paths.dialogue_normalized if paths.dialogue_normalized.exists() else paths.dialogue_mix)["duration"],
    )
    sample_rate = 1000
    frame_count = max(1, int(math.ceil(duration * sample_rate)) + 1)
    full_scale = 32767
    floor_scale = int(round(full_scale * duck_level))
    envelope = array.array("h", [full_scale]) * frame_count

    for start, end in groups:
        down_start = max(0.0, start - fade_seconds)
        up_end = min(duration, end + fade_seconds)
        for frame in range(int(down_start * sample_rate), min(frame_count, int(start * sample_rate) + 1)):
            progress = min(1.0, max(0.0, (frame / sample_rate - down_start) / fade_seconds))
            gain = int(round(full_scale - (full_scale - floor_scale) * progress))
            envelope[frame] = min(envelope[frame], gain)
        hold_start = max(0, int(start * sample_rate))
        hold_end = min(frame_count, int(math.ceil(end * sample_rate)) + 1)
        envelope[hold_start:hold_end] = array.array("h", [floor_scale]) * (hold_end - hold_start)
        for frame in range(hold_end, min(frame_count, int(math.ceil(up_end * sample_rate)) + 1)):
            progress = min(1.0, max(0.0, (frame / sample_rate - end) / fade_seconds))
            gain = int(round(floor_scale + (full_scale - floor_scale) * progress))
            envelope[frame] = min(envelope[frame], gain)

    temporary = paths.duck_envelope.with_suffix(".tmp.wav")
    if temporary.exists():
        temporary.unlink()
    try:
        payload = envelope
        if sys.byteorder != "little":
            payload = array.array("h", envelope)
            payload.byteswap()
        with wave.open(str(temporary), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(sample_rate)
            handle.writeframes(payload.tobytes())
        os.replace(temporary, paths.duck_envelope)
    finally:
        if temporary.exists():
            temporary.unlink()
    return len(groups)


def mix(
    paths: JobPaths,
    *,
    background_volume: float = 1.0,
    voice_volume: float = 1.10,
    limiter: float = 0.85,
    original_ducking_level: float = 0.10,
    duck_fade_seconds: float = 0.35,
    progress_callback: ProgressCallback | None = None,
) -> tuple[Path, Path]:
    if not paths.normalized.exists():
        raise WorkflowError("normalized original audio is missing; run preparation first")
    if not paths.dialogue_mix.exists():
        raise WorkflowError("aligned dialogue mix is missing; run alignment first")
    paths.output.mkdir(parents=True, exist_ok=True)
    manifest = load_manifest(paths)
    podcast = manifest.get("podcast") if isinstance(manifest.get("podcast"), dict) else {}
    source = manifest.get("source") if isinstance(manifest.get("source"), dict) else {}
    episode_title = str(source.get("title", paths.job_id))
    podcast_title = str(podcast.get("title", "未分类播客"))
    values = {
        "background_volume": float(background_volume),
        "voice_volume": float(voice_volume),
        "limiter": float(limiter),
        "original_ducking_level": float(original_ducking_level),
        "duck_fade_seconds": float(duck_fade_seconds),
    }
    if not 0 <= values["background_volume"] <= 4:
        raise WorkflowError("background volume must be between 0 and 4")
    if not 0 <= values["voice_volume"] <= 4:
        raise WorkflowError("voice volume must be between 0 and 4")
    if not 0.1 <= values["limiter"] <= 1:
        raise WorkflowError("limiter must be between 0.1 and 1")
    if not 0 <= values["original_ducking_level"] <= 1:
        raise WorkflowError("original ducking level must be between 0 and 1")
    if not 0.05 <= values["duck_fade_seconds"] <= 2:
        raise WorkflowError("duck fade duration must be between 0.05 and 2 seconds")
    ducking_groups = _build_original_duck_envelope(
        paths,
        duck_level=values["original_ducking_level"],
        fade_seconds=values["duck_fade_seconds"],
    )
    values["ducking_groups"] = ducking_groups
    _emit_progress(
        progress_callback,
        "mix",
        1,
        3,
        f"已生成 {ducking_groups} 个平滑原声避让区",
    )
    filter_value = (
        f"[0:a]volume={values['background_volume']:.4f}[original];"
        "[2:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[duck_envelope];"
        "[original][duck_envelope]amultiply[original_ducked];"
        f"[1:a]volume={values['voice_volume']:.4f}[voice];"
        "[original_ducked][voice]amix=inputs=2:duration=longest:normalize=0,"
        f"alimiter=limit={values['limiter']:.4f}:level=false:attack=5:release=50[out]"
    )
    wav_temporary = paths.final_wav.with_suffix(".tmp.wav")
    mp3_temporary = paths.final_mp3.with_suffix(".tmp.mp3")
    for temporary in (wav_temporary, mp3_temporary):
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
            "-i",
            str(paths.normalized),
            "-i",
            str(paths.dialogue_normalized if paths.dialogue_normalized.exists() else paths.dialogue_mix),
            "-i",
            str(paths.duck_envelope),
            "-filter_complex",
            filter_value,
            "-map",
            "[out]",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-c:a",
            "pcm_s16le",
            str(wav_temporary),
            ]
        )
        _emit_progress(
            progress_callback,
            "mix",
            2,
            3,
            "原声避让与中文对白已合成为母带 WAV",
        )
        run_command(
            [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(wav_temporary),
            "-codec:a",
            "libmp3lame",
            "-q:a",
            "2",
            "-metadata",
            f"title={episode_title}",
            "-metadata",
            f"album={podcast_title}",
            "-metadata",
            "comment=AI-generated Mandarin voices; original voice identity not cloned",
            str(mp3_temporary),
            ]
        )
        library_mp3 = publish_mp3_to_library(mp3_temporary, paths, manifest)
        os.replace(wav_temporary, paths.final_wav)
        os.replace(mp3_temporary, paths.final_mp3)
    finally:
        for temporary in (wav_temporary, mp3_temporary):
            if temporary.exists():
                temporary.unlink()
    _emit_progress(
        progress_callback,
        "mix",
        3,
        3,
        "最终 MP3 编码完成",
    )
    manifest.setdefault("status", {})["completed_at"] = now_iso()
    manifest["mix"] = values
    manifest["outputs"] = {
        "wav": str(paths.final_wav),
        "mp3": str(paths.final_mp3),
        "library_mp3": str(library_mp3),
        "library_filename": library_mp3.name,
    }
    atomic_write_json(paths.manifest, manifest)
    (paths.output / "DISCLOSURE.txt").write_text(
        manifest["disclosure"] + "\n" + manifest["source"].get("attribution", "") + "\n",
        encoding="utf-8",
    )
    return paths.final_wav, paths.final_mp3


def job_status(paths: JobPaths) -> dict[str, Any]:
    manifest = load_manifest(paths)
    checks = {
        "prepared": paths.normalized.exists(),
        "separated": paths.background.exists(),
        "transcribed": paths.transcript.exists(),
        "translated": paths.translation.exists(),
        "synthesized": paths.tts_dir.exists() and any(paths.tts_dir.glob("*.wav")),
        "aligned": paths.dialogue_mix.exists(),
        "loudness_normalized": paths.dialogue_normalized.exists(),
        "completed": paths.final_mp3.exists(),
    }
    return {"job_id": paths.job_id, "checks": checks, "status": manifest.get("status", {})}
