"""Per-show speaker voice assignments and voice-cloning helpers.

The store keeps one stable speaker -> voice mapping per podcast feed so every
episode of the same show sounds consistent. A mapping entry is either a system
Qwen voice or a cloned voice (cloud qwen3-tts-vc or local IndexTTS2).
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
import threading
import urllib.error
import urllib.request
import wave
from array import array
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
SPEAKER_MODEL_NAME = "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx"
SPEAKER_MODEL_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
    f"speaker-recongition-models/{SPEAKER_MODEL_NAME}"
)
SPEAKER_MODEL_SHA256 = "aa3cfc16963a10586a9393f5035d6d6b57e98d358b347f80c2a30bf4f00ceba2"
SPEAKER_MATCH_THRESHOLD = 0.60
SPEAKER_MATCH_MARGIN = 0.05
SPEAKER_PROFILE_UPDATE_THRESHOLD = 0.72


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


def _normalize_embedding(value: list[float]) -> list[float]:
    try:
        vector = [float(item) for item in value]
    except (TypeError, ValueError) as exc:
        raise WorkflowError("声纹向量包含无效数值") from exc
    if not vector or any(not math.isfinite(item) for item in vector):
        raise WorkflowError("声纹向量为空或包含无效数值")
    norm = math.sqrt(sum(item * item for item in vector))
    if norm <= 1e-12:
        raise WorkflowError("声纹向量没有有效能量")
    return [item / norm for item in vector]


def _cosine(left: list[float], right: list[float]) -> float:
    if len(left) != len(right):
        return -1.0
    return max(-1.0, min(1.0, sum(a * b for a, b in zip(left, right))))


class SpeakerIdentityStore:
    """Private per-show biometric profiles that stabilize speakers across episodes.

    ASR labels such as ``speaker-1`` are only valid inside one recording. This store
    maps those temporary labels to stable ``person-###`` identities using local
    speaker embeddings. Raw embeddings and episode mappings are never returned by
    :meth:`public_feeds`.
    """

    def __init__(self, root: Path):
        self.path = root.resolve() / "work" / "speaker-identities.json"
        self._lock = threading.RLock()

    def _load(self) -> dict[str, Any]:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"version": 1, "feeds": {}}
        if not isinstance(value, dict):
            return {"version": 1, "feeds": {}}
        feeds = value.get("feeds")
        if not isinstance(feeds, dict):
            value["feeds"] = {}
        value["version"] = 1
        return value

    @staticmethod
    def _next_identity_id(identities: dict[str, Any]) -> str:
        largest = 0
        for identity_id in identities:
            match = re.fullmatch(r"person-(\d+)", str(identity_id))
            if match:
                largest = max(largest, int(match.group(1)))
        return f"person-{largest + 1:03d}"

    @staticmethod
    def _result(
        identity_id: str,
        identity: dict[str, Any],
        *,
        status: str,
        score: float | None,
    ) -> dict[str, Any]:
        return {
            "identity_id": identity_id,
            "label": str(identity.get("label") or identity_id),
            "status": status,
            "score": round(score, 4) if score is not None else None,
        }

    def resolve_episode(
        self,
        feed_key: str,
        feed_title: str,
        episode_id: str,
        embeddings: dict[str, list[float]],
        *,
        match_threshold: float = SPEAKER_MATCH_THRESHOLD,
        match_margin: float = SPEAKER_MATCH_MARGIN,
    ) -> dict[str, dict[str, Any]]:
        """Resolve temporary ASR speakers with conservative one-to-one matching."""
        if not embeddings:
            return {}
        normalized = {speaker: _normalize_embedding(value) for speaker, value in embeddings.items()}
        with self._lock:
            data = self._load()
            feeds = data.setdefault("feeds", {})
            feed = feeds.setdefault(
                feed_key,
                {"feed_title": feed_title, "identities": {}, "episodes": {}},
            )
            feed["feed_title"] = feed_title or str(feed.get("feed_title", ""))
            identities = feed.setdefault("identities", {})
            episodes = feed.setdefault("episodes", {})

            cached = episodes.get(episode_id)
            if isinstance(cached, dict) and all(speaker in cached for speaker in normalized):
                result: dict[str, dict[str, Any]] = {}
                valid = True
                for speaker in normalized:
                    mapping = cached.get(speaker)
                    identity_id = str(mapping.get("identity_id", "")) if isinstance(mapping, dict) else ""
                    identity = identities.get(identity_id)
                    if not isinstance(identity, dict):
                        valid = False
                        break
                    result[speaker] = self._result(
                        identity_id,
                        identity,
                        status="cached",
                        score=mapping.get("score") if isinstance(mapping, dict) else None,
                    )
                if valid:
                    return result

            profiles: dict[str, list[float]] = {}
            for identity_id, raw in identities.items():
                if not isinstance(raw, dict) or not isinstance(raw.get("embedding"), list):
                    continue
                try:
                    profile = _normalize_embedding(raw["embedding"])
                except WorkflowError:
                    continue
                if len(profile) == len(next(iter(normalized.values()))):
                    profiles[str(identity_id)] = profile

            ranked: dict[str, list[tuple[float, str]]] = {}
            for speaker, embedding in normalized.items():
                ranked[speaker] = sorted(
                    ((_cosine(embedding, profile), identity_id) for identity_id, profile in profiles.items()),
                    reverse=True,
                )
            identity_best_speaker: dict[str, str] = {}
            for identity_id in profiles:
                identity_best_speaker[identity_id] = max(
                    normalized,
                    key=lambda speaker: _cosine(normalized[speaker], profiles[identity_id]),
                )

            matches: dict[str, tuple[str, float]] = {}
            for speaker, options in ranked.items():
                if not options:
                    continue
                best_score, best_identity = options[0]
                runner_score = options[1][0] if len(options) > 1 else -1.0
                if (
                    best_score >= match_threshold
                    and best_score - runner_score >= match_margin
                    and identity_best_speaker.get(best_identity) == speaker
                ):
                    matches[speaker] = (best_identity, best_score)

            now = _now_iso()
            result: dict[str, dict[str, Any]] = {}
            episode_mapping: dict[str, dict[str, Any]] = {}
            for speaker, embedding in normalized.items():
                matched = matches.get(speaker)
                if matched is None:
                    identity_id = self._next_identity_id(identities)
                    identity = {
                        "label": f"人物 {len(identities) + 1}",
                        "embedding": embedding,
                        "sample_count": 1,
                        "created_at": now,
                        "updated_at": now,
                        "last_score": None,
                    }
                    identities[identity_id] = identity
                    status = "new"
                    score = None
                else:
                    identity_id, score = matched
                    identity = identities[identity_id]
                    status = "matched"
                    if score >= SPEAKER_PROFILE_UPDATE_THRESHOLD:
                        count = max(1, int(identity.get("sample_count", 1)))
                        previous = profiles[identity_id]
                        identity["embedding"] = _normalize_embedding(
                            [old * count + new for old, new in zip(previous, embedding)]
                        )
                        identity["sample_count"] = count + 1
                    identity["updated_at"] = now
                    identity["last_score"] = round(score, 6)
                identity["last_episode_id"] = episode_id
                identity["last_source_speaker"] = speaker
                episode_mapping[speaker] = {
                    "identity_id": identity_id,
                    "score": round(score, 6) if score is not None else None,
                }
                result[speaker] = self._result(
                    identity_id,
                    identity,
                    status=status,
                    score=score,
                )
            episodes[episode_id] = episode_mapping
            atomic_write_json(self.path, data)
            return result

    def create_unmatched_episode(
        self,
        feed_key: str,
        feed_title: str,
        episode_id: str,
        speakers: list[str],
        *,
        reason: str,
    ) -> dict[str, dict[str, Any]]:
        """Create fresh identities when embeddings are unavailable; never guess by label."""
        if not speakers:
            return {}
        with self._lock:
            data = self._load()
            feed = data.setdefault("feeds", {}).setdefault(
                feed_key,
                {"feed_title": feed_title, "identities": {}, "episodes": {}},
            )
            feed["feed_title"] = feed_title or str(feed.get("feed_title", ""))
            identities = feed.setdefault("identities", {})
            episodes = feed.setdefault("episodes", {})
            cached = episodes.get(episode_id)
            if isinstance(cached, dict) and all(speaker in cached for speaker in speakers):
                result = {}
                for speaker in speakers:
                    identity_id = str(cached[speaker].get("identity_id", ""))
                    identity = identities.get(identity_id, {})
                    result[speaker] = self._result(
                        identity_id, identity, status="cached", score=None
                    )
                return result
            now = _now_iso()
            mapping: dict[str, dict[str, Any]] = {}
            result: dict[str, dict[str, Any]] = {}
            for speaker in speakers:
                identity_id = self._next_identity_id(identities)
                identity = {
                    "label": f"人物 {len(identities) + 1}",
                    "sample_count": 0,
                    "created_at": now,
                    "updated_at": now,
                    "last_score": None,
                    "last_episode_id": episode_id,
                    "last_source_speaker": speaker,
                    "unmatched_reason": reason,
                }
                identities[identity_id] = identity
                mapping[speaker] = {"identity_id": identity_id, "score": None}
                result[speaker] = self._result(identity_id, identity, status="new", score=None)
            episodes[episode_id] = mapping
            atomic_write_json(self.path, data)
            return result

    def add_identity(
        self,
        feed_key: str,
        feed_title: str,
        label: str,
        embedding: list[float],
    ) -> dict[str, Any]:
        """Register a user-supplied voiceprint as a new identity; returns its public view."""
        normalized = _normalize_embedding(embedding)
        label = label.strip()
        if not label or len(label) > 60:
            raise WorkflowError("声纹名称必须是 1-60 个字符")
        with self._lock:
            data = self._load()
            feed = data.setdefault("feeds", {}).setdefault(
                feed_key,
                {"feed_title": feed_title, "identities": {}, "episodes": {}},
            )
            feed["feed_title"] = feed_title or str(feed.get("feed_title", ""))
            identities = feed.setdefault("identities", {})
            identity_id = self._next_identity_id(identities)
            now = _now_iso()
            identities[identity_id] = {
                "label": label,
                "embedding": normalized,
                "sample_count": 1,
                "created_at": now,
                "updated_at": now,
                "last_score": None,
            }
            atomic_write_json(self.path, data)
            return {"identity_id": identity_id, "label": label}

    def rename_identity(self, feed_key: str, identity_id: str, label: str) -> None:
        label = label.strip()
        if not label or len(label) > 60:
            raise WorkflowError("声纹名称必须是 1-60 个字符")
        with self._lock:
            data = self._load()
            identity = (
                data.get("feeds", {}).get(feed_key, {}).get("identities", {}).get(identity_id)
            )
            if not isinstance(identity, dict):
                raise WorkflowError("找不到该声纹")
            identity["label"] = label
            identity["updated_at"] = _now_iso()
            atomic_write_json(self.path, data)

    def delete_identity(self, feed_key: str, identity_id: str) -> None:
        with self._lock:
            data = self._load()
            feed = data.get("feeds", {}).get(feed_key)
            if not isinstance(feed, dict) or identity_id not in feed.get("identities", {}):
                raise WorkflowError("找不到该声纹")
            feed["identities"].pop(identity_id, None)
            for mapping in feed.get("episodes", {}).values():
                if isinstance(mapping, dict):
                    for speaker, entry in list(mapping.items()):
                        if isinstance(entry, dict) and entry.get("identity_id") == identity_id:
                            mapping.pop(speaker, None)
            atomic_write_json(self.path, data)

    def public_feeds(self) -> dict[str, Any]:
        """Return non-biometric identity metadata for the local web interface."""
        with self._lock:
            data = self._load()
            result: dict[str, Any] = {}
            for feed_key, feed in data.get("feeds", {}).items():
                if not isinstance(feed, dict):
                    continue
                identities: dict[str, Any] = {}
                for identity_id, identity in feed.get("identities", {}).items():
                    if not isinstance(identity, dict):
                        continue
                    identities[str(identity_id)] = {
                        "label": str(identity.get("label") or identity_id),
                        "sample_count": int(identity.get("sample_count", 0) or 0),
                        "last_score": identity.get("last_score"),
                        "updated_at": identity.get("updated_at"),
                    }
                result[str(feed_key)] = {
                    "feed_title": str(feed.get("feed_title", "")),
                    "identities": identities,
                }
            return result


class SpeakerEmbeddingEngine:
    """Lazy local CAM++ speaker embedding engine backed by sherpa-onnx."""

    def __init__(self, root: Path):
        self.root = root.resolve()
        self.model_path = self.root / "work" / "models" / SPEAKER_MODEL_NAME
        self._extractor: Any = None
        self._numpy: Any = None

    def _ensure_model(self) -> Path:
        self.model_path.parent.mkdir(parents=True, exist_ok=True)
        if self.model_path.is_file():
            digest = hashlib.sha256(self.model_path.read_bytes()).hexdigest()
            if digest == SPEAKER_MODEL_SHA256:
                return self.model_path
            raise WorkflowError("本机声纹模型校验失败，请删除 work/models 中的损坏模型后重试")
        temporary = self.model_path.with_suffix(".download")
        if temporary.exists():
            temporary.unlink()
        digest = hashlib.sha256()
        request = urllib.request.Request(
            SPEAKER_MODEL_URL,
            headers={"User-Agent": "PodcastDubber/0.1 speaker-identity"},
        )
        try:
            with urllib.request.urlopen(request, timeout=300) as response, temporary.open("wb") as handle:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    handle.write(chunk)
                    digest.update(chunk)
        except (OSError, urllib.error.URLError) as exc:
            temporary.unlink(missing_ok=True)
            raise WorkflowError(f"无法下载本机声纹模型：{exc}") from exc
        if digest.hexdigest() != SPEAKER_MODEL_SHA256:
            temporary.unlink(missing_ok=True)
            raise WorkflowError("下载的本机声纹模型校验失败")
        temporary.replace(self.model_path)
        return self.model_path

    def _load(self) -> Any:
        if self._extractor is not None:
            return self._extractor
        try:
            import numpy
            import sherpa_onnx
        except ImportError as exc:
            raise WorkflowError(
                "缺少本机声纹依赖，请重新执行 pip install -e . 后重启 Podcast Dubber"
            ) from exc
        model_path = self._ensure_model()
        config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=str(model_path),
            num_threads=max(1, min(4, os.cpu_count() or 1)),
            debug=False,
            provider="cpu",
        )
        if not config.validate():
            raise WorkflowError("本机声纹模型配置无效")
        self._extractor = sherpa_onnx.SpeakerEmbeddingExtractor(config)
        self._numpy = numpy
        return self._extractor

    def embed(self, audio_path: Path) -> list[float]:
        extractor = self._load()
        try:
            with wave.open(str(audio_path), "rb") as handle:
                channels = handle.getnchannels()
                sample_width = handle.getsampwidth()
                sample_rate = handle.getframerate()
                frames = handle.readframes(handle.getnframes())
        except (OSError, wave.Error) as exc:
            raise WorkflowError(f"无法读取声纹参考音频：{audio_path}") from exc
        if sample_width != 2:
            raise WorkflowError("声纹参考音频必须是 16 位 PCM WAV")
        samples = array("h")
        samples.frombytes(frames)
        if sys.byteorder != "little":
            samples.byteswap()
        if channels > 1:
            samples = array("h", samples[::channels])
        waveform = self._numpy.asarray(samples, dtype=self._numpy.float32) / 32768.0
        waveform = self._numpy.ascontiguousarray(waveform)
        if waveform.size < sample_rate:
            raise WorkflowError("声纹参考音频不足 1 秒")
        stream = extractor.create_stream()
        stream.accept_waveform(sample_rate=sample_rate, waveform=waveform)
        stream.input_finished()
        if not extractor.is_ready(stream):
            raise WorkflowError("声纹模型无法处理这段参考音频")
        embedding = extractor.compute(stream)
        return _normalize_embedding([float(item) for item in embedding])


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
                "identity_label": str(entry.get("identity_label", "")),
                "match_status": str(entry.get("match_status", "")),
                "match_score": entry.get("match_score"),
                "updated_at": _now_iso(),
            }
            if entry.get("ref_audio"):
                record["ref_audio"] = str(entry["ref_audio"])
            feed.setdefault("speakers", {})[speaker] = record
            atomic_write_json(self.path, data)

    def delete_speaker_entry(self, feed_key: str, speaker: str) -> None:
        with self._lock:
            data = self._load()
            feed = data.get(feed_key)
            if not isinstance(feed, dict):
                return
            if speaker in feed.get("speakers", {}):
                feed["speakers"].pop(speaker, None)
                atomic_write_json(self.path, data)


def _select_reference_segments(
    transcript: dict[str, Any],
    speaker: str,
    *,
    target_seconds: float,
) -> list[dict[str, Any]]:
    """Prefer long single-speaker windows and reject cross-talk when possible."""
    all_segments = [item for item in transcript.get("segments", []) if isinstance(item, dict)]
    candidates = [
        item
        for item in all_segments
        if item.get("speaker") == speaker
        and float(item.get("end", 0)) - float(item.get("start", 0)) >= 1.25
        and str(item.get("text", "")).strip()
    ]
    other_windows = [
        (float(item.get("start", 0)), float(item.get("end", 0)))
        for item in all_segments
        if item.get("speaker") != speaker and float(item.get("end", 0)) > float(item.get("start", 0))
    ]

    def has_cross_talk(item: dict[str, Any]) -> bool:
        start = float(item.get("start", 0))
        end = float(item.get("end", 0))
        return any(max(0.0, min(end, other_end) - max(start, other_start)) > 0.08 for other_start, other_end in other_windows)

    clean = [item for item in candidates if not has_cross_talk(item)]
    pool = clean if sum(float(item["end"]) - float(item["start"]) for item in clean) >= 3.0 else candidates
    pool.sort(key=lambda item: float(item["end"]) - float(item["start"]), reverse=True)
    selected: list[dict[str, Any]] = []
    collected = 0.0
    for item in pool:
        selected.append(item)
        collected += float(item["end"]) - float(item["start"])
        if collected >= target_seconds:
            break
    return selected


def build_speaker_reference(
    paths: JobPaths,
    speaker: str,
    *,
    target_seconds: float = 15.0,
    max_seconds: float = 20.0,
) -> Path:
    """Cut a clean mono 24 kHz reference clip for one speaker from the dialogue track."""
    transcript = read_json(paths.transcript)
    segments = _select_reference_segments(
        transcript,
        speaker,
        target_seconds=target_seconds,
    )
    if not segments:
        raise WorkflowError(f"说话人 {speaker} 没有可用于克隆参考的片段")
    if not paths.dialogue_reference.is_file():
        raise WorkflowError("缺少分离后的人声轨，无法构建克隆参考音频")
    out_dir = paths.work / "voice-ref"
    out_dir.mkdir(parents=True, exist_ok=True)
    destination = out_dir / f"{speaker}.identity-v1.wav"
    if destination.is_file():
        return destination
    parts: list[Path] = []
    collected = 0.0
    try:
        for index, segment in enumerate(segments):
            start = max(0.0, float(segment["start"]) + 0.12)
            end = max(start, float(segment["end"]) - 0.12)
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
    emo_text: str = "",
) -> None:
    """Ask the local IndexTTS2 server to synthesize one cloned segment."""
    payload = json.dumps(
        {
            "text": text,
            "ref_audio": str(ref_audio),
            "out_path": str(destination),
            "emo_text": emo_text,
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
