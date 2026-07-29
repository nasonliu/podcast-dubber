"""Voiceprint management: record, import (split + cluster), preview, rename, delete.

User-created voiceprints live under a dedicated feed (``user-voiceprints``) in
the same identity/voice stores the dubbing and creator pipelines already use,
so they show up as clone voices everywhere in the app.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import threading
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from .core import WorkflowError, probe_audio, run_command
from .pipeline import _dashscope_base_url, _http_json, _synthesize_qwen_vc, enroll_qwen_voice
from .settings import SettingsStore
from .voices import (
    LOCAL_TTS_SERVER,
    SPEAKER_MATCH_THRESHOLD,
    SpeakerEmbeddingEngine,
    SpeakerIdentityStore,
    SpeakerVoiceStore,
    sanitize_voice_prefix,
    synthesize_local_clone,
    _cosine,
    _normalize_embedding,
)

USER_FEED_KEY = "user-voiceprints"
USER_FEED_TITLE = "我的声纹"
RECORD_MIN_SECONDS = 10.0
RECORD_MAX_SECONDS = 90.0
IMPORT_MIN_SECONDS = 180.0
IMPORT_MAX_SECONDS = 7200.0
MAX_AUDIO_BYTES = 12 * 1024 * 1024
MAX_IMPORT_CHUNKS = 200


def cluster_embeddings(
    items: list[tuple[Any, float, list[float]]],
    *,
    threshold: float = SPEAKER_MATCH_THRESHOLD,
) -> list[dict[str, Any]]:
    """Greedy speaker clustering: heaviest items seed clusters first.

    ``items`` are ``(key, weight, embedding)`` tuples. Returns clusters as
    ``{"members": [...], "weight": float, "center": [...]}`` sorted by weight.
    """
    clusters: list[dict[str, Any]] = []
    for key, weight, embedding in sorted(items, key=lambda item: -item[1]):
        normalized = _normalize_embedding(embedding)
        best_index = -1
        best_score = -1.0
        for index, cluster in enumerate(clusters):
            score = _cosine(normalized, cluster["center"])
            if score > best_score:
                best_score = score
                best_index = index
        if best_index >= 0 and best_score >= threshold:
            cluster = clusters[best_index]
            total = cluster["weight"] + weight
            cluster["center"] = _normalize_embedding(
                [old * cluster["weight"] + new * weight for old, new in zip(cluster["center"], normalized)]
            )
            cluster["weight"] = total
            cluster["members"].append(key)
        else:
            clusters.append({"members": [key], "weight": weight, "center": normalized})
    return sorted(clusters, key=lambda cluster: -cluster["weight"])


def merge_clusters(
    clusters: list[dict[str, Any]],
    *,
    merge_threshold: float = 0.72,
) -> list[dict[str, Any]]:
    """Second pass: fold clusters whose centers are confidently the same person.

    Chunk-level assignment uses a loose threshold; cluster centers are cleaner,
    so a stricter merge threshold collapses same-person splits (varying mic /
    phone quality) without joining different people.
    """
    merged = [dict(cluster) for cluster in clusters]
    changed = True
    while changed:
        changed = False
        for index in range(len(merged)):
            if changed:
                break
            for other in range(index + 1, len(merged)):
                if _cosine(merged[index]["center"], merged[other]["center"]) >= merge_threshold:
                    heavier, lighter = (
                        (merged[index], merged[other])
                        if merged[index]["weight"] >= merged[other]["weight"]
                        else (merged[other], merged[index])
                    )
                    total = heavier["weight"] + lighter["weight"]
                    heavier["center"] = _normalize_embedding(
                        [
                            old * heavier["weight"] + new * lighter["weight"]
                            for old, new in zip(heavier["center"], lighter["center"])
                        ]
                    )
                    heavier["weight"] = total
                    heavier["members"] = heavier["members"] + lighter["members"]
                    merged.remove(lighter)
                    changed = True
                    break
    return sorted(merged, key=lambda cluster: -cluster["weight"])


class VoiceprintManager:
    def __init__(self, root: Path, settings: SettingsStore | None = None):
        self.root = root.resolve()
        self.settings = settings or SettingsStore(self.root)
        self.identities = SpeakerIdentityStore(self.root)
        self.voices = SpeakerVoiceStore(self.root)
        self.embedder = SpeakerEmbeddingEngine(self.root)
        self._tasks: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()

    # -- paths -----------------------------------------------------------

    def _dir(self, identity_id: str) -> Path:
        if not re.fullmatch(r"person-\d{3}", identity_id):
            raise WorkflowError("无效的声纹编号")
        return self.root / "work" / "voiceprints" / identity_id

    def media_path(self, identity_id: str, filename: str) -> Path:
        if filename not in {"ref.wav", "preview.wav"}:
            raise WorkflowError("不允许访问该文件")
        path = self._dir(identity_id) / filename
        if not path.is_file():
            raise WorkflowError("找不到音频文件")
        return path

    def _local_ready(self) -> bool:
        try:
            request = urllib.request.Request(f"{LOCAL_TTS_SERVER}/health")
            with urllib.request.urlopen(request, timeout=2) as response:
                return json.loads(response.read().decode("utf-8")).get("ready") is True
        except Exception:
            return False

    # -- list -------------------------------------------------------------

    def list(self) -> dict[str, Any]:
        public = self.identities.public_feeds()
        voice_feeds = self.voices.feeds()
        items: list[dict[str, Any]] = []
        for feed_key, feed in public.items():
            voice_speakers = voice_feeds.get(feed_key, {}).get("speakers", {})
            for identity_id, identity in feed.get("identities", {}).items():
                entry = voice_speakers.get(identity_id) or {}
                ref = self._dir(identity_id) / "ref.wav"
                has_ref = ref.is_file() or bool(entry.get("ref_audio"))
                items.append(
                    {
                        "feed_key": feed_key,
                        "identity_id": identity_id,
                        "label": str(identity.get("label") or identity_id),
                        "source": feed.get("feed_title") or "未知来源",
                        "kind": str(entry.get("kind", "")),
                        "voice": str(entry.get("voice", "")),
                        "has_ref": has_ref,
                        "sample_count": int(identity.get("sample_count", 0) or 0),
                        "updated_at": identity.get("updated_at"),
                        "own": feed_key == USER_FEED_KEY,
                    }
                )
        items.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
        items.sort(key=lambda item: not item["own"])
        return {"voiceprints": items, "local_clone_ready": self._local_ready()}

    # -- recording ----------------------------------------------------------

    def create_from_recording(
        self,
        label: str,
        audio: bytes,
        fmt: str,
        *,
        enroll_cloud: bool = False,
    ) -> dict[str, Any]:
        if fmt not in {"webm", "wav"}:
            raise WorkflowError("录音格式无效")
        if not audio or len(audio) > MAX_AUDIO_BYTES:
            raise WorkflowError("录音文件为空或超过大小限制")
        scratch = Path(tempfile.mkdtemp(prefix="voiceprint-", dir=tempfile.gettempdir()))
        try:
            source = scratch / f"recording.{fmt}"
            source.write_bytes(audio)
            converted = scratch / "ref.wav"
            run_command(
                [
                    "ffmpeg",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-i",
                    str(source),
                    "-ar",
                    "24000",
                    "-ac",
                    "1",
                    "-c:a",
                    "pcm_s16le",
                    str(converted),
                ]
            )
            duration = float(probe_audio(converted)["duration"])
            if not RECORD_MIN_SECONDS <= duration <= RECORD_MAX_SECONDS:
                raise WorkflowError(
                    f"录音时长 {duration:.0f} 秒不符合要求：需要 15-60 秒清晰人声"
                )
            embedding = self.embedder.embed(converted)
            result = self._register(label, converted, embedding, enroll_cloud=enroll_cloud, source="录制")
            return result
        finally:
            shutil.rmtree(scratch, ignore_errors=True)

    def _register(
        self,
        label: str,
        ref_wav: Path,
        embedding: list[float],
        *,
        enroll_cloud: bool,
        source: str,
    ) -> dict[str, Any]:
        created = self.identities.add_identity(USER_FEED_KEY, USER_FEED_TITLE, label, embedding)
        identity_id = created["identity_id"]
        destination_dir = self._dir(identity_id)
        destination_dir.mkdir(parents=True, exist_ok=True)
        ref_destination = destination_dir / "ref.wav"
        shutil.copy2(ref_wav, ref_destination)
        entry: dict[str, Any] = {
            "kind": "local-clone",
            "voice": "",
            "ref_audio": str(ref_destination),
            "label": created["label"],
            "identity_label": created["label"],
        }
        if enroll_cloud:
            if not self.settings.preferences().get("voice_clone_authorized"):
                raise WorkflowError("注册云端克隆需要在设置里确认声音克隆授权")
            key = self.settings.get_key("qwen")
            if not key and not os.environ.get("DASHSCOPE_API_KEY"):
                raise WorkflowError("注册云端克隆需要千问 API Key")
            if key:
                os.environ.setdefault("DASHSCOPE_API_KEY", key)
            voice_id = enroll_qwen_voice(ref_destination, sanitize_voice_prefix(created["label"], 0))
            entry.update({"kind": "qwen-clone", "voice": voice_id})
        entry["label"] = f"{created['label']}（{source}）"
        self.voices.set_speaker_entry(USER_FEED_KEY, USER_FEED_TITLE, identity_id, entry)
        return {
            "identity_id": identity_id,
            "label": created["label"],
            "kind": entry["kind"],
            "voice": entry.get("voice", ""),
        }

    # -- import -------------------------------------------------------------

    def start_import(self, source_path: str, *, enroll_cloud: bool = False) -> dict[str, Any]:
        source = Path(source_path.strip().strip('"'))
        if not source.is_file():
            raise WorkflowError(f"音频文件不存在：{source}")
        task_id = uuid.uuid4().hex[:12]
        with self._lock:
            self._tasks[task_id] = {
                "status": "running",
                "progress": 0,
                "detail": "准备分析音频",
                "result": None,
                "updated_at": time.time(),
            }
        thread = threading.Thread(
            target=self._run_import,
            args=(task_id, source, enroll_cloud),
            daemon=True,
            name=f"voiceprint-import-{task_id}",
        )
        thread.start()
        return {"task_id": task_id}

    def import_task(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                raise WorkflowError("找不到该导入任务")
            return dict(task)

    def _task_update(self, task_id: str, **changes: Any) -> None:
        with self._lock:
            self._tasks[task_id].update(changes)
            self._tasks[task_id]["updated_at"] = time.time()

    def _split_chunks(self, source: Path, scratch: Path) -> list[Path]:
        analysis = run_command(
            [
                "ffmpeg",
                "-hide_banner",
                "-nostats",
                "-i",
                str(source),
                "-af",
                "silencedetect=noise=-35dB:d=0.6",
                "-f",
                "null",
                "-",
            ],
            capture=True,
        )
        stderr = analysis.stderr or ""
        starts = [float(value) for value in re.findall(r"silence_start: ([\d.]+)", stderr)]
        ends = [float(value) for value in re.findall(r"silence_end: ([\d.]+)", stderr)]
        duration = float(probe_audio(source)["duration"])
        ranges: list[tuple[float, float]] = []
        cursor = 0.0
        for index, silence_start in enumerate(starts):
            if silence_start - cursor >= 2.0:
                ranges.append((cursor, silence_start))
            if index < len(ends):
                cursor = max(cursor, ends[index])
        if duration - cursor >= 2.0:
            ranges.append((cursor, duration))
        chunks: list[Path] = []
        for start, end in ranges:
            if len(chunks) >= MAX_IMPORT_CHUNKS:
                break
            length = min(end - start, 40.0)
            if length < 2.0:
                continue
            chunk = scratch / f"chunk-{len(chunks):03d}.wav"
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
                    str(source),
                    "-t",
                    f"{length:.3f}",
                    "-ar",
                    "24000",
                    "-ac",
                    "1",
                    "-c:a",
                    "pcm_s16le",
                    str(chunk),
                ]
            )
            chunks.append(chunk)
        return chunks

    def _run_import(self, task_id: str, source: Path, enroll_cloud: bool) -> None:
        scratch = Path(tempfile.mkdtemp(prefix="voiceprint-import-", dir=tempfile.gettempdir()))
        try:
            duration = float(probe_audio(source)["duration"])
            if not IMPORT_MIN_SECONDS <= duration <= IMPORT_MAX_SECONDS:
                raise WorkflowError(
                    f"音频时长 {duration / 60:.0f} 分钟不符合要求：需要 3 分钟到 2 小时"
                )
            self._task_update(task_id, progress=10, detail="正在按静音切分语音")
            chunks = self._split_chunks(source, scratch)
            if not chunks:
                raise WorkflowError("没有检测到有效语音段；请确认音频里有人声")
            embeddings: list[tuple[int, float, list[float]]] = []
            for index, chunk in enumerate(chunks):
                weight = float(probe_audio(chunk)["duration"])
                embeddings.append((index, weight, self.embedder.embed(chunk)))
                self._task_update(
                    task_id,
                    progress=10 + int(70 * (index + 1) / len(chunks)),
                    detail=f"正在提取声纹 {index + 1}/{len(chunks)}",
                )
            clusters = merge_clusters(
                [
                    cluster
                    for cluster in cluster_embeddings(embeddings)
                    if cluster["weight"] >= 8.0
                ]
            )
            if not clusters:
                raise WorkflowError("未能聚类出稳定的声纹；音频可能过于嘈杂")
            created: list[dict[str, Any]] = []
            for position, cluster in enumerate(clusters, start=1):
                best_index = max(
                    cluster["members"], key=lambda idx: embeddings[idx][1]
                )
                best_chunk = chunks[best_index]
                ref = scratch / f"ref-{position}.wav"
                run_command(
                    [
                        "ffmpeg",
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-y",
                        "-i",
                        str(best_chunk),
                        "-t",
                        "20",
                        "-ar",
                        "24000",
                        "-ac",
                        "1",
                        "-c:a",
                        "pcm_s16le",
                        str(ref),
                    ]
                )
                label = f"导入声纹 {position}"
                result = self._register(
                    label,
                    ref,
                    cluster["center"],
                    enroll_cloud=enroll_cloud,
                    source="导入",
                )
                result["speech_seconds"] = round(cluster["weight"], 1)
                created.append(result)
                self._task_update(
                    task_id,
                    progress=80 + int(20 * position / len(clusters)),
                    detail=f"已登记声纹 {position}/{len(clusters)}",
                )
            self._task_update(
                task_id,
                status="completed",
                progress=100,
                detail=f"识别出 {len(created)} 个声纹",
                result={"count": len(created), "voiceprints": created},
            )
        except Exception as exc:
            self._task_update(task_id, status="failed", detail=str(exc))
        finally:
            shutil.rmtree(scratch, ignore_errors=True)

    # -- rename / speak / delete -------------------------------------------

    def rename(self, feed_key: str, identity_id: str, label: str) -> None:
        self.identities.rename_identity(feed_key, identity_id, label)
        entry = self.voices.speaker_entry(feed_key, identity_id)
        if entry:
            source_note = "导入" if "（导入）" in str(entry.get("label", "")) else "录制" if "（录制）" in str(entry.get("label", "")) else ""
            entry["label"] = f"{label}（{source_note}）" if source_note else label
            entry["identity_label"] = label
            self.voices.set_speaker_entry(feed_key, USER_FEED_TITLE if feed_key == USER_FEED_KEY else "", identity_id, entry)

    def reference_url(self, feed_key: str, identity_id: str) -> dict[str, Any]:
        destination = self._dir(identity_id) / "ref.wav"
        if not destination.is_file():
            entry = self.voices.speaker_entry(feed_key, identity_id)
            source = Path(str(entry.get("ref_audio", ""))) if entry else None
            if source is None or not source.is_file():
                raise WorkflowError("该声纹没有参考音频")
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
        return {"url": f"/voiceprints-media/{identity_id}/ref.wav"}

    def speak(self, feed_key: str, identity_id: str, text: str) -> dict[str, Any]:
        text = text.strip()
        if not text or len(text) > 300:
            raise WorkflowError("请输入 300 字以内的试听内容")
        entry = self.voices.speaker_entry(feed_key, identity_id)
        if not entry or not entry.get("kind"):
            raise WorkflowError("该声纹还没有可合成的声线（节目身份需先在一期节目里固定声线）")
        destination_dir = self._dir(identity_id)
        destination_dir.mkdir(parents=True, exist_ok=True)
        destination = destination_dir / "preview.wav"
        kind = entry["kind"]
        if kind == "qwen-clone":
            key = self.settings.get_key("qwen")
            if key:
                os.environ.setdefault("DASHSCOPE_API_KEY", key)
            _synthesize_qwen_vc(text, str(entry["voice"]), destination)
        elif kind == "local-clone":
            ref = Path(str(entry.get("ref_audio", "")))
            if not ref.is_file():
                raise WorkflowError("本机克隆参考音频不存在")
            synthesize_local_clone(text, ref, destination, server=LOCAL_TTS_SERVER)
        elif kind == "system":
            key = self.settings.get_key("qwen")
            if key:
                os.environ.setdefault("DASHSCOPE_API_KEY", key)
            response = _http_json(
                "POST",
                f"{_dashscope_base_url()}/services/audio/tts/SpeechSynthesizer",
                payload={
                    "model": os.environ.get("PODCAST_TTS_MODEL", "qwen-audio-3.0-tts-plus"),
                    "input": {
                        "text": text,
                        "voice": str(entry["voice"]),
                        "format": "wav",
                        "sample_rate": 48000,
                        "language_hints": ["zh"],
                        "instruction": "普通话播客口吻，自然亲切的中等语速。不模仿特定真人身份。",
                        "enable_aigc_tag": True,
                    },
                },
                timeout=120,
            )
            from .pipeline import _download_to

            _download_to(str(response["output"]["audio"]["url"]), destination)
        else:
            raise WorkflowError("无效的声线类型")
        return {"url": f"/voiceprints-media/{identity_id}/preview.wav"}

    def delete(self, feed_key: str, identity_id: str) -> None:
        if feed_key != USER_FEED_KEY:
            raise WorkflowError("只能删除自己创建的声纹；节目声纹会随节目自动维护")
        self.identities.delete_identity(feed_key, identity_id)
        self.voices.delete_speaker_entry(feed_key, identity_id)
        shutil.rmtree(self._dir(identity_id), ignore_errors=True)
