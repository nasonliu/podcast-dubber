"""MCP server: expose the whole podcast-dubber toolbox to external agents.

Run over streamable HTTP (for always-on local agents):

    podcast-dubber mcp --port 8767

or over stdio (for agents that spawn the command themselves):

    podcast-dubber mcp --stdio

Requires the ``fastmcp`` package (``pip install fastmcp``), which is a dev
dependency and intentionally not bundled into the frozen desktop exe.
"""

from __future__ import annotations

import argparse
import os
import re
from pathlib import Path
from typing import Any

from .core import JobPaths, WorkflowError, probe_audio, run_command
from .creator import CreatorRegistry, _loudnorm_two_pass
from .settings import SettingsStore
from .voiceprints import VoiceprintManager
from .voices import LOCAL_TTS_SERVER, SpeakerVoiceStore, synthesize_local_clone

DEFAULT_ROOT_NOTE = "默认数据目录为 %LOCALAPPDATA%\\PodcastDubber（与桌面应用共享）。"

VOICE_SPEC_GUIDE = """声纹指定方式（voice 参数，字符串）：
- "system:<声线id>"：千问系统声线，如 system:longanlingxin（温暖女声）、system:longanlufeng（明亮男声）；完整列表用 list_available_voices 查看
- "qwen-clone:<音色id>"：云端克隆音色（千问 qwen3-tts-vc 注册过的 id）
- "local-clone:<参考音频绝对路径>"：本机 IndexTTS2 克隆（需要先启动本机克隆服务）
- "voiceprint:person-XXX"：直接引用声纹库里的一个已存声纹（list_voiceprints 可查到编号），自动使用它登记的类型
- 留空 ""：主播默认 system:longanlingxin，嘉宾默认 system:longanlufeng"""

EMOTION_GUIDE = """情绪/表演标签写法（emotion、tone、voice_affect 三个字段，均为简短中文短语）：
- emotion（情绪）：这段台词当下的情绪，如 兴奋、好奇、沉思、感慨、轻松、严肃、惊讶、担忧、幽默
- tone（语气）：说话的态度/口吻，如 亲切、客观、调侃、追问、赞同、反驳、循循善诱、娓娓道来
- voice_affect（音色状态）：声音的物理状态，如 自然、压低、放慢、清亮、沙哑一点、靠近麦克风
示例：emotion="好奇"、tone="追问"、voice_affect="自然"。写稿时不需要全换花样，大部分段落保持"自然/亲切"更像真人。
生效范围：系统声线完整生效；本机克隆（IndexTTS2）会把 emotion+tone 转成情绪描述（emo_text）生效；云端克隆（qwen3-tts-vc）暂不支持标签，只跟随文本内容。"""


def default_data_root() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    if base and os.sys.platform == "win32":
        return Path(base) / "PodcastDubber"
    return Path.cwd()


def _voiceprint_entry(voices: SpeakerVoiceStore, identity_id: str) -> dict[str, Any]:
    for feed in voices.feeds().values():
        entry = (feed.get("speakers") or {}).get(identity_id)
        if isinstance(entry, dict) and entry.get("kind"):
            result = {"kind": entry["kind"]}
            if entry.get("voice"):
                result["voice"] = str(entry["voice"])
            if entry.get("ref_audio"):
                result["ref_audio"] = str(entry["ref_audio"])
            return result
    raise WorkflowError(f"声纹库里找不到 {identity_id}；先用 list_voiceprints 查看可用编号")


def resolve_voice(spec: str, voices: SpeakerVoiceStore, *, role: str) -> dict[str, Any]:
    """Parse a voice spec string into a role_voices entry (unit-tested)."""
    spec = (spec or "").strip()
    if not spec:
        return {"kind": "system", "voice": "longanlingxin" if role == "host" else "longanlufeng"}
    if spec.startswith("voiceprint:"):
        return _voiceprint_entry(voices, spec.split(":", 1)[1].strip())
    for kind in ("system", "qwen-clone", "local-clone"):
        prefix = kind + ":"
        if spec.startswith(prefix):
            value = spec[len(prefix):].strip()
            if not value:
                raise WorkflowError(f"声纹参数缺少内容：{spec}")
            return {"kind": kind, "voice": value} if kind != "local-clone" else {"kind": kind, "ref_audio": value}
    # 兼容直接传系统声线 id
    if re.fullmatch(r"[a-z0-9.-]+", spec):
        return {"kind": "system", "voice": spec}
    raise WorkflowError(f"无法识别的声纹参数：{spec}。{VOICE_SPEC_GUIDE}")


def _job_result(job: dict[str, Any], root: Path) -> dict[str, Any]:
    """Attach absolute output paths so agents can read the files directly."""
    job_id = job.get("job_id", "")
    output_dir = JobPaths(root, job_id).output
    result = {key: value for key, value in job.items() if key != "events"}
    result["output_dir"] = str(output_dir)
    if output_dir.is_dir():
        result["files"] = {item.name: str(item) for item in sorted(output_dir.iterdir()) if item.is_file()}
    return result


def create_mcp(root: Path):
    from fastmcp import FastMCP

    from .discovery import DiscoveryService
    from .pipeline import _dashscope_base_url, _download_to, _http_json, _synthesize_qwen_vc
    from .rss import fetch_feed
    from .webapp import JobRegistry

    root = root.resolve()
    settings = SettingsStore(root)
    creator = CreatorRegistry(root, settings)
    registry = JobRegistry(root, settings)
    voiceprints = VoiceprintManager(root, settings)
    voices = SpeakerVoiceStore(root)
    discovery = DiscoveryService()

    mcp = FastMCP(
        "podcast-dubber",
        instructions=(
            "回声译制台：本机播客工厂。三条主线："
            "1) 创作——给一个主题，自动联网搜资料、写稿（单人或对谈）、用指定声纹配音、"
            "产出带响度统一（-16 LUFS）和 show notes 的完整 MP3；"
            "2) 声纹——列出/新建/导入/重命名/删除声纹，让任意声纹说任意一句话；"
            "3) 译配——把英文播客单集做成中文配音版。"
            "所有产物都在本机 output_dir 下，可直接读文件。"
            + DEFAULT_ROOT_NOTE
        ),
    )

    # ------------------------------------------------------------------
    # 创作

    @mcp.tool()
    def create_podcast(
        topic: str,
        format: str = "solo",
        target_minutes: float = 10,
        style_prompt: str = "",
        reference_text: str = "",
        search: bool = True,
        script_provider: str = "deepseek",
        host_voice: str = "",
        guest_voice: str = "",
        teaser: bool = True,
        intro_music: str = "",
        outro_music: str = "",
        rights_confirmed: bool = False,
    ) -> dict[str, Any]:
        """从主题生成一整期播客：联网搜资料 → 写稿（带情绪标签）→ 声纹配音 → 响度统一成片。

        流程全自动，返回 job_id，用 get_create_job 轮询直到 status=completed，成品在 output_dir
        （episode.mp3、shownotes.md、DISCLOSURE.txt）。

        - topic: 节目主题（必填，≤500 字）
        - format: "solo" 单人讲座 / "dialogue" 双人对谈
        - target_minutes: 目标时长（2-120 分钟，按每分钟一章写稿，实测时长误差约 10%）
        - style_prompt: 风格要求，例："主播冷静理性，嘉宾实战派爱举例子，偶尔互相打趣"。
          稿件的每段台词会自动带上情绪/语气/音色标签指导配音，无需你手写；如需了解标签体系：
          """ + EMOTION_GUIDE + """
        - reference_text: 可选，你提供的参考材料文本（优先采信）
        - search: 是否让千问联网搜集资料（约 0.003 元/次；False 则只靠模型知识和 reference_text）
        - script_provider: 写稿模型 "deepseek"（默认）或 "qwen"
        - host_voice / guest_voice: 角色声纹。""" + VOICE_SPEC_GUIDE + """
        - teaser: 是否把亮点片段放到片头
        - intro_music / outro_music: 可选，本机音乐文件绝对路径（自动淡入淡出并压低）
        - rights_confirmed: 必须为 true，表示你确认内容为原创且有权制作
        """
        role_voices = {
            "host": resolve_voice(host_voice, voices, role="host"),
        }
        if format == "dialogue":
            role_voices["guest"] = resolve_voice(guest_voice, voices, role="guest")
        payload = {
            "topic": topic,
            "format": format,
            "target_minutes": target_minutes,
            "style_prompt": style_prompt,
            "reference_text": reference_text,
            "search": search,
            "script_provider": script_provider,
            "role_voices": role_voices,
            "teaser": teaser,
            "intro_music": intro_music,
            "outro_music": outro_music,
            "rights_confirmed": rights_confirmed,
        }
        return creator.start(payload)

    @mcp.tool()
    def get_create_job(job_id: str) -> dict[str, Any]:
        """查询创作任务状态。status: queued/running/completed/failed；完成后 files 里有
        episode.mp3、shownotes.md、DISCLOSURE.txt 的绝对路径。"""
        return _job_result(creator.get(job_id), root)

    @mcp.tool()
    def list_create_jobs() -> list[dict[str, Any]]:
        """列出最近的创作任务（含状态与进度）。"""
        return [_job_result(job, root) for job in creator.list()]

    @mcp.tool()
    def list_available_voices() -> dict[str, Any]:
        """列出创作可用的全部声纹：千问系统声线目录（id/标签/音色描述）+ 所有已存克隆声纹
        （含你在声纹库录制/导入的）+ 本机克隆服务是否在线。""" + VOICE_SPEC_GUIDE
        return creator.available_voices()

    @mcp.tool()
    def synthesize_speech(
        text: str,
        voice: str,
        output_path: str,
        emotion: str = "自然",
        tone: str = "亲切",
        voice_affect: str = "自然",
    ) -> dict[str, Any]:
        """用任意声纹把一段文字合成语音（48kHz WAV），适合做单句试听或自定义片段。

        - text: 要合成的中文文本（≤1000 字）
        - voice: 声纹参数。""" + VOICE_SPEC_GUIDE + """
        - output_path: 输出 WAV 绝对路径
        - emotion / tone / voice_affect: 表演标签。""" + EMOTION_GUIDE + """
        注意：系统声线完整支持三个标签；本机克隆会把 emotion+tone 转成情绪描述生效（voice_affect 不适用）；
        云端克隆暂不支持标签，只跟随文本内容本身的情绪。
        """
        text = text.strip()
        if not text or len(text) > 1000:
            raise WorkflowError("文本需要 1-1000 字")
        entry = resolve_voice(voice, voices, role="host")
        destination = Path(output_path).expanduser().resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        key = settings.get_key("qwen")
        if key:
            os.environ.setdefault("DASHSCOPE_API_KEY", key)
        if entry["kind"] == "qwen-clone":
            _synthesize_qwen_vc(text, entry["voice"], destination)
        elif entry["kind"] == "local-clone":
            emo_text = "，".join(part for part in (emotion, tone) if part and part != "自然")
            synthesize_local_clone(
                text,
                Path(entry["ref_audio"]),
                destination,
                server=LOCAL_TTS_SERVER,
                emo_text=emo_text,
            )
        else:
            instruction = (
                f"普通话播客口吻；音色状态：{voice_affect}; 语气：{tone}; 情绪：{emotion}; "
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
                        "language_hints": ["zh"],
                        "instruction": instruction,
                        "enable_aigc_tag": True,
                    },
                },
                timeout=180,
            )
            _download_to(str(response["output"]["audio"]["url"]), destination)
        return {"path": str(destination), "duration": float(probe_audio(destination)["duration"])}

    # ------------------------------------------------------------------
    # 声纹

    @mcp.tool()
    def list_voiceprints() -> dict[str, Any]:
        """列出全部已存声纹（自建的在前）：编号（person-XXX）、名称、来源、类型
        （云端克隆/本机克隆/系统声线）、样本数。编号可直接用于 voiceprint: 声纹参数。"""
        return voiceprints.list()

    @mcp.tool()
    def create_voiceprint_from_file(
        label: str,
        path: str,
        enroll_cloud: bool = False,
    ) -> dict[str, Any]:
        """用一段现成音频新建声纹：需要 15-60 秒（建议约 30 秒）清晰单人人声，安静无背景音乐。

        系统会提取嵌入并登记为可用声纹；enroll_cloud=true 时同时注册千问云端克隆
        （约 0.01 元/个，需在设置里确认过克隆授权），否则默认本机克隆。"""
        source = Path(path.strip().strip('"'))
        if not source.is_file():
            raise WorkflowError(f"音频文件不存在：{source}")
        return voiceprints.create_from_recording(
            label, source.read_bytes(), "wav", enroll_cloud=enroll_cloud
        )

    @mcp.tool()
    def import_voiceprints(path: str, enroll_cloud: bool = False) -> dict[str, Any]:
        """导入一段较长的音频，自动按静音切分并聚类识别其中有几个不同声纹。

        要求：至少 3 分钟清晰人声（建议 5-10 分钟以上效果更好），最长 2 小时，单人多人皆可。
        返回 task_id，用 get_import_task 轮询；完成后每个声纹自动入库（命名"导入声纹 N"，可改名）。"""
        return voiceprints.start_import(path, enroll_cloud=enroll_cloud)

    @mcp.tool()
    def get_import_task(task_id: str) -> dict[str, Any]:
        """查询声纹导入任务：status（running/completed/failed）、progress、result
        （识别出的声纹列表与各自有效语音秒数）。"""
        return voiceprints.import_task(task_id)

    @mcp.tool()
    def speak_with_voiceprint(
        identity_id: str,
        text: str,
        feed_key: str = "user-voiceprints",
    ) -> dict[str, Any]:
        """让某个已存声纹说一句话（≤300 字），返回合成音频的文件路径，用于试听音色。

        情绪由文本内容自然决定（克隆音色）；想预览不同情绪可以换不同语气的文本。"""
        result = voiceprints.speak(feed_key, identity_id, text)
        preview = voiceprints.media_path(identity_id, "preview.wav")
        return {"path": str(preview), "url": result["url"]}

    @mcp.tool()
    def get_voiceprint_reference(identity_id: str, feed_key: str = "user-voiceprints") -> dict[str, Any]:
        """获取某个声纹的参考音频文件路径（原始声音样本）。"""
        voiceprints.reference_url(feed_key, identity_id)
        return {"path": str(voiceprints.media_path(identity_id, "ref.wav"))}

    @mcp.tool()
    def rename_voiceprint(identity_id: str, label: str, feed_key: str = "user-voiceprints") -> dict[str, Any]:
        """重命名声纹（1-60 字）。建议导入后立刻改成有意义的名字，如"主播小王"。"""
        voiceprints.rename(feed_key, identity_id, label)
        return {"ok": True}

    @mcp.tool()
    def delete_voiceprint(identity_id: str, feed_key: str = "user-voiceprints") -> dict[str, Any]:
        """删除自建声纹（仅限"我的声纹"库里的，节目自动产生的声纹不可删）。"""
        voiceprints.delete(feed_key, identity_id)
        return {"ok": True}

    # ------------------------------------------------------------------
    # 译配（英文播客 → 中文配音版）

    @mcp.tool()
    def search_podcasts(query: str, country: str = "us", limit: int = 10) -> dict[str, Any]:
        """搜索英文播客节目（Podcast Index + Apple 备选）。返回节目列表（标题/作者/RSS 地址）。"""
        return discovery.search(query, str(limit), country)

    @mcp.tool()
    def get_feed_episodes(rss_url: str, limit: int = 20) -> dict[str, Any]:
        """读取一个播客 RSS 的单集列表（标题/日期/时长/音频地址），用于挑选要译配的单集。"""
        feed = fetch_feed(rss_url)
        episodes = feed.get("episodes", [])[: max(1, min(100, int(limit)))]
        return {
            "title": feed.get("title", ""),
            "description": feed.get("description", "")[:300],
            "url": feed.get("url", rss_url),
            "episodes": episodes,
        }

    @mcp.tool()
    def dub_episode(
        rss_url: str,
        episode_title: str = "",
        rights_confirmed: bool = False,
        voice_clone_mode: str = "off",
    ) -> dict[str, Any]:
        """把一期英文播客译配成中文配音版（转写→说话人分离→翻译→配音→对齐→混音）。

        - rss_url: 播客 RSS 地址
        - episode_title: 要译配的单集标题（留空则取最新一期）
        - rights_confirmed: 必须为 true，表示你拥有录音或许可允许个人译配
        - voice_clone_mode: "off" 用系统声线；"qwen" 用已登记的云端克隆声纹；
          "local" 用本机克隆（需本机服务在线）。同一节目的每个说话人声纹会自动跨集固定。
        返回 job_id，用 get_dub_job 轮询。"""
        feed = fetch_feed(rss_url)
        episodes = feed.get("episodes", [])
        if not episodes:
            raise WorkflowError("这个 RSS 没有可取的单集")
        episode = None
        if episode_title.strip():
            needle = episode_title.strip().lower()
            episode = next(
                (item for item in episodes if needle in str(item.get("title", "")).lower()), None
            )
            if episode is None:
                raise WorkflowError(f"没有找到标题包含「{episode_title}」的单集")
        else:
            episode = episodes[0]
        job = registry.start(
            {
                "rss_url": feed.get("url", rss_url),
                "feed_title": feed.get("title", ""),
                "feed_description": feed.get("description", ""),
                "feed_image": feed.get("image", ""),
                "episode": episode,
                "rights_confirmed": rights_confirmed,
                "config": {"voice_clone_mode": voice_clone_mode},
            }
        )
        return job

    @mcp.tool()
    def get_dub_job(job_id: str) -> dict[str, Any]:
        """查询译配任务状态；完成后 files 里有 dub.zh-CN.mp3 / dub.zh-CN.wav / DISCLOSURE.txt。"""
        return _job_result(registry.get(job_id), root)

    @mcp.tool()
    def list_dub_jobs() -> list[dict[str, Any]]:
        """列出最近的译配任务（含状态与进度）。"""
        return [_job_result(job, root) for job in registry.list()]

    # ------------------------------------------------------------------
    # 音频工具

    @mcp.tool()
    def normalize_audio(
        input_path: str,
        output_path: str = "",
        target_lufs: float = -16.0,
        true_peak_db: float = -1.5,
    ) -> dict[str, Any]:
        """把任意音频文件做两遍 EBU R128 响度统一（播客标准 -16 LUFS / -1.5 dBTP）。

        - input_path: 输入音频（wav/mp3/m4a 等 ffmpeg 可读格式）
        - output_path: 输出 WAV 路径；留空则在原文件旁生成 <原名>.loudnorm.wav
        - target_lufs: 目标响度（-30 到 -12，播客常用 -16，配音人声常用 -18）
        """
        source = Path(input_path.strip().strip('"'))
        if not source.is_file():
            raise WorkflowError(f"音频文件不存在：{source}")
        if not -30 <= float(target_lufs) <= -12:
            raise WorkflowError("target_lufs 必须在 -30 到 -12 之间")
        destination = (
            Path(output_path).expanduser().resolve()
            if output_path.strip()
            else source.with_name(source.stem + ".loudnorm.wav")
        )
        destination.parent.mkdir(parents=True, exist_ok=True)
        _loudnorm_two_pass(source, destination, target_lufs=float(target_lufs), true_peak_db=float(true_peak_db))
        return {
            "path": str(destination),
            "duration": float(probe_audio(destination)["duration"]),
            "target_lufs": float(target_lufs),
        }

    @mcp.tool()
    def get_audio_info(path: str) -> dict[str, Any]:
        """读取音频文件信息：时长（秒）、采样率、声道、编码。"""
        source = Path(path.strip().strip('"'))
        if not source.is_file():
            raise WorkflowError(f"音频文件不存在：{source}")
        return probe_audio(source)

    return mcp


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="podcast-dubber mcp", description="MCP server for podcast-dubber")
    parser.add_argument("--root", type=Path, default=None, help="数据目录（默认与桌面应用共享）")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8767)
    parser.add_argument("--path", default="/mcp", help="HTTP 端点路径（streamable HTTP）")
    parser.add_argument("--stdio", action="store_true", help="使用 stdio 传输（供 agent 以子进程方式调用）")
    args = parser.parse_args(argv)

    root = (args.root or default_data_root()).resolve()
    root.mkdir(parents=True, exist_ok=True)
    mcp = create_mcp(root)
    if args.stdio:
        mcp.run(transport="stdio")
    else:
        if args.host not in {"127.0.0.1", "localhost", "::1"}:
            raise WorkflowError("MCP 服务只允许监听本机回环地址")
        print(f"Podcast Dubber MCP: http://{args.host}:{args.port}{args.path}", flush=True)
        mcp.run(transport="http", host=args.host, port=args.port, path=args.path)
    return 0
