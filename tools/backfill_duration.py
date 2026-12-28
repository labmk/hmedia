#!/usr/bin/env python3
"""Fill in `duration_s` for videos stored before it was recorded.

`ffprobe` reads the duration at upload since 2.9.0, but the clips already in
the archive have NULL. This walks them once.

**It reads the stored file, not the thumbnail** - a thumbnail is one frame and
knows nothing about length. It has to run where ffprobe and the data are, i.e.
inside the container - and **`tools/` is NOT in the image**, so it is copied in
rather than exec'd from a path that has never existed:

    podman cp tools/backfill_duration.py hmeme-backend-pod-backend:/tmp/
    podman exec -w /app hmeme-backend-pod-backend python /tmp/backfill_duration.py

That is the second time a tool in this directory has been documented with an
in-container path that does not exist (`shard_store.py` and `fetch_models.py`
were the first). The image ships `backend/`, `frontend/public`, `plugins/` and
`VERSION` - nothing else.

Idempotent: it only looks at rows that are a video and have no duration, so
running it twice does nothing the second time. Safe against a running app -
it writes one column that nothing else writes.
"""
import asyncio
import os
import sys

# WHERE THE APP IS, asked rather than derived from `__file__`.
#
# This used to be `dirname(dirname(abspath(__file__)))`, which is the repo root
# when run from a checkout and **`/`** once the file has been copied to `/tmp`
# to run inside the container - the only way it can be run, since `tools/` is
# not in the image. `/` then shadowed the real package: `import app` found the
# `/app` DIRECTORY as an empty namespace package and failed with "cannot import
# name 'media' from 'app' (unknown location)", which reads like a missing
# module rather than a path problem.
for _root in (os.getcwd(), "/app",
              os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "backend")):
    if os.path.isfile(os.path.join(_root, "app", "config.py")):
        sys.path.insert(0, _root)
        break
else:
    raise SystemExit("cannot find the app package - run this with -w /app in "
                     "the container, or from the repo root")

from sqlalchemy import select  # noqa: E402

from app import media, storage  # noqa: E402
from app.config import settings  # noqa: E402
from app.database import async_session_factory  # noqa: E402
from app.models import Meme  # noqa: E402


async def main() -> int:
    if not media.available():
        print(media.unavailable_reason())
        return 1

    async with async_session_factory() as db:
        rows = (await db.execute(
            select(Meme).where(Meme.mime_type.like("video/%"),
                               Meme.duration_s.is_(None))
        )).scalars().all()

        print(f"{len(rows)} video(s) with no duration")
        filled = missing = unreadable = 0
        for meme in rows:
            path = storage.resolve(settings.UPLOAD_DIR, meme.filename, meme.content_hash)
            if not path:
                # REPORTED, NEVER DELETED. A row whose file has gone is a
                # separate problem and not this script's to decide about.
                print(f"  meme {meme.id}: file missing")
                missing += 1
                continue
            _, _, duration = media.probe(path)
            if not duration or duration <= 0:
                print(f"  meme {meme.id}: ffprobe found no duration")
                unreadable += 1
                continue
            meme.duration_s = int(round(duration))
            filled += 1

        await db.commit()

    print(f"filled {filled}, file missing {missing}, unreadable {unreadable}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
