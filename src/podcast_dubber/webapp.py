from __future__ import annotations

import contextlib
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.error
import urllib.request
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator

from .catalog import FeedStore, mp3_download_name, organize_existing_outputs
from .creator import CreatorRegistry
from .discovery import DiscoveryError, DiscoveryService
from .core import (
    JobPaths,
    WorkflowError,
    atomic_write_json,
    command_exists,
    load_manifest,
    probe_audio,
    read_json,
    validate_job_id,
)
from .pipeline import (
    QWEN_VOICE_CATALOG,
    align,
    analyze_prosody,
    enroll_qwen_voice,
    init_job,
    job_status,
    mix,
    normalize_dialogue,
    prepare,
    recommend_qwen_voices,
    separate,
    synthesize,
    transcribe,
    translate,
)
from .rss import fetch_feed
from .settings import SettingsStore
from .voiceprints import VoiceprintManager
from .voices import (
    SpeakerEmbeddingEngine,
    SpeakerIdentityStore,
    SpeakerVoiceStore,
    build_speaker_reference,
    feed_key_for,
    sanitize_voice_prefix,
)


WEB_ROOT = Path(__file__).with_name("web")
MAX_JSON_BYTES = 16 * 1024 * 1024
STAGE_LABELS = {
    "prepare": "下载与标准化",
    "separate": "分离对白与音效",
    "transcribe": "英文转写",
    "analyze": "表达分析",
    "translate": "中文翻译",
    "synthesize": "中文配音",
    "align": "时间轴对齐",
    "normalize": "人声响度统一",
    "mix": "最终混音",
}
STAGE_RANGES = {
    "prepare": (10, 22),
    "separate": (22, 38),
    "transcribe": (38, 48),
    "analyze": (48, 60),
    "translate": (60, 74),
    "synthesize": (74, 86),
    "align": (86, 93),
    "normalize": (93, 97),
    "mix": (97, 100),
}
STAGE_UNITS = {
    "transcribe": "段",
    "analyze": "段",
    "translate": "段",
    "synthesize": "段",
    "align": "段",
    "normalize": "遍",
    "mix": "步",
}


def _number(value: Any, name: str, low: float, high: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise WorkflowError(f"{name} 必须是数字") from exc
    if not low <= number <= high:
        raise WorkflowError(f"{name} 必须在 {low} 到 {high} 之间")
    return number


def _boolean(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise WorkflowError(f"{name} 必须是布尔值")
    return value


def _speaker_count(value: Any) -> int:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise WorkflowError("预计说话人数必须是整数") from exc
    if not number.is_integer() or int(number) not in {0, *range(2, 101)}:
        raise WorkflowError("预计说话人数必须为自动或 2 到 100")
    return int(number)


def _clone_or_copy(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin":
        result = subprocess.run(
            ["cp", "-c", str(source), str(destination)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if result.returncode == 0:
            return
    shutil.copy2(source, destination)


def _api_base(value: str, *, default: str, suffix: str = "") -> str:
    value = value.strip() or default
    if "://" not in value:
        value = "https://" + value
    parsed = urllib.parse.urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise WorkflowError("API Host 必须是无账号信息的 HTTPS 地址")
    if parsed.query or parsed.fragment:
        raise WorkflowError("API Host 不能包含查询参数或片段")
    path = parsed.path.rstrip("/")
    if suffix and not path:
        path = suffix
    return urllib.parse.urlunsplit(("https", parsed.netloc, path, "", "")).rstrip("/")


def _trusted_qwen_base(value: str) -> str:
    base = _api_base(
        value,
        default="https://dashscope.aliyuncs.com/api/v1",
        suffix="/api/v1",
    )
    parsed = urllib.parse.urlsplit(base)
    if not str(parsed.hostname).endswith(".aliyuncs.com") or not parsed.path.endswith("/api/v1"):
        raise WorkflowError("千问密钥只允许发送到阿里云官方原生 /api/v1 Host")
    return base


def _trusted_deepseek_base(value: str) -> str:
    base = _api_base(value, default="https://api.deepseek.com")
    if urllib.parse.urlsplit(base).hostname != "api.deepseek.com":
        raise WorkflowError("DeepSeek 密钥只允许发送到官方 api.deepseek.com")
    return base


def check_provider_connection(provider: str, key: str, host: str, model: str = "") -> dict[str, Any]:
    if not key:
        raise WorkflowError("还没有设置该供应商的 API Key")
    if provider == "qwen":
        base = _trusted_qwen_base(host)
        url = f"{base}/services/aigc/text-generation/generation"
        payload = {
            "model": "qwen-plus",
            "input": {"messages": [{"role": "user", "content": "只回复 OK"}]},
            "parameters": {"result_format": "message", "max_tokens": 2},
        }
        label = "千问"
    elif provider == "deepseek":
        base = _trusted_deepseek_base(host)
        url = f"{base}/chat/completions"
        payload = {
            "model": model or "deepseek-v4-flash",
            "messages": [{"role": "user", "content": "Reply only OK"}],
            "thinking": {"type": "disabled"},
            "max_tokens": 2,
            "stream": False,
        }
        label = "DeepSeek"
    else:
        raise WorkflowError("未知的模型供应商")
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            body = json.loads(exc.read().decode("utf-8"))
            detail = str(body.get("error", {}).get("message", ""))
        except Exception:
            pass
        raise WorkflowError(f"{label}连接失败（HTTP {exc.code}）{(': ' + detail) if detail else ''}") from exc
    except Exception as exc:
        raise WorkflowError(f"{label}连接失败：{exc}") from exc
    return {"ok": True, "provider": provider, "message": f"{label}连接成功"}


def _slug(value: str) -> str:
    value = value.lower()
    value = re.sub(r"[^a-z0-9]+", "-", value).strip("-")
    return (value[:32] or "podcast")


def _media_payload(paths: JobPaths) -> dict[str, str]:
    manifest = load_manifest(paths)
    outputs = manifest.get("outputs") if isinstance(manifest.get("outputs"), dict) else {}
    filename = str(outputs.get("library_filename") or mp3_download_name(paths, manifest))
    return {
        "mp3": f"/media/{paths.job_id}/dub.zh-CN.mp3",
        "mp3_filename": filename,
        "wav": f"/media/{paths.job_id}/dub.zh-CN.wav",
        "disclosure": f"/media/{paths.job_id}/DISCLOSURE.txt",
    }


@contextlib.contextmanager
def _temporary_environment(values: dict[str, str]) -> Iterator[None]:
    previous = {key: os.environ.get(key) for key in values}
    try:
        for key, value in values.items():
            if value:
                os.environ[key] = value
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


class JobRegistry:
    def __init__(self, root: Path, settings: SettingsStore | None = None):
        self.root = root.resolve()
        self.settings = settings or SettingsStore(self.root)
        self.server_voices = SpeakerVoiceStore(self.root)
        self.server_identities = SpeakerIdentityStore(self.root)
        self.speaker_embedder = SpeakerEmbeddingEngine(self.root)
        self._jobs: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()
        self._pipeline_lock = threading.Lock()

    def _update(self, job_id: str, **changes: Any) -> None:
        with self._lock:
            self._jobs[job_id].update(changes)
            self._jobs[job_id]["updated_at"] = time.time()

    def _log(self, job_id: str, message: str, progress: int) -> None:
        with self._lock:
            state = self._jobs[job_id]
            state["message"] = message
            state["progress"] = progress
            state["events"].append({"time": time.time(), "message": message, "progress": progress})
            state["events"] = state["events"][-80:]
            state["updated_at"] = time.time()

    def _stage_update(self, job_id: str, update: dict[str, Any]) -> None:
        stage = str(update.get("stage", ""))
        if stage not in STAGE_LABELS:
            return
        now = time.time()
        current = max(0, int(update.get("current") or 0))
        raw_total = update.get("total")
        total = max(0, int(raw_total)) if raw_total is not None else None
        if total is not None:
            current = min(current, total)
        with self._lock:
            state = self._jobs[job_id]
            previous = state.get("stage_progress")
            same_stage = isinstance(previous, dict) and previous.get("stage") == stage
            started_at = float(previous.get("started_at", now)) if same_stage else now
            rate_per_second: float | None = None
            previous_rate = previous.get("rate_per_second") if same_stage else None
            current_basis = int(update.get("generated", current)) if stage == "synthesize" else current
            if same_stage:
                previous_basis = int(
                    previous.get("generated", previous.get("current", 0))
                    if stage == "synthesize"
                    else previous.get("current", 0)
                )
                elapsed = now - float(previous.get("last_activity_at", now))
                delta = current_basis - previous_basis
                if elapsed > 0.05 and delta > 0:
                    instant = delta / elapsed
                    rate_per_second = (
                        instant if not previous_rate else float(previous_rate) * 0.72 + instant * 0.28
                    )
                elif previous_rate:
                    rate_per_second = float(previous_rate)
            eta_seconds = None
            if total is not None and rate_per_second and rate_per_second > 0 and current < total:
                eta_seconds = round((total - current) / rate_per_second)
            detail = {
                "stage": stage,
                "label": STAGE_LABELS[stage],
                "current": current,
                "total": total,
                "unit": str(update.get("unit") or STAGE_UNITS.get(stage, "项")),
                "detail": str(update.get("detail") or STAGE_LABELS[stage]),
                "started_at": started_at,
                "last_activity_at": now,
                "rate_per_second": rate_per_second,
                "rate_per_minute": round(rate_per_second * 60, 1) if rate_per_second else None,
                "eta_seconds": eta_seconds,
                "heartbeat": bool(update.get("heartbeat")),
                "source": str(update.get("source") or "pipeline"),
            }
            for key in (
                "reused",
                "generated",
                "dropped",
                "batch_current",
                "batch_total",
                "attempt",
                "max_attempts",
                "speaker_count",
            ):
                if key in update:
                    detail[key] = int(update[key])
            state["stage_progress"] = detail
            if total:
                start, end = STAGE_RANGES[stage]
                stage_fraction = current / total
                computed = min(end - 1, int(start + stage_fraction * max(1, end - start - 1)))
                state["progress"] = max(int(state.get("progress", 0)), computed)
            state["message"] = detail["detail"]
            if bool(update.get("event")):
                state["events"].append(
                    {"time": now, "message": detail["detail"], "progress": state.get("progress", 0)}
                )
                state["events"] = state["events"][-80:]
            state["updated_at"] = now

    def _artifact_progress(self, paths: JobPaths) -> dict[str, Any] | None:
        try:
            manifest = load_manifest(paths)
            status = manifest.get("status", {}) if isinstance(manifest.get("status"), dict) else {}
            if paths.final_mp3.is_file():
                return {"stage": "mix", "current": 3, "total": 3, "detail": "最终 MP3 已完成"}
            if paths.dialogue_mix.is_file() and not status.get("aligned_at"):
                expected_bytes = paths.normalized.stat().st_size if paths.normalized.is_file() else 0
                current_bytes = paths.dialogue_mix.stat().st_size
                current_mb = max(0, round(current_bytes / 1024 / 1024))
                total_mb = max(1, round(expected_bytes / 1024 / 1024)) if expected_bytes else None
                aligned_count = len(list(paths.aligned_dir.glob("*.wav"))) if paths.aligned_dir.exists() else 0
                return {
                    "stage": "align",
                    "current": min(current_mb, total_mb) if total_mb else current_mb,
                    "total": total_mb,
                    "unit": "MB",
                    "detail": f"正在汇总 {aligned_count} 条对齐音轨 · 已写入 {current_mb} MB",
                }
            if paths.dialogue_normalized.is_file() and not status.get("loudness_normalized_at"):
                return {
                    "stage": "normalize",
                    "current": 1,
                    "total": 2,
                    "detail": "响度分析完成，正在写入标准化人声音轨",
                }
            if paths.dialogue_normalized.is_file():
                return {
                    "stage": "mix",
                    "current": 2 if paths.final_wav.is_file() else 1 if paths.duck_envelope.is_file() else 0,
                    "total": 3,
                    "detail": "正在完成最终混音与编码",
                }
            if paths.dialogue_mix.is_file():
                return {
                    "stage": "normalize",
                    "current": 0,
                    "total": 2,
                    "detail": "等待分析中文人声响度",
                }
            translation = read_json(paths.translation) if paths.translation.is_file() else None
            transcript = read_json(paths.transcript) if paths.transcript.is_file() else None
            translated_segments = translation.get("segments") if isinstance(translation, dict) else None
            transcript_segments = transcript.get("segments") if isinstance(transcript, dict) else None
            if isinstance(translated_segments, list) and translated_segments:
                ids = {str(item.get("id")) for item in translated_segments if isinstance(item, dict)}
                tts_count = sum(1 for item in paths.tts_dir.glob("*.wav") if item.stem in ids)
                aligned_count = sum(1 for item in paths.aligned_dir.glob("*.wav") if item.stem in ids)
                total = len(ids)
                if status.get("synthesized_at") or tts_count >= total:
                    return {
                        "stage": "align",
                        "current": aligned_count,
                        "total": total,
                        "detail": f"时间轴对齐 {aligned_count}/{total} 段",
                    }
                return {
                    "stage": "synthesize",
                    "current": tts_count,
                    "total": total,
                    "detail": f"中文配音已生成 {tts_count}/{total} 段",
                }
            if isinstance(transcript_segments, list) and transcript_segments:
                total = len(transcript_segments)
                if isinstance(transcript, dict) and "prosody_analysis" in transcript:
                    return {
                        "stage": "translate",
                        "current": 0,
                        "total": total,
                        "detail": f"正在翻译 {total} 段英文内容",
                    }
                return {
                    "stage": "analyze",
                    "current": 0,
                    "total": total,
                    "detail": f"正在分析 {total} 段表达特征",
                }
            if paths.asr_audit.is_file():
                audit = read_json(paths.asr_audit)
                accepted = int(audit.get("accepted_count", 0)) if isinstance(audit, dict) else 0
                if accepted:
                    return {
                        "stage": "transcribe",
                        "current": accepted,
                        "total": accepted,
                        "detail": f"千问已返回 {accepted} 段有效转写",
                    }
        except (OSError, TypeError, ValueError, WorkflowError):
            return None
        return None

    def _runtime(
        self,
        payload: dict[str, Any],
        base_config: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], dict[str, str], dict[str, str]]:
        config = dict(base_config or self.settings.preferences())
        if isinstance(payload.get("config"), dict):
            config.update(payload["config"])
        separation = str(config.get("separation", "auto"))
        if separation not in {"auto", "demucs", "center-cancel", "frequency-gate", "silence"}:
            raise WorkflowError("无效的人声分离模式")
        translation_provider = str(config.get("translation_provider", "deepseek"))
        if translation_provider not in {"deepseek", "qwen"}:
            raise WorkflowError("无效的翻译模型供应商")
        translation_model = str(
            config.get("translation_model")
            or ("deepseek-v4-flash" if translation_provider == "deepseek" else "qwen-plus")
        ).strip()
        configured_voices = config.get("voice_ids")
        if isinstance(configured_voices, list):
            voice_ids = [str(value).strip() for value in configured_voices if str(value).strip()]
        else:
            voice_ids = [
                str(value).strip()
                for value in (config.get("voice_primary"), config.get("voice_secondary"))
                if str(value or "").strip()
            ]
        if not voice_ids:
            voice_ids = ["auto"]
        public_config = {
            "separation": separation,
            "translation_provider": translation_provider,
            "translation_model": translation_model,
            "speaker_diarization_enabled": _boolean(
                config.get("speaker_diarization_enabled", True), "说话人分离开关"
            ),
            "speaker_identity_enabled": _boolean(
                config.get("speaker_identity_enabled", True), "跨期声纹匹配开关"
            ),
            "expected_speakers": _speaker_count(config.get("expected_speakers", 0)),
            "voice_ids": voice_ids,
            "background_volume": _number(config.get("background_volume", 1.0), "原播客音量", 0, 4),
            "voice_volume": _number(config.get("voice_volume", 1.10), "中文人声音量", 0, 4),
            "limiter": _number(config.get("limiter", 0.85), "峰值限制", 0.1, 1),
            "voice_loudness_enabled": _boolean(
                config.get("voice_loudness_enabled", True), "人声响度统一开关"
            ),
            "voice_target_lufs": _number(
                config.get("voice_target_lufs", -18.0), "目标人声响度", -30, -12
            ),
            "voice_true_peak_db": _number(
                config.get("voice_true_peak_db", -1.5), "人声真峰值", -9, 0
            ),
            "preserve_tts_speed": _boolean(
                config.get("preserve_tts_speed", True), "保持中文原速开关"
            ),
            "tts_speech_rate": _number(
                config.get("tts_speech_rate", 1.0), "全片中文语速", 0.5, 2
            ),
            "original_ducking_level": _number(
                config.get("original_ducking_level", 0.10), "中文出现时原声比例", 0, 1
            ),
            "duck_fade_seconds": _number(
                config.get("duck_fade_seconds", 0.35), "原声淡变时间", 0.05, 2
            ),
        }
        voice_clone_mode = str(config.get("voice_clone_mode", "off"))
        if voice_clone_mode not in {"off", "qwen", "local"}:
            raise WorkflowError("无效的声音克隆模式")
        voice_clone_authorized = _boolean(
            config.get("voice_clone_authorized", False), "声音克隆授权开关"
        )
        if voice_clone_mode != "off" and not voice_clone_authorized:
            raise WorkflowError("声音克隆需要你确认拥有每位说话人的明确授权")
        public_config["voice_clone_mode"] = voice_clone_mode
        public_config["voice_clone_authorized"] = voice_clone_authorized
        public_config["asr_model"] = (
            "fun-asr"
            if public_config["speaker_diarization_enabled"]
            else "qwen3-asr-flash-filetrans"
        )
        secrets = {
            "DASHSCOPE_API_KEY": str(payload.get("qwen_api_key", "")).strip()
            or self.settings.get_key("qwen")
            or "",
            "DEEPSEEK_API_KEY": str(payload.get("deepseek_api_key", "")).strip()
            or self.settings.get_key("deepseek")
            or "",
        }
        if not secrets["DASHSCOPE_API_KEY"] and not os.environ.get("DASHSCOPE_API_KEY"):
            raise WorkflowError("请输入千问 API Key；转写和配音必须使用")
        if (
            translation_provider == "deepseek"
            and not secrets["DEEPSEEK_API_KEY"]
            and not os.environ.get("DEEPSEEK_API_KEY")
        ):
            raise WorkflowError("选择 DeepSeek 翻译时请输入 DeepSeek API Key")
        preferences = self.settings.preferences()
        qwen_base = _trusted_qwen_base(
            str(payload.get("qwen_host", preferences.get("qwen_host", "")))
        )
        deepseek_base = _trusted_deepseek_base(
            str(payload.get("deepseek_host", preferences.get("deepseek_host", "")))
        )
        env = {
            **secrets,
            "DASHSCOPE_BASE_URL": qwen_base,
            "DEEPSEEK_BASE_URL": deepseek_base,
        }
        return public_config, env, secrets

    def start(self, payload: dict[str, Any]) -> dict[str, Any]:
        episode = payload.get("episode")
        if not isinstance(episode, dict):
            raise WorkflowError("请选择一个播客单集")
        title = str(episode.get("title", "")).strip()
        audio_url = str(episode.get("audio_url", "")).strip()
        if not title or urllib.parse.urlparse(audio_url).scheme not in {"http", "https"}:
            raise WorkflowError("单集标题或音频地址无效")
        if payload.get("rights_confirmed") is not True:
            raise WorkflowError("开始前必须确认你有权为该音频制作个人译配版本")

        public_config, env, secrets = self._runtime(payload)
        job_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{_slug(title)}-{uuid.uuid4().hex[:5]}"[:64]
        state = {
            "job_id": job_id,
            "title": title,
            "feed_title": str(payload.get("feed_title", "")),
            "status": "queued",
            "progress": 0,
            "message": "已加入本机任务队列",
            "events": [{"time": time.time(), "message": "已加入本机任务队列", "progress": 0}],
            "config": public_config,
            "created_at": time.time(),
            "updated_at": time.time(),
            "media": {},
        }
        with self._lock:
            self._jobs[job_id] = state
        thread = threading.Thread(
            target=self._run,
            args=(job_id, episode, payload, public_config, env, secrets),
            daemon=True,
            name=f"podcast-dubber-{job_id}",
        )
        thread.start()
        return self.get(job_id)

    def _validate_resume_audio(self, paths: JobPaths) -> None:
        manifest = load_manifest(paths)
        expected_duration = float(manifest.get("media", {}).get("duration") or 0)
        for path in (paths.normalized, paths.background, paths.dialogue_reference):
            if not path.is_file():
                raise WorkflowError(f"无法续跑：缺少中间音频 {path.name}")
            duration = probe_audio(path)["duration"]
            if expected_duration and abs(duration - expected_duration) > 0.25:
                raise WorkflowError(f"无法续跑：中间音频时长不一致 {path.name}")

    def resume(self, job_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        validate_job_id(job_id)
        paths = JobPaths(self.root, job_id)
        manifest = load_manifest(paths)
        if paths.final_mp3.is_file():
            raise WorkflowError("该任务已经完成，无需继续")
        with self._lock:
            existing = self._jobs.get(job_id)
            if existing and existing.get("status") in {"queued", "running"}:
                raise WorkflowError("该任务已经在处理中")
        self._validate_resume_audio(paths)
        base_config = manifest.get("requested_config", {})
        if not isinstance(base_config, dict):
            base_config = {}
        public_config, env, secrets = self._runtime(payload, base_config)
        state = {
            "job_id": job_id,
            "title": str(manifest.get("source", {}).get("title", job_id)),
            "feed_title": str(manifest.get("podcast", {}).get("title", "")),
            "status": "queued",
            "progress": 22,
            "message": "已加入断点续跑队列",
            "events": [
                {"time": time.time(), "message": "已复用下载与分离结果，从断点继续", "progress": 22}
            ],
            "config": public_config,
            "created_at": time.time(),
            "updated_at": time.time(),
            "media": {},
        }
        with self._lock:
            self._jobs[job_id] = state
        thread = threading.Thread(
            target=self._run_resume,
            args=(job_id, public_config, env, secrets),
            daemon=True,
            name=f"podcast-dubber-resume-{job_id}",
        )
        thread.start()
        return self.get(job_id)

    def redo_asr(self, parent_job_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        validate_job_id(parent_job_id)
        parent_paths = JobPaths(self.root, parent_job_id)
        parent_manifest = load_manifest(parent_paths)
        with self._lock:
            existing = self._jobs.get(parent_job_id)
            if existing and existing.get("status") in {"queued", "running"}:
                raise WorkflowError("原任务仍在处理中，不能创建按角色重制")
        self._validate_resume_audio(parent_paths)
        base_config = parent_manifest.get("requested_config", {})
        if not isinstance(base_config, dict):
            base_config = {}
        public_config, env, secrets = self._runtime(payload, base_config)
        public_config["speaker_diarization_enabled"] = True
        public_config["asr_model"] = "fun-asr"
        suffix = uuid.uuid4().hex[:5]
        revision_id = f"{parent_job_id[:48]}-roles-{suffix}"[:64]
        revision_paths = JobPaths(self.root, revision_id)
        source = parent_manifest.get("source", {})
        try:
            init_job(
                self.root,
                revision_id,
                str(source.get("uri", "")),
                title=str(source.get("title", parent_job_id)),
                license_name=str(source.get("license_name", "用户确认的个人译配权限")),
                license_url=str(source.get("license_url", "")),
                attribution=str(source.get("attribution", "")),
                allow_derivatives=bool(source.get("derivative_rights_confirmed", True)),
            )
            for source_path, destination in (
                (parent_paths.normalized, revision_paths.normalized),
                (parent_paths.background, revision_paths.background),
                (parent_paths.dialogue_reference, revision_paths.dialogue_reference),
            ):
                _clone_or_copy(source_path, destination)
            manifest = load_manifest(revision_paths)
            for key in ("rss", "podcast", "episode", "media", "separation"):
                if key in parent_manifest:
                    manifest[key] = parent_manifest[key]
            if isinstance(manifest.get("media"), dict):
                manifest["media"]["normalized_path"] = str(revision_paths.normalized)
            if isinstance(manifest.get("separation"), dict):
                manifest["separation"]["background_path"] = str(revision_paths.background)
                manifest["separation"]["dialogue_reference_path"] = str(
                    revision_paths.dialogue_reference
                )
            manifest["requested_config"] = public_config
            manifest["revision"] = {
                "parent_job_id": parent_job_id,
                "kind": "speaker-diarization-redo",
                "preserved_parent_output": True,
            }
            parent_status = parent_manifest.get("status", {})
            manifest["status"] = {
                "initialized_at": manifest.get("status", {}).get("initialized_at"),
                "prepared_at": parent_status.get("prepared_at"),
                "separated_at": parent_status.get("separated_at"),
            }
            atomic_write_json(revision_paths.manifest, manifest)
            self._validate_resume_audio(revision_paths)
        except Exception:
            secrets.clear()
            for key in ("DASHSCOPE_API_KEY", "DEEPSEEK_API_KEY"):
                env.pop(key, None)
            if revision_paths.work.exists():
                shutil.rmtree(revision_paths.work)
            if revision_paths.output.exists():
                shutil.rmtree(revision_paths.output)
            raise
        state = {
            "job_id": revision_id,
            "title": str(source.get("title", parent_job_id)),
            "feed_title": str(parent_manifest.get("podcast", {}).get("title", "")),
            "status": "queued",
            "progress": 38,
            "message": "已创建按角色重制，原成品保持不变",
            "events": [
                {
                    "time": time.time(),
                    "message": "已复用基础音频，从说话人识别重新制作；原成品保持不变",
                    "progress": 38,
                }
            ],
            "config": public_config,
            "created_at": time.time(),
            "updated_at": time.time(),
            "media": {},
            "parent_job_id": parent_job_id,
        }
        with self._lock:
            self._jobs[revision_id] = state
        thread = threading.Thread(
            target=self._run_resume,
            args=(revision_id, public_config, env, secrets),
            daemon=True,
            name=f"podcast-dubber-redo-{revision_id}",
        )
        thread.start()
        return self.get(revision_id)

    def _assign_speaker_voices(
        self,
        job_id: str,
        paths: JobPaths,
        config: dict[str, Any],
        fallback_voices: list[str],
    ) -> tuple[dict[str, str] | None, dict[str, dict[str, Any]]]:
        """Resolve temporary ASR labels to stable people, then assign voices."""
        manifest = load_manifest(paths)
        recommendation = manifest.get("voice_recommendation", {})
        if not isinstance(recommendation, dict):
            recommendation = {}
        speaker_order = [str(speaker) for speaker in recommendation.get("speaker_order", [])]
        if not speaker_order:
            return None, {}
        podcast = manifest.get("podcast", {})
        if not isinstance(podcast, dict):
            podcast = {}
        feed_url = str(podcast.get("feed_url", ""))
        feed_title = str(podcast.get("title", ""))
        feed_key = feed_key_for(feed_url, feed_title)
        clone_mode = str(config.get("voice_clone_mode", "off"))
        configured_voices = list(config.get("voice_ids") or [])
        store = self.server_voices
        try:
            if bool(config.get("speaker_identity_enabled", True)):
                model_path = getattr(self.speaker_embedder, "model_path", None)
                if isinstance(model_path, Path) and not model_path.is_file():
                    self._log(job_id, "首次准备本机声纹模型（约 27 MB，仅下载一次）", 74)
                embeddings: dict[str, list[float]] = {}
                for speaker in speaker_order:
                    self._log(job_id, f"正在提取 {speaker} 的本机声纹", 74)
                    embeddings[speaker] = self.speaker_embedder.embed(
                        build_speaker_reference(paths, speaker)
                    )
                identities = self.server_identities.resolve_episode(
                    feed_key,
                    feed_title,
                    paths.job_id,
                    embeddings,
                )
            else:
                identities = self.server_identities.create_unmatched_episode(
                    feed_key,
                    feed_title,
                    paths.job_id,
                    speaker_order,
                    reason="disabled",
                )
        except WorkflowError as exc:
            self._log(job_id, f"跨期声纹不可用，本期使用新人物：{exc}", 74)
            identities = self.server_identities.create_unmatched_episode(
                feed_key,
                feed_title,
                paths.job_id,
                speaker_order,
                reason=str(exc),
            )
        speaker_voices: dict[str, str] = {}
        clone_voices: dict[str, dict[str, Any]] = {}
        existing_entries: dict[str, dict[str, Any] | None] = {}
        reserved_system_voices: set[str] = set()
        for speaker in speaker_order:
            identity_id = str(identities[speaker]["identity_id"])
            existing = store.speaker_entry(feed_key, identity_id)
            existing_entries[speaker] = existing
            if existing and existing.get("kind") == "system" and existing.get("voice"):
                reserved_system_voices.add(str(existing["voice"]))
        for index, speaker in enumerate(speaker_order):
            identity_match = identities[speaker]
            identity_id = str(identity_match["identity_id"])
            identity_label = str(identity_match["label"])
            match_status = str(identity_match["status"])
            match_score = identity_match.get("score")
            if match_status == "matched":
                self._log(
                    job_id,
                    f"{speaker} 已识别为 {identity_label} · 相似度 {float(match_score):.2f}",
                    74,
                )
            elif match_status == "new":
                self._log(job_id, f"{speaker} 建立为新身份 {identity_label}", 74)
            entry = existing_entries[speaker]
            if entry is None:
                configured = (
                    str(configured_voices[index]) if index < len(configured_voices) else "auto"
                )
                if clone_mode != "off" and configured == "auto":
                    self._log(job_id, f"为 {identity_label} 构建克隆参考音频", 74)
                    ref = build_speaker_reference(paths, speaker)
                    central_ref = self.root / "work" / "voice-ref" / feed_key / f"{identity_id}.wav"
                    central_ref.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(ref, central_ref)
                    if clone_mode == "qwen":
                        self._log(job_id, f"为 {identity_label} 创建千问克隆音色（约 0.01 元，90 天免费额度内不计费）", 74)
                        identity_number = int(identity_id.rsplit("-", 1)[-1]) - 1
                        voice_id = enroll_qwen_voice(
                            central_ref, sanitize_voice_prefix(feed_title, identity_number)
                        )
                        entry = {
                            "kind": "qwen-clone",
                            "voice": voice_id,
                            "ref_audio": str(central_ref),
                            "label": f"千问克隆音色（{identity_label}）",
                        }
                    else:
                        entry = {
                            "kind": "local-clone",
                            "voice": "",
                            "ref_audio": str(central_ref),
                            "label": f"本机克隆音色（{identity_label}）",
                        }
                else:
                    if configured != "auto":
                        chosen = configured
                    else:
                        ordered = fallback_voices[index:] + fallback_voices[:index]
                        chosen = next(
                            (voice for voice in ordered if voice not in reserved_system_voices),
                            fallback_voices[min(index, len(fallback_voices) - 1)],
                        )
                    reserved_system_voices.add(chosen)
                    entry = {"kind": "system", "voice": chosen, "label": "系统声线"}
                entry["identity_label"] = identity_label
                entry["match_status"] = match_status
                entry["match_score"] = match_score
                store.set_speaker_entry(feed_key, feed_title, identity_id, entry)
                self._log(
                    job_id,
                    f"{identity_label} 声线已固定并保存：{entry.get('label') or entry['kind']}",
                    74,
                )
            if entry["kind"] == "system":
                speaker_voices[speaker] = str(entry["voice"])
            else:
                clone_voices[speaker] = entry
        return speaker_voices or None, clone_voices

    def voice_overview(self) -> dict[str, Any]:
        """Merge public identity metadata into voice assignments without embeddings."""
        voice_feeds = self.server_voices.feeds()
        identity_feeds = self.server_identities.public_feeds()
        result: dict[str, Any] = {}
        for feed_key, raw_feed in voice_feeds.items():
            if not isinstance(raw_feed, dict):
                continue
            feed = {
                "feed_title": str(raw_feed.get("feed_title", "")),
                "speakers": {},
            }
            identities = identity_feeds.get(feed_key, {}).get("identities", {})
            for identity_id, raw_entry in raw_feed.get("speakers", {}).items():
                if not isinstance(raw_entry, dict):
                    continue
                entry = dict(raw_entry)
                entry.pop("ref_audio", None)
                identity = identities.get(identity_id, {})
                entry["identity_label"] = str(
                    identity.get("label") or entry.get("identity_label") or identity_id
                )
                entry["sample_count"] = int(identity.get("sample_count", 0) or 0)
                entry["match_score"] = identity.get("last_score", entry.get("match_score"))
                feed["speakers"][identity_id] = entry
            result[feed_key] = feed
        return result

    def _continue_pipeline(
        self,
        job_id: str,
        paths: JobPaths,
        config: dict[str, Any],
    ) -> None:
        progress_callback = lambda update: self._stage_update(job_id, update)
        if not paths.transcript.is_file():
            diarization_enabled = bool(config.get("speaker_diarization_enabled", True))
            expected_speakers = int(config.get("expected_speakers", 0) or 0)
            speaker_hint = f"预计 {expected_speakers} 人" if expected_speakers else "自动估计人数"
            self._log(
                job_id,
                f"阿里正在转写英文并识别说话人 · {speaker_hint}"
                if diarization_enabled
                else "千问正在转写英文时间线",
                38,
            )
            self._stage_update(
                job_id,
                {
                    "stage": "transcribe",
                    "current": 0,
                    "total": None,
                    "detail": (
                        f"正在识别说话人 · {speaker_hint}"
                        if diarization_enabled
                        else "正在等待千问云端转写"
                    ),
                },
            )
            transcribe(
                paths,
                model=str(config.get("asr_model") or "fun-asr"),
                diarization_enabled=diarization_enabled,
                speaker_count=expected_speakers or None,
                progress_callback=progress_callback,
            )
        transcript = read_json(paths.transcript)
        if not isinstance(transcript, dict) or "prosody_analysis" not in transcript:
            self._log(job_id, "分析语速、能量和停顿", 48)
            segment_count = len(transcript.get("segments", [])) if isinstance(transcript, dict) else 0
            self._stage_update(
                job_id,
                {"stage": "analyze", "current": 0, "total": segment_count, "detail": "准备分析语速、能量和音高"},
            )
            analyze_prosody(paths, progress_callback=progress_callback)
        if not paths.translation.is_file():
            provider_name = "DeepSeek" if config["translation_provider"] == "deepseek" else "千问"
            self._log(job_id, f"{provider_name} 正在生成中文译配", 60)
            transcript = read_json(paths.transcript)
            segment_count = len(transcript.get("segments", [])) if isinstance(transcript, dict) else 0
            self._stage_update(
                job_id,
                {
                    "stage": "translate",
                    "current": 0,
                    "total": segment_count,
                    "detail": f"{provider_name} 正在生成中文译配",
                },
            )
            translate(
                paths,
                provider=config["translation_provider"],
                model=config["translation_model"],
                progress_callback=progress_callback,
            )
        manifest = load_manifest(paths)
        if not manifest.get("status", {}).get("synthesized_at"):
            self._log(job_id, "千问正在按声线与情绪逐段配音", 74)
            translation = read_json(paths.translation)
            segment_count = len(translation.get("segments", [])) if isinstance(translation, dict) else 0
            existing_count = len(list(paths.tts_dir.glob("*.wav"))) if paths.tts_dir.exists() else 0
            self._stage_update(
                job_id,
                {
                    "stage": "synthesize",
                    "current": min(existing_count, segment_count),
                    "total": segment_count,
                    "detail": f"中文配音已生成 {min(existing_count, segment_count)}/{segment_count} 段",
                    "reused": 0,
                    "generated": 0,
                },
            )
            recommended_voices = recommend_qwen_voices(paths)
            configured_voices = list(config["voice_ids"])
            fallback_voices = [
                (
                    recommended
                    if index >= len(configured_voices) or configured_voices[index] == "auto"
                    else configured_voices[index]
                )
                for index, recommended in enumerate(recommended_voices)
            ]
            speaker_voices, clone_voices = self._assign_speaker_voices(
                job_id, paths, config, fallback_voices
            )
            synthesize(
                paths,
                "qwen",
                fallback_voices,
                speech_rate=config.get("tts_speech_rate", 1.0),
                speaker_voices=speaker_voices,
                clone_voices=clone_voices,
                progress_callback=progress_callback,
            )
        alignment = load_manifest(paths).get("alignment", {})
        alignment_matches = (
            paths.dialogue_mix.is_file()
            and isinstance(alignment, dict)
            and alignment.get("preserve_tts_speed") is config.get("preserve_tts_speed", True)
        )
        if not alignment_matches:
            self._log(job_id, "将中文对白对齐原时间线", 86)
            translation = read_json(paths.translation)
            segment_count = len(translation.get("segments", [])) if isinstance(translation, dict) else 0
            self._stage_update(
                job_id,
                {"stage": "align", "current": 0, "total": segment_count, "detail": "开始逐段对齐中文对白"},
            )
            align(
                paths,
                preserve_speed=config.get("preserve_tts_speed", True),
                progress_callback=progress_callback,
            )
        if not paths.dialogue_normalized.is_file():
            self._log(job_id, "两遍扫描并统一中文人声响度", 93)
            self._stage_update(
                job_id,
                {
                    "stage": "normalize",
                    "current": 0,
                    "total": 2,
                    "detail": "第一遍正在测量中文人声综合响度",
                },
            )
            normalize_dialogue(
                paths,
                enabled=config.get("voice_loudness_enabled", True),
                target_lufs=config.get("voice_target_lufs", -18.0),
                true_peak_db=config.get("voice_true_peak_db", -1.5),
                progress_callback=progress_callback,
            )
        if not paths.final_mp3.is_file():
            self._log(job_id, "平滑避让原声并完成最终混音", 97)
            self._stage_update(
                job_id,
                {"stage": "mix", "current": 0, "total": 3, "detail": "正在生成整句原声避让包络"},
            )
            mix(
                paths,
                background_volume=config["background_volume"],
                voice_volume=config["voice_volume"],
                limiter=config["limiter"],
                original_ducking_level=config.get("original_ducking_level", 0.10),
                duck_fade_seconds=config.get("duck_fade_seconds", 0.35),
                progress_callback=progress_callback,
            )

    def _run_resume(
        self,
        job_id: str,
        config: dict[str, Any],
        env: dict[str, str],
        secrets: dict[str, str],
    ) -> None:
        try:
            with self._pipeline_lock:
                self._update(job_id, status="running")
                paths = JobPaths(self.root, job_id)
                with _temporary_environment(env):
                    self._continue_pipeline(job_id, paths, config)
                self._complete(job_id)
        except Exception as exc:
            self._update(job_id, status="failed", message=str(exc))
            self._log(job_id, f"任务停止：{exc}", self.get(job_id).get("progress", 0))
        finally:
            secrets.clear()
            for key in ("DASHSCOPE_API_KEY", "DEEPSEEK_API_KEY"):
                env.pop(key, None)

    def _complete(self, job_id: str) -> None:
        paths = JobPaths(self.root, job_id)
        self._update(
            job_id,
            status="completed",
            progress=100,
            message="中文译配已完成",
            media=_media_payload(paths),
        )
        self._log(job_id, "中文译配已完成，可以试听和下载", 100)

    def _run(
        self,
        job_id: str,
        episode: dict[str, Any],
        request_payload: dict[str, Any],
        config: dict[str, Any],
        env: dict[str, str],
        secrets: dict[str, str],
    ) -> None:
        try:
            with self._pipeline_lock:
                self._update(job_id, status="running")
                self._log(job_id, "创建任务并记录来源", 3)
                paths = init_job(
                    self.root,
                    job_id,
                    str(episode["audio_url"]),
                    title=str(episode["title"]),
                    license_name="用户确认的个人译配权限",
                    license_url=str(request_payload.get("rss_url", "")) or str(episode["audio_url"]),
                    attribution=f"来源：{request_payload.get('feed_title', '')} — {episode['title']}",
                    allow_derivatives=True,
                )
                manifest = load_manifest(paths)
                manifest["rss"] = {
                    "feed_url": str(request_payload.get("rss_url", "")),
                    "episode_id": str(episode.get("id", "")),
                    "published": str(episode.get("published", "")),
                }
                manifest["podcast"] = {
                    "title": str(request_payload.get("feed_title", "")) or "未命名播客",
                    "feed_url": str(request_payload.get("rss_url", "")),
                    "description": str(request_payload.get("feed_description", "")),
                    "image": str(request_payload.get("feed_image", "")),
                }
                manifest["episode"] = {
                    "id": str(episode.get("id", "")),
                    "title": str(episode.get("title", "")),
                    "published": str(episode.get("published", "")),
                    "description": str(episode.get("description", "")),
                    "image": str(episode.get("image", "")),
                    "audio_url": str(episode.get("audio_url", "")),
                    "duration_seconds": episode.get("duration_seconds"),
                }
                manifest["requested_config"] = config
                atomic_write_json(paths.manifest, manifest)
                with _temporary_environment(env):
                    self._log(job_id, "下载并标准化英文音频", 10)
                    prepare(paths)
                    self._log(job_id, "分离原对白与背景音效", 22)
                    separate(paths, config["separation"])
                    self._continue_pipeline(job_id, paths, config)
                self._complete(job_id)
        except Exception as exc:
            self._update(job_id, status="failed", message=str(exc))
            self._log(job_id, f"任务停止：{exc}", self.get(job_id).get("progress", 0))
        finally:
            secrets.clear()
            for key in ("DASHSCOPE_API_KEY", "DEEPSEEK_API_KEY"):
                env.pop(key, None)

    def get(self, job_id: str) -> dict[str, Any]:
        validated_id = validate_job_id(job_id)
        paths = JobPaths(self.root, validated_id)
        with self._lock:
            state = self._jobs.get(job_id)
            if state is not None:
                live = True
            else:
                live = False
        if live:
            snapshot = self._artifact_progress(paths)
            if snapshot:
                with self._lock:
                    previous = self._jobs[job_id].get("stage_progress", {})
                if (
                    previous.get("stage") != snapshot.get("stage")
                    or int(snapshot.get("current") or 0) > int(previous.get("current") or 0)
                ):
                    self._stage_update(job_id, {**snapshot, "source": "artifacts"})
            with self._lock:
                return json.loads(json.dumps(self._jobs[job_id], ensure_ascii=False))
        if not paths.manifest.is_file():
            raise WorkflowError("找不到该任务")
        return self._historical_state(paths)

    def _historical_state(self, paths: JobPaths) -> dict[str, Any]:
        manifest = load_manifest(paths)
        status = job_status(paths)
        completed = bool(status["checks"]["completed"])
        state = {
            "job_id": paths.job_id,
            "title": str(manifest.get("source", {}).get("title", paths.job_id)),
            "feed_title": str(manifest.get("podcast", {}).get("title", "")),
            "status": "completed" if completed else "paused",
            "progress": 100 if completed else 0,
            "message": "中文译配已完成" if completed else "任务已暂停，可以继续制作",
            "events": [],
            "config": manifest.get("requested_config", {}),
            "created_at": 0,
            "updated_at": paths.manifest.stat().st_mtime,
            "media": _media_payload(paths) if completed else {},
            "parent_job_id": str(manifest.get("revision", {}).get("parent_job_id", ""))
            if isinstance(manifest.get("revision"), dict)
            else "",
        }
        if completed:
            state["stage_progress"] = {
                "stage": "mix",
                "label": STAGE_LABELS["mix"],
                "current": 3,
                "total": 3,
                "unit": STAGE_UNITS["mix"],
                "detail": "全部制作步骤已完成",
                "started_at": 0,
                "last_activity_at": paths.manifest.stat().st_mtime,
                "rate_per_second": None,
                "rate_per_minute": None,
                "eta_seconds": 0,
                "source": "artifacts",
            }
        snapshot = self._artifact_progress(paths)
        if not snapshot and not completed:
            manifest_status = manifest.get("status")
            manifest_status = manifest_status if isinstance(manifest_status, dict) else {}
            if manifest_status.get("separated_at"):
                snapshot = {
                    "stage": "transcribe",
                    "current": 0,
                    "total": None,
                    "detail": "下载与分离已完成，可从英文转写继续",
                }
            elif manifest_status.get("prepared_at"):
                snapshot = {
                    "stage": "separate",
                    "current": 0,
                    "total": None,
                    "detail": "英文音频已准备，可从原声分离继续",
                }
        if snapshot and not completed:
            stage = str(snapshot["stage"])
            total = int(snapshot.get("total") or 0)
            current = int(snapshot.get("current") or 0)
            start, end = STAGE_RANGES[stage]
            state["progress"] = min(end - 1, int(start + (current / total) * max(1, end - start - 1))) if total else start
            state["stage_progress"] = {
                **snapshot,
                "label": STAGE_LABELS[stage],
                "unit": str(snapshot.get("unit") or STAGE_UNITS.get(stage, "项")),
                "started_at": 0,
                "last_activity_at": paths.manifest.stat().st_mtime,
                "rate_per_second": None,
                "rate_per_minute": None,
                "eta_seconds": None,
                "source": "artifacts",
            }
            state["message"] = str(snapshot.get("detail", state["message"]))
        return state

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            live_ids = list(self._jobs)
        live = [self.get(job_id) for job_id in live_ids]
        known = {item["job_id"] for item in live}
        work_root = self.root / "work"
        if work_root.exists():
            for manifest_path in sorted(work_root.glob("*/job.json"), reverse=True):
                try:
                    job_id = str(json.loads(manifest_path.read_text(encoding="utf-8")).get("job_id", manifest_path.parent.name))
                    if job_id in known:
                        continue
                    live.append(self._historical_state(JobPaths(self.root, job_id)))
                except Exception:
                    continue
        return sorted(live, key=lambda item: item.get("updated_at", 0), reverse=True)[:30]

    def open_output_folder(self, job_id: str) -> dict[str, Any]:
        validated_id = validate_job_id(job_id)
        folder = (self.root / "outputs" / validated_id).resolve()
        output_root = (self.root / "outputs").resolve()
        if output_root not in folder.parents or not folder.is_dir():
            raise WorkflowError("找不到成品文件夹")
        if not any(folder.iterdir()):
            raise WorkflowError("该任务还没有成品文件")
        if sys.platform == "win32":
            os.startfile(folder)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.run(["open", str(folder)], check=False)
        else:
            subprocess.run(["xdg-open", str(folder)], check=False)
        return {"opened": str(folder)}


class PodcastDubberServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], root: Path):
        super().__init__(address, PodcastDubberHandler)
        self.root = root.resolve()
        self.settings = SettingsStore(self.root)
        organize_existing_outputs(self.root)
        self.feeds = FeedStore(self.root)
        self.discovery = DiscoveryService()
        self.registry = JobRegistry(self.root, self.settings)
        self.creator = CreatorRegistry(self.root, self.settings, self.registry._pipeline_lock)
        self.voiceprints = VoiceprintManager(self.root, self.settings)


class PodcastDubberHandler(BaseHTTPRequestHandler):
    server: PodcastDubberServer

    def _headers(
        self,
        content_type: str,
        length: int,
        status: int = 200,
        *,
        content_disposition: str | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if content_disposition:
            self.send_header("Content-Disposition", content_disposition)
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; connect-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: https:; media-src 'self' data: blob: http: https:",
        )
        self.end_headers()

    def _json(self, value: Any, status: int = 200) -> None:
        payload = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self._headers("application/json; charset=utf-8", len(payload), status)
        self.wfile.write(payload)

    def _empty(self, status: int = HTTPStatus.NO_CONTENT) -> None:
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def _error(self, exc: Exception, status: int = 400) -> None:
        self._json({"error": str(exc)}, status)

    def _read_json(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise WorkflowError("无效的请求长度") from exc
        if length <= 0 or length > MAX_JSON_BYTES:
            raise WorkflowError("请求内容为空或超过 1 MB")
        try:
            value = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise WorkflowError("请求不是有效 JSON") from exc
        if not isinstance(value, dict):
            raise WorkflowError("请求必须是 JSON 对象")
        return value

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        try:
            if path == "/api/health":
                self._json(
                    {
                        "ready": command_exists("ffmpeg") and command_exists("ffprobe"),
                        "ffmpeg": command_exists("ffmpeg"),
                        "demucs": command_exists("demucs"),
                        "voice_catalog": QWEN_VOICE_CATALOG,
                        "local_only": self.server.server_address[0] in {"127.0.0.1", "localhost", "::1"},
                    }
                )
            elif path == "/api/settings":
                self._json(self.server.settings.public())
            elif path == "/api/feeds":
                self._json({"feeds": self.server.feeds.list()})
            elif path == "/api/discovery/top":
                query = urllib.parse.parse_qs(parsed.query)
                self._json(
                    self.server.discovery.top(
                        str(query.get("country", ["us"])[0]),
                        str(query.get("limit", ["25"])[0]),
                    )
                )
            elif path == "/api/discovery/search":
                query = urllib.parse.parse_qs(parsed.query)
                self._json(
                    self.server.discovery.search(
                        str(query.get("q", [""])[0]),
                        str(query.get("limit", ["20"])[0]),
                        str(query.get("country", ["us"])[0]),
                    )
                )
            elif path == "/api/jobs":
                self._json({"jobs": self.server.registry.list()})
            elif path == "/api/voices":
                self._json({"feeds": self.server.registry.voice_overview()})
            elif path == "/api/create/voices":
                self._json(self.server.creator.available_voices())
            elif path == "/api/voiceprints":
                self._json(self.server.voiceprints.list())
            elif path.startswith("/api/voiceprints/import/"):
                task_id = path.rsplit("/", 1)[-1]
                self._json(self.server.voiceprints.import_task(task_id))
            elif path.startswith("/voiceprints-media/"):
                self._serve_voiceprint_media(path)
            elif path == "/api/create/jobs":
                self._json({"jobs": self.server.creator.list()})
            elif path.startswith("/api/create/jobs/"):
                job_id = path.rsplit("/", 1)[-1]
                self._json(self.server.creator.get(job_id))
            elif path.startswith("/api/jobs/"):
                job_id = path.rsplit("/", 1)[-1]
                self._json(self.server.registry.get(job_id))
            elif path.startswith("/media/"):
                self._serve_media(path)
            elif path == "/favicon.ico":
                self._empty()
            else:
                self._serve_static(path)
        except DiscoveryError as exc:
            self._error(exc, HTTPStatus.BAD_GATEWAY)
        except WorkflowError as exc:
            self._error(exc, HTTPStatus.NOT_FOUND if "找不到" in str(exc) else HTTPStatus.BAD_REQUEST)
        except Exception:
            self._error(WorkflowError("本机服务发生意外错误"), HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        try:
            if parsed.path == "/events":
                length = min(int(self.headers.get("Content-Length", "0") or 0), 64 * 1024)
                if length:
                    self.rfile.read(length)
                self._empty()
                return
            payload = self._read_json()
            if parsed.path == "/api/rss":
                feed = fetch_feed(str(payload.get("url", "")))
                self.server.feeds.save(feed)
                self._json(feed)
            elif parsed.path == "/api/settings":
                self._json(self.server.settings.save(payload))
            elif parsed.path == "/api/settings/test":
                provider = str(payload.get("provider", ""))
                key = str(payload.get("api_key", "")).strip() or self.server.settings.get_key(provider) or ""
                preferences = self.server.settings.preferences()
                host = str(
                    payload.get("host", "")
                    or preferences.get("qwen_host" if provider == "qwen" else "deepseek_host", "")
                )
                self._json(
                    check_provider_connection(
                        provider,
                        key,
                        host,
                        str(payload.get("model", "")),
                    )
                )
            elif parsed.path == "/api/jobs":
                self._json(self.server.registry.start(payload), HTTPStatus.ACCEPTED)
            elif re.fullmatch(r"/api/jobs/[a-z0-9][a-z0-9_-]{0,63}/resume", parsed.path):
                job_id = parsed.path.split("/")[3]
                self._json(self.server.registry.resume(job_id, payload), HTTPStatus.ACCEPTED)
            elif re.fullmatch(r"/api/jobs/[a-z0-9][a-z0-9_-]{0,63}/redo-asr", parsed.path):
                job_id = parsed.path.split("/")[3]
                self._json(self.server.registry.redo_asr(job_id, payload), HTTPStatus.ACCEPTED)
            elif re.fullmatch(r"/api/jobs/[a-z0-9][a-z0-9_-]{0,63}/open-folder", parsed.path):
                job_id = parsed.path.split("/")[3]
                self._json(self.server.registry.open_output_folder(job_id))
            elif parsed.path == "/api/create/jobs":
                self._json(self.server.creator.start(payload), HTTPStatus.ACCEPTED)
            elif re.fullmatch(r"/api/create/jobs/[a-z0-9][a-z0-9_-]{0,63}/open-folder", parsed.path):
                job_id = parsed.path.split("/")[3]
                self._json(self.server.creator.open_output_folder(job_id))
            elif parsed.path == "/api/voiceprints":
                import base64

                audio_b64 = str(payload.get("audio", ""))
                try:
                    audio = base64.b64decode(audio_b64)
                except Exception as exc:
                    raise WorkflowError("录音数据不是有效的 base64") from exc
                self._json(
                    self.server.voiceprints.create_from_recording(
                        str(payload.get("label", "")),
                        audio,
                        str(payload.get("format", "webm")),
                        enroll_cloud=payload.get("enroll_cloud") is True,
                    ),
                    HTTPStatus.CREATED,
                )
            elif parsed.path == "/api/voiceprints/import":
                self._json(
                    self.server.voiceprints.start_import(
                        str(payload.get("path", "")),
                        enroll_cloud=payload.get("enroll_cloud") is True,
                    ),
                    HTTPStatus.ACCEPTED,
                )
            elif re.fullmatch(
                r"/api/voiceprints/[a-z0-9][a-z0-9-]{0,63}/person-\d{3}/(rename|speak|delete|reference-url)",
                parsed.path,
            ):
                parts = parsed.path.split("/")
                feed_key, identity_id, action = parts[3], parts[4], parts[5]
                if action == "rename":
                    self._json(
                        self.server.voiceprints.rename(
                            feed_key, identity_id, str(payload.get("label", ""))
                        )
                        or {"ok": True}
                    )
                elif action == "speak":
                    self._json(
                        self.server.voiceprints.speak(
                            feed_key, identity_id, str(payload.get("text", ""))
                        )
                    )
                elif action == "delete":
                    self._json(
                        self.server.voiceprints.delete(feed_key, identity_id) or {"ok": True}
                    )
                else:
                    self._json(self.server.voiceprints.reference_url(feed_key, identity_id))
            else:
                self._error(WorkflowError("接口不存在"), HTTPStatus.NOT_FOUND)
        except WorkflowError as exc:
            self._error(exc)
        except Exception:
            self._error(WorkflowError("本机服务发生意外错误"), HTTPStatus.INTERNAL_SERVER_ERROR)

    def _serve_static(self, path: str) -> None:
        name = "index.html" if path in {"", "/"} else path.lstrip("/")
        if name not in {"index.html", "app.js", "styles.css"}:
            raise WorkflowError("找不到页面")
        file_path = WEB_ROOT / name
        payload = file_path.read_bytes()
        content_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type in {"application/javascript"}:
            content_type += "; charset=utf-8"
        self._headers(content_type, len(payload))
        self.wfile.write(payload)

    def _serve_media(self, path: str) -> None:
        parts = path.strip("/").split("/")
        if len(parts) != 3 or parts[0] != "media":
            raise WorkflowError("无效的媒体地址")
        _, job_id, filename = parts
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", job_id):
            raise WorkflowError("无效的任务编号")
        if filename not in {"dub.zh-CN.mp3", "dub.zh-CN.wav", "DISCLOSURE.txt", "episode.mp3", "shownotes.md"}:
            raise WorkflowError("不允许访问该文件")
        file_path = (self.server.root / "outputs" / job_id / filename).resolve()
        output_root = (self.server.root / "outputs").resolve()
        if output_root not in file_path.parents or not file_path.is_file():
            raise WorkflowError("找不到媒体文件")
        payload = file_path.read_bytes()
        content_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
        disposition = None
        if filename == "dub.zh-CN.mp3":
            paths = JobPaths(self.server.root, job_id)
            disposition = (
                "inline; filename*=UTF-8''"
                + urllib.parse.quote(mp3_download_name(paths), safe="")
            )
        self._headers(content_type, len(payload), content_disposition=disposition)
        self.wfile.write(payload)

    def _serve_voiceprint_media(self, path: str) -> None:
        parts = path.strip("/").split("/")
        if len(parts) != 3 or parts[0] != "voiceprints-media":
            raise WorkflowError("无效的媒体地址")
        file_path = self.server.voiceprints.media_path(parts[1], parts[2])
        payload = file_path.read_bytes()
        content_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
        self._headers(content_type, len(payload))
        self.wfile.write(payload)

    def log_message(self, format: str, *args: Any) -> None:
        if urllib.parse.urlsplit(self.path).path == "/events":
            return
        print(f"[web] {self.address_string()} {format % args}")


def create_server(root: Path, host: str = "127.0.0.1", port: int = 8765) -> PodcastDubberServer:
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise WorkflowError("个人版网页只允许监听本机回环地址")
    if not 0 <= port <= 65535:
        raise WorkflowError("端口必须在 0 到 65535 之间")
    return PodcastDubberServer((host, port), root)


def serve(root: Path, host: str = "127.0.0.1", port: int = 8765) -> None:
    server = create_server(root, host, port)
    actual_host, actual_port = server.server_address[:2]
    print(f"Podcast Dubber: http://{actual_host}:{actual_port}", flush=True)
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
