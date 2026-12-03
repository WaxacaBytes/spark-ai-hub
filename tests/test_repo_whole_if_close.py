"""A clone that would spare under 1 GB takes the whole repo."""
import tempfile
import unittest
from pathlib import Path

from daemon.services.repo_git_fetch import to_fetch, whole_if_close

GB = 10**9


def f(path, size, blob=None):
    return {"path": path, "size": size, "lfs": True, "blob": blob or path}


class WholeIfCloseTests(unittest.TestCase):
    def setUp(self):
        self.blobs = tempfile.mkdtemp()

    def test_small_rest_is_taken(self):
        files = [f("model.safetensors", 20 * GB), f("demo.mp4", 90_000_000), f("README.md", 1000)]
        self.assertEqual(whole_if_close(files, self.blobs, ["*.safetensors"], None), (None, None))
        self.assertEqual(whole_if_close(files, self.blobs, None, ["*.mp4"]), (None, None))

    def test_big_rest_stays_out(self):
        files = [f("int8.safetensors", 20 * GB), f("bf16.safetensors", 40 * GB)]
        self.assertEqual(whole_if_close(files, self.blobs, ["int8*"], None), (["int8*"], None))

    def test_a_file_held_twice_is_one_download(self):
        files = [f("transformer/m", 38 * GB, "x"), f("transformer_ref/m", 38 * GB, "x")]
        self.assertEqual(whole_if_close(files, self.blobs, None, ["transformer/*"]), (None, None))
        self.assertEqual(to_fetch(files, self.blobs), {"x": 38 * GB})

    def test_what_is_on_disk_costs_nothing(self):
        (Path(self.blobs) / "y").write_text("")
        files = [f("a", 2 * GB, "x"), f("b", 5 * GB, "y")]
        self.assertEqual(whole_if_close(files, self.blobs, ["a"], None), (None, None))


if __name__ == "__main__":
    unittest.main()
