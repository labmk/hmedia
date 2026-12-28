"""Move a flat meme store into content-hash shards, while the app is serving.

    podman cp tools/shard_store.py hmeme-backend-pod-backend:/tmp/
    podman exec hmeme-backend-pod-backend python3 /tmp/shard_store.py --dry-run
    podman exec hmeme-backend-pod-backend python3 /tmp/shard_store.py

`tools/` is deliberately NOT in the image - it is developer tooling, not the
app - so it is copied in for the run. (The instruction here used to name a
path inside the container, which has never existed.)

Idempotent and resumable, because it touches every row: it looks only at what
is still in the old place, so an interrupted run is finished by running it
again, and a finished run does nothing. (hmedia#19, docs/operations.md, "Scaling".)

**It links before it unlinks, and that is the whole reason it is safe to run
against a live app.** A rename has a window: a request can resolve the flat
path, the file can move, and the open then fails - a 404 on a picture that is
perfectly fine, for whoever happened to be scrolling. `os.link` creates the new
name while the old one still works, so both paths are valid at once; only then
is the old name removed, by which point `app/storage.resolve` has been
preferring the new one all along. A hard link costs no bytes: it is a second
name for the same inode.

Files with no database row are REPORTED, never moved and never deleted. An
orphan is a separate problem and not this tool's to decide - and a housekeeping
pass that deletes things is one nobody dares run.
"""
import argparse
import asyncio
import os
import sys

sys.path.insert(0, "/app")

from sqlalchemy import select

from app import storage
from app.config import settings
from app.database import async_session_factory
from app.models import Meme


def relocate(directory: str, filename: str, content_hash: str, dry: bool) -> str:
    """Return one of: done, already, missing, failed."""
    target = storage.stored_path(directory, filename, content_hash)
    if os.path.exists(target):
        return "already"
    source = storage.flat_path(directory, filename)
    if not os.path.exists(source):
        return "missing"
    if dry:
        return "done"
    try:
        storage.ensure_parent(target)
        try:
            os.link(source, target)
        except OSError:
            # No hard links here (or a cross-device store). Fall back to the
            # rename, which is correct but has the window described above.
            os.replace(source, target)
            return "done"
        os.unlink(source)
        return "done"
    except OSError as e:
        print(f"  ! {source}: {e}")
        return "failed"


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true",
                    help="say what would move, move nothing")
    args = ap.parse_args()

    dirs = [("memes", settings.UPLOAD_DIR), ("thumbnails", settings.THUMBNAIL_DIR)]

    async with async_session_factory() as db:
        rows = (await db.execute(
            select(Meme.id, Meme.filename, Meme.content_hash)
            .order_by(Meme.id)
        )).all()

    print(f"{len(rows)} rows{' (dry run)' if args.dry_run else ''}")
    known = {name: set() for name, _ in dirs}
    rc = 0

    for label, directory in dirs:
        if not os.path.isdir(directory):
            print(f"{label}: {directory} does not exist, skipped")
            continue
        tally = {"done": 0, "already": 0, "missing": 0, "failed": 0}
        for _id, filename, content_hash in rows:
            known[label].add(filename)
            tally[relocate(directory, filename, content_hash, args.dry_run)] += 1
        print(f"{label}: moved {tally['done']}, already sharded {tally['already']}, "
              f"no file {tally['missing']}, failed {tally['failed']}")
        if tally["failed"]:
            rc = 1

        # Anything left directly in the top of the tree belongs to no row.
        orphans = [n for n in os.listdir(directory)
                   if os.path.isfile(os.path.join(directory, n))
                   and n not in known[label]]
        if orphans:
            print(f"{label}: {len(orphans)} file(s) with no database row, left "
                  f"where they are:")
            for n in sorted(orphans)[:20]:
                print(f"    {n}")
            if len(orphans) > 20:
                print(f"    ... and {len(orphans) - 20} more")

    return rc


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
