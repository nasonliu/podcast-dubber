# 架构与数据流

[文档索引](README.md) · [CLI 参考](cli-reference.md) · [隐私与版权](privacy-and-rights.md)

## 设计目标

Podcast Dubber 是单机、文件驱动、可恢复的制作流水线。核心原则：

- 每个阶段把可检查产物写入磁盘；
- 远程模型失败时保留已经完成的本地工作；
- 密钥不进入任务清单；
- 中文语速、响度和原声避让分别处理，避免一个步骤同时改变多个听感维度；
- 最终混音保留完整原播客，而不是用分离 stem 直接替换节目。

## 模块

| 模块 | 职责 |
| --- | --- |
| `cli.py` | 命令行解析和阶段调度 |
| `webapp.py` | 本机 HTTP 服务、设置、任务队列、进度和恢复 |
| `pipeline.py` | 转写、翻译、TTS、对齐、响度和混音 |
| `core.py` | 路径契约、JSON 原子写入、FFmpeg 调用和输入验证 |
| `rss.py` | RSS / Atom 获取、解析和单集标准化 |
| `discovery.py` | Apple Podcasts 热门榜和 Podcast Index 搜索 |
| `catalog.py` | 已保存 RSS、MP3 命名、元数据和节目分类归档 |
| `settings.py` | 普通偏好、会话密钥和平台安全存储 |
| `web/` | 无框架 HTML、CSS 和 JavaScript 界面 |

## 流水线阶段

### 1. 初始化

`init_job` 创建 `work/<job_id>/job.json`，记录来源、标题、许可、署名、语言和 AI 声明。创建者必须显式确认允许改编。

### 2. 准备音频

`prepare` 下载或读取源文件，并用 FFmpeg 生成：

```text
normalized.wav   48 kHz / stereo / 16-bit PCM
```

这是后续时间轴和总时长的基准。

### 3. 分析参考轨

`separate` 生成：

```text
background.wav
dialogue-reference.wav
```

有 Demucs 时 `auto` 优先使用两轨分离，否则回退到本地后备方法。对白参考轨用于感知音高和表达分析；背景轨用于质量检查。最终混音仍使用完整 `normalized.wav`。

### 4. 英文转写

网页默认用 Fun-ASR，提交公网音频 URL、英文提示、声道 0 和可选说话人数。结果被标准化为严格时间线：

```text
transcript.json
asr.qwen.raw.json
asr.qwen.audit.json
```

`asr.qwen.*` 是兼容保留的历史文件名，Fun-ASR 结果也写入该位置。审计文件记录原始句数、接收数、丢弃原因、角色数和缺失角色数。

### 5. 表达分析

`analyze_prosody` 为每段计算：

- 时长和前置停顿；
- RMS、峰值和相对能量；
- 源语速分类；
- 标点 / Provider 情绪提示；
- 感知基频中位值。

这些是配音表现特征，不是生物身份特征。

### 6. 中文翻译

`translate` 按批次向 DeepSeek 或千问发送带 ID、角色、起止时间、英文文本和表达信息的段落。返回内容必须保持完全相同的段 ID，随后与源时间线合并为：

```text
translation.zh-CN.json
```

### 7. 多角色 TTS

`recommend_qwen_voices` 按角色聚合表达特征，推荐尽量不重复的系统声线。`synthesize` 为每段生成：

```text
tts/<segment_id>.wav
```

有效的已有 WAV 会复用。只有缺失、无效或强制重做的片段才再次请求 Provider。

### 8. 时间轴对齐

默认保持 TTS 原速，把片段放到源起点；发生冲突时顺延。对齐阶段会对片段边缘进行安全处理，组合成：

```text
aligned/<segment_id>.wav
dialogue.zh-CN.wav
```

显式 `--fit-to-window` 才会采用逐窗口速度适配。

### 9. 人声响度统一

`normalize_dialogue` 使用 FFmpeg `loudnorm` 两遍扫描：第一遍测量，第二遍按测量参数生成：

```text
dialogue.zh-CN.loudnorm.wav
```

网页默认 -18 LUFS、-1.5 dBTP。

### 10. 原声避让和最终混音

`mix` 根据中文对白活动区间创建 48 kHz 平滑增益包络：

```text
original-duck-envelope.wav
```

相邻对白区间合并成避让组，避免句内短停顿导致原声反复抽动。完整原声乘以包络后与中文对白叠加，限幅并输出 WAV / MP3。

## 目录结构

```text
<root>/
├── work/
│   ├── .podcast-dubber-settings.json
│   ├── .podcast-dubber-feeds.json
│   └── <job_id>/
│       ├── job.json
│       ├── source/
│       ├── normalized.wav
│       ├── background.wav
│       ├── dialogue-reference.wav
│       ├── transcript.json
│       ├── translation.zh-CN.json
│       ├── tts/
│       ├── aligned/
│       ├── dialogue.zh-CN.wav
│       ├── dialogue.zh-CN.loudnorm.wav
│       └── original-duck-envelope.wav
└── outputs/
    ├── <job_id>/
    │   ├── dub.zh-CN.wav
    │   ├── dub.zh-CN.mp3
    │   └── DISCLOSURE.txt
    └── 播客资料库/
        └── <播客标题>/<单集标题>.mp3
```

## 断点恢复

网页的 `JobRegistry` 同时读取内存状态和磁盘产物。服务重启后，磁盘文件是事实来源：

| 已存在产物 | 恢复位置 |
| --- | --- |
| `normalized.wav` | 分析参考轨 |
| `background.wav` + `dialogue-reference.wav` | 英文转写 |
| `transcript.json` | 表达分析或翻译 |
| `translation.zh-CN.json` | 中文配音 |
| 有效 `tts/*.wav` | 复用已完成片段 |
| `dialogue.zh-CN.wav` | 响度统一 |
| `dialogue.zh-CN.loudnorm.wav` | 最终混音 |
| `dub.zh-CN.mp3` | 已完成 |

JSON 使用临时文件加原子替换写入，避免进程中断留下半个清单。

## 并发模型

网页使用线程化 HTTP 服务响应页面和 API，但流水线通过本机锁串行执行，避免多个重型 FFmpeg / 模型任务同时争用资源。任务状态每两秒由前端轮询；阶段回调报告段数、速率、ETA、心跳和事件。

## 跨期人物身份层

Fun-ASR 的 `speaker_id` 只在单个录音内有效。配音前，`SpeakerEmbeddingEngine` 从无明显串话的长片段构建参考音频，并用本机 CAM++ 生成归一化嵌入。`SpeakerIdentityStore` 在每个 RSS 节目范围内做保守的一对一匹配，将临时 `speaker-N` 映射到稳定的 `person-###`，之后声线与克隆音色都绑定稳定人物。低置信度、候选过近、模型不可用或参考音频不足时建立本期新人物，不回退到跨期复用 ASR 编号。

原始 transcript 和时间戳不会被改写。私有嵌入保存在 `work/speaker-identities.json`；`/api/voices` 只返回人物标签、样本数、匹配分数和声线，不返回向量或逐期映射。

面向用户的匹配解释、数据清单和重置方法见 [跨期说话人声纹指南](speaker-identity.md)。

## 非目标

- 不提供账户、多租户、远程公开服务或队列集群；
- 不自动上传本地音频到对象存储；
- 不在未确认授权时克隆真人声音；
- 不保证自动识别真实姓名、性别、年龄或身份；
- 不保证无需试听即可发布。
