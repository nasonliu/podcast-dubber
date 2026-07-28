# 参与贡献

感谢你改进 Podcast Dubber。项目仍处于早期阶段，提交应保持范围清晰、可测试，并避免把受版权保护的音频或任何凭据带入仓库。

## 开发环境

```bash
git clone https://github.com/nasonliu/podcast-dubber.git
cd podcast-dubber
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -e '.[dev]'
```

音频测试需要系统已安装 `ffmpeg` 和 `ffprobe`。高质量分离功能可额外安装：

```bash
python3 -m pip install -e '.[separation]'
```

## 修改原则

- 一次提交只解决一个清晰问题，不顺带重构无关模块。
- 新行为或缺陷修复必须补充自动化测试。
- 修改 CLI、设置项、输出路径或恢复行为时，同步更新 README 和对应的 `docs/` 文档。
- 不要提交真实 API Key、Workspace Host、签名媒体 URL、私有 RSS、下载音频或 `work/`、`outputs/` 运行产物。
- 说话人听感分析只能描述非生物特征，不得宣称识别真人身份、年龄或性别。
- 音频改动除测试外还应进行真实播放验收，检查响度、真峰值、语速、进出点和原声避让。

## 验证

提交前运行：

```bash
node --check src/podcast_dubber/web/app.js
python3 -m py_compile src/podcast_dubber/*.py
PYTHONPATH=src pytest -q
git diff --check
```

## Pull Request 清单

- [ ] 变更范围和原因写清楚。
- [ ] 新行为有测试，完整测试通过。
- [ ] 用户可见行为已同步到文档。
- [ ] 没有包含密钥、私有地址、签名 URL 或音频素材。
- [ ] 涉及音频处理时，已记录实际试听和测量结果。
- [ ] 没有把第三方播客内容作为测试夹具提交。

安全问题不要通过公开 Issue 报告，请阅读 [SECURITY.md](SECURITY.md)。
