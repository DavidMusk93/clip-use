import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location("clip_use", Path(__file__).resolve().parents[1] / "clip_use.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class ClipUseTest(unittest.TestCase):
    def test_filter_and_aliases(self):
        blocks = [
            {"text": "beta", "x": 200, "y": 20, "w": 30, "h": 10, "confidence": 0.9},
            {"text": "Alpha", "x": 10, "y": 10, "w": 20, "h": 10, "confidence": 0.8},
            {"text": "noise", "x": 1, "y": 1, "w": 5, "h": 5, "confidence": 0.1},
        ]
        args = type("Args", (), {"min_conf": 0.3, "query": None, "region": None, "limit": 10})()
        out = mod.filter_blocks(blocks, args)
        self.assertEqual([b["text"] for b in out], ["Alpha", "beta"])
        self.assertEqual([b["a"] for b in out], [1, 2])
        args.query = "alp"
        out = mod.filter_blocks(blocks, args)
        self.assertEqual([b["text"] for b in out], ["Alpha"])

    def test_format_ui_rows(self):
        args = type("Args", (), {"json": False, "full": False, "coords": False})()
        text = mod.format_ui({"app_name": "Feishu", "window_id": 188, "screenshot_width": 100, "screenshot_height": 50},
                             [{"a": 1, "text": "hello", "x": 1, "y": 10}, {"a": 2, "text": "world", "x": 40, "y": 12}], args)
        self.assertIn("[10] @1 hello | @2 world", text)
        self.assertIn("Feishu 188 100x50 blocks=2", text)

    def test_find_selector(self):
        state = {"blocks": [{"a": 1, "text": "x-dev", "x": 0, "y": 0, "w": 10, "h": 10},
                            {"a": 2, "text": "Doubao", "x": 0, "y": 20, "w": 10, "h": 10}]}
        self.assertEqual(mod.find_selector(state, "@2", None)["text"], "Doubao")
        self.assertEqual(mod.find_selector(state, None, "x-dev")["a"], 1)
        with self.assertRaises(RuntimeError):
            mod.find_selector(state, "@9", None)

    def test_chat_visible_right_pane_only(self):
        blocks = [
            {"text": "x-dev old chat", "x": 10, "y": 10},
            {"text": "Active: x-dev", "x": 700, "y": 10},
        ]
        self.assertFalse(mod.chat_visible(blocks[:1], 1000, "x-dev"))
        self.assertTrue(mod.chat_visible(blocks, 1000, "x-Dev"))
        self.assertFalse(mod.chat_visible(blocks, 1000, "other"))

    def test_context_guard(self):
        state = {
            "screenshot_width": 1000,
            "blocks": [
                {"text": "Header", "x": 100, "y": 10},
                {"text": "x-dev chat", "x": 700, "y": 10},
                {"text": "hello anchor", "x": 720, "y": 80},
            ],
        }
        mod.context_guard(state, chat="x-dev", require="ANCHOR")
        with self.assertRaises(RuntimeError):
            mod.context_guard(state, chat="other")
        with self.assertRaises(RuntimeError):
            mod.context_guard(state, require="missing")

    def test_context_summary_and_format(self):
        state = {
            "session": "work",
            "app_name": "Feishu",
            "title": " 飞书 ",
            "pid": 3489,
            "window_id": 188,
            "screenshot_width": 1000,
            "chat": "x-dev",
            "anchor": "Auto-UI",
            "last_action": {"cmd": "tap", "selector": "@12", "at": 100},
            "blocks": [{"text": "a"}, {"text": "b"}],
            "updated_at": 100,
        }
        summary = mod.context_summary(state, now=112)
        self.assertEqual(summary["age_s"], 12)
        self.assertEqual(summary["blocks"], 2)
        self.assertEqual(summary["title"], "飞书")
        line = mod.format_context(state, now=112)
        self.assertIn("session=work", line)
        self.assertIn("window=188", line)
        self.assertIn("chat=x-dev", line)
        self.assertIn("last=tap @12", line)
        self.assertIn("age=12s", line)

    def test_record_action_and_update_state(self):
        old_home = mod.HOME
        with tempfile.TemporaryDirectory() as tmp:
            mod.HOME = Path(tmp)
            try:
                mod.save_state("t", {"session": "t", "pid": 1, "window_id": 2, "blocks": []})
                mod.update_state("t", chat="x-dev", anchor="anchor")
                mod.record_action("t", "type", chars=5, at="@3", chat="x-dev")
                state = mod.load_state("t")
                self.assertEqual(state["chat"], "x-dev")
                self.assertEqual(state["anchor"], "anchor")
                self.assertEqual(state["last_action"]["cmd"], "type")
                self.assertEqual(state["last_action"]["chars"], 5)
                self.assertNotIn("text", state["last_action"])
            finally:
                mod.HOME = old_home


if __name__ == "__main__":
    unittest.main()
