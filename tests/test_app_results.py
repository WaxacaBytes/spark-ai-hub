"""Who an app page is told is asking, and what "Add to my files" keeps (routers/files.py)."""
import asyncio
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from daemon import db as db_module
from daemon.middleware.auth import AuthMiddleware
from daemon.models.recipe import Recipe
from daemon.routers import auth, files, mcp
from daemon.services import audio_service, auth_service, image_service, mesh_service, proxy_service, video_service

APP = Recipe(name="Qwen Image", slug="qwen-image-2512", ui={"type": "web", "port": 7860, "proxy": True})
PASSWORD = "correct horse battery"


class AppResultTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        for target, name, value in (
                (db_module, "DB_PATH", str(home / "hub.db")), (image_service, "IMAGE_DIR", home / "images"),
                (video_service, "VIDEO_DIR", home / "videos"), (audio_service, "AUDIO_DIR", home / "audio"),
                (mesh_service, "MESH_DIR", home / "meshes"), (files, "get_recipe", {APP.slug: APP}.get)):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        asyncio.run(db_module.init_db())
        app = FastAPI()
        app.add_middleware(AuthMiddleware)
        for router in (auth.router, files.router, mcp.router):
            app.include_router(router)
        self.people = []
        asyncio.run(auth_service.create_user("admin@example.com", PASSWORD))     # would also list ownerless files
        for n in range(2):
            user = asyncio.run(auth_service.create_user(f"p{n}@example.com", PASSWORD))
            asyncio.run(auth_service.update_user(user["id"], status="active"))
            person = TestClient(app)
            self.assertEqual(person.post("/api/auth/login", json={"email": user["email"], "password": PASSWORD}).status_code, 200)
            self.people.append((user["id"], person))
        self.stranger = TestClient(app)

    def add(self, person, raw, **about):
        return person.post("/api/media", content=json.dumps({"model": APP.slug, **about}).encode() + b"\n" + raw)

    def test_a_result_is_kept_as_it_is_and_only_for_the_one_who_added_it(self):
        (_, owner), (_, other) = self.people
        out = io.BytesIO()
        Image.new("RGBA", (8, 8), (200, 10, 10, 60)).save(out, "PNG")
        name = self.add(owner, out.getvalue(), prompt="two\nlines é", seed=7, seconds=12.34,
                        name="../mine.png", user_id=1).json()["name"]
        self.assertRegex(name, r"^[0-9a-f]{32}\.png$")
        kept, = owner.get("/api/media").json()["files"]
        self.assertEqual([kept[k] for k in ("name", "upload", "slug", "prompt", "seed", "seconds")],
                         [name, False, APP.slug, "two\nlines é", 7, 12.3])
        self.assertEqual(Image.open(io.BytesIO(owner.get(f"/images/{name}").content)).getpixel((0, 0)), (200, 10, 10, 60))
        self.assertEqual(other.get("/api/media").json()["files"], [])
        self.assertEqual(other.get(f"/images/{name}").status_code, 404)

    def test_each_kind_goes_to_its_own_place(self):
        owner = self.people[0][1]
        for raw in (b"RIFF\0\0\0\0WAVEfmt ", b"glTF\2\0\0\0", b"\0\0\0\x18ftypisom\0\0\0\0isomiso2"):
            self.assertEqual(self.add(owner, raw).status_code, 200)
        listed = {f["kind"]: f for f in owner.get("/api/media").json()["files"]}
        self.assertEqual(set(listed), {"audio", "mesh", "video"})
        self.assertEqual(owner.get(f"/api/media/{listed['mesh']['name']}/thumb").status_code, 404)     # not drawn yet

    def test_what_is_not_a_result_is_refused_and_leaves_nothing(self):
        owner = self.people[0][1]
        wav = b"RIFF\0\0\0\0WAVEfmt "
        for answer in (self.add(owner, b"<html>"), self.add(owner, b"\x89PNG broken"), self.add(owner, wav, model="gone"),
                       self.add(owner, wav, seed=2**80), owner.post("/api/media", content=wav)):
            self.assertEqual(answer.status_code, 400)
        self.assertEqual(self.add(self.stranger, wav).status_code, 401)
        self.assertEqual(owner.get("/api/media").json()["files"], [])

    def test_only_the_session_says_who_is_asking(self):
        for user_id, person in self.people:
            said = person.get("/api/auth/me", headers={proxy_service.USER_HEADER: "999"}).headers
            self.assertEqual(said[proxy_service.USER_HEADER], str(user_id))
        with mock.patch.object(proxy_service, "_proxied_recipes", return_value=[(APP.slug, "c", 7860, True)]), \
                mock.patch.object(proxy_service, "probe_token", return_value="t"):
            config = proxy_service.render_caddyfile()
        strip = config.index(f"request_header -{proxy_service.USER_HEADER}")
        self.assertLess(strip, config.index("@probe-"))         # before every route, the probe's included
        self.assertLess(strip, config.index(f"copy_headers {proxy_service.USER_HEADER}"))


if __name__ == "__main__":
    unittest.main()
