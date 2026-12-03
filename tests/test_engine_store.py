"""Engines kept at uninstall: remembered, named and matched to their image."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from daemon.services import engine_store as es


class EngineStoreTests(unittest.TestCase):
    def test_keep_and_forget(self):
        with mock.patch.object(es, "KEPT_FILE", Path(tempfile.mkdtemp()) / "kept.json"):
            self.assertEqual(es.kept(), set())
            es.keep({"a/b:1", "c:2"})
            es.forget({"c:2"})
            self.assertEqual(es.kept(), {"a/b:1"})

    def test_source(self):
        self.assertEqual(es.source("spark-ai-hub/x:1", True), "Built on install")
        self.assertEqual(es.source("vllm/vllm-openai:v1", False), "Docker Hub")
        self.assertEqual(es.source("ghcr.io/o/x@sha256:ab", False), "GitHub")
        self.assertEqual(es.source("nas.local:3000/o/x:1", False), "nas.local:3000")

    def test_matches(self):
        img = {"RepoTags": ["o/x:latest"], "RepoDigests": ["o/x@sha256:ab"]}
        self.assertTrue(es._matches("o/x", img))
        self.assertTrue(es._matches("docker.io/o/x@sha256:ab", img))
        self.assertFalse(es._matches("o/y@sha256:ab", img))
        self.assertFalse(es._matches("o/x:2", img))

    def test_made_from_and_project(self):
        sources = es.made_from(
            "FROM python:3.13-slim AS fetch\n"
            "# see https://github.com/not/used\n"
            "FROM lmsysorg/sglang:v0.5.22-cu130\n"
            "COPY --from=fetch /a /a\n"
            "RUN pip install 'd @ git+https://github.com/huggingface/diffusers@de988b7ee77c'\n"
            "RUN curl https://github.com/o/x/archive/fa2d1324c600.tar.gz && git clone https://github.com/o/y.git\n")
        self.assertEqual([(s["name"], s.get("commit")) for s in sources], [
            ("python:3.13-slim", None), ("lmsysorg/sglang:v0.5.22-cu130", None),
            ("huggingface/diffusers", "de988b7ee77c"), ("o/x", "fa2d1324c600"), ("o/y", "")])
        sglang = {"org.opencontainers.image.source": "https://github.com/sgl-project/sglang"}
        # The tag names the code it was built for; else the image's own word.
        self.assertEqual(es.project("spark-ai-hub/f:fa2d1324", sglang, sources), "o/x")
        self.assertEqual(es.project("spark-ai-hub/f:v1", sglang, sources), "sgl-project/sglang")
        self.assertEqual(es.project("spark-ai-hub/f:v1", {}, sources), "huggingface/diffusers")
        self.assertIsNone(es.project("a/b:1", {}, []))

    def test_commit_from_checkout(self):
        sha = "b" * 40
        made = es.made_from(f"FROM x:1\nRUN git clone https://github.com/o/kit /kit \\\n && git -C /kit checkout {sha}\n")
        self.assertEqual([s["commit"] for s in made if s["kind"] == "code"], [sha])

    def test_own_steps(self):
        # Each step of the last stage is one history entry over its base.
        self.assertEqual(es._own_steps("""
            # comment
            FROM a:1 AS code
            RUN one
            FROM b:1
            COPY --from=code /x /x
            RUN two \\
                # inside
                && three
            RUN python3 <<'PY'
            import os
            RUN = 1
            PY
            ENTRYPOINT ["x"]
        """), 4)
        self.assertEqual(es._own_steps("FROM a:1 AS base\nRUN one\nFROM base\nRUN two"), 2)

    def test_image_url(self):
        self.assertEqual(es.image_url("vllm/vllm-openai:v1"), "https://hub.docker.com/r/vllm/vllm-openai")
        self.assertEqual(es.image_url("python:3.13"), "https://hub.docker.com/_/python")
        self.assertEqual(es.image_url("ghcr.io/o/x@sha256:ab"), "https://ghcr.io/o/x")
        self.assertIsNone(es.image_url("nvcr.io/nvidia/cuda:13"))

    def test_bytes(self):
        self.assertEqual(es._bytes("61.25MB"), 61_250_000)
        self.assertEqual(es._bytes("0B"), 0)


if __name__ == "__main__":
    unittest.main()
