import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from daemon.services import memory_guard as guard

CID_A = "a" * 64
CID_B = "b" * 64


class ParseTests(unittest.TestCase):
    def test_gpu_apps_in_gib_summed_per_pid(self):
        text = "4534, 24858\n9158, 18836\n4534, 1024\nnot a line\n"
        apps = guard.parse_gpu_apps(text)
        self.assertAlmostEqual(apps[4534], (24858 + 1024) / 1024)
        self.assertAlmostEqual(apps[9158], 18836 / 1024)
        self.assertEqual(len(apps), 2)

    def test_projects_keep_only_hub_apps(self):
        text = (f"{CID_A}\tspark-ai-hub-diffusers-fibo2-edit-turbo\n"
                f"{CID_B}\topen-webui\n"
                f"{'c' * 64}\t\n")
        self.assertEqual(guard.parse_projects(text), {CID_A: "diffusers-fibo2-edit-turbo"})

    def test_container_of_pid_reads_the_docker_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp)
            (proc / "42").mkdir()
            (proc / "42" / "cgroup").write_text(f"0::/system.slice/docker-{CID_A}.scope\n")
            (proc / "43").mkdir()
            (proc / "43" / "cgroup").write_text("0::/user.slice/user-1000.slice/session-3.scope\n")
            self.assertEqual(guard.container_of_pid(42, proc), CID_A)
            self.assertIsNone(guard.container_of_pid(43, proc))
            self.assertIsNone(guard.container_of_pid(44, proc))


class ChooseTests(unittest.TestCase):
    usage = {"qwen": 59.7, "fibo": 29.1, "tiny": 1.2}

    def test_newest_that_frees_enough(self):
        # tiny is newest, but stopping it would not get back above the floor.
        self.assertEqual(guard.choose(self.usage, ["tiny", "fibo", "qwen"], 3.0), "fibo")

    def test_tiny_app_is_stopped_when_it_is_enough(self):
        self.assertEqual(guard.choose(self.usage, ["tiny", "fibo", "qwen"], 1.0), "tiny")

    def test_largest_when_none_is_enough(self):
        self.assertEqual(guard.choose(self.usage, ["tiny", "fibo", "qwen"], 100.0), "qwen")

    def test_apps_with_no_measured_memory_are_skipped(self):
        self.assertEqual(guard.choose({"searxng": 0.0, "fibo": 29.1}, ["searxng", "fibo"], 3.0), "fibo")

    def test_nothing_to_stop(self):
        self.assertIsNone(guard.choose({}, [], 3.0))


class RelieveTests(unittest.TestCase):
    def test_stops_the_chosen_app_and_says_why(self):
        from daemon.services import docker_service as ds

        async def fake_order(running):
            return ["tiny", "fibo", "qwen"]

        killed = []

        async def fake_kill(slug):
            killed.append(slug)

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(guard, "_LOG", Path(tmp) / "memory-guard.log"), \
                mock.patch.object(guard, "measure_apps", mock.AsyncMock(return_value=ChooseTests.usage)), \
                mock.patch.object(guard, "_stop_order", fake_order), \
                mock.patch.object(guard, "_kill", fake_kill), \
                mock.patch.object(guard.settings, "memory_guard_floor_gib", 2.0):
            event = asyncio.run(guard.relieve(1.6))
            self.assertEqual(killed, ["fibo"])
            self.assertEqual(event["slug"], "fibo")
            self.assertIn("free memory fell to 1.6 GiB", event["message"])
            self.assertIn("It was using 29.1 GiB", event["message"])
            self.assertEqual(ds.get_startup_error("fibo"), event["message"])
            # Logged, so a restarted Hub still shows it.
            guard._events.clear()
            guard.load_events()
            self.assertEqual(guard.events()[-1]["slug"], "fibo")
        ds.clear_startup_error("fibo")


if __name__ == "__main__":
    unittest.main()
