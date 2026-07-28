# Release Documentation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the existing development-oriented README with a bilingual, release-quality documentation set for the public Podcast Dubber repository.

**Architecture:** Keep `README.md` and `README.en.md` as concise, complete entry pages and move operational depth into focused Chinese documents under `docs/`. Add a documentation contract test that verifies required files, relative links, core CLI coverage, and absence of credential-shaped content.

**Tech Stack:** Markdown, Python 3.9+, pytest, setuptools metadata, GitHub Markdown.

---

### Task 1: Add the documentation contract test

**Files:**
- Create: `tests/test_documentation.py`

- [ ] **Step 1: Write the failing documentation contract test**

Create a unittest that requires the approved public document set, resolves local Markdown links, verifies that both READMEs link to each other, confirms every CLI command is named in `docs/cli-reference.md`, and scans tracked documentation for real-key, private-key, and user-specific Workspace Host patterns.

- [ ] **Step 2: Run the test and verify it fails for missing release documents**

Run: `PYTHONPATH=src pytest -q tests/test_documentation.py`

Expected: failure listing files such as `README.en.md`, `LICENSE`, and `docs/installation.md` that have not been created yet.

### Task 2: Add release metadata and policy files

**Files:**
- Create: `LICENSE`
- Create: `CONTRIBUTING.md`
- Create: `SECURITY.md`
- Modify: `pyproject.toml`
- Modify: `.env.example`

- [ ] **Step 1: Add the MIT License**

Use the standard MIT text with `Copyright (c) 2026 nasonliu`.

- [ ] **Step 2: Add contributor and security policies**

Document reproducible setup, the exact validation commands, documentation expectations, secret hygiene, issue-report redaction, and private vulnerability reporting guidance.

- [ ] **Step 3: Align package metadata**

Declare the MIT license file, Python classifiers, repository URLs, and project keywords in `pyproject.toml`. Keep package version `0.1.0` and runtime dependencies unchanged.

- [ ] **Step 4: Keep the environment template aligned**

Preserve empty key values and provider/model overrides; add only explanatory comments and never add a real host or credential.

### Task 3: Rewrite the bilingual project entry pages

**Files:**
- Replace: `README.md`
- Create: `README.en.md`

- [ ] **Step 1: Write the Chinese README**

Use the approved order: positioning, maturity, language switch, features, pipeline, requirements, five-minute setup, safe provider setup, web workflow, outputs, documentation navigation, development checks, contribution, license, and rights notice.

- [ ] **Step 2: Write the English README**

Mirror the Chinese README's claims and commands without turning it into a redirect. Link back to `README.md` at the top.

- [ ] **Step 3: Check README claims against current source**

Verify model names, defaults, output paths, local port, saved-feed behavior, speaker redo behavior, and recovery statements against `settings.py`, `cli.py`, `webapp.py`, `pipeline.py`, and `catalog.py`.

### Task 4: Create focused operational documentation

**Files:**
- Create: `docs/README.md`
- Create: `docs/installation.md`
- Create: `docs/configuration.md`
- Create: `docs/web-interface.md`
- Create: `docs/cli-reference.md`
- Create: `docs/architecture.md`
- Create: `docs/troubleshooting.md`
- Create: `docs/privacy-and-rights.md`

- [ ] **Step 1: Create the documentation index and onboarding path**

Route new users through installation, configuration, and web usage; route operators to CLI, architecture, troubleshooting, and privacy/rights.

- [ ] **Step 2: Document installation and configuration**

Cover Python, FFmpeg/FFprobe, optional Demucs, venv setup, editable install, provider responsibilities, Keychain/session storage, Workspace Host pairing, environment variables, speaker hints, separation, loudness, speed, ducking, fade, and limiter settings.

- [ ] **Step 3: Document web and CLI workflows**

Cover RSS import, discovery, saved feeds, rights confirmation, progress, resume, non-destructive role redo, outputs, every CLI subcommand, all current options, one full staged example, and manual JSON correction contracts.

- [ ] **Step 4: Document architecture, troubleshooting, and rights**

Describe pipeline stages and checkpoints; add symptom/cause/action guidance for provider, speaker, speed, loudness, ducking, click/pop, and dependency issues; explain network boundaries, secret storage, derivative rights, non-biometric matching, and AI disclosure.

### Task 5: Make the documentation contract green

**Files:**
- Modify as required: all release documentation files

- [ ] **Step 1: Run the focused documentation test**

Run: `PYTHONPATH=src pytest -q tests/test_documentation.py`

Expected: all documentation contract tests pass.

- [ ] **Step 2: Run Markdown and secret checks**

Run a repository scan for placeholders, secret-shaped tokens, user-specific Workspace Hosts, private-key blocks, MP3/WAV files, local settings, and broken relative links.

- [ ] **Step 3: Review source-of-truth differences**

Confirm that web defaults and CLI defaults are not conflated, that Fun-ASR diarization limitations are stated, and that the final mix is described as original-track ducking rather than background-stem replacement.

### Task 6: Validate, commit, and publish

**Files:**
- All intended release documentation and metadata changes

- [ ] **Step 1: Run complete verification**

Run:

```bash
node --check src/podcast_dubber/web/app.js
python3 -m py_compile src/podcast_dubber/*.py
PYTHONPATH=src pytest -q
git diff --check
```

Expected: JavaScript and Python syntax succeed, the full test suite passes, and Git reports no whitespace errors.

- [ ] **Step 2: Audit the staged tree**

Stage only the intended files and verify no credential, signed URL, private Workspace Host, runtime settings, audio, or cache file is included.

- [ ] **Step 3: Commit and push**

Commit with `docs: rewrite public project documentation` and push `main` to `origin` through the existing SSH 443 remote.

- [ ] **Step 4: Verify the public repository**

Confirm GitHub reports `PUBLIC`, `main` points to the new commit, and the remote tree contains only `.gitkeep` entries under `work/` and `outputs/`.
