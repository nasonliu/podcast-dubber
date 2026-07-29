"""Podcast creator pipeline: topic -> research -> script -> notes -> synthesize -> produce.

Reuses the dubbing app's secrets (qwen/deepseek), voice stores (system,
cloud-clone, local-clone) and ffmpeg helpers, but keeps its own job type,
state file (create.json) and registry so the dubbing pipeline is untouched.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable

from .core import (
    JobPaths,
    WorkflowError,
    atomic_write_json,
    probe_audio,
    read_json,
    require_command,
    run_command,
    validate_job_id,
)
from .pipeline import (
    _dashscope_base_url,
    _deepseek_json,
    _download_to,
    _emit_progress,
    _http_json,
    _synthesize_qwen_vc,
    _valid_qwen_voice,
    now_iso,
)
from .settings import SettingsStore
from .voices import LOCAL_TTS_SERVER, SpeakerVoiceStore, synthesize_local_clone

ProgressCallback = Callable[[dict[str, Any]], None]

CREATE_STAGES = {
    "research": "搜集资料",
    "script": "撰写稿件",
    "notes": "生成简介",
    "synthesize": "语音合成",
    "produce": "制作成片",
}
CREATE_STAGE_RANGES = {
    "research": (5, 20),
    "script": (20, 45),
    "notes": (45, 55),
    "synthesize": (55, 85),
    "produce": (85, 100),
}
CHARS_PER_MINUTE = 250
FORMATS = {"solo", "dialogue"}
REQUIRED_ROLES = {"solo": ("host",), "dialogue": ("host", "guest")}


def _slug(text: str, limit: int = 20) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:limit].strip("-") or "episode"


# ---------------------------------------------------------------------------
# Job state helpers


def init_create_job(root: Path, job_id: str, request: dict[str, Any]) -> JobPaths:
    validate_job_id(job_id)
    paths = JobPaths(root.resolve(), job_id)
    paths.work.mkdir(parents=True, exist_ok=False)
    paths.output.mkdir(parents=True, exist_ok=True)
    atomic_write_json(
        paths.work / "create.json",
        {
            "schema_version": 1,
            "kind": "create",
            "job_id": job_id,
            "created_at": now_iso(),
            "request": request,
            "status": {"initialized_at": now_iso()},
        },
    )
    return paths


def _load_state(paths: JobPaths) -> dict[str, Any]:
    return read_json(paths.work / "create.json")


def _save_state(paths: JobPaths, state: dict[str, Any]) -> None:
    atomic_write_json(paths.work / "create.json", state)


def _mark_stage(paths: JobPaths, stage: str) -> None:
    state = _load_state(paths)
    state.setdefault("status", {})[f"{stage}_at"] = now_iso()
    _save_state(paths, state)


# ---------------------------------------------------------------------------
# Research (qwen web search)


def research(
    paths: JobPaths,
    *,
    topic: str,
    reference_text: str = "",
    search_enabled: bool = True,
    progress_callback: ProgressCallback | None = None,
) -> dict[str, Any]:
    state = _load_state(paths)
    if (paths.work / "research.json").is_file():
        return read_json(paths.work / "research.json")
    _emit_progress(progress_callback, "research", 0, 2, "正在让千问联网搜集资料")
    user = f"播客主题：{topic}\n"
    if reference_text:
        user += f"\n主播提供的参考材料（优先采信）：\n{reference_text[:12000]}\n"
    user += (
        "\n请输出：1) 8-12 条可靠的事实要点（每条一句话，尽量给出来源角标）；"
        "2) 3 个适合做成播客的切入角度；3) 需要谨慎表述或有争议的点。"
    )
    parameters: dict[str, Any] = {
        "result_format": "message",
        "temperature": 0.4,
        "top_p": 0.8,
    }
    if search_enabled:
        parameters["enable_search"] = True
        parameters["search_options"] = {
            "search_strategy": "turbo",
            "forced_search": True,
            "enable_source": True,
            "enable_citation": True,
        }
    response = _http_json(
        "POST",
        f"{_dashscope_base_url()}/services/aigc/text-generation/generation",
        payload={
            "model": "qwen-plus",
            "input": {
                "messages": [
                    {
                        "role": "system",
                        "content": "你是中文播客的资料研究员。只输出可核查的事实与清晰的角度建议，"
                        "不编造数据和引语；无法核实的说法要明确标注。",
                    },
                    {"role": "user", "content": user},
                ]
            },
            "parameters": parameters,
        },
        timeout=180,
    )
    output = response.get("output", {})
    content = output.get("choices", [{}])[0].get("message", {}).get("content")
    if isinstance(content, list):
        content = "".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
    if not isinstance(content, str) or not content.strip():
        raise WorkflowError("千问资料搜集没有返回内容")
    search_info = output.get("search_info") or {}
    sources = [
        {
            "title": str(item.get("title", "")),
            "url": str(item.get("url", "")),
            "site_name": str(item.get("site_name", "")),
        }
        for item in search_info.get("search_results", [])[:20]
        if isinstance(item, dict)
    ]
    if search_enabled and not sources:
        _emit_progress(
            progress_callback,
            "research",
            1,
            2,
            "联网搜索未返回来源（可能触发限流），已改用模型自身知识",
        )
    result = {
        "summary": content.strip(),
        "sources": sources,
        "search_used": bool(sources),
        "created_at": now_iso(),
    }
    atomic_write_json(paths.work / "research.json", result)
    _mark_stage(paths, "research")
    _emit_progress(
        progress_callback,
        "research",
        2,
        2,
        f"资料整理完成 · {len(sources)} 条来源" if sources else "资料整理完成（模型知识）",
    )
    return result


# ---------------------------------------------------------------------------
# Script writing


def _script_prompt(fmt: str) -> str:
    shape = (
        "这是一档单人讲座式播客，唯一角色 id 是 host。"
        if fmt == "solo"
        else "这是一档双人对话播客，角色 id 是 host（主播）和 guest（嘉宾），两人有来有往。"
    )
    return (
        "你是资深中文播客主编剧。" + shape +
        "按用户给的主题、资料和本章大纲，撰写一整期播客中【一章】的台词。要求："
        "1) 活人感：口语短句、自然语气词、允许停顿和即兴感；不要书面腔、不要新闻播报腔、不要列表腔。"
        "2) 对谈要有真实的互动：接话、追问、打断、赞同或反驳，偶尔用（笑）（停顿）等简短标注。"
        "3) 事实以给定资料为准，不要编造具体数字、人名和引语；拿不准的内容不要讲死。"
        "4) 只写本章台词：直接进入内容，不要复述章节标题；只有第一章可以有简短自然的开场，"
        "只有最后一章需要有收束感的结尾；其他章节开头要与上一章结尾自然衔接（用户会给上一章末尾）。"
        "5) 本章如果有特别适合做片头亮点的金句片段，标 highlight=true（最多 1 个）。"
        "6) 每段 1-3 句话（30-90 字），情绪有起伏；emotion/tone/voice_affect 用简短中文写给配音的表演指令。"
        "必须只返回一个 JSON 对象：{\"segments\": [{\"speaker\": 角色id, "
        "\"text\": 中文台词, \"emotion\": \"\", \"tone\": \"\", \"voice_affect\": \"\", \"highlight\": false}]}。"
        "不得输出 JSON 以外的任何内容，字数必须达到用户给定的本章字数要求。"
    )


def validate_script(data: Any, fmt: str, target_chars: int, *, min_segments: int = 4) -> dict[str, Any]:
    """Normalize and validate the LLM script; raises WorkflowError on hard failures."""
    if not isinstance(data, dict):
        raise WorkflowError("稿件不是 JSON 对象")
    segments_in = data.get("segments")
    if not isinstance(segments_in, list) or not segments_in:
        raise WorkflowError("稿件缺少 segments")
    allowed = set(REQUIRED_ROLES[fmt])
    title = str(data.get("title", "")).strip() or "未命名节目"
    segments: list[dict[str, Any]] = []
    total_chars = 0
    for index, item in enumerate(segments_in, start=1):
        if not isinstance(item, dict):
            raise WorkflowError(f"稿件第 {index} 段不是对象")
        speaker = str(item.get("speaker", "")).strip()
        if speaker not in allowed:
            raise WorkflowError(f"稿件第 {index} 段包含未配置声纹的角色：{speaker or '空'}")
        text = str(item.get("text", "")).strip()
        if not text:
            continue
        total_chars += len(text)
        segments.append(
            {
                "id": f"seg-{len(segments) + 1:04d}",
                "speaker": speaker,
                "text": text,
                "emotion": str(item.get("emotion", "自然")).strip() or "自然",
                "tone": str(item.get("tone", "亲切")).strip() or "亲切",
                "voice_affect": str(item.get("voice_affect", "自然")).strip() or "自然",
                "highlight": item.get("highlight") is True,
            }
        )
    if len(segments) < min_segments:
        raise WorkflowError("稿件段落太少，无法成片")
    if not 0.35 * target_chars <= total_chars <= 2.5 * target_chars:
        raise WorkflowError(f"稿件长度（{total_chars} 字）与目标时长（约 {target_chars} 字）差距过大")
    if fmt == "dialogue" and len({s["speaker"] for s in segments}) < 2:
        raise WorkflowError("对谈稿件里只有一个角色在说话")
    return {"title": title, "segments": segments, "total_chars": total_chars}


def _chat_json(
    provider: str,
    model: str | None,
    system_prompt: str,
    user: str,
    *,
    temperature: float = 0.7,
    max_tokens: int = 8192,
) -> str:
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user},
    ]
    if provider == "qwen":
        response = _http_json(
            "POST",
            f"{_dashscope_base_url()}/services/aigc/text-generation/generation",
            payload={
                "model": model or "qwen-plus",
                "input": {"messages": messages},
                "parameters": {
                    "result_format": "message",
                    "response_format": {"type": "json_object"},
                    "temperature": temperature,
                    "top_p": 0.8,
                },
            },
            timeout=300,
        )
        content = response.get("output", {}).get("choices", [{}])[0].get("message", {}).get("content")
    else:
        response = _deepseek_json(
            {
                "model": model or "deepseek-v4-flash",
                "messages": messages,
                "response_format": {"type": "json_object"},
                "thinking": {"type": "disabled"},
                "temperature": temperature,
                "max_tokens": max_tokens,
                "stream": False,
            },
            timeout=300,
        )
        content = response.get("choices", [{}])[0].get("message", {}).get("content")
    if isinstance(content, list):
        content = "".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
    if not isinstance(content, str) or not content.strip():
        raise WorkflowError(f"{provider} 没有返回内容")
    return content


def script(
    paths: JobPaths,
    research_result: dict[str, Any],
    *,
    topic: str,
    fmt: str,
    target_minutes: float,
    style_prompt: str = "",
    provider: str = "deepseek",
    model: str | None = None,
    progress_callback: ProgressCallback | None = None,
) -> dict[str, Any]:
    if (paths.work / "script.json").is_file():
        return read_json(paths.work / "script.json")
    target_chars = int(target_minutes * CHARS_PER_MINUTE)
    chapter_count = max(2, int(round(target_minutes)))
    provider_name = "千问" if provider == "qwen" else "DeepSeek"

    _emit_progress(progress_callback, "script", 0, chapter_count + 1, f"{provider_name} 正在策划节目大纲")
    outline_system = (
        "你是中文播客主编。为节目设计大纲。必须只返回一个 JSON 对象："
        "{\"title\": 吸引人的节目标题, \"chapters\": [{\"title\": 章节名, \"goal\": 这一章要讲的重点（一句话）}]}。"
        f"章节数量必须正好是 {chapter_count} 个，第一章用来开场破冰，最后一章是总结收尾。"
    )
    outline_user = json.dumps(
        {
            "topic": topic,
            "format": "单人讲座" if fmt == "solo" else "双人对谈",
            "chapters_required": chapter_count,
            "research": str(research_result.get("summary", ""))[:8000],
        },
        ensure_ascii=False,
    )
    outline: dict[str, Any] | None = None
    last_error: Exception | None = None
    for _ in (1, 2):
        try:
            content = _chat_json(provider, model, outline_system, outline_user, temperature=0.5)
            data = json.loads(content)
            chapters = [
                {"title": str(c.get("title", "")).strip()[:40], "goal": str(c.get("goal", "")).strip()[:120]}
                for c in data.get("chapters", [])
                if isinstance(c, dict) and str(c.get("title", "")).strip()
            ]
            if len(chapters) < 2:
                raise WorkflowError("大纲章节太少")
            outline = {"title": str(data.get("title", "")).strip() or "未命名节目", "chapters": chapters}
            break
        except (WorkflowError, json.JSONDecodeError, KeyError) as exc:
            last_error = exc
    if outline is None:
        raise WorkflowError(f"大纲生成失败：{last_error}")

    segments: list[dict[str, Any]] = []
    chapter_chars = max(200, target_chars // len(outline["chapters"]))
    for index, chapter in enumerate(outline["chapters"], start=1):
        _emit_progress(
            progress_callback,
            "script",
            index,
            chapter_count + 1,
            f"{provider_name} 正在撰写第 {index}/{len(outline['chapters'])} 章：{chapter['title']}",
        )
        chapter_user = json.dumps(
            {
                "topic": topic,
                "episode_title": outline["title"],
                "chapter_index": index,
                "chapter_count": len(outline["chapters"]),
                "chapter_title": chapter["title"],
                "chapter_goal": chapter["goal"],
                "chapter_chars": chapter_chars,
                "length_requirement": f"本章台词总字数必须接近 {chapter_chars} 字（不少于其 90%），这是硬性要求。",
                "style_requirements": style_prompt or "自然亲切，像朋友聊天",
                "research": str(research_result.get("summary", ""))[:6000],
                "previous_tail": segments[-1]["text"][:60] if segments else "",
            },
            ensure_ascii=False,
        )
        chapter_result = None
        for _ in (1, 2):
            try:
                content = _chat_json(provider, model, _script_prompt(fmt), chapter_user)
                data = json.loads(content)
                chapter_result = validate_script(
                    {"title": outline["title"], "segments": data.get("segments")},
                    fmt,
                    chapter_chars,
                    min_segments=2,
                )
                break
            except (WorkflowError, json.JSONDecodeError) as exc:
                last_error = exc
                chapter_user += "\n\n上一次输出不合格，请严格按字数与格式要求重新输出完整 JSON。"
        if chapter_result is None:
            raise WorkflowError(f"第 {index} 章稿件生成失败：{last_error}")
        segments.extend(chapter_result["segments"])

    total_chars = sum(len(seg["text"]) for seg in segments)
    for position, seg in enumerate(segments, start=1):
        seg["id"] = f"seg-{position:04d}"
    highlight_budget = 2
    for seg in segments:
        if seg.get("highlight") and highlight_budget > 0:
            highlight_budget -= 1
        elif seg.get("highlight"):
            seg["highlight"] = False
    result = {"title": outline["title"], "segments": segments, "total_chars": total_chars}
    atomic_write_json(paths.work / "script.json", result)
    _mark_stage(paths, "script")
    _emit_progress(
        progress_callback,
        "script",
        chapter_count + 1,
        chapter_count + 1,
        f"稿件完成：《{result['title']}》· {len(result['segments'])} 段约 {result['total_chars']} 字",
    )
    return result


# ---------------------------------------------------------------------------
# Show notes


def notes(
    paths: JobPaths,
    script_result: dict[str, Any],
    research_result: dict[str, Any],
    *,
    provider: str = "deepseek",
    model: str | None = None,
    progress_callback: ProgressCallback | None = None,
) -> dict[str, Any]:
    if (paths.work / "notes.json").is_file():
        return read_json(paths.work / "notes.json")
    _emit_progress(progress_callback, "notes", 0, 1, "正在生成简介与 show notes")
    outline = "；".join(
        f"{seg['id']}:{seg['text'][:18]}" for seg in script_result["segments"][:: max(1, len(script_result["segments"]) // 12)]
    )
    user = json.dumps(
        {
            "title": script_result["title"],
            "outline": outline,
            "segment_count": len(script_result["segments"]),
            "sources": research_result.get("sources", [])[:10],
        },
        ensure_ascii=False,
    )
    system = (
        "你是中文播客运营编辑。根据节目稿件梗概和资料来源，产出发布文案。"
        "必须只返回一个 JSON 对象：{\"description\": 120字以内的节目简介, "
        "\"show_notes\": Markdown 格式的本期要点（3-6 条，不要章节、不要来源）, "
        "\"chapters\": [{\"segment_id\": \"seg-XXXX\", \"title\": \"章节名\"}]（挑 3-6 个关键节点）, "
        "\"tags\": [3-6 个标签]}。"
    )
    last_error: Exception | None = None
    for _ in (1, 2):
        try:
            content = _chat_json(provider, model, system, user, temperature=0.5, max_tokens=4096)
            data = json.loads(content)
            if not isinstance(data, dict) or not str(data.get("description", "")).strip():
                raise WorkflowError("简介生成结果无效")
            chapters = [
                {"segment_id": str(c.get("segment_id", "")), "title": str(c.get("title", ""))[:40]}
                for c in data.get("chapters", [])
                if isinstance(c, dict) and re.fullmatch(r"seg-\d{4}", str(c.get("segment_id", "")))
            ]
            result = {
                "description": str(data["description"]).strip(),
                "show_notes": str(data.get("show_notes", "")).strip(),
                "chapters": chapters,
                "tags": [str(t)[:20] for t in data.get("tags", [])][:8],
            }
            break
        except (WorkflowError, json.JSONDecodeError, KeyError) as exc:
            last_error = exc
    else:
        raise WorkflowError(f"简介生成失败：{last_error}")
    atomic_write_json(paths.work / "notes.json", result)
    _mark_stage(paths, "notes")
    _emit_progress(progress_callback, "notes", 1, 1, "简介与 show notes 已生成")
    return result


# ---------------------------------------------------------------------------
# Voice validation and synthesis


def validate_role_voices(
    role_voices: Any,
    fmt: str,
    *,
    clone_authorized: bool,
) -> dict[str, dict[str, Any]]:
    if not isinstance(role_voices, dict):
        raise WorkflowError("请为每个角色选择声纹")
    required = REQUIRED_ROLES[fmt]
    result: dict[str, dict[str, Any]] = {}
    for role in required:
        entry = role_voices.get(role)
        if not isinstance(entry, dict):
            raise WorkflowError(f"缺少角色 {role} 的声纹配置")
        kind = str(entry.get("kind", ""))
        if kind == "system":
            voice = str(entry.get("voice", ""))
            if not _valid_qwen_voice(voice):
                raise WorkflowError(f"角色 {role} 的系统声线无效")
            result[role] = {"kind": "system", "voice": voice}
        elif kind == "qwen-clone":
            if not clone_authorized:
                raise WorkflowError("使用克隆声纹需要确认拥有说话人授权")
            voice = str(entry.get("voice", ""))
            if not voice:
                raise WorkflowError(f"角色 {role} 的克隆音色 ID 为空")
            result[role] = {"kind": "qwen-clone", "voice": voice}
        elif kind == "local-clone":
            if not clone_authorized:
                raise WorkflowError("使用克隆声纹需要确认拥有说话人授权")
            ref = str(entry.get("ref_audio", ""))
            if not ref or not Path(ref).is_file():
                raise WorkflowError(f"角色 {role} 的本机克隆参考音频不存在")
            result[role] = {"kind": "local-clone", "ref_audio": ref}
        else:
            raise WorkflowError(f"角色 {role} 的声纹类型无效：{kind}")
    return result


def synthesize_script(
    paths: JobPaths,
    script_result: dict[str, Any],
    role_voices: dict[str, dict[str, Any]],
    *,
    speech_rate: float = 1.0,
    progress_callback: ProgressCallback | None = None,
) -> int:
    segments = script_result["segments"]
    paths.tts_dir.mkdir(parents=True, exist_ok=True)
    generated = 0
    for index, segment in enumerate(segments, start=1):
        destination = paths.tts_dir / f"{segment['id']}.wav"
        if destination.is_file():
            try:
                probe_audio(destination)
                _emit_progress(
                    progress_callback,
                    "synthesize",
                    index,
                    len(segments),
                    f"语音合成 {index}/{len(segments)} · 复用已有片段",
                )
                continue
            except WorkflowError:
                destination.unlink()
        entry = role_voices[segment["speaker"]]
        text = segment["text"]
        if entry["kind"] == "qwen-clone":
            _synthesize_qwen_vc(text, entry["voice"], destination)
        elif entry["kind"] == "local-clone":
            synthesize_local_clone(text, Path(entry["ref_audio"]), destination, server=LOCAL_TTS_SERVER)
        else:
            instruction = (
                f"普通话播客口吻；音色状态：{segment['voice_affect']}; "
                f"语气：{segment['tone']}; 情绪：{segment['emotion']}; "
                "全片统一使用自然的中等语速，不因情绪、句长或角色改变语速；"
                "句内短停顿、句末自然停顿；保留语义重音。不模仿特定真人身份。"
            )
            response = _http_json(
                "POST",
                f"{_dashscope_base_url()}/services/audio/tts/SpeechSynthesizer",
                payload={
                    "model": os.environ.get("PODCAST_TTS_MODEL", "qwen-audio-3.0-tts-plus"),
                    "input": {
                        "text": text,
                        "voice": entry["voice"],
                        "format": "wav",
                        "sample_rate": 48000,
                        "rate": float(speech_rate),
                        "language_hints": ["zh"],
                        "instruction": instruction,
                        "enable_aigc_tag": True,
                    },
                },
                timeout=180,
            )
            try:
                audio_url = str(response["output"]["audio"]["url"])
            except (KeyError, TypeError) as exc:
                raise WorkflowError(f"Qwen TTS response did not contain an audio URL: {response}") from exc
            _download_to(audio_url, destination)
        generated += 1
        _emit_progress(
            progress_callback,
            "synthesize",
            index,
            len(segments),
            f"语音合成 {index}/{len(segments)} 段",
        )
    _mark_stage(paths, "synthesize")
    return generated


# ---------------------------------------------------------------------------
# Production (assemble, music, loudness, notes, disclosure)


def _music_bed(source: Path, destination: Path, *, max_seconds: float) -> Path:
    """Convert a user music file to a trimmed, faded 48k stereo bed."""
    run_command(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(source),
            "-t",
            f"{max_seconds:.3f}",
            "-af",
            f"volume=0.55,afade=t=in:st=0:d=1.2,afade=t=out:st={max(0.0, max_seconds - 2.5):.3f}:d=2.5",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-c:a",
            "pcm_s16le",
            str(destination),
        ]
    )
    return destination


def plan_sequence(
    script_result: dict[str, Any],
    tts_dir: Path,
    *,
    intro_music: Path | None = None,
    outro_music: Path | None = None,
    teaser: bool = True,
) -> list[dict[str, Any]]:
    """Build the ordered part list (music/wav/gap) for the final episode."""
    parts: list[dict[str, Any]] = []
    if intro_music:
        parts.append({"kind": "music", "path": intro_music})
    highlights = [s for s in script_result["segments"] if s.get("highlight")][:2]
    if teaser and highlights:
        for seg in highlights:
            parts.append({"kind": "wav", "path": tts_dir / f"{seg['id']}.wav", "id": seg["id"]})
        parts.append({"kind": "gap", "seconds": 0.8})
    for seg in script_result["segments"]:
        parts.append({"kind": "wav", "path": tts_dir / f"{seg['id']}.wav", "id": seg["id"]})
        parts.append({"kind": "gap", "seconds": 0.35})
    if outro_music:
        parts[-1] = {"kind": "gap", "seconds": 1.0}
        parts.append({"kind": "music", "path": outro_music})
    else:
        parts.pop()
    return parts


def _render_sequence(paths: JobPaths, parts: list[dict[str, Any]], output: Path) -> None:
    """Render music/wav/gap parts into one wav, batching ffmpeg inputs (Windows cmdline cap)."""
    prepared_dir = paths.work / "produce"
    prepared_dir.mkdir(parents=True, exist_ok=True)
    prepared: list[dict[str, Any]] = []
    for part in parts:
        if part["kind"] == "music":
            bed = prepared_dir / f"music-{len(prepared):03d}.wav"
            if not bed.is_file():
                _music_bed(Path(part["path"]), bed, max_seconds=9.0)
            prepared.append({"kind": "wav", "path": bed})
        else:
            prepared.append(part)

    batch_size = 64
    chunks: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    wav_count = 0
    for part in prepared:
        if part["kind"] == "wav" and wav_count >= batch_size:
            chunks.append(current)
            current = []
            wav_count = 0
        current.append(part)
        if part["kind"] == "wav":
            wav_count += 1
    if current:
        chunks.append(current)

    script_file = prepared_dir / "sequence.ffscript"
    intermediates: list[Path] = []
    for batch_index, chunk in enumerate(chunks):
        filters: list[str] = []
        labels: list[str] = []
        inputs: list[Path] = []
        for part in chunk:
            if part["kind"] == "gap":
                label = f"g{len(labels)}"
                filters.append(f"anullsrc=r=48000:cl=stereo:d={float(part['seconds']):.3f}[{label}]")
                labels.append(f"[{label}]")
            else:
                labels.append(f"[{len(inputs)}:a]")
                inputs.append(Path(part["path"]))
        filters.append("".join(labels) + f"concat=n={len(labels)}:v=0:a=1[mix]")
        script_file.write_text(";\n".join(filters) + "\n", encoding="utf-8")
        args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
        for item in inputs:
            args.extend(["-i", str(item)])
        args.extend(
            [
                "-filter_complex_script",
                str(script_file),
                "-map",
                "[mix]",
                "-ar",
                "48000",
                "-ac",
                "2",
                "-c:a",
                "pcm_s16le",
            ]
        )
        if len(chunks) == 1:
            args.append(str(output))
            run_command(args)
            return
        part_out = prepared_dir / f"part-{batch_index:03d}.wav"
        args.append(str(part_out))
        run_command(args)
        intermediates.append(part_out)

    list_file = prepared_dir / "sequence.concat.txt"
    list_file.write_text("".join(f"file '{p.name}'\n" for p in intermediates), encoding="utf-8")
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
            str(output),
        ]
    )
    for item in intermediates:
        item.unlink(missing_ok=True)


def _loudnorm_two_pass(source: Path, destination: Path, *, target_lufs: float = -16.0, true_peak_db: float = -1.5) -> None:
    target = f"I={target_lufs:.1f}:LRA=7.0:TP={true_peak_db:.1f}"
    analysis = run_command(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostats",
            "-i",
            str(source),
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
        raise WorkflowError("FFmpeg 未返回响度分析结果")
    measured = json.loads(reports[-1])
    second_pass = (
        f"loudnorm={target}:"
        f"measured_I={float(measured['input_i']):.2f}:"
        f"measured_TP={float(measured['input_tp']):.2f}:"
        f"measured_LRA={float(measured['input_lra']):.2f}:"
        f"measured_thresh={float(measured['input_thresh']):.2f}:"
        f"offset={float(measured['target_offset']):.2f}:linear=true:print_format=summary"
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
                "-i",
                str(source),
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
        os.replace(temporary, destination)
    finally:
        if temporary.exists():
            temporary.unlink()


def _chapter_times(script_result: dict[str, Any], tts_dir: Path) -> dict[str, float]:
    times: dict[str, float] = {}
    cursor = 0.0
    for seg in script_result["segments"]:
        times[seg["id"]] = cursor
        try:
            duration = float(probe_audio(tts_dir / f"{seg['id']}.wav")["duration"])
        except WorkflowError:
            duration = 0.0
        cursor += duration + 0.35
    return times


def _fmt_timestamp(seconds: float) -> str:
    total = int(round(seconds))
    return f"{total // 3600:02d}:{(total % 3600) // 60:02d}:{total % 60:02d}"


def produce(
    paths: JobPaths,
    script_result: dict[str, Any],
    notes_result: dict[str, Any],
    *,
    intro_music: str = "",
    outro_music: str = "",
    teaser: bool = True,
    progress_callback: ProgressCallback | None = None,
) -> tuple[Path, Path]:
    require_command("ffmpeg")
    intro = Path(intro_music) if intro_music else None
    outro = Path(outro_music) if outro_music else None
    parts = plan_sequence(
        script_result,
        paths.tts_dir,
        intro_music=intro,
        outro_music=outro,
        teaser=teaser,
    )
    _emit_progress(progress_callback, "produce", 0, 4, "正在拼接节目结构")
    body = paths.work / "episode-body.wav"
    _render_sequence(paths, parts, body)
    _emit_progress(progress_callback, "produce", 1, 4, "两遍扫描并统一节目响度到 -16 LUFS")
    normalized = paths.work / "episode-normalized.wav"
    _loudnorm_two_pass(body, normalized)
    _emit_progress(progress_callback, "produce", 2, 4, "正在编码 MP3 并写入元数据")
    title = script_result["title"]
    mp3 = paths.output / "episode.mp3"
    temporary = mp3.with_suffix(".tmp.mp3")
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
                str(normalized),
                "-c:a",
                "libmp3lame",
                "-b:a",
                "160k",
                "-metadata",
                f"title={title}",
                "-metadata",
                "artist=回声译制台 · AI 创作",
                "-metadata",
                "comment=本节目由 AI 生成（资料、稿件与语音合成）",
                str(temporary),
            ]
        )
        os.replace(temporary, mp3)
    finally:
        if temporary.exists():
            temporary.unlink()

    times = _chapter_times(script_result, paths.tts_dir)
    chapter_lines = []
    valid_ids = set(times)
    for chapter in notes_result.get("chapters", []):
        seg_id = chapter["segment_id"]
        if seg_id in valid_ids:
            chapter_lines.append(f"- `{_fmt_timestamp(times[seg_id])}` {chapter['title']}")
    research_sources: list[dict[str, Any]] = []
    research_file = paths.work / "research.json"
    if research_file.is_file():
        research_sources = read_json(research_file).get("sources", [])
    source_lines = [
        f"- [{item['title'] or item['url']}]({item['url']})"
        + (f"（{item['site_name']}）" if item.get("site_name") else "")
        for item in research_sources
        if item.get("url")
    ]
    shownotes = paths.output / "shownotes.md"
    shownotes.write_text(
        f"# {title}\n\n{notes_result.get('description', '')}\n\n"
        f"## 本期要点\n\n{notes_result.get('show_notes', '')}\n\n"
        + ("## 章节\n\n" + "\n".join(chapter_lines) + "\n\n" if chapter_lines else "")
        + ("## 资料来源\n\n" + "\n".join(source_lines) + "\n\n" if source_lines else "")
        + ("## 标签\n\n" + " · ".join(notes_result.get("tags", [])) + "\n\n" if notes_result.get("tags") else "")
        + "---\n本节目由 AI 生成（资料搜集、稿件撰写与语音合成）；发布前请人工核对事实。\n",
        encoding="utf-8",
    )
    (paths.output / "DISCLOSURE.txt").write_text(
        "本节目由 AI 生成（资料搜集、稿件撰写与语音合成）。"
        "如使用了克隆音色，均已获得说话人明确授权，仅限个人使用。\n",
        encoding="utf-8",
    )
    _mark_stage(paths, "produce")
    _emit_progress(progress_callback, "produce", 4, 4, "成片与 show notes 已完成")
    return mp3, shownotes


# ---------------------------------------------------------------------------
# Registry (mirrors the dubbing JobRegistry shape so the UI renders uniformly)


class CreatorRegistry:
    def __init__(
        self,
        root: Path,
        settings: SettingsStore | None = None,
        pipeline_lock: threading.Lock | None = None,
    ):
        self.root = root.resolve()
        self.settings = settings or SettingsStore(self.root)
        self.voices = SpeakerVoiceStore(self.root)
        self._jobs: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()
        self._pipeline_lock = pipeline_lock or threading.Lock()

    # -- state helpers -------------------------------------------------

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
        if stage not in CREATE_STAGES:
            return
        now = time.time()
        current = max(0, int(update.get("current") or 0))
        raw_total = update.get("total")
        total = max(0, int(raw_total)) if raw_total is not None else None
        if total is not None:
            current = min(current, total)
        with self._lock:
            state = self._jobs[job_id]
            detail = {
                "stage": stage,
                "label": CREATE_STAGES[stage],
                "current": current,
                "total": total,
                "unit": str(update.get("unit") or "步"),
                "detail": str(update.get("detail") or CREATE_STAGES[stage]),
                "last_activity_at": now,
                "rate_per_minute": None,
                "eta_seconds": None,
            }
            state["stage_progress"] = detail
            if total:
                start, end = CREATE_STAGE_RANGES[stage]
                fraction = current / total
                computed = min(end - 1, int(start + fraction * max(1, end - start - 1)))
                state["progress"] = max(int(state.get("progress", 0)), computed)
            state["message"] = detail["detail"]
            state["events"].append({"time": now, "message": detail["detail"], "progress": state.get("progress", 0)})
            state["events"] = state["events"][-80:]
            state["updated_at"] = now

    # -- payload validation ---------------------------------------------

    def _validate_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        topic = str(payload.get("topic", "")).strip()
        if not topic or len(topic) > 500:
            raise WorkflowError("请输入 500 字以内的节目主题")
        fmt = str(payload.get("format", "solo"))
        if fmt not in FORMATS:
            raise WorkflowError("无效的节目形式")
        try:
            target_minutes = float(payload.get("target_minutes", 10))
        except (TypeError, ValueError) as exc:
            raise WorkflowError("目标时长必须是数字") from exc
        if not 2 <= target_minutes <= 120:
            raise WorkflowError("目标时长必须在 2 到 120 分钟之间")
        style_prompt = str(payload.get("style_prompt", "")).strip()[:1000]
        reference_text = str(payload.get("reference_text", "")).strip()[:20000]
        search_enabled = payload.get("search", True) is True
        script_provider = str(payload.get("script_provider", "deepseek"))
        if script_provider not in {"deepseek", "qwen"}:
            raise WorkflowError("无效的写稿模型供应商")
        if payload.get("rights_confirmed") is not True:
            raise WorkflowError("开始前必须确认内容为原创且你有权制作")
        clone_authorized = payload.get("voice_clone_authorized") is True or bool(
            self.settings.preferences().get("voice_clone_authorized")
        )
        role_voices = validate_role_voices(
            payload.get("role_voices"), fmt, clone_authorized=clone_authorized
        )
        intro_music = str(payload.get("intro_music", "")).strip()
        outro_music = str(payload.get("outro_music", "")).strip()
        for label, value in (("开场", intro_music), ("结尾", outro_music)):
            if value and not Path(value).is_file():
                raise WorkflowError(f"{label}音乐文件不存在：{value}")
        return {
            "topic": topic,
            "format": fmt,
            "target_minutes": target_minutes,
            "style_prompt": style_prompt,
            "reference_text": reference_text,
            "search": search_enabled,
            "script_provider": script_provider,
            "role_voices": role_voices,
            "intro_music": intro_music,
            "outro_music": outro_music,
            "teaser": payload.get("teaser", True) is True,
        }

    def _env(self, payload: dict[str, Any], provider: str) -> dict[str, str]:
        qwen_key = str(payload.get("qwen_api_key", "")).strip() or self.settings.get_key("qwen") or ""
        if not qwen_key and not os.environ.get("DASHSCOPE_API_KEY"):
            raise WorkflowError("请输入千问 API Key；资料搜集和配音必须使用")
        deepseek_key = str(payload.get("deepseek_api_key", "")).strip() or self.settings.get_key("deepseek") or ""
        if provider == "deepseek" and not deepseek_key and not os.environ.get("DEEPSEEK_API_KEY"):
            raise WorkflowError("选择 DeepSeek 写稿时请输入 DeepSeek API Key")
        env = {}
        if qwen_key:
            env["DASHSCOPE_API_KEY"] = qwen_key
        if deepseek_key:
            env["DEEPSEEK_API_KEY"] = deepseek_key
        return env

    # -- job lifecycle ----------------------------------------------------

    def start(self, payload: dict[str, Any]) -> dict[str, Any]:
        request = self._validate_payload(payload)
        env = self._env(payload, request["script_provider"])
        job_id = f"create-{time.strftime('%Y%m%d-%H%M%S')}-{_slug(request['topic'], 16)}-{uuid.uuid4().hex[:5]}"[:64]
        state = {
            "job_id": job_id,
            "kind": "create",
            "title": f"创作中：{request['topic'][:30]}",
            "status": "queued",
            "progress": 0,
            "message": "已加入本机任务队列",
            "events": [{"time": time.time(), "message": "已加入本机任务队列", "progress": 0}],
            "created_at": time.time(),
            "updated_at": time.time(),
            "media": {},
            "request": {
                key: value for key, value in request.items() if key != "role_voices"
            },
        }
        with self._lock:
            self._jobs[job_id] = state
        thread = threading.Thread(
            target=self._run,
            args=(job_id, request, env),
            daemon=True,
            name=f"podcast-creator-{job_id}",
        )
        thread.start()
        return self.get(job_id)

    def _run(self, job_id: str, request: dict[str, Any], env: dict[str, str]) -> None:
        previous: dict[str, str] = {}
        for key, value in env.items():
            previous[key] = os.environ.get(key, "")
            os.environ[key] = value
        try:
            with self._pipeline_lock:
                self._update(job_id, status="running")
                paths = init_create_job(self.root, job_id, request)
                self._log(job_id, "创建创作任务并记录主题", 3)
                research_result = research(
                    paths,
                    topic=request["topic"],
                    reference_text=request["reference_text"],
                    search_enabled=request["search"],
                    progress_callback=lambda update: self._stage_update(job_id, update),
                )
                script_result = script(
                    paths,
                    research_result,
                    topic=request["topic"],
                    fmt=request["format"],
                    target_minutes=request["target_minutes"],
                    style_prompt=request["style_prompt"],
                    provider=request["script_provider"],
                    progress_callback=lambda update: self._stage_update(job_id, update),
                )
                self._update(job_id, title=script_result["title"])
                notes_result = notes(
                    paths,
                    script_result,
                    research_result,
                    provider=request["script_provider"],
                    progress_callback=lambda update: self._stage_update(job_id, update),
                )
                synthesize_script(
                    paths,
                    script_result,
                    request["role_voices"],
                    progress_callback=lambda update: self._stage_update(job_id, update),
                )
                mp3, shownotes = produce(
                    paths,
                    script_result,
                    notes_result,
                    intro_music=request["intro_music"],
                    outro_music=request["outro_music"],
                    teaser=request["teaser"],
                    progress_callback=lambda update: self._stage_update(job_id, update),
                )
                self._update(
                    job_id,
                    status="completed",
                    progress=100,
                    message="节目创作完成",
                    media={
                        "mp3": f"/media/{job_id}/episode.mp3",
                        "mp3_filename": f"{script_result['title']}.mp3",
                        "shownotes": f"/media/{job_id}/shownotes.md",
                        "disclosure": f"/media/{job_id}/DISCLOSURE.txt",
                    },
                )
                self._log(job_id, "节目创作完成，可以试听或打开成品文件夹", 100)
        except Exception as exc:
            self._update(job_id, status="failed", message=str(exc))
            self._log(job_id, f"任务停止：{exc}", self.get(job_id).get("progress", 0))
        finally:
            for key, value in previous.items():
                if value:
                    os.environ[key] = value
                else:
                    os.environ.pop(key, None)

    def get(self, job_id: str) -> dict[str, Any]:
        validate_job_id(job_id)
        with self._lock:
            state = self._jobs.get(job_id)
            if state is not None:
                return json.loads(json.dumps(state, ensure_ascii=False))
        paths = JobPaths(self.root, job_id)
        state_file = paths.work / "create.json"
        if not state_file.is_file():
            raise WorkflowError("找不到该创作任务")
        stored = read_json(state_file)
        request = stored.get("request", {}) if isinstance(stored.get("request"), dict) else {}
        completed = (paths.output / "episode.mp3").is_file()
        title = request.get("topic", job_id)
        script_file = paths.work / "script.json"
        if script_file.is_file():
            title = read_json(script_file).get("title", title)
        return {
            "job_id": job_id,
            "kind": "create",
            "title": title,
            "status": "completed" if completed else "paused",
            "progress": 100 if completed else 0,
            "message": "节目创作完成" if completed else "创作任务已暂停",
            "events": [],
            "created_at": stored.get("created_at", ""),
            "updated_at": state_file.stat().st_mtime,
            "media": {
                "mp3": f"/media/{job_id}/episode.mp3",
                "mp3_filename": f"{title}.mp3",
                "shownotes": f"/media/{job_id}/shownotes.md",
                "disclosure": f"/media/{job_id}/DISCLOSURE.txt",
            }
            if completed
            else {},
            "request": {key: value for key, value in request.items() if key != "role_voices"},
        }

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            live_ids = list(self._jobs)
        jobs = [self.get(job_id) for job_id in live_ids]
        known = set(live_ids)
        work_root = self.root / "work"
        if work_root.exists():
            for state_path in sorted(work_root.glob("*/create.json"), reverse=True):
                job_id = state_path.parent.name
                if job_id in known:
                    continue
                try:
                    jobs.append(self.get(job_id))
                except Exception:
                    continue
        return sorted(jobs, key=lambda item: item.get("updated_at", 0), reverse=True)[:30]

    def available_voices(self) -> dict[str, Any]:
        from .pipeline import QWEN_VOICE_CATALOG

        cloned: list[dict[str, Any]] = []
        for feed in self.voices.feeds().values():
            feed_title = str(feed.get("feed_title", ""))
            for speaker, entry in (feed.get("speakers") or {}).items():
                if not isinstance(entry, dict) or entry.get("kind") not in {"qwen-clone", "local-clone"}:
                    continue
                cloned.append(
                    {
                        "kind": entry["kind"],
                        "voice": str(entry.get("voice", "")),
                        "ref_audio": str(entry.get("ref_audio", "")),
                        "label": f"{entry.get('identity_label') or entry.get('label') or speaker}（{feed_title}）",
                    }
                )
        local_ready = False
        try:
            request = urllib.request.Request(f"{LOCAL_TTS_SERVER}/health")
            with urllib.request.urlopen(request, timeout=2) as response:
                local_ready = json.loads(response.read().decode("utf-8")).get("ready") is True
        except Exception:
            local_ready = False
        return {
            "system": QWEN_VOICE_CATALOG,
            "cloned": cloned,
            "local_clone_ready": local_ready,
        }

    def open_output_folder(self, job_id: str) -> dict[str, Any]:
        validated_id = validate_job_id(job_id)
        folder = (self.root / "outputs" / validated_id).resolve()
        output_root = (self.root / "outputs").resolve()
        if output_root not in folder.parents or not folder.is_dir():
            raise WorkflowError("找不到成品文件夹")
        if not any(folder.iterdir()):
            raise WorkflowError("该任务还没有成品文件")
        if os.sys.platform == "win32":
            os.startfile(folder)  # type: ignore[attr-defined]
        elif os.sys.platform == "darwin":
            import subprocess

            subprocess.run(["open", str(folder)], check=False)
        else:
            import subprocess

            subprocess.run(["xdg-open", str(folder)], check=False)
        return {"opened": str(folder)}
