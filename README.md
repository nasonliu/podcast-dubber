# 回声译制台：英文播客中文译配工作流

这是一条可恢复、可检查的本机制作流水线：英文播客经过音频标准化、说话人转写、表达特征分析、时长感知翻译、千问中文配音和逐句时间对齐，再与完整原声按中文时间窗平滑避让混合。

工作流不会调用 OpenAI，也不会把任何 API 密钥写入作业文件。语音使用阿里云百炼 / DashScope，中文译配可以选择 DeepSeek 或千问：

- `fun-asr`：默认英文转写、句级时间戳和说话人分离。
- `qwen3-asr-flash-filetrans`：关闭说话人分离时使用的单角色转写模型。
- `deepseek-v4-flash` / `deepseek-v4-pro`：默认中文译配模型。
- `qwen-plus`：可选的千问中文译配模型。
- `qwen-audio-3.0-tts-plus`：带自然语言表演指令的中文配音。
- FFmpeg：标准化、时间伸缩、对白重建和最终混音。
- Demucs（可选）：高质量人声与背景/音效分离。

## 现实边界

“完全一样”需要拆成三个目标：

1. 原背景音乐、环境声和音效尽量直接保留；高质量结果建议安装 Demucs。
2. 情绪、语速、停顿和重音通过时间线分析与千问 TTS instruction 复现。
3. 原主播的生物声纹默认不克隆。只有在你拥有每位说话人的明确授权时，才应另行接入千问的 Voice Enrollment；本项目默认使用千问系统声线并在成品中写入 AIGC 水印和披露。

网页默认使用阿里 Fun-ASR 自动分离说话人，并把 `speaker-1`、`speaker-2` 等角色编号原样传给翻译与配音。同一角色全片固定使用同一系统声线；不同角色尽量使用不重复的声线。可让系统自动估计人数，也可给出 2–100 人的提示。说话人分离适合单声道节目，过长节目和严重重叠说话仍需要试听校正。

系统会估算每个片段的感知音高、能量和语速，为说话人推荐接近的千问基础声线。网页也提供从青年到成熟、男声到女声的手动听感选择。这是声音表现匹配，不是对真人年龄、性别或身份的事实判断。

## 本机网页（推荐）

```bash
PYTHONPATH=src python3 -m podcast_dubber.cli serve
```

浏览器打开 `http://127.0.0.1:8765`。网页支持：

- “发现英文播客”：免密读取 Apple Podcasts 英语地区热门榜，并通过 Podcast Index 搜索节目。
- 发现页只读取轻量节目资料；点击某档节目后才读取它的 RSS、显示单集并保存到本机。
- 输入 RSS、搜索并选择具体单集，直接试听英文原音。
- 自动保存成功导入的 RSS；下次可从“已保存播客”直接选择并刷新单集列表。
- DeepSeek / 千问译配切换，以及各自 API Key 和 Host。
- 顶栏全局设置中心：无需先选择单集即可配置、测试和清除供应商连接。
- 默认用 Fun-ASR 自动区分说话人，可选自动估计或填写预计人数。
- 每名说话人自动听感匹配一条系统声线；主要、第二说话人也可手动指定，其余角色自动推荐。
- 历史单声线成品可点“重新按角色制作”新建角色版；旧 MP3 不覆盖，基础音频会复用。
- 均衡保真、对白优先、沉浸现场三组推荐预设。
- 人声分离方式、中文人声、原背景音效和峰值限制调节。
- 实时制作进度、最近任务、MP3/WAV 试听与下载。
- MP3 使用单集标题作为文件名，并写入单集标题、播客标题等音频元数据。

服务只监听 `127.0.0.1`。API Key 默认只保存在当前服务进程的内存中；若你在设置中心明确勾选，可保存到 macOS 钥匙串。浏览器、普通设置 JSON、任务记录和 `localStorage` 都不会保存或回显完整密钥。普通模型、声线和混音默认值保存在 `work/.podcast-dubber-settings.json`。

节目发现功能不需要额外密钥。热门榜按地区缓存 6 小时，节目搜索缓存 10 分钟；支持美国、英国、加拿大和澳大利亚。榜单来自 Apple Podcasts，搜索优先使用 Podcast Index，网络异常时自动回退到 Apple Podcast Search。发现结果不会写入“已保存播客”，只有你点击并成功读取某档节目的 RSS 后才会保存。

## 安装

要求 Python 3.9+、FFmpeg 和 FFprobe。macOS 上当前环境已经有 FFmpeg。

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -e .
```

高质量分离（安装体积较大）：

```bash
python3 -m pip install -e '.[separation]'
```

在阿里云百炼创建中国内地（北京）地域的 API Key，然后只在本地终端设置：

```bash
export DASHSCOPE_API_KEY='你的百炼密钥'
```

不要把密钥放进 `.env.example`、`job.json`、命令历史截图或聊天消息。工作区专属地址可选：

```bash
export DASHSCOPE_BASE_URL='https://你的WorkspaceId.cn-beijing.maas.aliyuncs.com/api/v1'
```

若使用 DeepSeek 翻译，可在网页中临时填写，或在终端设置：

```bash
export DEEPSEEK_API_KEY='你的DeepSeek密钥'
export DEEPSEEK_BASE_URL='https://api.deepseek.com'
```

## 建立作业

译配属于衍生作品。`init` 强制填写授权信息并显式确认允许改编：

```bash
podcast-dubber init nasa-demo \
  --source 'https://www.nasa.gov/wp-content/uploads/2026/01/artemis-ii-liftoff.mp3' \
  --title 'Artemis II: Liftoff!' \
  --license-name 'NASA Media Usage Guidelines' \
  --license-url 'https://www.nasa.gov/nasa-brand-center/images-and-media/' \
  --attribution 'Source: NASA; no NASA endorsement implied.' \
  --allow-derivatives
```

只有可公开访问的 URL 才能送入阿里的云端转写模型。播客 CDN 的短期签名或跨区域链路偶尔会被云端拒绝；遇到任务级或单文件级 `FILE_DOWNLOAD_FAILED` 时，工作流会重新读取 RSS、刷新临时媒体地址，并且只自动重试一次。重试仍失败时，本机下载与分离结果会保留，可以稍后从断点继续。反复失败的节目请改用你控制的同地域阿里云 OSS 公网地址，或使用下面的人工时间线入口。工作流不会自动上传，也不会把刷新得到的临时签名 URL 写入任务状态或清单。

## 逐阶段运行

```bash
podcast-dubber prepare nasa-demo
podcast-dubber separate nasa-demo --mode auto
podcast-dubber transcribe nasa-demo --model fun-asr
podcast-dubber analyze nasa-demo
podcast-dubber translate nasa-demo --provider deepseek --model deepseek-v4-flash
podcast-dubber synthesize nasa-demo --provider qwen --speech-rate 1.0
podcast-dubber align nasa-demo
podcast-dubber normalize nasa-demo --target-lufs -18 --true-peak-db -1.5
podcast-dubber mix nasa-demo --background-volume 1.0 --voice-volume 1.10 --original-ducking-level 0.10 --duck-fade-seconds 0.35 --limiter 0.85
podcast-dubber status nasa-demo
```

`synthesize` 用统一的显式语速生成整期中文。`align` 默认保持中文 TTS 原速，只顺延冲突片段；如确实需要旧式强制窗口对齐，可显式传入 `--fit-to-window`。混音使用完整原播客，并按整句时间窗生成平滑避让包络，句内停顿不会反复抽动。每一步落盘后都可恢复。中间文件在 `work/<job>/`，可恢复的任务产物仍保存在 `outputs/<job>/`；同时，最终 MP3 会按 `outputs/播客资料库/<播客标题>/<单集标题>.mp3` 归档，便于长期管理。

`transcribe` 默认开启 Fun-ASR 说话人分离。已知人数时可加 `--speaker-count 3`；只有明确需要单一角色转写时才使用 `--model qwen3-asr-flash-filetrans --no-speaker-diarization`。

### 分离模式

- `auto`：安装了 Demucs 就使用 `htdemucs`，否则用立体声中央声道抵消。
- `demucs`：推荐的高质量两轨分离。
- `center-cancel`：无需额外依赖，但必须试听检查英文残留。
- `frequency-gate`：适合双声道完全相同的单声道素材；保留超低频轰鸣和高频环境/音效，牺牲语音所在的中频，仍须检查英文残留与音效损失。
- `silence`：安全地不保留背景，适合单声道或版权不允许复用背景时。
- `passthrough`：会保留原英文人声，必须显式加 `--allow-original-speech`。

## 无密钥 / 人工校正入口

时间线 JSON：

```json
{
  "segments": [
    {"id": "seg-0001", "speaker": "host", "start": 0.4, "end": 3.8, "text": "Welcome to the show."}
  ]
}
```

```bash
podcast-dubber transcribe nasa-demo --manual-timeline timeline.json
```

中文译配 JSON 需要包含相同的 id，并提供合成表演字段：

```json
{
  "segments": [
    {
      "id": "seg-0001",
      "zh_text": "欢迎收听本期节目。",
      "voice_affect": "温暖自然",
      "tone": "亲切",
      "pacing": "平稳",
      "emotion": "愉快",
      "pauses": "句末短停",
      "emphasis": "强调欢迎",
      "delivery": "播客开场"
    }
  ]
}
```

```bash
podcast-dubber translate nasa-demo --manual-translation translation.json
```

macOS 可用系统中文声线做完全离线的工程验收：

```bash
podcast-dubber synthesize nasa-demo --provider macos
```

它只用于验证时间线和混音，正式成品建议使用 `--provider qwen`。

## 验收清单

- 对比原音频与成品总时长，以及每个说话片段的进出点。
- 戴耳机检查背景轨是否仍残留可辨认的英文对白。
- 检查音乐、掌声、笑声、转场、环境声是否被 Demucs 误伤。
- 核对专业名词、数字、人物称谓和跨句上下文。
- 检查相邻片段是否抢话、截字或出现不自然的极端加速。
- 发布时保留来源、许可和“中文人声由 AI 合成”的披露。
