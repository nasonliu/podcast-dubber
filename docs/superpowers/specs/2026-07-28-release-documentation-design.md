# Podcast Dubber Release Documentation Design

## Objective

Replace the current development-oriented README with a release-quality documentation set for the public `nasonliu/podcast-dubber` repository. The documentation must let a first-time user understand the product, install it, configure providers safely, run the web interface or CLI, find outputs, recover failed jobs, and troubleshoot common audio or provider failures without reading source code.

## Audience and language

- `README.md` is the primary Chinese project page.
- `README.en.md` is a complete English project page, not a short redirect.
- Detailed documents under `docs/` are maintained in Chinese.
- Both READMEs link to each other at the top.
- Commands, model identifiers, environment variables, filenames, and API field names remain in their exact technical form.

## Documentation architecture

The public documentation will use a concise front door plus focused reference documents:

```text
README.md
README.en.md
LICENSE
CONTRIBUTING.md
SECURITY.md
docs/
├── README.md
├── installation.md
├── configuration.md
├── web-interface.md
├── cli-reference.md
├── architecture.md
├── troubleshooting.md
└── privacy-and-rights.md
```

The existing examples remain under `examples/` and are linked from the CLI and manual-correction documentation.

## README contract

Both README files follow the same information order:

1. Project name, one-sentence positioning, maturity notice, and language switch.
2. A short feature list covering RSS discovery, speaker diarization, translation, multi-voice TTS, natural-speed alignment, loudness normalization, original-audio ducking, progress, recovery, and podcast-based output organization.
3. A compact pipeline overview from RSS input to final MP3.
4. Requirements and provider matrix.
5. A five-minute quick start using a virtual environment and the local web server.
6. Provider configuration without real credentials or user-specific hosts.
7. A short web workflow and a pointer to the detailed guide.
8. Output locations and data persistence behavior.
9. Documentation navigation.
10. Testing, contribution, license, copyright, AI disclosure, and rights notice.

The README must not contain an exhaustive CLI reference, long troubleshooting narratives, provider response schemas, or internal development history.

## Detailed document responsibilities

### `docs/README.md`

Acts as the documentation index. It provides a task-based navigation table and directs new users to installation, configuration, and the web guide in that order.

### `docs/installation.md`

Documents Python 3.9+, FFmpeg/FFprobe, optional Demucs, virtual environment setup, editable installation, service startup, supported operating-system boundaries, and installation verification commands.

### `docs/configuration.md`

Documents every user-facing provider and audio setting that exists in the code. It explains the matching relationship among the DashScope API key, regional Workspace Host, Fun-ASR, Qwen TTS, DeepSeek translation, model overrides, speaker-count hint, separation mode, speech rate, loudness, ducking, fade duration, and limiter. It states that Workspace Host and key must belong to the same region/workspace context.

### `docs/web-interface.md`

Documents settings, saved RSS feeds, podcast discovery, episode selection, rights confirmation, job progress, retry/resume behavior, completed outputs, and the non-destructive “重新按角色制作” workflow. It explains which actions incur new provider charges.

### `docs/cli-reference.md`

Documents the global `--root` option and every current subcommand: `init`, `prepare`, `separate`, `transcribe`, `analyze`, `translate`, `synthesize`, `align`, `normalize`, `mix`, `status`, and `serve`. Options and defaults must be derived from current `--help` output. It includes one complete staged workflow and manual timeline/translation examples.

### `docs/architecture.md`

Explains the local HTTP server, RSS/discovery layer, job registry, resumable artifact pipeline, provider calls, audio processing stages, `work/`, `outputs/`, and `outputs/播客资料库/`. It includes the stage sequence and identifies which intermediate artifacts form recovery checkpoints.

### `docs/troubleshooting.md`

Uses symptom → likely cause → action entries for missing FFmpeg, provider authentication, mismatched Workspace Host, `FILE_DOWNLOAD_FAILED`, long-running ASR, one detected speaker, incorrect voice assignment, low Mandarin loudness, original audio too loud, clicks/pops, uneven speed, missing Demucs, and safe resume behavior. It must distinguish stage completion from real listening acceptance.

### `docs/privacy-and-rights.md`

Explains Keychain/session secret handling, ignored runtime files, localhost-only default binding, public media URLs sent to providers, RSS and discovery network access, output metadata, derivative-work responsibility, non-biometric voice matching, AI-generated voice disclosure, and the rule against committing credentials.

### `CONTRIBUTING.md`

Defines local setup, test commands, code and documentation expectations, secret hygiene, scope discipline, and a pull-request checklist suitable for a small Python project.

### `SECURITY.md`

Defines supported-version scope, private vulnerability reporting guidance without publishing personal contact information, credential incident response, and explicit instructions not to include keys, signed URLs, private feeds, or copyrighted audio in issue reports.

### `LICENSE`

Uses the MIT License with copyright attributed to `nasonliu`.

## Source-of-truth rules

- CLI syntax comes from `python3 -m podcast_dubber.cli <command> --help`.
- Defaults come from `settings.py`, `cli.py`, and the web form; documentation must call out web/CLI differences where they exist.
- Provider behavior comes from the current pipeline implementation and contract tests.
- Claims about recovery and output paths come from `JobPaths`, manifest handling, and catalog publishing behavior.
- The documentation does not promise voice cloning, factual gender/age recognition, perfect separation, exact timing, or unattended publishing quality.

## Security and privacy constraints

- Never include real API keys, GitHub tokens, signed media URLs, user-specific Workspace Hosts, account names other than the public repository handle, or local `Application Support` paths.
- Use placeholders such as `YOUR_DASHSCOPE_API_KEY` and `YOUR_WORKSPACE_ID`.
- Keep `.env.example` non-secret and aligned with documented environment variables.
- Preserve `.gitignore` coverage for settings, runtime artifacts, audio, caches, certificates, and local environment files.
- Link to `SECURITY.md` for vulnerability and credential incident guidance.

## Validation

Documentation completion requires all of the following:

- Every relative Markdown link resolves to an existing tracked file or anchor.
- Every documented CLI command and option exists in current help output.
- Environment-variable names match source code and `.env.example`.
- No secret-like token, private key, user-specific Workspace Host, MP3, WAV, or runtime settings file is staged.
- `node --check src/podcast_dubber/web/app.js` succeeds.
- `python3 -m py_compile src/podcast_dubber/*.py` succeeds.
- `PYTHONPATH=src pytest -q` passes.
- The final Git commit contains only intended release documentation and related metadata changes.

## Publishing

After validation, commit the documentation rewrite on `main` and push it to the existing public repository. Re-check the remote repository tree to confirm that no runtime media, settings, or credential file was introduced.
