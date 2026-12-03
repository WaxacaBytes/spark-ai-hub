"""Starting a program while a thread talks to Hugging Face must not hang."""
import subprocess
import sys
import unittest

SCRIPT = """
import asyncio, os, threading, time, uvloop
from daemon.services import hf_fork_safe
hf_fork_safe.install()
from huggingface_hub.utils import get_session
lock, held = get_session()._transport._pool._optional_thread_lock._lock, threading.Event()
def hold():                      # a request in flight, at the wrong instant
    with lock:
        held.set(); time.sleep(600)
threading.Thread(target=hold, daemon=True).start(); held.wait()
async def main():
    p = await asyncio.create_subprocess_exec("true")
    print("spawned", await p.wait(), flush=True)
    os._exit(0)
uvloop.run(main())
"""


class HfForkSafeTests(unittest.TestCase):
    def test_spawn_while_the_pool_lock_is_held(self):
        r = subprocess.run([sys.executable, "-c", SCRIPT], capture_output=True, text=True, timeout=20)
        self.assertIn("spawned 0", r.stdout, r.stderr[-500:])


if __name__ == "__main__":
    unittest.main()
