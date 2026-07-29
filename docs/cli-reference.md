# CLI 参考

[文档索引](README.md) · [安装指南](installation.md) · [架构](architecture.md)

## 全局语法

```bash
podcast-dubber [--root ROOT] <command> [options]
```

`--root` 指定包含 `work/` 和 `outputs/` 的数据根目录，默认是当前目录。它是全局参数，必须写在子命令前：

```bash
podcast-dubber --root /path/to/data status my-job
```

任务编号必须以小写字母或数字开头，只能包含小写字母、数字、`_`、`-`，最长 64 个字符。

## 完整分阶段示例

```bash
podcast-dubber init demo-episode \
  --source 'https://media.example.org/episode.mp3' \
  --title 'Example Episode' \
  --license-name 'Owner permission' \
  --license-url 'https://example.org/rights' \
  --attribution 'Source: Example Podcast' \
  --allow-derivatives

podcast-dubber prepare demo-episode
podcast-dubber separate demo-episode --mode auto
podcast-dubber transcribe demo-episode --model fun-asr --speaker-count 2
podcast-dubber analyze demo-episode
podcast-dubber translate demo-episode --provider deepseek --model deepseek-v4-flash
podcast-dubber synthesize demo-episode --provider qwen --speech-rate 1.0
podcast-dubber align demo-episode
podcast-dubber normalize demo-episode --target-lufs -18 --true-peak-db -1.5
podcast-dubber mix demo-episode \
  --background-volume 1.0 \
  --voice-volume 1.1 \
  --original-ducking-level 0.10 \
  --duck-fade-seconds 0.35 \
  --limiter 0.85
podcast-dubber status demo-episode
```

## `init`

创建任务和版权清单：

```bash
podcast-dubber init <job_id> \
  --source URL_OR_PATH \
  --title TITLE \
  --license-name NAME \
  --license-url URL \
  --attribution TEXT \
  --allow-derivatives
```

所有选项都必需。`--allow-derivatives` 表示用户已经确认拥有改编权，不是程序替用户授予许可。

## `prepare`

下载或复制源音频，并标准化为 48 kHz、双声道、16-bit PCM WAV：

```bash
podcast-dubber prepare <job_id>
```

## `separate`

生成分析用背景和对白参考轨：

```bash
podcast-dubber separate <job_id> \
  [--mode auto|demucs|center-cancel|frequency-gate|silence|passthrough] \
  [--allow-original-speech]
```

默认 `--mode auto`。`passthrough` 会保留可辨认原人声，必须同时使用 `--allow-original-speech`。最终混音不直接用背景 stem 替代原节目，而是避让完整原声。

## `transcribe`

生成带时间戳和角色标签的英文时间线：

```bash
podcast-dubber transcribe <job_id> \
  [--manual-timeline FILE] \
  [--model MODEL] \
  [--no-speaker-diarization] \
  [--speaker-count 2]
```

- 默认模型：`fun-asr`。
- 默认开启说话人分离。
- `--speaker-count` 允许 2–100，只是提示，不保证结果一定相同。
- 使用 `--no-speaker-diarization` 时，应配合 `--model qwen3-asr-flash-filetrans`。
- `--manual-timeline` 跳过远程 ASR，导入人工 JSON。

人工时间线格式：

```json
{
  "segments": [
    {
      "id": "seg-0001",
      "speaker": "host",
      "start": 0.4,
      "end": 3.8,
      "text": "Welcome to the show."
    }
  ]
}
```

可参考 [`examples/nasa_liftoff_timeline.json`](../examples/nasa_liftoff_timeline.json)。

## `analyze`

为每段增加非生物表达特征：

```bash
podcast-dubber analyze <job_id>
```

分析内容包括 RMS、峰值、相对能量、源语速、停顿、标点情绪启发和感知音高。它不识别真人身份。

## `translate`

生成中文译配 JSON：

```bash
podcast-dubber translate <job_id> \
  [--manual-translation FILE] \
  [--provider qwen|deepseek] \
  [--model MODEL]
```

CLI 默认 Provider 是 `qwen`；网页默认是 DeepSeek。常用组合：

```bash
podcast-dubber translate <job_id> --provider deepseek --model deepseek-v4-flash
podcast-dubber translate <job_id> --provider qwen --model qwen-plus
```

人工译文必须和英文时间线拥有完全相同的段 ID：

```json
{
  "segments": [
    {
      "id": "seg-0001",
      "zh_text": "欢迎收听本期节目。",
      "voice_affect": "温暖自然",
      "tone": "亲切",
      "pacing": "平稳",
      "emotion": "自然",
      "pauses": "句末短停",
      "emphasis": "欢迎",
      "delivery": "播客开场"
    }
  ]
}
```

参考 [`examples/nasa_liftoff_translation.zh-CN.json`](../examples/nasa_liftoff_translation.zh-CN.json)。

## `synthesize`

逐段生成中文配音：

```bash
podcast-dubber synthesize <job_id> \
  [--provider qwen|macos] \
  [--voice longanlingxin|longanlufeng] \
  [--speech-rate 1.0]
```

- 默认 Provider：`qwen`。
- 默认语速：1.0。
- `macos` 用于无云端 TTS 的工程验收，不代表正式成品质感。
- 已存在且可探测的 TTS WAV 会被复用。

网页支持更多千问系统声线和按角色自动推荐；CLI 的 `--voice` 仅公开两个基础选项。

## `align`

把 TTS 片段放回时间线：

```bash
podcast-dubber align <job_id> [--fit-to-window]
```

默认保持 TTS 自然语速，并在冲突时顺延。`--fit-to-window` 启用旧式窗口适配，会改变片段速度，可能造成不自然的忽快忽慢。

## `normalize`

对中文对白执行两遍 EBU R128 统一：

```bash
podcast-dubber normalize <job_id> \
  [--target-lufs -18] \
  [--true-peak-db -1.5]
```

默认目标为 -18 LUFS，真峰值为 -1.5 dBTP。

## `mix`

把中文对白与完整原播客混合：

```bash
podcast-dubber mix <job_id> \
  [--background-volume 1.0] \
  [--voice-volume 1.10] \
  [--limiter 0.85] \
  [--original-ducking-level 0.10] \
  [--duck-fade-seconds 0.35]
```

中文语音时间窗会生成连续避让包络。句内短停顿不会反复拉高原声；相邻语句会合并成避让组，降低抽动和爆音风险。

## `status`

显示任务检查点：

```bash
podcast-dubber status <job_id>
```

检查项包括 prepared、separated、transcribed、translated、synthesized、aligned、loudness_normalized 和 completed。

## `serve`

启动本机网页：

```bash
podcast-dubber serve [--host 127.0.0.1] [--port 8765]
```

默认只监听本机。网页使用平台安全存储保存用户明确选择持久化的密钥，不建议暴露到局域网或公网。

## `app`

在本机窗口中打开同一个界面（Windows 上基于系统自带的 Edge WebView2）：

```bash
podcast-dubber app
```

服务改为监听临时端口；未安装 pywebview（`pip install -e '.[desktop]'`）时回退为打开系统浏览器。打包成免安装 exe 见项目根 README 的 Windows 桌面应用章节。

## 模型环境变量

```bash
export PODCAST_TRANSCRIBE_MODEL='fun-asr'
export PODCAST_TRANSLATION_MODEL='deepseek-v4-flash'
export PODCAST_TRANSLATION_BATCH_SIZE=50
export PODCAST_TTS_MODEL='qwen-audio-3.0-tts-plus'
```

Provider 密钥和端点见 [配置参考](configuration.md)。
