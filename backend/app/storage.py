"""Where a picture's bytes live, and the one place that decides it.

The store was flat: every meme and every thumbnail in a single directory. XFS
copes with 50,000 entries perfectly well; everything that *walks* the directory
does not - restic's scanner, `ls`, the diagnostics file count, and an operator
trying to diagnose something else entirely. (hmedia#19, docs/operations.md, "Scaling".)

The layout is `<dir>/<ab>/<filename>`, where `ab` is the first two hex
characters of the SHA-256 that deduplication already computes for every upload.
The hash is therefore free, and unlike the stored name - which begins with a
timestamp - it distributes evenly: 50,000 files become 256 directories of about
200 each, which is a size every one of those tools is happy with.

**Two characters, not four.** 65,536 directories for 50,000 files is a worse
shape than one flat directory, not a better one: the files stop being the thing
that is walked and the empty directories start.

**Reads fall back to the flat path, and that is permanent.** The migration
(`tools/shard_store.py`) renames files while the app is serving them, so during
it both layouts are live and a read must find either. Afterwards the fallback
still earns its keep: a file the migration could not move stays readable
instead of becoming a 404. It costs one `os.path.exists` on a miss, against an
archive that would otherwise lose pictures to a housekeeping change.

Every path in the app is built here. The rule this replaces - "join UPLOAD_DIR
and meme.filename" - was written out at nine call sites, and a layout known in
nine places is one that drifts the first time somebody adds a tenth.
"""
import os
import re
from typing import Iterator, Optional

HEX2 = re.compile(r"^[0-9a-f]{2}")

# The shard for a row whose content hash is missing or unreadable. It is a real
# directory, not an error: a meme with no usable hash still has bytes, and
# refusing to name a path for it would turn a data oddity into a 500.
FALLBACK_SHARD = "00"


def shard(content_hash: Optional[str]) -> str:
    """The subdirectory a given content hash belongs in."""
    h = (content_hash or "").strip().lower()
    m = HEX2.match(h)
    return m.group(0) if m else FALLBACK_SHARD


def stored_path(directory: str, filename: str, content_hash: Optional[str]) -> str:
    """Where this file SHOULD be. The path a write creates and a read prefers."""
    return os.path.join(directory, shard(content_hash), filename)


def flat_path(directory: str, filename: str) -> str:
    """Where this file used to be, before the store was sharded."""
    return os.path.join(directory, filename)


def resolve(directory: str, filename: str, content_hash: Optional[str]) -> str:
    """Where this file IS - sharded if it is there, flat if it is not.

    Returns the sharded path when neither exists, so that a caller checking
    `os.path.exists` and logging the miss names the canonical location rather
    than the retired one.
    """
    p = stored_path(directory, filename, content_hash)
    if os.path.exists(p):
        return p
    old = flat_path(directory, filename)
    if os.path.exists(old):
        return old
    return p


def ensure_parent(path: str) -> None:
    """Create the shard directory for a path about to be written."""
    os.makedirs(os.path.dirname(path), exist_ok=True)


def meme_file(meme, directory: str) -> str:
    """Resolve the stored image for a Meme row."""
    return resolve(directory, meme.filename, meme.content_hash)


def iter_files(directory: str) -> Iterator[str]:
    """Every stored file under `directory`, in either layout.

    Used by anything that counts or sweeps. It walks, because after the
    migration a plain `os.listdir` sees 256 directories and zero files - a
    count that reads as "the archive is empty", which is the worst possible
    way for this change to announce itself.
    """
    for root, dirs, files in os.walk(directory):
        # Not a dot-directory: `.ingest` holds uploads still arriving (HMC#259).
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in files:
            yield os.path.join(root, name)


def use_disk_for_temp(directory: str) -> str:
    """Point Python's temporary files at `<directory>/.tmp` and empty it.

    The container's /tmp is a memory-backed tmpfs, and Starlette spools every
    multipart upload there past its first megabyte, so each file in flight sat
    in the pod's memory limit however carefully the code then streamed it
    (HMC#259). Under the store's own filesystem instead; a dot-directory, so
    `iter_files` and the export never see it. Emptied at start, because a
    killed process leaves its temporary files behind.
    """
    import shutil
    import tempfile
    for name in (".tmp", ".ingest"):
        shutil.rmtree(os.path.join(directory, name), ignore_errors=True)
    tmp = os.path.join(directory, ".tmp")
    os.makedirs(tmp, exist_ok=True)
    tempfile.tempdir = tmp
    return tmp
