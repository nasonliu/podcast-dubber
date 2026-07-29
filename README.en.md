# Podcast Dubber

> Turn an English podcast RSS feed into a Mandarin MP3 with speaker-aware dubbing and natural original-audio ducking.

[中文](README.md) · [Documentation](docs/README.md) · [Issues](https://github.com/nasonliu/podcast-dubber/issues)

[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-3776AB.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Status: Alpha](https://img.shields.io/badge/status-alpha-orange.svg)](#project-status)

Podcast Dubber is a local-first English-to-Mandarin podcast dubbing workflow. Give it an RSS feed, choose an episode, and it handles transcription, speaker diarization, translation, multi-voice TTS, loudness normalization, and final mixing. The complete original program remains underneath the dub and is smoothly ducked while Mandarin speech is active, preserving music, ambience, and effects without abrupt cuts.

## Features

- Load, save, browse, and audition podcast episodes from RSS feeds.
- Browse English-language Apple Podcasts charts and search via Podcast Index.
- Build a timestamped, speaker-aware English timeline with Alibaba Fun-ASR.
- Translate with DeepSeek or Qwen using duration-aware segment contracts.
- Use local CAM++ voiceprints to map episode-local diarization labels to stable per-show people, even when ASR labels swap.
- Assign each stable person a distinct Qwen voice; authorized users may optionally select Qwen or local voice cloning.
- Analyze pitch, energy, pace, and pauses; identity matching distinguishes voices within a show without inferring names, gender, or age.
- Keep Mandarin delivery at a consistent speech rate instead of stretching every sentence into its English window.
- Normalize Mandarin dialogue with two-pass EBU R128 analysis and true-peak control.
- Preserve the full original program and duck it with a configurable fade envelope under Mandarin dialogue.
- Show per-stage and per-segment progress and resume from durable intermediate artifacts.
- Rebuild an older single-voice job as a separate speaker-aware revision without overwriting the original MP3.
- Archive MP3 files by podcast and episode title with title, album, and AI-disclosure metadata.

## Pipeline

```text
RSS / podcast episode
        │
        ▼
Download and normalize to 48 kHz PCM
        │
        ├── analysis reference ──► Fun-ASR diarization ──► delivery analysis
        │                                                   │
        │                                                   ▼
        │                                        DeepSeek / Qwen translation
        │                                                   │
        │                                                   ▼
        │                                        multi-speaker Qwen TTS
        │                                                   │
        ▼                                                   ▼
full original audio ──► smooth ducking ◄── natural alignment + loudness normalization
                                   │
                                   ▼
                            Mandarin WAV / MP3
```

Separated stems are analysis references. The final mix uses the complete original program as its bed and lowers it smoothly while Mandarin dialogue is active.

## Cross-episode speaker identity

Fun-ASR labels such as `speaker-1` and `speaker-2` are valid only inside one episode. The local CAM++ layer maps them to stable `person-###` records within the same RSS show, so hosts and guests retain their Mandarin voices when ASR labels swap in later episodes.

Reuse requires a minimum similarity, a clear margin over the runner-up, and mutual one-to-one matching. Ambiguous or insufficient reference audio creates a new person instead of guessing from `speaker-1`. The UI percentage is cosine similarity, not a real-world identity probability.

The first run downloads an approximately 27 MB model. Reference clips and 192-dimensional embeddings remain under local `work/`. See the [cross-episode speaker identity guide](docs/speaker-identity.en.md) for matching behavior, privacy, reset, migration, and troubleshooting.

## Project status

The current release is **0.1.0 Alpha**. It is intended for personal, local, human-reviewed production—not unattended publishing. Podcast recording styles vary widely, so diarization, translation, voice matching, and the final mix still require listening review.

The local service binds to `127.0.0.1`. Provider keys stay in memory unless the user explicitly saves them to macOS Keychain or Windows DPAPI. Cross-episode speaker embeddings stay in `work/speaker-identities.json` and are never returned by the web API. The first identity-enabled job downloads an approximately 27 MB CAM++ model from the official sherpa-onnx release.

## Requirements

| Component | Purpose | Required |
| --- | --- | --- |
| Python 3.9+ | Application and pipeline | Yes |
| FFmpeg / FFprobe | Normalization, loudness, mixing, encoding | Yes |
| sherpa-onnx / CAM++ | Local cross-episode speaker identity matching | Installed with the project |
| macOS | Web settings and Keychain integration | Recommended for the web UI |
| Alibaba Cloud Model Studio / DashScope | Fun-ASR, Qwen TTS, optionally translation | Yes |
| DeepSeek API | Default translation provider | When DeepSeek is selected |
| Demucs | Higher-quality analysis reference | Optional |

Cloud ASR must be able to fetch the episode audio from a public URL. Private files or expired signed URLs must be placed on public storage you control, or supplied through the manual timeline workflow.

## Five-minute setup

### 1. Install

```bash
git clone https://github.com/nasonliu/podcast-dubber.git
cd podcast-dubber

# macOS
brew install ffmpeg

python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -e .
```

Optional Demucs support:

```bash
python3 -m pip install -e '.[separation]'
```

### 2. Start the web UI

```bash
podcast-dubber serve
```

Open <http://127.0.0.1:8765>, then open **Settings**:

1. Enter an Alibaba Cloud Model Studio API key and its matching Workspace Host.
2. Choose DeepSeek or Qwen for translation.
3. Enter a DeepSeek key when DeepSeek is selected.
4. Test the connections and save the settings.
5. Paste an RSS feed or choose a show from podcast discovery, select an episode, and start the job.

Keys are never written to job JSON. They remain in process memory by default and are saved to the platform secure store (macOS Keychain or Windows DPAPI) only when explicitly requested. Never put real credentials in `.env.example`, issues, logs, or screenshots.

### 3. Environment variables for the CLI

```bash
export DASHSCOPE_API_KEY='YOUR_DASHSCOPE_API_KEY'
export DASHSCOPE_BASE_URL='https://YOUR_WORKSPACE_ID.cn-beijing.maas.aliyuncs.com/api/v1'

export DEEPSEEK_API_KEY='YOUR_DEEPSEEK_API_KEY'
export DEEPSEEK_BASE_URL='https://api.deepseek.com'
```

The Alibaba API key and Workspace Host must belong to a matching region and workspace context. Do not mix values from different accounts or regions.

See the Chinese [installation guide](docs/installation.md) and [configuration reference](docs/configuration.md) for the complete operational details.

## Web workflow

1. Load a show from charts, search, saved feeds, or a manually entered RSS URL.
2. Select an episode and confirm that you have the right to create a derivative dub.
3. Configure diarization, voices, Mandarin loudness, original-audio ducking, and fade duration.
4. Start the job and monitor each stage and segment count.
5. Audition or download the WAV, MP3, and AI disclosure when processing completes.
6. For an older single-voice output, choose **重新按角色制作** to create a new speaker-aware revision. This incurs new provider usage but preserves the original files.

See the Chinese [web interface guide](docs/web-interface.md) or [CLI reference](docs/cli-reference.md).

## Outputs and recovery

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

outputs/播客资料库/<podcast title>/<episode title>.mp3
```

`work/` contains durable recovery artifacts. After a server restart, the web app reconstructs job state from disk; failed jobs can reuse completed download, separation, transcription, translation, or TTS work. Both `work/` and `outputs/` are ignored by Git.

## Documentation

Most detailed documentation is currently maintained in Chinese; the speaker-identity guide is bilingual:

| Document | Contents |
| --- | --- |
| [Documentation index](docs/README.md) | Task-based reading paths |
| [Installation](docs/installation.md) | Dependencies, installation, startup |
| [Configuration](docs/configuration.md) | Providers, models, voices, audio parameters |
| [Speaker identity](docs/speaker-identity.en.md) | Matching behavior, privacy, reset, migration, troubleshooting |
| [Web interface](docs/web-interface.md) | RSS, jobs, progress, recovery, speaker redo |
| [CLI reference](docs/cli-reference.md) | Every command, option, and manual contract |
| [Architecture](docs/architecture.md) | Modules, stages, data, and checkpoints |
| [Troubleshooting](docs/troubleshooting.md) | Provider, speaker, speed, loudness, and mix issues |
| [Privacy and rights](docs/privacy-and-rights.md) | Network boundaries, secrets, derivative rights |

## Development

```bash
python3 -m pip install -e '.[dev]'
node --check src/podcast_dubber/web/app.js
python3 -m py_compile src/podcast_dubber/*.py
PYTHONPATH=src pytest -q
```

Read [CONTRIBUTING.md](CONTRIBUTING.md) before contributing. Report security issues privately according to [SECURITY.md](SECURITY.md).

## Rights, voices, and AI disclosure

- Podcast dubbing creates a derivative work. Process or publish material only when you own it or its license permits adaptation.
- The default workflow uses system voices. Local identity matching compares embeddings for continuity but does not clone or impersonate the original voice.
- Voice cloning is a separate, disabled-by-default feature and runs only after the user confirms authorization for every speaker.
- Pitch, pace, and energy are used only for perceptual voice matching; neither those features nor voiceprints determine a person's name, gender, or age.
- Published outputs should retain source attribution, license information, and an AI-generated Mandarin voice disclosure.
- Upstream models, RSS metadata, shows, and recordings remain subject to their own terms and copyrights.

## License

The code is available under the [MIT License](LICENSE). The license grants no rights to third-party podcasts, voices, trademarks, or model outputs.
