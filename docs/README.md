# Podcast Dubber 文档

[返回中文 README](../README.md) · [English README](../README.en.md)

## 新用户阅读顺序

1. [安装指南](installation.md)：安装 Python、FFmpeg 和 Podcast Dubber。
2. [配置参考](configuration.md)：配置阿里云百炼、DeepSeek、声线和混音参数。
3. [跨期说话人声纹](speaker-identity.md)：理解人物匹配、隐私和失败时的安全降级。
4. [网页界面指南](web-interface.md)：从 RSS 选择节目并完成第一期中文译配。

## 按任务查找

| 你要做什么 | 阅读 |
| --- | --- |
| 安装或升级本机环境 | [安装指南](installation.md) |
| 配置 API Key、Workspace Host 或模型 | [配置参考](configuration.md) |
| 保持主持人和嘉宾跨期声线一致 | [跨期说话人声纹](speaker-identity.md) |
| 使用 RSS、热门榜、历史任务和角色重制 | [网页界面](web-interface.md) |
| 分阶段运行或人工修订 JSON | [CLI 参考](cli-reference.md) |
| 理解流水线、目录和断点恢复 | [架构](architecture.md) |
| 解决转写失败、单一声线、低音量、爆音或语速问题 | [故障排查](troubleshooting.md) |
| 了解密钥、联网、版权和 AI 声明 | [隐私、版权与 AI 声明](privacy-and-rights.md) |
| 参与开发 | [贡献指南](../CONTRIBUTING.md) |
| 私下报告漏洞 | [安全政策](../SECURITY.md) |

## 快速诊断

```bash
ffmpeg -version
ffprobe -version
python3 --version
podcast-dubber --help
PYTHONPATH=src pytest -q
```

网页默认地址是 <http://127.0.0.1:8765>。如果任务看起来长时间没有变化，先打开任务详情查看当前阶段、分段数量、最近活动和重试次数，再参考 [故障排查](troubleshooting.md)。

## 文档约定

- 命令均从仓库根目录执行。
- `<job_id>` 表示只含小写字母、数字、`_`、`-` 的任务编号，最长 64 个字符。
- `YOUR_...` 表示必须由用户在本机替换的占位符，不应提交到 Git。
- 网页默认值与 CLI 默认值不完全相同，具体差异在 [配置参考](configuration.md) 标出。
- 完成一个流水线阶段不代表音频已经通过验收；最终仍需试听和测量。
