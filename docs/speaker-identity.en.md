# Cross-episode speaker identity

[Documentation index](README.md) · [Configuration](configuration.md) · [Troubleshooting](troubleshooting.md) · [中文](speaker-identity.md)

## Why this layer exists

Fun-ASR emits episode-local labels such as `speaker-1` and `speaker-2`. Those labels are not stable identities: the host can become `speaker-2` in the next episode. Binding Mandarin voices directly to those labels can therefore swap host and guest voices.

Podcast Dubber adds a local, per-show identity layer:

```text
current speaker-1 ──┐
                    ├── local CAM++ match ──► person-001 ──► stable Mandarin voice
past person-### ────┘
```

- `speaker-N` is valid only within the current recording.
- `person-###` is stable only within one RSS show.
- System voices and authorized cloned voices are bound to `person-###`, not to the temporary ASR label.

This distinguishes similar voices for dubbing continuity. It does not verify a real-world identity or infer a person's name, gender, or age.

## Matching process

1. Fun-ASR creates the diarized episode timeline.
2. The app prefers longer speech windows without obvious overlap and trims about 0.12 seconds from each edge.
3. On first use, it downloads an approximately 27 MB CAM++ model into `work/models/`.
4. sherpa-onnx creates a normalized 192-dimensional embedding locally.
5. Current speakers are compared one-to-one with the existing people for the same RSS show.
6. A successful match reuses the person's Mandarin voice; an uncertain match creates a new person.

A match requires all of the following:

- cosine similarity of at least `0.60`;
- a margin of at least `0.05` over the runner-up;
- mutual-best current-speaker and historical-person candidates;
- no historical person assigned to two current speakers.

Only higher-confidence matches update the stored profile centroid. The policy intentionally prefers a new person over an unsupported guess.

## Web UI behavior

Keep both **自动区分不同说话人** and **跨期声纹匹配** enabled in Settings. The first processed episode of a show usually creates “人物 1”, “人物 2”, and so on. Later episodes show the latest match percentage when a person is safely reused.

The displayed percentage is cosine similarity, not an accuracy score, probability, or real-world identity confidence. If diarization is disabled, cross-episode identity is disabled as well.

## Local data and privacy

| Path | Contents | Uploaded |
| --- | --- | --- |
| `work/models/3dspeaker_*.onnx` | Local CAM++ model | Model is downloaded; episode audio is not uploaded for matching |
| `work/speaker-identities.json` | Per-show people, embeddings, and episode mappings | No |
| `work/speaker-voices.json` | Stable person-to-Mandarin-voice assignments | No |
| `work/<job_id>/voice-ref/*.identity-v1.wav` | Local identity reference audio | No |
| `work/voice-ref/` | Voice-cloning references when cloning is enabled | Depends on the selected cloning mode |

`/api/voices` exposes labels, sample counts, match scores, and voice assignments. It does not expose embeddings, per-episode mappings, or reference-audio paths.

Speaker identity matching and voice cloning are separate features. Matching is local and enabled by default. Cloning is disabled by default, requires explicit authorization, and may upload a reference clip when cloud cloning is selected.

## Troubleshooting

### The same host becomes a new person

Likely causes include less than three seconds of useful solo speech, overlapping voices, telephone audio, a microphone change, strong music, or incorrect ASR diarization. Verify the transcript roles first, use Demucs for a cleaner analysis reference when appropriate, provide an expected speaker count, or establish the profile from an episode with longer clean speech.

Do not lower the threshold casually: doing so increases the chance that different guests reuse the same Mandarin voice.

### Different people reuse one voice

First check whether ASR merged them into one `speaker-N`; the identity layer cannot split an already merged timeline. If diarization is correct but the stored identity is wrong, stop the service, back up and move `work/speaker-identities.json` and `work/speaker-voices.json`, then restart and establish profiles from a clean episode.

The current release has no per-person merge, split, or rename UI. Do not hand-edit embedding vectors.

### Model download or validation fails

Check GitHub connectivity and free disk space. The model is verified with a fixed SHA-256 digest. If the model, dependency, or reference audio is unavailable, the job safely creates new episode-local people and records the fallback reason; it never reuses historical voices by guessing from `speaker-1`.

## Reset, migration, and limits

- Resetting the identity store does not modify already exported MP3 files.
- Legacy `speaker-N` voice assignments are not treated as verified identities; the first identity-enabled run establishes new `person-###` mappings.
- Removing only the model triggers a fresh download and does not erase identity profiles.
- `work/` is ignored by Git. Never publish embeddings, reference audio, or provider credentials.
- Matching is scoped to one RSS show and does not recognize the same person across unrelated shows.
- Short interjections, cross-talk, voice effects, and severe channel changes remain difficult.
- Final listening review is required even when processing completes successfully.
