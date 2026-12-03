import asyncio
import unittest
from unittest import mock

from daemon.services import docker_service


class _Proc:
    def __init__(self, out=b""):
        self.out = out

    async def communicate(self):
        return self.out, b""

    async def wait(self):
        return 0


class PruneOrphanedImagesTests(unittest.TestCase):
    def _removed(self, pending, images=None, untagged=None):
        images = images or {"a": "hub/a:1", "b": "hub/b:1", "c": "hub/c:1"}
        untagged = untagged or {}       # image id -> the digest reference it answers to
        removed = []

        async def exec_(*cmd, **_):
            if cmd[:2] == ("docker", "images") and "dangling=true" in cmd:
                return _Proc("\n".join(untagged).encode())
            if cmd[:2] == ("docker", "images"):
                tagged = [i for i in images.values() if "@" not in i]
                return _Proc("\n".join(tagged + ["<none>:<none>"] * len(untagged)).encode())
            if cmd[:3] == ("docker", "image", "inspect"):
                return _Proc("\n".join(i for i, ref in untagged.items() if ref in cmd).encode())
            if cmd[:2] == ("docker", "rmi"):
                removed.append(cmd[-1])
            return _Proc()

        with mock.patch.object(docker_service, "get_installed_slugs", mock.AsyncMock(return_value={"a"})), \
                mock.patch.object(docker_service, "_parse_compose_images", lambda s: [images[s]]), \
                mock.patch.object(docker_service, "_pending_actions", pending), \
                mock.patch("asyncio.create_subprocess_exec", exec_):
            asyncio.run(docker_service._prune_orphaned_images())
        return removed

    def test_an_image_no_recipe_needs_is_removed(self):
        self.assertEqual(self._removed({}), ["hub/b:1", "hub/c:1"])

    def test_a_recipe_still_installing_keeps_its_new_image(self):
        self.assertEqual(self._removed({"b": "installing", "c": "stopping"}), ["hub/c:1"])

    def test_a_stopped_apps_digest_pinned_image_stays(self):
        # Pulled by digest, it has no tag, and Docker calls it dangling once
        # its app stops; `docker image prune` deleted these (2026-12-02).
        pinned = "lmsysorg/sglang@sha256:6216"
        removed = self._removed({}, images={"a": pinned, "b": "hub/b:1", "c": "hub/c:1"},
                                untagged={"sha256:keep": pinned, "sha256:junk": "nothing@sha256:0"})
        self.assertEqual(removed, ["hub/b:1", "hub/c:1", "sha256:junk"])


if __name__ == "__main__":
    unittest.main()
