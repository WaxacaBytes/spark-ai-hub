"""build_view: an app's read-only view of the Repos store, with the two ways a
recipe lays files over a repo (`into:` another repo's files, its own overlay/)."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from daemon.models.recipe import RecipeWeights
from daemon.services import repo_store

A, B = "org/model", "org/extra"
SHA_A, SHA_B = "a" * 40, "b" * 40


class BuildViewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.repos, self.views, self.recipe_dir = self.tmp / "repos", self.tmp / "views", self.tmp / "recipe"
        for repo, sha, files in ((A, SHA_A, {"config.json": "orig", "model.safetensors": "w", "tok.json": "t-a"}),
                                 (B, SHA_B, {"mtp.safetensors": "m", "tok.json": "t-b"})):
            org, name = repo.split("/")
            d = self.repos / org / name / ".hf" / f"models--{org}--{name}"
            for rel, text in files.items():
                blob = d / "blobs" / f"{sha}-{rel}"
                blob.parent.mkdir(parents=True, exist_ok=True)
                blob.write_text(text)
                link = d / "snapshots" / sha / rel
                link.parent.mkdir(parents=True, exist_ok=True)
                os.symlink(blob, link)
        (self.recipe_dir / "overlay" / "org" / "model").mkdir(parents=True)
        (self.recipe_dir / "overlay" / "org" / "model" / "config.json").write_text("patched")

    def _build(self, weights):
        recipe = mock.Mock(weights=weights, lora=None)
        with mock.patch.object(repo_store, "REPOS_DIR", self.repos), \
                mock.patch.object(repo_store, "VIEWS_DIR", self.views), \
                mock.patch.object(repo_store, "home", lambda r: self.repos / r), \
                mock.patch("daemon.services.registry_service.get_recipe", lambda s: recipe), \
                mock.patch("daemon.services.registry_service.get_recipe_dir", lambda s: self.recipe_dir):
            repo_store.build_view("app")
        return self.views / "app"

    def test_into_and_overlay(self):
        view = self._build([RecipeWeights(repo=A, revision=SHA_A),
                            RecipeWeights(repo=B, revision=SHA_B, into=A)])
        for base in (view / "org" / "model", view / "hub" / "models--org--model" / "snapshots" / SHA_A):
            self.assertEqual((base / "mtp.safetensors").read_text(), "m")       # B's file laid in
            self.assertEqual((base / "tok.json").read_text(), "t-b")            # and replacing A's
            self.assertEqual((base / "config.json").read_text(), "patched")     # overlay/ wins
            self.assertEqual((base / "model.safetensors").read_text(), "w")
        self.assertFalse((view / "org" / "extra").exists())                    # `into` makes no folder of its own
        # The store's own files are untouched: nothing was written through a link.
        blobs = self.repos / "org" / "model" / ".hf" / "models--org--model" / "blobs"
        self.assertEqual((blobs / f"{SHA_A}-config.json").read_text(), "orig")
        self.assertEqual((blobs / f"{SHA_A}-tok.json").read_text(), "t-a")

    def test_overlay_link_names_a_file_of_the_view(self):
        # Qwen4 keeps tokenizer.json under tokenizer-compat/; an engine that
        # reads it from the root gets a link, within a repo or from another.
        (self.recipe_dir / "overlay" / "org" / "model" / "sub").mkdir()
        os.symlink("../../extra/tok.json", self.recipe_dir / "overlay" / "org" / "model" / "sub" / "from-b.json")
        os.symlink("model.safetensors", self.recipe_dir / "overlay" / "org" / "model" / "same.safetensors")
        view = self._build([RecipeWeights(repo=A, revision=SHA_A), RecipeWeights(repo=B, revision=SHA_B)])
        for base in (view / "org" / "model", view / "hub" / "models--org--model" / "snapshots" / SHA_A):
            self.assertEqual((base / "same.safetensors").read_text(), "w")
            self.assertFalse((base / "same.safetensors").is_symlink())             # a hardlink, not a copy of the link
            self.assertEqual((base / "same.safetensors").stat().st_ino, (base / "model.safetensors").stat().st_ino)
            self.assertEqual((base / "sub" / "from-b.json").read_text(), "t-b")

    def test_overlay_link_outside_the_view(self):
        os.symlink("../../../etc/passwd", self.recipe_dir / "overlay" / "org" / "model" / "x")
        with self.assertRaises(ValueError):
            self._build([RecipeWeights(repo=A, revision=SHA_A)])

    def test_into_a_repo_the_recipe_does_not_load(self):
        with self.assertRaises(ValueError):
            self._build([RecipeWeights(repo=B, revision=SHA_B, into="org/missing")])


if __name__ == "__main__":
    unittest.main()
