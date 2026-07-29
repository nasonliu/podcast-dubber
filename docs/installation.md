# 安装指南

[文档索引](README.md) · [配置参考](configuration.md) · [网页界面](web-interface.md)

## 支持边界

- Python：3.9 或更高版本。
- 音频工具：必须有 `ffmpeg` 和 `ffprobe`。
- 网页界面：支持 macOS 与 Windows；持久化密钥分别使用 macOS 钥匙串和 Windows DPAPI。
- CLI：可在其他系统运行，但需要自行提供 FFmpeg 和 API 凭据。
- Demucs：可选，只影响分析参考轨质量，不是生成最终混音的必需组件。

## macOS 安装

### 1. 安装系统依赖

使用 Homebrew：

```bash
brew install python ffmpeg
```

确认工具可用：

```bash
python3 --version
ffmpeg -version
ffprobe -version
```

### 2. 获取源码

```bash
git clone https://github.com/nasonliu/podcast-dubber.git
cd podcast-dubber
```

### 3. 创建虚拟环境

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install --upgrade pip
python3 -m pip install -e .
```

安装完成后：

```bash
podcast-dubber --help
```

### 4. 可选：安装 Demucs

```bash
python3 -m pip install -e '.[separation]'
```

确认：

```bash
demucs --help
```

如果不安装，网页的 `auto` 分离模式会使用内置后备方式。最终成品仍以完整原播客为底进行避让混音。

## 启动网页服务

```bash
podcast-dubber serve
```

默认监听：

```text
http://127.0.0.1:8765
```

使用其他端口：

```bash
podcast-dubber serve --port 9000
```

默认只监听本机回环地址。不要为了远程访问直接改成 `0.0.0.0`；网页包含供应商配置和本机任务资料，没有认证层。

## 指定数据目录

全局 `--root` 决定 `work/` 和 `outputs/` 所在位置：

```bash
podcast-dubber --root /path/to/podcast-data serve
```

注意 `--root` 必须放在子命令前。CLI 的其他命令也遵循相同规则：

```bash
podcast-dubber --root /path/to/podcast-data status my-job
```

## 开发环境

```bash
python3 -m pip install -e '.[dev]'
node --check src/podcast_dubber/web/app.js
python3 -m py_compile src/podcast_dubber/*.py
PYTHONPATH=src pytest -q
```

## 卸载

如果使用虚拟环境安装，退出后删除 `.venv/` 即可移除 Python 环境。任务数据位于所选根目录的 `work/` 和 `outputs/`，不会随虚拟环境一起删除。

删除任务数据前应先备份需要保留的 MP3、WAV、清单和人工修订 JSON。不要对不明确的目录执行递归删除。

## 下一步

继续阅读 [配置参考](configuration.md)，然后按 [网页界面指南](web-interface.md) 制作第一期节目。
