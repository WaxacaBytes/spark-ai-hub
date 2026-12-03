"""Clone one revision of a model repo from any git + Git LFS server (a Gitea
on a NAS, Hugging Face's own git endpoint, ...) into a Hugging Face hub cache.

Run by repo_store in a child process:

    python repo_git_fetch.py '{"url": "http://nas:3000/MiniMaxAI/MiniMax-Music3",
        "revision": "main" | "<sha>", "cache": ".../.hf/models--MiniMaxAI--MiniMax-Music3",
        "allow": [...] | null, "ignore": [...] | null}'
    (the token, if any, comes in as REPO_GIT_TOKEN)

It needs only `git`, not git-lfs: the tree comes from git, and each large
file from the server's LFS batch API, checked against its sha256 as it
streams. Blobs are named as huggingface_hub names them (an LFS file by its
sha256, any other by its git blob id), so a commit cloned from a Gitea
mirror is byte-for-byte the cache a Hugging Face download makes. Prints one
JSON line at the end: the commit sha and every file with its size and hash.
"""
import base64
import fnmatch
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import urllib.request

POINTER = b"version https://git-lfs.github.com/spec/v1"
CHUNK = 8 * 1024 * 1024
# A clone that would leave out less than this takes the whole repo instead:
# demo pictures and a README are not worth a repo that is missing files.
WHOLE_UNDER = 10**9


def matches(path, allow, ignore):
    if allow and not any(fnmatch.fnmatch(path, p) for p in allow):
        return False
    return not (ignore and any(fnmatch.fnmatch(path, p) for p in ignore))


def to_fetch(files, blobs, allow=None, ignore=None):
    """{blob: size} a clone would still download: the matching files whose blob
    is not on disk. A file a repo holds twice is one blob, fetched once."""
    return {str(f["blob"]): f["size"] for f in files
            if matches(f["path"], allow, ignore) and not os.path.isfile(os.path.join(blobs, str(f["blob"])))}


def whole_if_close(files, blobs, allow, ignore):
    """The patterns to clone with: none when they would spare under WHOLE_UNDER."""
    wanted = to_fetch(files, blobs, allow, ignore)
    spared = sum(size for blob, size in to_fetch(files, blobs).items() if blob not in wanted)
    return (None, None) if spared < WHOLE_UNDER else (allow, ignore)


def git(repo_dir, *args, auth=None, binary=False):
    cmd = ["git", "-C", repo_dir]
    if auth:
        cmd += ["-c", f"http.extraHeader=Authorization: {auth}"]
    out = subprocess.run(cmd + list(args), check=True, capture_output=True,
                         env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    return out.stdout if binary else out.stdout.decode()


def lfs_batch(url, objects, auth):
    req = urllib.request.Request(
        url.rstrip("/") + ".git/info/lfs/objects/batch",
        data=json.dumps({"operation": "download", "transfers": ["basic"],
                         "objects": objects}).encode(),
        headers={"Accept": "application/vnd.git-lfs+json",
                 "Content-Type": "application/vnd.git-lfs+json",
                 **({"Authorization": auth} if auth else {})},
        method="POST")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())["objects"]


def download(obj, dest):
    action = (obj.get("actions") or {}).get("download")
    if not action:
        raise RuntimeError(f"LFS object {obj['oid']}: {obj.get('error', 'no download link')}")
    part = dest + ".incomplete"
    have = os.path.getsize(part) if os.path.exists(part) else 0
    digest = hashlib.sha256()
    if have:
        with open(part, "rb") as f:
            for chunk in iter(lambda: f.read(CHUNK), b""):
                digest.update(chunk)
    headers = dict(action.get("header") or {})
    if have:
        headers["Range"] = f"bytes={have}-"
    req = urllib.request.Request(action["href"], headers=headers)
    with urllib.request.urlopen(req, timeout=120) as r:
        if have and r.status != 206:           # the server ignored the range
            have, digest = 0, hashlib.sha256()
        with open(part, "ab" if have else "wb") as f:
            for chunk in iter(lambda: r.read(CHUNK), b""):
                digest.update(chunk)
                f.write(chunk)
    if digest.hexdigest() != obj["oid"]:
        os.unlink(part)
        raise RuntimeError(f"LFS object {obj['oid']}: checksum mismatch")
    os.rename(part, dest)


def main():
    a = json.loads(sys.argv[1])
    token = os.environ.get("REPO_GIT_TOKEN")
    auth = "Basic " + base64.b64encode(f"hub:{token}".encode()).decode() if token else None
    url, cache, rev = a["url"], a["cache"], a.get("revision") or "main"
    blobs = os.path.join(cache, "blobs")
    os.makedirs(blobs, exist_ok=True)

    with tempfile.TemporaryDirectory(dir=os.path.dirname(cache)) as tmp:
        git(tmp, "init", "-q")
        # Large files are LFS pointers here, so even the full history is
        # small; fetching by branch works on every server, by sha not.
        git(tmp, "fetch", "-q", "--no-tags", url,
            "+refs/heads/*:refs/remotes/src/*", auth=auth)
        ref = rev if len(rev) == 40 else f"refs/remotes/src/{rev}"
        sha = git(tmp, "rev-parse", f"{ref}^{{commit}}").strip()
        files, lfs = [], {}
        for line in git(tmp, "ls-tree", "-r", "-l", "-z", sha).split("\0"):
            if not line:
                continue
            meta, path = line.split("\t", 1)
            _mode, kind, blob_id, size = meta.split()
            if kind != "blob":
                continue
            data = git(tmp, "cat-file", "blob", blob_id, binary=True) if int(size) < 1024 else None
            if data is not None and data.startswith(POINTER):
                fields = dict(l.split(" ", 1) for l in data.decode().splitlines() if " " in l)
                oid, lsize = fields["oid"].split(":", 1)[1], int(fields["size"])
                files.append({"path": path, "size": lsize, "lfs": True, "blob": oid})
            else:
                files.append({"path": path, "size": int(size), "lfs": False, "blob": blob_id})

        allow, ignore = whole_if_close(files, blobs, a.get("allow"), a.get("ignore"))
        for f in files:
            target = os.path.join(blobs, f["blob"])
            if not matches(f["path"], allow, ignore) or os.path.exists(target):
                continue
            if f["lfs"]:
                lfs[f["blob"]] = f          # held twice, fetched once
            else:
                with open(target + ".incomplete", "wb") as out:
                    out.write(git(tmp, "cat-file", "blob", f["blob"], binary=True))
                os.rename(target + ".incomplete", target)

    lfs = list(lfs.values())
    for i in range(0, len(lfs), 100):
        batch = lfs[i:i + 100]
        objects = lfs_batch(url, [{"oid": f["blob"], "size": f["size"]} for f in batch], auth)
        for obj in objects:
            download(obj, os.path.join(blobs, obj["oid"]))

    snap = os.path.join(cache, "snapshots", sha)
    for f in files:
        if not matches(f["path"], allow, ignore):
            continue
        link = os.path.join(snap, f["path"])
        os.makedirs(os.path.dirname(link), exist_ok=True)
        if not os.path.lexists(link):
            os.symlink(os.path.relpath(os.path.join(blobs, f["blob"]), os.path.dirname(link)), link)
    if len(rev) != 40:
        os.makedirs(os.path.join(cache, "refs"), exist_ok=True)
        with open(os.path.join(cache, "refs", rev), "w") as f:
            f.write(sha)
    print(json.dumps({"sha": sha, "siblings": files}))


if __name__ == "__main__":
    main()
