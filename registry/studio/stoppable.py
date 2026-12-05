"""Run the image's own command (`python3 stoppable.py sglang serve ...`) so that
a job can be stopped between two steps: the engines here have no such call.

Every step of theirs ends in a progress bar's update. Here that update also
looks for the file STUDIO_STOP names, and raises if it is there; the engine
answers that request with an error and stays ready for the next one. The
engine starts its workers with "spawn", which runs this file in them as well.
"""
import os
import sys

from tqdm.std import tqdm

_update = tqdm.update


def update(self, n=1):
    if os.path.exists(os.environ["STUDIO_STOP"]):
        raise RuntimeError("Stopped")
    return _update(self, n)


tqdm.update = update

if __name__ == "__main__":
    from importlib.metadata import entry_points

    sys.argv = sys.argv[1:]
    command = next(iter(entry_points(group="console_scripts", name=sys.argv[0])))
    sys.exit(command.load()())
