---
name: agn-score
description: Batch scoring and triage — use when the user asks to filter, score, rank, shortlist, or pick top-N items across multiple texts, images, screenshots, audio, video, or PDFs using AgentNave's `score` tool via the decision model (批量打分/筛选/评分/排序/挑前N项/初筛).
---

# Batch Scoring

Reply to the user in the user's language (unless they ask otherwise).

`score` sends a batch of items to the source configured under **Settings → Orchestration & Seats → Decision Model**, evaluates the same set of checks on every item, and classifies each as `keep`, `drop`, or `review` by threshold (or ranks the top N). It writes no code and launches no CLI—ideal for tasks like "pick usable screenshots from these 200 images" or "rank these titles by appeal".

## Designing Checks

- **One question per check.** Split "sharp, well-composed, and watermark-free" into three separate positive questions; combining them prevents the model from assigning separate probabilities and prevents independent thresholds.
- **Make `instructions` self-contained.** The model does not see check key names; state the target and criteria clearly inside `instructions`.
- **Three check types:**
  - `yes_no`: Binary question, e.g. "Is the full error message clearly readable in the screenshot?"
  - `choice`: Single choice; explain every entry in `options` clearly. Use `other` for the catch-all key—NEVER use positional keys like `a`/`b` (Gemini reorders options alphabetically).
  - `score`: Ordered `levels` from low to high; describe concrete criteria for each level (e.g., "subject blurry and unrecognizable" → "subject clear but background cluttered" → "subject clear, clean composition, ready to use") rather than bare numbers `1`–`5`.
- **Write `title` and every check's `label` in the user's language**, as the tray's **Scoring** page displays them directly.

## Thresholds

- Configure `rules` per check: `min_probability` for `yes_no`, `allowed` (with optional `min_probability`) for `choice`, and `min_score` for `score`. A `score` value is the probability-weighted 0-based level index: with 4 levels, max is 3 and `min_score: 2` roughly means level 3 or above.
- An item is `keep` ONLY if every check passes; failing any check marks it `drop`; refusals, missing answers, low confidence, or request errors go to `review`.
- Be cautious with high `min_confidence`. Its meaning varies by provider (for Gemini it is the top option's probability, often only `0.4`–`0.5` on multi-level scores), so setting it too high floods `review`. When unsure, omit it first and inspect results.
- Set `top_n` to rank items; when there is a single `score` check it ranks by that automatically, or pass `rank_by` when multiple exist.

## Input Files & Privacy

- Pass small batches inline via `items`: `{kind: "text", text: ...}` for text, or `{kind: "image"|"audio"|"video"|"pdf", path: ...}` for local files (format is detected by magic bytes and MUST match `kind`). URLs are not supported—download locally first.
- For larger text or mixed batches, pass a local UTF-8 JSONL manifest via `items_path` (one item JSON per line, max 16 MiB and 1,000 items; mutually exclusive with `items`) instead of stuffing large payloads into tool arguments.
- **Stage temporary data in temp; check privacy on existing files**: Write temporary candidates generated or fetched for this task to the system temp directory (do not pollute the user's workspace). Pre-existing files or manifests on disk may be passed by their original path, but BEFORE setting `path` or `items_path`, verify file scope and privacy (confirm no secrets, credentials, sensitive personal data, or out-of-scope content—for existing manifests, check provenance, field schema, and sensitive keywords without dumping the whole file into chat).
- Omit `cwd` when passing absolute paths; pass the absolute base directory in `cwd` when using relative paths (including relative `path` entries inside a JSONL manifest).
- Audio, video, and PDF are supported ONLY by Gemini: pass `source="gemini"` if the active decision source is not Gemini. Unsupported media types or missing keys fail immediately without auto-switching sources; follow the error message to ask the user to add the key or switch sources in Settings.

## Collecting Results

- Small plain-text batches (≤5 items) usually return inline immediately; larger or media batches return a `score_id` and run in the background.
- Call `wait(ids=[score_id])` to collect counts, top-N items, and the per-item `results_path` (`wait_seconds=0` checks progress only); call `cancel(id=score_id)` to stop early.
- In your report, give `keep`, `drop`, and `review` counts plus the top items, explain why items landed in `review`, and let the user know they can inspect every item and adjust threshold sliders interactively on the tray's **Scoring** page (without re-scoring).
