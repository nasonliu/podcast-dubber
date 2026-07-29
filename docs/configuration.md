# 配置参考

[文档索引](README.md) · [安装指南](installation.md) · [故障排查](troubleshooting.md)

## Provider 分工

| Provider / 工具 | 默认用途 | 是否可替换 |
| --- | --- | --- |
| 阿里 Fun-ASR | 英文转写、时间戳、说话人分离 | 关闭分离时可用 `qwen3-asr-flash-filetrans` |
| DeepSeek | 网页默认中文翻译 | 可切换到 `qwen-plus` |
| 千问 TTS | 多角色中文配音 | CLI 可用 macOS 系统声线做工程验收 |
| FFmpeg / FFprobe | 标准化、对齐、响度、避让、编码 | 不可替换 |
| Demucs | 高质量分析参考轨 | 可选，有后备模式 |

## 阿里云百炼 / DashScope

需要：

- `DASHSCOPE_API_KEY`
- `DASHSCOPE_BASE_URL`，或网页中的 Workspace Host

示例：

```bash
export DASHSCOPE_API_KEY='YOUR_DASHSCOPE_API_KEY'
export DASHSCOPE_BASE_URL='https://YOUR_WORKSPACE_ID.cn-beijing.maas.aliyuncs.com/api/v1'
```

API Key 与 Workspace Host 必须属于相匹配的地域、账户和工作空间上下文。把北京地域的 Key 与其他地域端点混用，或把不同 Workspace 的值拼在一起，可能得到 401、无权限或模型不可用错误。

网页接受工作空间域名，并自动补全协议和 `/api/v1`。只允许可信的阿里云百炼域名，避免把密钥发往任意主机。

### 转写模型

- 网页开启“自动区分不同说话人”时：`fun-asr`。
- 网页关闭说话人分离时：`qwen3-asr-flash-filetrans`。
- CLI `transcribe` 默认：`fun-asr` 且开启说话人分离。
- 流水线函数在未显式传模型时仍保留 `qwen3-asr-flash-filetrans` 兼容默认；普通用户应以网页和 CLI 行为为准。

Fun-ASR 的说话人标签只是当前录音内的聚类结果，下一期可能交换编号。网页默认开启“跨期声纹匹配”，使用本机 sherpa-onnx CAM++ 把临时标签映射为节目级 `person-###`。只有相似度至少 0.60、与次优候选至少相差 0.05、并满足一对一互选时才复用人物；否则建立新人物，避免猜错声线。首次使用会下载约 27 MB 模型到 `work/models/`。完整规则、文件位置和重置方法见 [跨期说话人声纹指南](speaker-identity.md)。

### 千问 TTS

默认模型：

```bash
export PODCAST_TTS_MODEL='qwen-audio-3.0-tts-plus'
```

网页允许主要和第二说话人手动选择系统声线；其他角色使用自动推荐。自动模式参考每个角色的感知音高、节奏和能量，并尽量避免重复声线。

## DeepSeek

```bash
export DEEPSEEK_API_KEY='YOUR_DEEPSEEK_API_KEY'
export DEEPSEEK_BASE_URL='https://api.deepseek.com'
```

网页可选模型：

- `deepseek-v4-flash`（默认）
- `deepseek-v4-pro`

翻译批大小默认 50 段，可在 CLI 环境中调整：

```bash
export PODCAST_TRANSLATION_BATCH_SIZE=50
```

允许范围为 1–100。批次越大，上下文越完整，但单次失败的重试成本和响应时间也越高。

## 千问翻译

不使用 DeepSeek 时可选择 `qwen-plus`：

```bash
podcast-dubber translate <job_id> --provider qwen --model qwen-plus
```

此时同一个 `DASHSCOPE_API_KEY` 承担转写、翻译和配音。

## 网页默认设置

| 设置 | 默认值 | 作用 |
| --- | ---: | --- |
| 翻译 Provider | DeepSeek | 生成中文译文 |
| 翻译模型 | `deepseek-v4-flash` | 翻译质量与成本 |
| 说话人分离 | 开启 | Fun-ASR 输出不同角色 |
| 预计人数 | 自动（0） | 可提示 2–100 人 |
| 主要 / 第二声线 | 自动 | 按听感推荐系统声线 |
| 分离模式 | `auto` | 生成分析参考轨 |
| 中文人声音量 | 1.10 | 最终混音中的中文增益 |
| 原播客音量 | 1.00 | 完整原声基础增益 |
| 峰值限制 | 0.85 | 最终输出限幅 |
| 人声响度统一 | 开启 | 两遍 EBU R128 |
| 目标响度 | -18 LUFS | 中文对白综合响度 |
| 人声真峰值 | -1.5 dBTP | 中文对白峰值上限 |
| 保持中文原速 | 开启 | 不逐句硬塞英文窗口 |
| 中文语速 | 1.00× | TTS 全片统一语速 |
| 中文出现时原声保留 | 0.10 | 中文期间保留 10% 原声 |
| 原声淡变时间 | 0.35 秒 | 压低和恢复的过渡时间 |

## 分离模式

| 模式 | 说明 |
| --- | --- |
| `auto` | 有 Demucs 时使用 `htdemucs`，否则选择后备处理 |
| `demucs` | 强制使用 Demucs；未安装时失败 |
| `center-cancel` | 中央声道抵消，适合部分立体声节目 |
| `frequency-gate` | 保留部分低频和高频，牺牲语音频段 |
| `silence` | 分析背景为空，适合安全工程验证 |
| `passthrough` | CLI 专用；保留原人声，必须显式允许 |

这些模式主要影响分析参考轨。最终成品使用完整原播客，通过时间包络进行原声避让。

## 密钥保存

- 网页输入的密钥先进入当前服务进程内存。
- 只有勾选“保存到系统安全存储”后才持久化（macOS 钥匙串 / Windows DPAPI）。
- 网页不会回显完整密钥。
- `work/.podcast-dubber-settings.json` 保存普通偏好和可能具有私密性的 Host，不保存 API Key，并被 Git 忽略。
- CLI 环境变量只在当前 shell 或你的 shell 配置中存在；不要写入仓库。

密钥安全和网络边界见 [隐私、版权与 AI 声明](privacy-and-rights.md)。
