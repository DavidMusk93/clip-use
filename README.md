# clip-use

Token-efficient observe -> act loop for native GUI agents on macOS. It reuses
**ClipVault OCR layout mode** to turn a window screenshot into compact text rows
with `@N` aliases, uses `cua-driver` only for capture and input, and keeps large
screenshots/JSON out of the model context.

Inspired by [`sim-use`](https://github.com/lycorp-jp/sim-use)'s compact `ui` /
`tap @N` loop, adapted to desktop windows and ClipVault's local Vision OCR.
Desktop capture and input are provided by
[`cua-driver`](https://github.com/trycua/cua) (`trycua/cua`).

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
| `clip-use scroll-to TEXT --chat NAME` | verify the active chat, re-check each frame, then scroll until anchor text appears (bounded, no blind scroll) |
| `clip-use context [--check]` | show the session's operation context: window, chat, anchor, last action; `--check` verifies the target window is still alive |
| `clip-use shot out.png` | copy the latest screenshot to a path |
| `clip-use ui --image shot.png` | OCR an existing image without capturing |

Useful `ui` options: `--query TEXT` (only show matching blocks), `--region x,y,w,h`
(filter by block centre), `--min-conf 0.3`, `--limit N`, `--full`, `--coords`,
`--json`. State is saved per `--session` under `~/.cache/clip-use/sessions/`.

Actions accept context guards: `--chat NAME` (require that chat in the right pane
of the latest observation) and `--require TEXT` (require TEXT visible before
acting). `ui --chat NAME` verifies and records the active chat.

Environment: `CLIPVAULT_URL`, `CUA_DRIVER`, `CLIP_USE_HOME`.

## Context awareness

Context is part of the session state, not just the latest screenshot:

- `pid` + `window_id` identify the exact target window; actions re-check that it
  is still on screen and refuse to act if it disappeared or moved.
- `chat` records the last verified right-pane chat; `anchor` records the last
  `scroll-to` target. Both survive re-observations and appear in `ui` headers
  and `clip-use context`.
- `last_action` records what clip-use last did (`tap @12`, `type` length, key,
  scroll, scroll-to) so a resumed session can tell where it stopped and whether
  the observation is stale (`age=...`).
- `scroll-to --chat NAME` checks the chat before scrolling and on every frame,
  stopping immediately if context drifts instead of scrolling blindly.
- Typed text is not stored in session state (only its character count).

## Acknowledgements

- [`trycua/cua`](https://github.com/trycua/cua) — Cua Driver (`cua-driver`) provides
  window screenshots and native input delivery.
- [`lycorp-jp/sim-use`](https://github.com/lycorp-jp/sim-use) — the compact
  `ui` / `tap @N` observe-act loop that inspired clip-use's alias design.
- ClipVault — local Vision OCR `POST /api/ocr` with `layout: true` pixel boxes.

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
