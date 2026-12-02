"""Source provenance and exclusive publication for checkpoint measurements."""

import contextlib
import fcntl
import os
import pathlib
import re
import subprocess
import tempfile


COMMIT = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


def source_revision(root):
    root = root.resolve()
    marker = root / ".archive-revision"
    if marker.is_file():
        archived = marker.read_text(encoding="ascii").strip()
        if COMMIT.fullmatch(archived):
            return archived, "archive"
    if (root / ".git").exists():
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--show-toplevel", "HEAD"],
            capture_output=True, text=True, check=False,
        )
        lines = result.stdout.splitlines()
        if result.returncode == 0 and len(lines) == 2:
            checkout, revision = lines
            if pathlib.Path(checkout).resolve() == root and COMMIT.fullmatch(revision):
                return revision, "checkout"
    return None, "unknown"


@contextlib.contextmanager
def publish_outputs(folder, names):
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / ".kt2.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise FileExistsError(f"another run is writing to {folder}; choose another --out") from None
        if any(os.path.lexists(folder / name) for name in names):
            raise FileExistsError(f"output already exists in {folder}; choose another --out")

        with tempfile.TemporaryDirectory(prefix=".staging-", dir=folder) as temp:
            staging = pathlib.Path(temp)
            yield staging
            published = []
            try:
                for name in names:
                    dest = folder / name
                    os.link(staging / name, dest)
                    published.append(dest)
            except BaseException:
                for dest in published:
                    dest.unlink()
                raise
