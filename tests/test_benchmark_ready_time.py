import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

_spec = importlib.util.spec_from_file_location(
    "benchmark_editing_column",
    Path(__file__).resolve().parent.parent / "tools" / "benchmark_editing_column.py")
bench = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bench)

RECIPE = """name: "Test"
model_id: "org/test"
tokens_per_second: 39.8
tokens_per_second_editing: 100.0
editing_workload: "code-edit"
benchmarks:
  prose: 30.0
  code-edit: 100.0
load_seconds: 300
tags: [llm]
"""


class ReadyTimeTests(unittest.TestCase):
    def _write(self, ready):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "x").mkdir()
            (Path(tmp) / "x" / "recipe.yaml").write_text(RECIPE)
            with mock.patch.object(bench, "RECIPES_DIR", Path(tmp)):
                bench.update_recipe_yaml("x", 111.4, {"prose": 33.6, "code-edit": 111.4}, ready)
            return (Path(tmp) / "x" / "recipe.yaml").read_text()

    def test_import_writes_no_session(self):
        self.assertIsNone(bench.HUB_SESSION)

    def test_measured_ready_time_replaces_the_old_one(self):
        text = self._write(107.6)
        data = yaml.safe_load(text)
        self.assertEqual(data["load_seconds"], 108)
        self.assertEqual(text.count("load_seconds:"), 1)
        # Written beside the speeds, at the top level.
        self.assertIn("  code-edit: 111.4\nload_seconds: 108\n", text)
        self.assertEqual(data["tokens_per_second"], 39.8)
        self.assertEqual(data["tags"], ["llm"])

    def test_unmeasured_run_keeps_the_published_figure(self):
        data = yaml.safe_load(self._write(None))
        self.assertEqual(data["load_seconds"], 300)
        self.assertEqual(data["tokens_per_second_editing"], 111.4)


if __name__ == "__main__":
    unittest.main()
