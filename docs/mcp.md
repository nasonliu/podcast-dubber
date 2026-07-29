# 回声译制台 MCP 服务 · 接入文档

> 给外部 agent 的入口说明。本服务把本机的播客工厂全部能力（创作、声纹、译配、音频工具）暴露为 MCP 工具。

## 连接方式

- **传输**：MCP Streamable HTTP
- **地址**：`http://127.0.0.1:8767/mcp`（只监听本机回环，无鉴权——请勿暴露到局域网）
- **服务未启动时**，在 `C:\Users\jhliu\Documents\podcast-dubber` 执行：
  ```powershell
  .venv\Scripts\python -m podcast_dubber.cli mcp --port 8767
  ```
  也支持 stdio 模式（agent 以子进程方式调用）：`podcast-dubber mcp --stdio`

### 客户端配置示例

Claude Desktop / 支持远程 MCP 的客户端（`claude_desktop_config.json`）：

```json
{
  "mcpServers": {
    "podcast-dubber": { "url": "http://127.0.0.1:8767/mcp" }
  }
}
```

Python（fastmcp）：

```python
from fastmcp import Client
async with Client("http://127.0.0.1:8767/mcp") as client:
    tools = await client.list_tools()
    result = await client.call_tool("list_voiceprints", {})
```

## 重要约定

- **异步任务**：`create_podcast`、`dub_episode`、`import_voiceprints` 返回任务 ID，必须轮询对应的 `get_create_job` / `get_dub_job` / `get_import_task` 直到 `status` 为 `completed` 或 `failed`（建议每 5–15 秒一次；10 分钟节目创作约需 5–10 分钟）。
- **产物文件**：任务完成后返回对象里的 `files` 字段给出**绝对路径**，可直接读取（MP3、shownotes.md、DISCLOSURE.txt）。
- **数据共享**：与桌面应用共用数据目录（`%LOCALAPPDATA%\PodcastDubber`），声纹、密钥、成品互通。
- **费用**（人民币）：联网搜索 ≈0.003 元/次；云端克隆注册 ≈0.01 元/个（90 天免费额度内 0）；TTS 合成 0.8 元/万字（10 分钟节目约 0.2 元）；写稿按 DeepSeek/千问 token 标准价。本机克隆（IndexTTS2）完全免费。
- **本机克隆**：使用 `local-clone` 声纹前，需要本机克隆服务在线（先运行 `C:\Users\jhliu\Documents\podcast-dubber\.venv-tts\Scripts\python tools\local_tts_server.py`；用 `list_available_voices` 查 `local_clone_ready`）。
- **合规**：`create_podcast` / `dub_episode` 的 `rights_confirmed` 必须传 `true`，表示调用方已确认内容原创/有授权。成品的 DISCLOSURE 文件注明 AI 生成，发布需保留。

## 声纹参数（voice 类参数统一写法）

| 写法 | 含义 | 示例 |
|---|---|---|
| `system:<声线id>` | 千问系统声线 | `system:longanlingxin`（温暖女声）、`system:longanlufeng`（明亮男声） |
| `qwen-clone:<音色id>` | 云端克隆音色 | `qwen-clone:qwen-tts-vc-nasonspk1-voice-...` |
| `local-clone:<路径>` | 本机克隆（参考音频绝对路径） | `local-clone:C:/Users/jhliu/refs/me.wav` |
| `voiceprint:person-XXX` | 直接引用声纹库编号（推荐） | `voiceprint:person-014` |
| `""`（留空） | 默认：主播 longanlingxin / 嘉宾 longanlufeng | |

完整声线目录与克隆声纹列表用 `list_available_voices` 查询；已存声纹编号用 `list_voiceprints` 查询。

## 情绪/表演标签写法

`emotion`（情绪）、`tone`（语气）、`voice_affect`（音色状态）三个字段均为**简短中文短语**：

- emotion：这段台词当下的情绪 —— 兴奋、好奇、沉思、感慨、轻松、严肃、惊讶、担忧、幽默
- tone：说话的态度/口吻 —— 亲切、客观、调侃、追问、赞同、反驳、循循善诱、娓娓道来
- voice_affect：声音的物理状态 —— 自然、压低、放慢、清亮、沙哑一点、靠近麦克风

大部分段落保持"自然/亲切"更像真人，只在情绪高点变化。**标签对系统声线完整生效；本机克隆（IndexTTS2）会把 emotion+tone 转成情绪描述（emo_text）生效；云端克隆暂不支持标签，只跟随文本内容的情绪。**

## 工具清单（20 个）

### 创作

| 工具 | 说明 | 关键参数 |
|---|---|---|
| `create_podcast` | 主题 → 整期播客（搜资料→写稿→配音→-16 LUFS 成片+show notes）。返回 `job_id` | `topic` 必填；`format` solo/dialogue；`target_minutes` 2-120；`style_prompt`；`search`；`script_provider` deepseek/qwen；`host_voice`/`guest_voice` 见声纹参数表；`intro_music`/`outro_music` 本机路径可选；`teaser`；`rights_confirmed` 必填 true |
| `get_create_job` | 查创作任务；完成后 `files` 含 episode.mp3、shownotes.md | `job_id` |
| `list_create_jobs` | 最近创作任务列表 | — |
| `list_available_voices` | 全部可用声纹（系统声线目录+克隆声纹+本机服务状态） | — |
| `synthesize_speech` | 用任意声纹合成一段话（48kHz WAV），单句/片段级 | `text` ≤1000 字；`voice`；`output_path`；`emotion`/`tone`/`voice_affect` 见情绪标签写法 |

### 声纹

| 工具 | 说明 | 关键参数 |
|---|---|---|
| `list_voiceprints` | 全部已存声纹（编号/名称/来源/类型/样本数） | — |
| `create_voiceprint_from_file` | 用现成音频新建声纹（15-60 秒清晰单人人声） | `label`；`path`；`enroll_cloud` 是否同时注册云端克隆（约 0.01 元） |
| `import_voiceprints` | 导入长音频，自动切分聚类识别多个声纹。返回 `task_id` | `path`（≥3 分钟清晰人声，建议 5-10 分钟，≤2 小时）；`enroll_cloud` |
| `get_import_task` | 查导入任务进度与结果 | `task_id` |
| `speak_with_voiceprint` | 让声纹说一句话，返回音频路径 | `identity_id`；`text` ≤300 字 |
| `get_voiceprint_reference` | 取声纹参考音频（原始样本）路径 | `identity_id` |
| `rename_voiceprint` | 重命名声纹 | `identity_id`；`label` 1-60 字 |
| `delete_voiceprint` | 删除自建声纹（仅限"我的声纹"库） | `identity_id` |

### 译配（英文播客 → 中文配音版）

| 工具 | 说明 | 关键参数 |
|---|---|---|
| `search_podcasts` | 搜索英文播客 | `query`；`country` us/gb/ca/au；`limit` |
| `get_feed_episodes` | 读 RSS 单集列表 | `rss_url`；`limit` |
| `dub_episode` | 译配单集（说话人声纹跨集自动固定）。返回 `job_id` | `rss_url`；`episode_title` 留空取最新；`voice_clone_mode` off/qwen/local；`rights_confirmed` 必填 true |
| `get_dub_job` | 查译配任务；完成后 `files` 含 dub.zh-CN.mp3 | `job_id` |
| `list_dub_jobs` | 最近译配任务列表 | — |

### 音频工具

| 工具 | 说明 | 关键参数 |
|---|---|---|
| `normalize_audio` | 任意音频两遍 EBU R128 响度统一 | `input_path`；`output_path` 可空；`target_lufs` 默认 -16（播客标准，人声配音可用 -18）；`true_peak_db` 默认 -1.5 |
| `get_audio_info` | 读音频时长/采样率/声道/编码 | `path` |

## 典型流程

### A. 生成一期双人对谈播客

```python
job = await client.call_tool("create_podcast", {
    "topic": "2026 年固态电池商业化走到哪一步了",
    "format": "dialogue",
    "target_minutes": 10,
    "style_prompt": "主播冷静理性，嘉宾实战派爱举例子，偶尔互相打趣",
    "host_voice": "voiceprint:person-014",   # 用户自己的声纹
    "guest_voice": "system:longanlufeng",
    "rights_confirmed": True,
})
job_id = json.loads(job.content[0].text)["job_id"]
# 轮询 get_create_job(job_id) 直到 completed → files["episode.mp3"] 即成品，shownotes.md 为发布文案
```

### B. 新建声纹并使用

```python
# 1) 短音频直接建（15-60 秒清晰人声）
await client.call_tool("create_voiceprint_from_file", {"label": "主播小王", "path": "C:/refs/xiaowang.wav"})
# 或：长音频自动识别多人
task = await client.call_tool("import_voiceprints", {"path": "C:/audio/interview.mp3"})
# 轮询 get_import_task → result.voiceprints → 用 rename_voiceprint 改成有意义的名字
# 2) 使用：voiceprint:person-XXX 传给 create_podcast 或 synthesize_speech
```

### C. 译配英文播客最新一期

```python
await client.call_tool("dub_episode", {
    "rss_url": "https://feeds.example.com/show.xml",
    "voice_clone_mode": "qwen",
    "rights_confirmed": True,
})
# 轮询 get_dub_job → files["dub.zh-CN.mp3"]
```

### D. 任意音频响度统一

```python
await client.call_tool("normalize_audio", {"input_path": "C:/audio/raw.mp3", "target_lufs": -16})
```
