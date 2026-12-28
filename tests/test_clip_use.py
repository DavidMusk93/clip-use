import importlib.util
import sys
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


if __name__ == "__main__":
    unittest.main()
