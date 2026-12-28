---
name: clip-use
description: "Token-efficient native GUI observation and action using ClipVault OCR + cua-driver, with context-aware session guards. Use for clicking/reading macOS apps (Feishu, browsers, dashboards) while avoiding huge accessibility-tree snapshots. Triggers: debug UI, click in app, screenshot acceptance, visual layout check, x-dev rendering test."
---

# clip-use

Prefer `clip-use` over raw `cua-driver get_window_state` trees. It captures a window, OCRs it through ClipVault (layout mode), prints a compact `@N` outline, and prints only newly appeared text after actions.

## Loop

1. Observe narrowly:
   ```bash
   clip-use --session work ui --app Feishu
   clip-use --session work ui --app Feishu --chat x-dev        # verify + record active chat
   clip-use --session work ui --app Feishu --query x-dev      # narrow to one label
   clip-use --session work ui --region 680,0,700,809          # one pane only
   clip-use --session work scroll-to "Auto-UI layout v2" --chat x-dev  # verify chat, bounded anchor search
   clip-use --session work context                             # show window/chat/anchor/last action
   clip-use --session work context --check                     # verify target window is still alive
   ```
2. Act by alias (aliases are valid for the latest `ui` in that session):
   ```bash
   clip-use --session work tap @12 --expect "Target title" --chat x-dev
   clip-use --session work type "hello" --at @3 --require "Input"
   clip-use --session work key return
   clip-use --session work scroll down --point 1000,450 --fg
   ```
3. Verify: `tap` already re-observes and prints only new text; use `--expect TEXT` (exit 3 if missing). Take a fresh `ui` when you need new aliases.

## Context awareness (unique design)

- Each session records its target window (`pid` + `window_id`), verified `chat`, verified `anchor`, and `last_action`.
- `tap` / `type` / `key` / `scroll` refuse to act when the target window disappeared or moved (`context --check` / automatic guard).
- `--chat NAME` refuses to act unless that chat is visible in the right pane of the latest observation; `--require TEXT` refuses unless TEXT is visible.
- `scroll-to --chat NAME` verifies the chat before scrolling and re-checks it on every frame, stopping if context drifts.
- `clip-use context` prints one compact line (`session=... app=... window=... chat=... last=... age=...`); `--json` returns the full summary.
- Typed text is never persisted in session state; only its length is recorded.

## Rules

- Always use one `--session` label for a multi-step flow.
- Keep the operation context explicit: pass `--chat <name>` / `--require <text>` on actions when the session spans multiple chats or panes; run `context` before resuming after a pause.
- Before scrolling a conversation, run `scroll-to "unique message title" --chat <name>` (or check the right-pane header). Never scroll blindly: old messages and other chats look similar.
- Keep a message anchor: verify the unique title before reporting a rendering result; an old message with a similar prefix is not the target.
- Use `--app` or `--pid/--window` when switching targets; pin the titled window when an app exposes helper windows.
- For Feishu/Electron/WebView, add `--fg` to `scroll` if background scrolling shows no change.
- `--query` and `--region` cut tokens. Default text is truncated at 64 chars; use `--full` only for the pane you must read.
- If OCR misses an icon or custom control, fall back to `cua-driver` targeted `get_window_state` (small `query`, no screenshot) or element token, then return to `clip-use` for verification.
- Never dump raw base64 screenshots or giant JSON to stdout; screenshots stay in `~/.cache/clip-use/sessions/` (use `shot` only when a file path is needed).
- `clip-use` is not proof of clickability; verify rendered state with fresh OCR or `--expect`.

## Acceptance pattern

For visual/layout acceptance without user feedback: capture the target pane (`--region`), scroll with `--point ... --fg`, union the OCR text across frames, verify every expected section appears in order, and check key positions/rows are present. Keep a local screenshot copy via `clip-use shot` for evidence.
