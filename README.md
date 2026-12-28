# clip-use

Token-efficient observe -> act loop for native GUI agents on macOS. It reuses
**ClipVault OCR layout mode** to turn a window screenshot into compact text rows
with `@N` aliases, uses `cua-driver` only for capture and input, and keeps large
screenshots/JSON out of the model context.

Inspired by `sim-use`'s compact `ui` / `tap @N` loop, adapted to desktop windows
and ClipVault's local Vision OCR.

```text
  +---------------------------+
  | cua-driver get_window_state|  screenshot -> file (no base64 in stdout)
  +-------------+-------------+
                |
                v
  +---------------------------+
  | ClipVault POST /api/ocr   |  layout=true -> text blocks + x/y/w/h
  +-------------+-------------+
                |
                v
  +---------------------------+
  | clip-use session cache    |  @1..@N aliases + target window
  +-------------+-------------+
                |
                v
  +---------------------------+        +---------------------------+
  | compact outline (stdout)  | -----> | cua-driver click/type/key |
  +---------------------------+        +-------------+-------------+
                                                   |
                                                   v
                                     post-action OCR diff (new text only)
```

## Requirements

- macOS with `cua-driver` installed and Screen Recording / Accessibility permissions.
- ClipVault running locally with `POST /api/ocr` layout support (default `http://127.0.0.1:8080`).
- Python 3 (standard library only).

```bash
ln -sf "$PWD/clip_use.py" ~/.local/bin/clip-use
clip-use ui --app Feishu
```

## Commands

| Command | Purpose |
| --- | --- |
| `clip-use ui [--app NAME] [--pid P --window ID]` | capture a window, OCR it, print compact rows with `@N` aliases |
| `clip-use tap @N [--expect TEXT]` | click an OCR block centre, re-observe, print newly appeared text |
| `clip-use tap --label TEXT` | click a unique matching block |
| `clip-use type TEXT [--at @N]` | type into the window (optionally click a field first) |
| `clip-use key KEY --modifiers cmd,shift` | press a key / shortcut |
| `clip-use scroll down --point 1000,450 --fg` | scroll inside a pane (use `--fg` for WebView/Electron) |
| `clip-use scroll-to TEXT --chat NAME` | verify the active chat, then scroll until anchor text appears (bounded, no blind scroll) |
| `clip-use shot out.png` | copy the latest screenshot to a path |
| `clip-use ui --image shot.png` | OCR an existing image without capturing |

Useful `ui` options: `--query TEXT` (only show matching blocks), `--region x,y,w,h`
(filter by block centre), `--min-conf 0.3`, `--limit N`, `--full`, `--coords`,
`--json`. State is saved per `--session` under `~/.cache/clip-use/sessions/`.

Environment: `CLIPVAULT_URL`, `CUA_DRIVER`, `CLIP_USE_HOME`.

## Token model

- No accessibility-tree dump: screenshots go to a file, only compact OCR text returns.
- `@N` aliases map to cached pixel boxes, so `tap @N` never echoes coordinates or JSON.
- Actions print only newly appeared text (or `expect=MISSING` with exit 3).
- `--query` / `--region` narrow output before it reaches the model.
- Use `clip-use` first; fall back to full `cua-driver` trees only for non-text controls
  (icons, custom canvas widgets). Then return to `clip-use` for verification.

## Boundaries

- OCR text is not proof a control is clickable; verify with `--expect` or a fresh `ui`.
- Pixel clicks use the window screenshot coordinate space from `cua-driver`.
- If a target app's window is untitled/shadowed, pass `--pid` + `--window` explicitly.
- ClipVault OCR caps decoded images at 5.5 MB and returns up to 500 blocks.
