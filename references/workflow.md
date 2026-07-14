# Workflow reference

## Runtime layout

- Input: `input/videos/`
- Per-source analysis and plans: `work/jobs/<video-id>/`
- Review previews: `outputs/previews/`
- Finals: `outputs/final/`
- SRT files: `outputs/subtitles/`
- QC reports: `outputs/reports/`
- Editable configuration: `config/project.json`

Always operate on a runtime copy created with `scripts/prepare_workflow.sh`; do not run or edit the template under `assets/workflow/`.

## Commands

Use `scripts/run_single.sh --workspace <absolute-run-dir> <command>`.

- `doctor`: check Python, FFmpeg, FFprobe, and required filters.
- `init`: create runtime folders and editable configuration.
- `scan`: index input videos.
- `analyze`: create manifests, audio extracts, contact sheets, and review files.
- `plan [--job <path>]`: create deterministic edit plans.
- `render [--job <path>]`: render previews.
- `batch [--preview]`: scan, analyze, plan, and optionally preview all inputs.
- `finalize --job <path> [--plan <path>]`: export finals after review gates pass.
- `verify [--preview] --input <path>`: run technical QC.

## Planning rules

- Use 1–7 non-overlapping segments.
- Prefer hook, product detail, install/process, final look, then optional CTA.
- Prefer approved final-look, before/after, close-up, dynamic evidence, or spoken benefits in the first 1–3 seconds.
- Reject near-duplicate candidate shots using visual fingerprints.
- Cap the timeline by actual source length and visual diversity.
- Preserve complete spoken sentences and keep AI voice fitting at or below `editing.max_speech_speed`.

## Subtitles

The default bottom subtitle style is proportional at preview and final resolution: Arial bold, compact white text, moderate black outline, at most two lines, and aligned to the lower safe area. Do not halve or double ASS font and margin values between preview and final; libass scales them automatically.

Use `subtitle-review.json` to override automatic lower-text detection:

- `null`: automatic detection.
- `true`: source already has bottom text; skip voiceover captions.
- `false`: source has no bottom text; add voiceover captions.

## Audio

- `original`: retain and normalize source audio.
- `ai`: use an authorized file from `audio.voiceover_audio_path`; the workflow does not call paid services.
- Keep licensed background music below speech.
- Never use voice cloning without explicit written authorization.

## Manual review files

- `contact-sheet.jpg`: inspect before semantic tagging.
- `manual-shots.json`: add only evidence-based tags and set `reviewed` to true.
- `transcript.json`: preserve complete English sentences with accurate source timecodes.
- `plans/*.plan.json`: check hook, order, crop, speed, subtitles, title, CTA, and seed.
- `review.json`: set all eight approval fields true only after human review.

If a final fails QC, keep it in place for diagnosis, report the failing checks, and do not present it as approved delivery.
