# Custom CSS characters guide

**English** | [中文](custom-characters.zh.md)

The AgentNave tray app's office and menu bar panel support two character rendering modes under **Settings → Characters**:

1. **CSS characters (default)**: Ready out of the box, with 12 model-family characters plus 1 Newcomer (`default`), built-in CSS animations for blinking, breathing, swaying parts, and floating icons, and per-family replacement with your own 27 WebP sprites.
2. **Optional video character packs (two tiers: ~`180.4 MB` / `525.9 MB` on macOS, ~`105.9 MB` / `308.4 MB` on Windows and Linux)**: Download and install the `272p` or `544p` official video pack in one click under **Settings → Characters**, then switch **Display mode** to enable it. Video characters continuously decode alpha video while the office window is open, using ~150–300 MB more memory and extra GPU/CPU than CSS characters (`544p` uses roughly twice as much as `272p`). Decoders are released automatically when the office window is closed or hidden, scrolled offscreen, or when **Reduce motion** is enabled.

**How the two modes interact**:
- **Custom CSS characters (per model family)** only replaces the sprites and avatars used in **CSS** display mode for that model family.
- When **Display mode** is set to **Video 272p** or **HD video 544p**, every character plays the built-in video pack. Switching back to **CSS** restores any custom CSS sets you imported, and clicking **Restore default** returns that family to its built-in CSS character.

---

## 1. Folder structure and 27-WebP specification

In **Settings → Characters → Custom CSS characters (per model family)**, click **Replace character** on a family and select a folder that contains the `s/`, `m/`, and `h/` subfolders (or a parent folder directly containing those three subfolders). The app decodes and validates the format and dimensions of all 27 images locally before replacing the set atomically, so you will never end up with a half-replaced set.

The selected folder must contain the following **27 `.webp` files** (square, true transparent background, **≤ 1 MB** per file):

```text
my-character/
├── s/                  # Office desk and meeting room sprites (266×266, 10 files)
│   ├── idle.webp
│   ├── blink.webp
│   ├── working.webp
│   ├── speaking.webp
│   ├── review.webp
│   ├── done.webp
│   ├── sleep.webp
│   ├── sad.webp
│   ├── walk-1.webp
│   └── walk-2.webp
├── m/                  # Medium preview sprites (320×320, 10 files, same states as s/)
│   ├── idle.webp
│   └── ... (10 files total)
└── h/                  # Menu bar and list circular avatars (96×96, 7 files, no sad/walk)
    ├── idle.webp
    ├── blink.webp
    ├── working.webp
    ├── speaking.webp
    ├── review.webp
    ├── done.webp
    └── sleep.webp
```

| Subfolder | Resolution | Count | State filenames | Usage |
| :--- | :--- | :--- | :--- | :--- |
| `s/` | `266×266` | 10 | `idle`, `blink`, `working`, `speaking`, `review`, `done`, `sleep`, `sad`, `walk-1`, `walk-2` | Office desks and meeting seats |
| `m/` | `320×320` | 10 | Same 10 states as above | Settings preview and medium sprites |
| `h/` | `96×96` | 7 | `idle`, `blink`, `working`, `speaking`, `review`, `done`, `sleep` | Menu bar panel and avatar badges |

---

## 2. AI image generation rules and prompt template

### 1. Sprite drawing and stage alignment rules

- **True transparent PNG source**: Output square RGBA PNGs with a true alpha channel directly (`1024×1024` recommended), fully transparent outside the character. Avoid generating on a white or colored background and cutting it out later, which leaves halo fringes.
- **Stage and desk alignment**: Each desk stacks four layers: chair → character → desk → laptop:
  - Place the top of the hair (excluding tall horns or ears) at ~`12%` from the top edge, and the shoe soles at ~`97.8%` from the top edge.
  - `idle`, `blink`, and `sleep` should be quiet seated poses with hands tucked into pockets or sleeves (not visible), so they do not clip through the closed laptop on the desk.
  - `working`, `speaking`, `review`, `done`, and `sad` should raise hands and props above desk height so the desk in front does not cover them.
  - `walk-1` and `walk-2` are two front-facing walking frames used when heading to a meeting room; keep the shoe soles at the same height as the seated poses.
- **Head avatar crop box (`h/`)**: Crop all 7 `h/<state>.webp` avatars for the same character using the **exact same square crop box** around the head and face so the avatar does not jump when switching states.

### 2. Prompt template

Pass the following prompt template to an image model or Agent that supports transparent-background generation to produce all 10 state source PNGs (`idle.png` … `walk-2.png`) for the same character:

```text
2D flat cel-shaded chibi anime character sprite, full body, front-facing, centered in a 1024x1024 square canvas, true transparent background (RGBA PNG).
Alignment: top of hair at ~12% from top edge, shoe soles at ~97.8% from top edge, consistent proportions across all 10 frames.
Generate 10 state frames for the same character:
- idle: seated quietly, hands tucked in sleeves/pockets (not visible), calm smile, eyes open
- blink: identical to idle but eyes gently closed
- working: seated, hands raised above desk height typing/working, focused expression
- speaking: seated, mouth open talking, expressive hand gesture above desk height
- review: seated, holding a magnifying glass or checklist above desk height, inspecting carefully
- done: seated, cheerful celebratory pose with hands raised above desk height
- sleep: seated quietly, eyes closed sleeping, hands hidden
- sad: seated, droopy/upset expression, wiping a tear above desk height
- walk-1: standing front-facing, left foot stepping forward, shoe soles at ~97.8%
- walk-2: standing front-facing, right foot stepping forward, shoe soles at ~97.8%
```

---

## 3. One-click Python script to export 27 WebPs

Once your 10 square transparent PNG source files (`idle.png`, `blink.png`, `working.png`, `speaking.png`, `review.png`, `done.png`, `sleep.png`, `sad.png`, `walk-1.png`, `walk-2.png`) are in one folder, run this Python (Pillow) script to export the validated `s/`, `m/`, and `h/` folders in one go:

```python
#!/usr/bin/env python3
"""Generate 27 s/m/h WebP files for one model family from 10 square transparent PNGs.
Usage: python build_css_character.py <input_png_dir> <output_dir> [head_box: left,top,size as ratios, default 0.22,0.06,0.56]
"""

import sys
from pathlib import Path
from PIL import Image

STATES_7 = ["idle", "blink", "working", "speaking", "review", "done", "sleep"]
STATES_10 = [*STATES_7, "sad", "walk-1", "walk-2"]

src_dir, out_dir = Path(sys.argv[1]), Path(sys.argv[2])
hx, hy, hw = (float(x) for x in (sys.argv[3] if len(sys.argv) > 3 else "0.22,0.06,0.56").split(","))

for folder in ("s", "m", "h"):
    (out_dir / folder).mkdir(parents=True, exist_ok=True)

for state in STATES_10:
    im = Image.open(src_dir / f"{state}.png").convert("RGBA")
    w, h = im.size
    im.resize((266, 266), Image.Resampling.LANCZOS).save(
        out_dir / "s" / f"{state}.webp", "WEBP", quality=92, method=6
    )
    im.resize((320, 320), Image.Resampling.LANCZOS).save(
        out_dir / "m" / f"{state}.webp", "WEBP", quality=92, method=6
    )
    if state in STATES_7:
        box = (round(w * hx), round(h * hy), round(w * (hx + hw)), round(h * (hy + hw)))
        im.crop(box).resize((96, 96), Image.Resampling.LANCZOS).save(
            out_dir / "h" / f"{state}.webp", "WEBP", quality=92, method=6
        )

print(f"Generated 27 WebPs -> {out_dir}")
```
