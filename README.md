# Podcast Dubber

> 把英文播客 RSS 转成带说话人区分、中文配音和自然原声避让的普通话 MP3。

[English](README.en.md) · [使用文档](docs/README.md) · [问题反馈](https://github.com/nasonliu/podcast-dubber/issues)

[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-3776AB.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Status: Alpha](https://img.shields.io/badge/status-alpha-orange.svg)](#项目状态)

Podcast Dubber 是一个本机运行的英文播客中文译配工作流。输入 RSS、选择单集后，它会完成英文转写、说话人分离、中文翻译、多声线合成、响度统一和最终混音。成品保留完整原播客，在中文出现时以平滑淡变压低原声，而不是突然切断背景、音乐或音效。

## 功能

- 从 RSS 读取并保存播客，按单集选择和试听原音。
- 浏览 Apple Podcasts 英语地区热门榜，并通过 Podcast Index 搜索节目。
- 使用阿里 Fun-ASR 生成句级时间线并区分说话人。
- 使用 DeepSeek 或千问生成时长感知的中文译文。
- 使用本机 CAM++ 声纹把每期临时说话人标签映射为节目级稳定人物，编号交换也不会串声线。
- 为每名稳定人物匹配不同的千问系统声线；经明确授权后也可选千问或本机声音克隆。
- 分析音高、能量、语速和停顿；声纹只用于同一节目内区分人物，不推断姓名、性别或年龄。
- 中文配音采用统一语速；默认不为塞进英文窗口而逐句忽快忽慢。
- 通过两遍 EBU R128 扫描统一中文人声响度并控制真峰值。
- 保留完整原声，用可调淡入淡出包络避让中文对白。
- 显示转写、翻译、配音、对齐和混音的分段进度，可从中间产物恢复。
- 历史单声线成品可新建“按角色重制版”，不会覆盖原 MP3。
- 按“播客 / 单集标题”整理 MP3，并写入标题、节目名和 AI 声明元数据。

## 工作流程

```text
RSS / 播客单集
      │
      ▼
下载与 48 kHz PCM 标准化
      │
      ├── 分析参考轨 ──► Fun-ASR 说话人转写 ──► 表达特征分析
      │                                      │
      │                                      ▼
      │                            DeepSeek / 千问翻译
      │                                      │
      │                                      ▼
      │                            千问多角色中文配音
      │                                      │
      ▼                                      ▼
完整原播客 ──► 平滑原声避让 ◄── 自然语速对齐 + 响度统一
                         │
                         ▼
                  中文 WAV / MP3
```

人声分离轨只用于说话人和表达分析；最终混音以完整原播客为底，中文出现时自动压低原声。

## 跨期人物声纹

Fun-ASR 的 `speaker-1`、`speaker-2` 只在当前单集内有效。默认开启的本机 CAM++ 层会把它们映射为同一 RSS 节目内稳定的 `person-###`，因此下一期编号互换时，主持人和嘉宾仍能沿用各自的中文声线。

匹配必须同时通过最低相似度、候选差距和一对一互选检查。不确定、串话过多或参考音频不足时会建立新人物，不会仅凭 `speaker-1` 猜测。页面显示的匹配百分比是声纹余弦相似度，不是现实身份概率。

首次使用会下载约 27 MB 模型；参考片段和 192 维向量留在本机 `work/`。工作方式、结果解释、隐私边界、重置和排错见 [跨期说话人声纹指南](docs/speaker-identity.md)。

## 项目状态

当前版本为 **0.1.0 Alpha**，适合个人、本机、可人工试听的制作流程，不是无人值守的发布服务。不同播客的录音结构差异很大，自动说话人分离、翻译、音色匹配和混音都需要最终试听检查。

服务只监听 `127.0.0.1`。API Key 默认只保存在当前服务进程的内存中；若你在设置中心明确勾选，可保存到系统安全存储（macOS 钥匙串 / Windows DPAPI）。浏览器、普通设置 JSON、任务记录和 `localStorage` 都不会保存或回显完整密钥。普通模型、声线和混音默认值保存在 `work/.podcast-dubber-settings.json`。跨期声纹向量仅保存在本机 `work/speaker-identities.json`，不会通过网页 API 返回；首次启用会从 sherpa-onnx 官方发布页下载约 27 MB 的 CAM++ 模型。

## Windows 桌面应用

在 Windows 上可以把本机网页包进原生窗口（基于系统自带的 Edge WebView2），双击即用：

```powershell
# 开发模式：直接用当前源码开桌面窗口
.venv\Scripts\python -m podcast_dubber.cli app

# 构建免安装 exe（产物在 dist\PodcastDubber\）
powershell -NoProfile -ExecutionPolicy Bypass -File packaging\build_windows.ps1
```

- 构建脚本会自动创建 `.venv`、安装依赖（含 pywebview、PyInstaller）、跑测试、生成图标并打包；产物是 `dist\PodcastDubber\PodcastDubber.exe` 免安装文件夹，整个拷走即可。
- 桌面版的数据（`work/`、`outputs/`）放在 `%LOCALAPPDATA%\PodcastDubber`，不会写在 exe 旁边。
- 密钥在设置中心勾选保存后使用 Windows DPAPI 按当前用户加密，存放在数据目录的 `.podcast-dubber-secrets.json`。
- 仍然需要 FFmpeg 和 FFprobe 在 PATH 中（例如 `winget install Gyan.FFmpeg`）。
- 未安装 pywebview 时 `app` 命令会回退为打开系统浏览器，与 `serve` 一致。

设置界面在 macOS 和 Windows 上都有原生体验（钥匙串 / DPAPI 安全存储）；分阶段 CLI 可在具备 Python、FFmpeg 和相应 API 凭据的其他系统上运行，但尚未作为正式支持平台持续验证。

## 系统要求

| 组件 | 用途 | 必需 |
| --- | --- | --- |
| Python 3.9+ | 应用与流水线 | 是 |
| FFmpeg / FFprobe | 标准化、响度、混音和编码 | 是 |
| sherpa-onnx / CAM++ | 本机跨期人物声纹匹配 | 安装项目时自动安装 |
| macOS | 网页设置和钥匙串集成 | 网页推荐环境 |
| 阿里云百炼 / DashScope | Fun-ASR、千问 TTS；也可承担翻译 | 是 |
| DeepSeek API | 默认中文翻译 | 选择 DeepSeek 时 |
| Demucs | 更高质量的分析参考轨 | 可选 |

阿里转写服务需要能够从公网读取单集音频 URL。私有文件或过期签名地址需要先放到你控制的公网存储，或使用人工时间线入口。

## 五分钟开始

### 1. 安装

```bash
git clone https://github.com/nasonliu/podcast-dubber.git
cd podcast-dubber

# macOS
brew install ffmpeg

python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -e .
```

需要 Demucs 时：

```bash
python3 -m pip install -e '.[separation]'
```

### 2. 启动网页

```bash
podcast-dubber serve
```

打开 <http://127.0.0.1:8765>，进入“设置”：

1. 填写阿里云百炼 API Key 和与其配套的 Workspace Host；
2. 选择 DeepSeek 或千问作为翻译模型；
3. 如果使用 DeepSeek，填写 DeepSeek API Key；
4. 测试连接并保存设置；
5. 输入 RSS 或从“发现英文播客”选择节目，选择单集后开始制作。

密钥不会写入任务 JSON。默认只保存在当前服务进程内存中；只有明确勾选时才保存到系统安全存储（macOS 钥匙串 / Windows DPAPI）。不要把真实密钥写入 `.env.example`、Issue、日志或截图。

### 3. 使用环境变量（CLI）

```bash
export DASHSCOPE_API_KEY='YOUR_DASHSCOPE_API_KEY'
export DASHSCOPE_BASE_URL='https://YOUR_WORKSPACE_ID.cn-beijing.maas.aliyuncs.com/api/v1'

export DEEPSEEK_API_KEY='YOUR_DEEPSEEK_API_KEY'
export DEEPSEEK_BASE_URL='https://api.deepseek.com'
```

阿里 API Key 与 Workspace Host 必须属于相匹配的地域和工作空间上下文，不能把不同账户或地域的值混用。

完整安装和供应商配置见 [安装指南](docs/installation.md) 与 [配置参考](docs/configuration.md)。

## 网页制作步骤

1. 从热门榜、搜索结果、已保存播客或手动 RSS 载入节目。
2. 选择单集并确认你拥有制作衍生译配版本的权利。
3. 选择自动说话人分离、声线、中文响度、原声避让和淡变参数。
4. 启动任务，在进度页查看每一阶段和分段数量。
5. 完成后直接试听或下载 WAV、MP3 和 AI 声明。
6. 老成品只有一个声音时，使用“重新按角色制作”新建版本；此操作会重新产生模型调用费用，但不会覆盖原文件。

详见 [网页界面指南](docs/web-interface.md)。偏好命令行时，请查看 [CLI 参考](docs/cli-reference.md)。

## 输出与恢复

```text
work/<job_id>/
├── job.json
├── transcript.json
├── translation.zh-CN.json
├── tts/
├── aligned/
└── dialogue.zh-CN.loudnorm.wav

outputs/<job_id>/
├── dub.zh-CN.wav
├── dub.zh-CN.mp3
└── DISCLOSURE.txt

outputs/播客资料库/<播客标题>/<单集标题>.mp3
```

`work/` 保存可恢复的中间产物。网页重启后会根据文件重新构建任务状态；失败任务可以复用已经完成的下载、分离、转写、翻译或配音片段。`work/` 和 `outputs/` 默认被 Git 忽略。

## 文档

| 文档 | 内容 |
| --- | --- |
| [文档索引](docs/README.md) | 按任务选择阅读路径 |
| [安装指南](docs/installation.md) | 系统依赖、安装与启动 |
| [配置参考](docs/configuration.md) | Provider、模型、声线和混音参数 |
| [跨期说话人声纹](docs/speaker-identity.md) | 人物匹配、结果解释、隐私、重置和排错 |
| [网页界面](docs/web-interface.md) | RSS、任务、进度、恢复和角色重制 |
| [CLI 参考](docs/cli-reference.md) | 全部命令、参数和人工校正格式 |
| [架构](docs/architecture.md) | 模块、流水线、目录和恢复检查点 |
| [故障排查](docs/troubleshooting.md) | 转写、角色、响度、语速和混音问题 |
| [隐私、版权与 AI 声明](docs/privacy-and-rights.md) | 网络边界、密钥和衍生作品责任 |

## 开发与测试

```bash
python3 -m pip install -e '.[dev]'
node --check src/podcast_dubber/web/app.js
python3 -m py_compile src/podcast_dubber/*.py
PYTHONPATH=src pytest -q
```

贡献前请阅读 [CONTRIBUTING.md](CONTRIBUTING.md)。安全问题请按 [SECURITY.md](SECURITY.md) 私下报告。

## 版权、声音和 AI 声明

- 播客译配属于衍生作品。只有在你拥有音频或许可证允许改编时才能制作和发布。
- 本项目默认使用系统声线；声音克隆只有在用户主动开启并确认获得每位说话人授权后才运行。
- 音高、语速和能量用于听感匹配；本机声纹只用于同一节目内保持人物声线一致，不推断真人姓名、性别或年龄。
- 发布成品时应保留来源、许可信息和“中文人声由 AI 合成”的披露。
- 上游模型、RSS、节目资料和音频仍受各自服务条款与版权约束。

## 许可证

代码使用 [MIT License](LICENSE)。MIT 许可证不授予任何第三方播客内容、声音、商标或模型输出的权利。
