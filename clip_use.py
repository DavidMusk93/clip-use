#!/usr/bin/env python3
"""clip-use: compact observe -> act loop for native GUI agents.

Uses cua-driver only for window screenshots and input, and ClipVault's
POST /api/ocr (layout mode) for compact text blocks with pixel bounds.
The goal is token efficiency: no accessibility-tree dumps, no base64 in
stdout, stable @N aliases cached in the session state file.

Context awareness is a first-class part of the loop: each session records its
target window, verified chat/anchor, and last action so actions can refuse to
run after the window drifts or the active chat changes.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

CLIPVAULT_URL = os.environ.get("CLIPVAULT_URL", "http://127.0.0.1:8080").rstrip("/")
CUA_DRIVER = os.environ.get("CUA_DRIVER", "cua-driver")
HOME = Path(os.environ.get("CLIP_USE_HOME", Path.home() / ".cache" / "clip-use"))
SESSION_FILE = "session.json"
TEXT_LIMIT = 64


def eprint(*args):
    print(*args, file=sys.stderr)


def session_dir(session: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", session or "default")
    d = HOME / "sessions" / safe
    d.mkdir(parents=True, exist_ok=True)
    return d


def load_state(session: str) -> dict:
    path = session_dir(session) / SESSION_FILE
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def save_state(session: str, state: dict) -> None:
    path = session_dir(session) / SESSION_FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def update_state(session: str, **fields) -> dict:
    """Merge fields into the latest state without clobbering a newer observation."""
    state = load_state(session)
    state.update(fields)
    save_state(session, state)
    return state


def norm_text(value: str) -> str:
    return "".join(ch for ch in (value or "").lower() if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")


def right_pane_blocks(blocks: list[dict], width: float) -> list[dict]:
    if width and width > 0:
        return [b for b in blocks if float(b.get("x", 0)) >= width * 0.45]
    return list(blocks)


def chat_visible(blocks: list[dict], width: float, chat: str) -> bool:
    hint = norm_text(chat)
    if not hint:
        return False
    return any(hint in norm_text(str(b.get("text", ""))) for b in right_pane_blocks(blocks, width))


def context_guard(state: dict, chat: str | None = None, require: str | None = None) -> None:
    """Pure guard against acting in the wrong conversational/visual context."""
    if chat:
        width = float(state.get("screenshot_width") or 0)
        if not chat_visible(state.get("blocks") or [], width, chat):
            raise RuntimeError(
                f"context guard: chat {chat!r} is not active in the right pane; refusing to act "
                "(select the chat or run `clip-use ui` first)"
            )
    if require:
        needle = require.lower()
        blocks = state.get("blocks") or []
        if not any(needle in str(b.get("text", "")).lower() for b in blocks):
            raise RuntimeError(
                f"context guard: required text {require!r} is not visible in the latest observation; refusing to act"
            )


def verify_window_alive(state: dict) -> None:
    """Refuse to act if the session's target window disappeared since the observation."""
    pid, window_id = state.get("pid"), state.get("window_id")
    if not pid or not window_id:
        return
    try:
        windows = list_windows(None, pid)
    except Exception as exc:
        raise RuntimeError(f"context guard: cannot verify target window {window_id} (pid {pid}): {exc}")
    if not any(w.get("window_id") == window_id for w in windows):
        raise RuntimeError(
            f"context guard: target window {window_id} (pid {pid}) is gone or moved; run `clip-use ui` again"
        )


def record_action(session: str, action: str, **fields) -> dict:
    """Persist the last action + context for the session (never stores typed secrets)."""
    entry = {"cmd": action, "at": int(time.time())}
    entry.update({k: v for k, v in fields.items() if v is not None})
    state = load_state(session)
    state["last_action"] = entry
    if fields.get("chat"):
        state["chat"] = fields["chat"]
    save_state(session, state)
    return state


def context_summary(state: dict, now: int | None = None) -> dict:
    now = int(time.time()) if now is None else int(now)
    updated = state.get("updated_at")
    age = max(0, now - int(updated)) if updated else None
    action = state.get("last_action") or None
    return {
        "session": state.get("session") or "default",
        "app": state.get("app_name") or "",
        "title": (state.get("title") or "").strip(),
        "pid": state.get("pid"),
        "window_id": state.get("window_id"),
        "chat": state.get("chat"),
        "anchor": state.get("anchor"),
        "last_action": action,
        "age_s": age,
        "blocks": len(state.get("blocks") or []),
    }


def format_context(state: dict, now: int | None = None) -> str:
    c = context_summary(state, now)
    parts = [
        f"session={c['session']}",
        f"app={c['app'] or '?'}",
        f"window={c['window_id'] if c['window_id'] is not None else '?'}",
        f"pid={c['pid'] if c['pid'] is not None else '?'}",
    ]
    if c["title"]:
        parts.append(f"title={c['title'][:40]}")
    if c["chat"]:
        parts.append(f"chat={c['chat']}")
    if c["anchor"]:
        parts.append(f"anchor={c['anchor'][:40]}")
    if c["last_action"]:
        action = c["last_action"]
        last = f"last={action.get('cmd', '?')}"
        if action.get("selector"):
            last += f" {action['selector']}"
        parts.append(last)
    if c["age_s"] is not None:
        parts.append(f"age={c['age_s']}s")
    parts.append(f"blocks={c['blocks']}")
    return " ".join(parts)


def cua_error(data: dict):
    if not isinstance(data, dict):
        return None
    if data.get("effect") == "refused":
        return data.get("code") or data.get("reason") or data.get("hint") or "refused"
    for key in ("error", "reason"):
        if data.get(key):
            return data.get(key)
    code = data.get("code")
    if isinstance(code, str) and code not in ("ok", "success"):
        return code
    return None


def run_cua(tool: str, args: dict) -> tuple[int, dict]:
    cmd = [CUA_DRIVER, "call", tool]
    proc = subprocess.run(cmd, input=json.dumps(args), text=True, capture_output=True)
    out = proc.stdout.strip()
    data = {}
    if out:
        try:
            data = json.loads(out)
        except Exception:
            data = {"text": out}
    if proc.returncode != 0:
        data.setdefault("error", proc.stderr.strip() or out or f"cua-driver exit {proc.returncode}")
    return proc.returncode, data


def list_windows(app: str | None, pid: int | None) -> list[dict]:
    args: dict = {}
    if app:
        args["app"] = app
    if pid:
        args["pid"] = pid
    code, data = run_cua("list_windows", args)
    if code != 0 or cua_error(data):
        raise RuntimeError(cua_error(data) or "list_windows failed")
    windows = data.get("windows") or []
    out = []
    for w in windows:
        if w.get("kind") == "window_sharing_indicator":
            continue
        if w.get("is_on_screen") is False or w.get("on_current_space") is False:
            continue
        out.append(w)
    return out


def pick_window(state: dict, args) -> dict:
    pid = getattr(args, "pid", None)
    window_id = getattr(args, "window", None)
    app = getattr(args, "app", None)
    if pid and window_id:
        return {"pid": pid, "window_id": window_id, "app_name": app or state.get("app_name", ""), "title": state.get("title", "")}
    # With no explicit filter, stay on the session's verified target window.
    if not app and not pid and not window_id and state.get("pid") and state.get("window_id"):
        same = [w for w in list_windows(None, state["pid"]) if w.get("window_id") == state["window_id"]]
        if same:
            return same[0]
    windows = list_windows(app, pid)
    if not windows:
        raise RuntimeError(f"no on-screen window found for app={app!r} pid={pid!r}")
    match = [w for w in windows if w.get("pid") == pid and w.get("window_id") == window_id] if pid and window_id else []
    if match:
        return match[0]
    # Prefer a titled window (the real document window) over untitled helper/shadow windows.
    windows.sort(key=lambda w: (
        1 if (w.get("title") or "").strip() else 0,
        w.get("z_index") or -1,
        (w.get("bounds") or {}).get("width", 0) * (w.get("bounds") or {}).get("height", 0),
    ), reverse=True)
    return windows[0]


def capture_window(state: dict, args, target: dict) -> dict:
    """Capture one window screenshot to a file and return metadata (no base64 in output)."""
    if getattr(args, "image", None):
        path = str(Path(args.image).expanduser().resolve())
        if not Path(path).exists():
            raise RuntimeError(f"image not found: {path}")
        return {
            "pid": getattr(args, "pid", None) or 0,
            "window_id": getattr(args, "window", None) or 0,
            "app_name": getattr(args, "app", None) or "image",
            "title": Path(path).name,
            "screenshot_path": path,
            "screenshot_width": getattr(args, "width", None),
            "screenshot_height": getattr(args, "height", None),
            "width": getattr(args, "width", None),
            "height": getattr(args, "height", None),
        }
    session = args.session
    shot_dir = session_dir(session)
    shot_path = shot_dir / f"shot-{target['pid']}-{target['window_id']}.png"
    payload = {
        "pid": target["pid"],
        "window_id": target["window_id"],
        "include_accessibility_tree": False,
        "include_screenshot": True,
        "screenshot_format": "png",
        "screenshot_out_file": str(shot_path),
        "max_image_dimension": 0,
        "session": f"clip-use-{session}",
    }
    code, data = run_cua("get_window_state", payload)
    if code != 0 or not shot_path.exists():
        err = data.get("error") or data.get("text") or "screenshot capture failed"
        raise RuntimeError(str(err))
    return {
        "pid": target["pid"],
        "window_id": target["window_id"],
        "app_name": data.get("app_name", target.get("app_name", "")),
        "title": target.get("title", ""),
        "screenshot_path": str(shot_path),
        "screenshot_width": data.get("screenshot_width"),
        "screenshot_height": data.get("screenshot_height"),
    }


def clipvault_ocr(path: str) -> dict:
    raw = Path(path).read_bytes()
    body = json.dumps({
        "image_base64": base64.b64encode(raw).decode("ascii"),
        "source": "clip-use",
        "layout": True,
    }).encode("utf-8")
    req = urllib.request.Request(f"{CLIPVAULT_URL}/api/ocr", data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:240]
        raise RuntimeError(f"ClipVault OCR HTTP {exc.code}: {detail}")
    except Exception as exc:
        raise RuntimeError(f"ClipVault OCR failed: {exc}")
    if not data.get("ok"):
        raise RuntimeError(f"ClipVault OCR error: {data.get('error') or data}")
    return data


def filter_blocks(blocks: list[dict], args) -> list[dict]:
    min_conf = getattr(args, "min_conf", 0.3)
    query = getattr(args, "query", None)
    region = getattr(args, "region", None)
    out = []
    for b in blocks:
        text = " ".join(str(b.get("text", "")).split())
        if not text:
            continue
        conf = float(b.get("confidence", 0.0))
        if conf < min_conf:
            continue
        if query and query.lower() not in text.lower():
            continue
        if region:
            rx, ry, rw, rh = region
            cx = float(b.get("x", 0)) + float(b.get("w", 0)) / 2
            cy = float(b.get("y", 0)) + float(b.get("h", 0)) / 2
            if not (rx <= cx <= rx + rw and ry <= cy <= ry + rh):
                continue
        out.append({
            "text": text,
            "x": int(b.get("x", 0)),
            "y": int(b.get("y", 0)),
            "w": int(b.get("w", 0)),
            "h": int(b.get("h", 0)),
            "conf": round(conf, 2),
        })
    limit = getattr(args, "limit", 0)
    if limit and limit > 0:
        out = out[:limit]
    out.sort(key=lambda b: (b["y"], b["x"]))
    for idx, block in enumerate(out, 1):
        block["a"] = idx
    return out


def format_ui(meta: dict, blocks: list[dict], args) -> str:
    if getattr(args, "json", False):
        return json.dumps({"target": meta, "blocks": blocks}, ensure_ascii=False)
    w = meta.get("screenshot_width") or meta.get("width") or "?"
    h = meta.get("screenshot_height") or meta.get("height") or "?"
    app = meta.get("app_name") or "?"
    head = f"{app} {meta.get('window_id', '?')} {w}x{h} blocks={len(blocks)}"
    if meta.get("session"):
        head += f" session={meta['session']}"
    if meta.get("chat"):
        head += f" chat={meta['chat']}"
    if not blocks:
        return head + "\n(no text; widen --min-conf or check ClipVault OCR)"
    full = getattr(args, "full", False)
    rows = []
    tol = 8
    for block in blocks:
        text = block["text"]
        if not full and len(text) > TEXT_LIMIT:
            text = text[: TEXT_LIMIT - 1] + "…"
        row = rows[-1] if rows else None
        if row and abs(block["y"] - row["y"]) <= tol:
            row["items"].append(f"@{block['a']} {text}")
        else:
            rows.append({"y": block["y"], "items": [f"@{block['a']} {text}"]})
    lines = [head]
    if getattr(args, "coords", False):
        for b in blocks:
            lines.append(f"@{b['a']} [{b['x']},{b['y']},{b['w']}x{b['h']}] {b['text']}")
        return "\n".join(lines)
    for row in rows:
        lines.append(f"[{row['y']}] " + " | ".join(row["items"]))
    return "\n".join(lines)


def observe(session: str, args, force_target: dict | None = None) -> tuple[dict, list[dict]]:
    state = load_state(session)
    target = force_target or pick_window(state, args)
    meta = capture_window(state, args, target)
    meta.update({"pid": target.get("pid", 0), "window_id": target.get("window_id", 0)})
    ocr = clipvault_ocr(meta["screenshot_path"])
    if meta.get("width") is None:
        meta["width"] = ocr.get("width")
    if meta.get("height") is None:
        meta["height"] = ocr.get("height")
    blocks = filter_blocks(ocr.get("blocks") or [], args)
    state.update({
        "session": session,
        "pid": meta["pid"],
        "window_id": meta["window_id"],
        "app_name": meta.get("app_name", ""),
        "title": meta.get("title", ""),
        "screenshot_path": meta["screenshot_path"],
        "screenshot_width": meta.get("screenshot_width") or ocr.get("width"),
        "screenshot_height": meta.get("screenshot_height") or ocr.get("height"),
        "blocks": blocks,
        "updated_at": int(time.time()),
    })
    save_state(session, state)
    meta["session"] = session
    meta["chat"] = state.get("chat")
    return meta, blocks


def find_selector(state: dict, selector: str, label: str | None) -> dict:
    blocks = state.get("blocks") or []
    if selector:
        m = re.fullmatch(r"[@#]?(\d+)", selector.strip())
        if not m:
            raise RuntimeError("selector must look like @3")
        idx = int(m.group(1))
        for b in blocks:
            if int(b.get("a", -1)) == idx:
                return b
        raise RuntimeError(f"alias @{idx} not in latest observation; run `clip-use ui` again")
    if label:
        hits = [b for b in blocks if b.get("text", "") == label]
        if not hits:
            hits = [b for b in blocks if label.lower() in b.get("text", "").lower()]
        if len(hits) == 1:
            return hits[0]
        if not hits:
            raise RuntimeError(f"label {label!r} not found in latest observation")
        raise RuntimeError(f"label {label!r} matches {len(hits)} blocks; be more specific")
    raise RuntimeError("need @N or --label")


def click_block(state: dict, block: dict, args, session: str) -> None:
    x = float(block["x"]) + float(block["w"]) / 2.0
    y = float(block["y"]) + float(block["h"]) / 2.0
    modes = ["foreground"] if getattr(args, "fg", False) else ["background", "foreground"]
    last_error = None
    for mode in modes:
        payload = {
            "pid": state.get("pid"),
            "window_id": state.get("window_id"),
            "x": x,
            "y": y,
            "delivery_mode": mode,
            "session": f"clip-use-{session}",
        }
        code, data = run_cua("click", payload)
        if code == 0 and not cua_error(data):
            return
        last_error = cua_error(data) or data.get("text") or f"click failed ({mode})"
        if "background_unavailable" in str(last_error) or "refused" in str(last_error):
            continue
        break
    raise RuntimeError(str(last_error))


def observe_diff(session: str, old_blocks: list[dict], args) -> tuple[dict, list[dict], list[str]]:
    time.sleep(float(getattr(args, "wait", 0.6)))
    old_target = load_state(session)
    old_texts = {b["text"] for b in old_blocks}
    meta, blocks = observe(session, args, force_target={
        "pid": old_target.get("pid"), "window_id": old_target.get("window_id"),
        "app_name": old_target.get("app_name", ""), "title": old_target.get("title", ""),
    })
    new_texts = [b["text"] for b in blocks if b["text"] not in old_texts]
    return meta, blocks, new_texts


def cmd_ui(args) -> int:
    meta, blocks = observe(args.session, args)
    if getattr(args, "chat", None):
        state = load_state(args.session)
        context_guard(state, chat=args.chat)
        update_state(args.session, chat=args.chat)
        meta["chat"] = args.chat
    print(format_ui(meta, blocks, args))
    return 0


def cmd_tap(args) -> int:
    state = load_state(args.session)
    verify_window_alive(state)
    context_guard(state, chat=getattr(args, "chat", None), require=getattr(args, "require", None))
    block = find_selector(state, args.selector, args.label)
    click_block(state, block, args, args.session)
    record_action(args.session, "tap", selector=f"@{block['a']}", target=block["text"][:32], chat=getattr(args, "chat", None))
    if args.no_ui:
        print(f"clicked @{block['a']} {block['text']}"[:TEXT_LIMIT])
        return 0
    # Re-observe with permissive filters for the diff; do not inherit --query/--limit.
    diff_args = argparse.Namespace(session=args.session, image=None, app=None, pid=None, window=None,
                                   min_conf=0.25, query=None, region=None, limit=140, full=False, coords=False, json=False)
    meta, blocks, new_texts = observe_diff(args.session, state.get("blocks") or [], diff_args)
    ok = True
    if args.expect:
        ok = any(args.expect.lower() in b["text"].lower() for b in blocks)
    if args.json:
        print(json.dumps({"clicked": block, "new": new_texts, "expect": args.expect, "ok": ok}, ensure_ascii=False))
    else:
        head = f"clicked @{block['a']} \"{block['text'][:32]}\""
        if args.expect:
            head += f"; expect={'ok' if ok else 'MISSING'} {args.expect!r}"
        print(head)
        for text in new_texts[:12]:
            print("+ " + text[: TEXT_LIMIT])
        if len(new_texts) > 12:
            print(f"+ ...{len(new_texts)-12} more")
    if args.expect and not ok:
        return 3
    return 0


def cmd_type(args) -> int:
    state = load_state(args.session)
    verify_window_alive(state)
    context_guard(state, chat=getattr(args, "chat", None), require=getattr(args, "require", None))
    if args.at:
        block = find_selector(state, args.at, None)
        click_block(state, block, args, args.session)
        time.sleep(0.15)
    modes = ["foreground"] if args.fg else ["background", "foreground"]
    last_error = None
    for mode in modes:
        payload = {"pid": state.get("pid"), "window_id": state.get("window_id"), "text": args.text, "delivery_mode": mode, "session": f"clip-use-{args.session}"}
        if args.literal:
            payload["literal"] = True
        code, data = run_cua("type_text", payload)
        if code == 0 and not cua_error(data):
            print(f"typed {len(args.text)} chars ({mode})")
            record_action(args.session, "type", chars=len(args.text), at=args.at, chat=getattr(args, "chat", None))
            if args.ui:
                return cmd_ui(args)
            return 0
        last_error = cua_error(data) or data.get("text") or f"type failed ({mode})"
        if "background_unavailable" in str(last_error) or "refused" in str(last_error):
            continue
        break
    raise RuntimeError(str(last_error))


def cmd_key(args) -> int:
    state = load_state(args.session)
    verify_window_alive(state)
    context_guard(state, chat=getattr(args, "chat", None), require=getattr(args, "require", None))
    modes = ["foreground"] if args.fg else ["background", "foreground"]
    last_error = None
    modifiers = [m for m in (args.modifiers or "").split(",") if m]
    for mode in modes:
        payload = {"pid": state.get("pid"), "window_id": state.get("window_id"), "key": args.key, "delivery_mode": mode, "session": f"clip-use-{args.session}"}
        if modifiers:
            payload["modifiers"] = modifiers
        code, data = run_cua("press_key", payload)
        if code == 0 and not cua_error(data):
            print("key sent")
            record_action(args.session, "key", key=args.key, modifiers=args.modifiers or None, chat=getattr(args, "chat", None))
            if args.ui:
                return cmd_ui(args)
            return 0
        last_error = cua_error(data) or data.get("text") or f"key failed ({mode})"
        if "background_unavailable" in str(last_error) or "refused" in str(last_error):
            continue
        break
    raise RuntimeError(str(last_error))


def cmd_scroll(args) -> int:
    state = load_state(args.session)
    verify_window_alive(state)
    context_guard(state, chat=getattr(args, "chat", None), require=getattr(args, "require", None))
    x, y = None, None
    if args.point:
        parts = list(args.point) if isinstance(args.point, tuple) else [float(v) for v in args.point.split(",")]
        if len(parts) != 2:
            raise RuntimeError("--point must be x,y")
        x, y = float(parts[0]), float(parts[1])
    elif args.at:
        block = find_selector(state, args.at, None)
        x = float(block["x"]) + float(block["w"]) / 2.0
        y = float(block["y"]) + float(block["h"]) / 2.0
    else:
        w = float(state.get("screenshot_width") or 0)
        h = float(state.get("screenshot_height") or 0)
        if w > 0 and h > 0:
            x, y = w * 0.70, h * 0.55
    modes = ["foreground"] if args.fg else ["background", "foreground"]
    last_error = None
    for mode in modes:
        payload = {
            "pid": state.get("pid"),
            "window_id": state.get("window_id"),
            "direction": args.direction,
            "amount": args.amount,
            "by": args.by,
            "delivery_mode": mode,
            "session": f"clip-use-{args.session}",
        }
        if x is not None and y is not None:
            payload["x"] = x
            payload["y"] = y
        code, data = run_cua("scroll", payload)
        if code == 0 and not cua_error(data):
            print(f"scrolled {args.direction} {args.amount} at {int(x) if x else '?'},{int(y) if y else '?'} ({mode})")
            record_action(args.session, "scroll", direction=args.direction, amount=args.amount, chat=getattr(args, "chat", None))
            if not args.no_ui:
                diff_args = argparse.Namespace(session=args.session, image=None, app=None, pid=None, window=None,
                                               min_conf=0.25, query=None, region=None, limit=140, full=False, coords=False, json=False)
                meta, blocks, new_texts = observe_diff(args.session, state.get("blocks") or [], diff_args)
                for text in new_texts[:10]:
                    print("+ " + text[:TEXT_LIMIT])
                if len(new_texts) > 10:
                    print(f"+ ...{len(new_texts)-10} more")
            return 0
        last_error = cua_error(data) or data.get("text") or f"scroll failed ({mode})"
        if "background_unavailable" in str(last_error) or "refused" in str(last_error):
            continue
        break
    raise RuntimeError(str(last_error))


def cmd_scroll_to(args) -> int:
    """Context-aware scroll: verify chat anchor, then search for a text anchor."""
    state = load_state(args.session)
    if not state.get("pid") or not state.get("window_id"):
        raise RuntimeError("no active target; run `clip-use ui --app NAME` first")
    verify_window_alive(state)

    def snap():
        meta, blocks = observe(args.session, args)
        width = float(meta.get("screenshot_width") or meta.get("width") or 0)
        return meta, blocks, right_pane_blocks(blocks, width)

    meta, blocks, right = snap()
    if args.chat:
        width = float(meta.get("screenshot_width") or meta.get("width") or 0)
        if not chat_visible(blocks, width, args.chat):
            raise RuntimeError(
                f"target chat {args.chat!r} is not active in the right pane; select it first (no blind scroll sent)"
            )
        update_state(args.session, chat=args.chat)
    anchor = norm_text(args.anchor)
    if not anchor:
        raise RuntimeError("anchor text is empty")
    for step in range(args.max_steps + 1):
        meta, blocks, right = snap()
        if args.chat:
            width = float(meta.get("screenshot_width") or meta.get("width") or 0)
            if not chat_visible(blocks, width, args.chat):
                raise RuntimeError(
                    f"context changed: chat {args.chat!r} is no longer active in the right pane after {step} steps; stopped scrolling"
                )
        hit = next((b for b in right if anchor in norm_text(b["text"])), None)
        if hit:
            update_state(args.session, anchor=args.anchor)
            record_action(args.session, "scroll-to", anchor=args.anchor, chat=args.chat)
            neighbours = [b["text"] for b in right if abs(b["y"] - hit["y"]) <= 40 and b["a"] != hit["a"]]
            print(f'found step={step} @{hit["a"]} y={hit["y"]} "' + hit["text"][:48] + '"')
            for text in neighbours[:3]:
                print("  near: " + text[:48])
            return 0
        if step == args.max_steps:
            break
        width = float(meta.get("screenshot_width") or 0)
        height = float(meta.get("screenshot_height") or 0)
        payload = {
            "pid": state.get("pid"),
            "window_id": state.get("window_id"),
            "direction": args.direction,
            "amount": args.amount,
            "by": "line",
            "x": args.point[0] if args.point else width * 0.70,
            "y": args.point[1] if args.point else height * 0.55,
            "delivery_mode": "foreground" if args.fg else "background",
            "session": f"clip-use-{args.session}",
        }
        code, data = run_cua("scroll", payload)
        if code != 0 or cua_error(data):
            raise RuntimeError(str(cua_error(data) or data))
        before = [b["text"] for b in right]
        time.sleep(args.wait)
        meta2, blocks2, right2 = snap()
        if [b["text"] for b in right2] == before:
            # one retry with foreground if background wheel did not land
            if not args.fg:
                payload["delivery_mode"] = "foreground"
                code, data = run_cua("scroll", payload)
                if code != 0 or cua_error(data):
                    raise RuntimeError(str(cua_error(data) or data))
                time.sleep(args.wait)
                meta2, blocks2, right2 = snap()
                if [b["text"] for b in right2] == before:
                    print(f"reached edge after {step} steps; anchor not found")
                    return 3
            else:
                print(f"reached edge after {step} steps; anchor not found")
                return 3
    print(f"anchor not found within {args.max_steps} steps")
    return 3


def cmd_context(args) -> int:
    state = load_state(args.session)
    if getattr(args, "check", False):
        verify_window_alive(state)
    if getattr(args, "json", False):
        summary = context_summary(state)
        if getattr(args, "check", False):
            summary["target_alive"] = True
        print(json.dumps(summary, ensure_ascii=False))
        return 0
    line = format_context(state)
    if getattr(args, "check", False):
        line += " alive=ok"
    print(line)
    return 0


def cmd_shot(args) -> int:
    state = load_state(args.session)
    src = state.get("screenshot_path")
    if not src or not Path(src).exists():
        raise RuntimeError("no screenshot yet; run `clip-use ui` first")
    dst = Path(args.output).expanduser()
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
    print(str(dst))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="clip-use", description="Token-efficient GUI observe/act with ClipVault OCR")
    p.add_argument("--session", default="default", help="session label for cached aliases/target (default: default)")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add_common(sp):
        sp.add_argument("--session", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
        sp.add_argument("--fg", action="store_true", help="force foreground input delivery")
        sp.add_argument("--json", action="store_true", help="emit JSON")
        sp.add_argument("--chat", help="context guard: require this chat active in the right pane before acting")
        sp.add_argument("--require", help="context guard: require this text visible in the latest observation before acting")

    ui = sub.add_parser("ui", help="observe window as compact OCR text rows with @N aliases")
    ui.add_argument("--session", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    ui.add_argument("--app", help="app name substring (e.g. Feishu)")
    ui.add_argument("--pid", type=int)
    ui.add_argument("--window", type=int)
    ui.add_argument("--image", help="OCR an existing image instead of capturing a window")
    ui.add_argument("--width", type=int)
    ui.add_argument("--height", type=int)
    ui.add_argument("--query", help="only show blocks containing this text")
    ui.add_argument("--region", help="filter to x,y,w,h")
    ui.add_argument("--min-conf", type=float, default=0.3)
    ui.add_argument("--limit", type=int, default=140)
    ui.add_argument("--full", action="store_true", help="do not truncate block text")
    ui.add_argument("--coords", action="store_true", help="print x,y,w,h for every block")
    ui.add_argument("--chat", help="verify and record this chat as the active right-pane context")
    ui.add_argument("--json", action="store_true")
    ui.set_defaults(func=cmd_ui)

    tap = sub.add_parser("tap", help="click @N or --label from the latest ui and show new text")
    add_common(tap)
    tap.add_argument("selector", nargs="?")
    tap.add_argument("--label")
    tap.add_argument("--expect", help="verify this text appears after the click (exit 3 if missing)")
    tap.add_argument("--no-ui", action="store_true", help="skip post-action observation")
    tap.add_argument("--wait", type=float, default=0.6)
    tap.set_defaults(func=cmd_tap)

    typ = sub.add_parser("type", help="type text into the current window (optionally --at @N)")
    add_common(typ)
    typ.add_argument("text")
    typ.add_argument("--at", help="click @N first")
    typ.add_argument("--literal", action="store_true")
    typ.add_argument("--ui", action="store_true", help="observe after typing")
    typ.set_defaults(func=cmd_type)

    key = sub.add_parser("key", help="press a key (optionally with --modifiers cmd,shift)")
    add_common(key)
    key.add_argument("key")
    key.add_argument("--modifiers", default="")
    key.add_argument("--ui", action="store_true")
    key.set_defaults(func=cmd_key)

    scroll = sub.add_parser("scroll", help="scroll up/down in the current window")
    add_common(scroll)
    scroll.add_argument("direction", choices=["up", "down", "left", "right"])
    scroll.add_argument("--amount", type=int, default=5)
    scroll.add_argument("--by", choices=["line", "page"], default="line")
    scroll.add_argument("--at", help="scroll at @N block centre")
    scroll.add_argument("--point", help="scroll at x,y screenshot pixels")
    scroll.add_argument("--no-ui", action="store_true")
    scroll.set_defaults(func=cmd_scroll)

    st = sub.add_parser("scroll-to", help="scroll until anchor text appears; verify chat first")
    st.add_argument("anchor")
    st.add_argument("--chat", help="require this chat name in the right pane before scrolling")
    st.add_argument("--direction", choices=["up", "down"], default="down")
    st.add_argument("--amount", type=int, default=4)
    st.add_argument("--max-steps", type=int, default=25)
    st.add_argument("--point", help="scroll point x,y in screenshot pixels")
    st.add_argument("--wait", type=float, default=0.4)
    st.add_argument("--fg", action="store_true")
    st.add_argument("--session", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    st.add_argument("--json", action="store_true", help=argparse.SUPPRESS)
    st.set_defaults(func=cmd_scroll_to)

    ctx = sub.add_parser("context", help="show the session's operation context (window, chat, anchor, last action)")
    ctx.add_argument("--session", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    ctx.add_argument("--json", action="store_true", help="emit JSON")
    ctx.add_argument("--check", action="store_true", help="verify the recorded target window is still on screen")
    ctx.set_defaults(func=cmd_context)

    shot = sub.add_parser("shot", help="copy the latest screenshot to a file")
    shot.add_argument("output")
    shot.add_argument("--session", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    shot.set_defaults(func=cmd_shot)
    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if getattr(args, "session", None) is None:
        args.session = "default"
    if getattr(args, "point", None) and isinstance(args.point, str):
        try:
            parts = [float(x) for x in args.point.split(",")]
            if len(parts) != 2:
                raise ValueError
            args.point = tuple(parts)
        except ValueError:
            eprint("error: --point must be x,y")
            return 2
    if getattr(args, "region", None):
        try:
            parts = [float(x) for x in args.region.split(",")]
            if len(parts) != 4:
                raise ValueError
            args.region = tuple(parts)
        except ValueError:
            eprint("error: --region must be x,y,w,h")
            return 2
    try:
        return args.func(args)
    except Exception as exc:
        eprint(f"clip-use: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
