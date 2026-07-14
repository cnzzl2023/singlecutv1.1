---
name: tiktok-wig-single-cut
description: Process one or more local wig creator MP4/MOV videos as independent TikTok-ready edits with deterministic non-repeating cuts, conditional bottom voiceover subtitles, script-derived titles, AI or original audio, review previews, and 1080x1920 60fps final QC. Use when the user asks for 单剪去重、假发达人素材单剪、单视频批量剪辑、TikTok 假发口播成片，or requests that every source remain a separate edit instead of a multi-source mix.
---

# TikTok Wig Single Cut

Use the bundled workflow template to create an isolated run directory. Never edit files under `assets/workflow/` in place and never modify or delete source videos.

## Start a run

1. Choose an absolute run directory outside the skill package, normally `<cwd>/tiktok-wig-single-run`.
2. Prepare or reuse the run directory:

```bash
scripts/prepare_workflow.sh /absolute/path/to/tiktok-wig-single-run
```

3. Copy each authorized MP4/MOV source into the run directory's `input/videos/`. Keep originals unchanged.
4. Run environment checks and generate previews:

```bash
scripts/run_single.sh --workspace /absolute/path/to/tiktok-wig-single-run doctor
scripts/run_single.sh --workspace /absolute/path/to/tiktok-wig-single-run batch --preview
```

If no command is supplied, `run_single.sh` checks the environment, scans the input folder, and builds previews when videos exist.

## Editing contract

- Treat every source as an independent job; never mix footage from different files.
- Use strictly non-overlapping source ranges and visual fingerprints. End early when distinct footage runs out; never repeat shots to fill a target duration.
- Keep outputs under 20 seconds and allow short sources to produce naturally short edits.
- Never mirror footage, materially change product color, over-process skin, or add unsupported claims.
- Do not add a workflow watermark.
- Detect source text in the lower area. Add compact white, black-outlined voiceover captions in the bottom safe area only when source bottom text is absent.
- Derive a TikTok-style title from the applied voiceover script and use it as the output filename.
- Deliver finals at 1080x1920, 60fps, H.264/AAC.

## Review and finalize

Return preview paths, job paths, warnings, and the required review action. Require human approval of transcript, claims, hook, voice rights, timeline, subtitle safe area, product color, and final appearance before final export.

After every field in the job's `review.json` is true, finalize and verify:

```bash
scripts/run_single.sh --workspace /absolute/path/to/tiktok-wig-single-run \
  finalize --job /absolute/path/to/job --plan /absolute/path/to/plan.json
scripts/run_single.sh --workspace /absolute/path/to/tiktok-wig-single-run \
  verify --input /absolute/path/to/tiktok-wig-single-run/outputs/final
```

Use only commercially authorized music and standard voices. Never clone a creator's voice without explicit written authorization.

Read [references/workflow.md](references/workflow.md) before changing subtitle detection, audio mode, timing rules, output settings, or review files.
