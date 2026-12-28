"""Embed the memes that were stored before the models arrived.

Run inside the running pod, where the models are already mounted:

    podman cp tools/backfill_embeddings.py hmeme-backend-pod-backend:/tmp/
    podman exec hmeme-backend-pod-backend python3 /tmp/backfill_embeddings.py

`tools/` is not in the image, so it is copied in for the run; this used to name
`/app/../tools/`, which does not exist inside the container.

A NULL embedding is a normal state, not an error - it means the picture was
uploaded before this feature existed, or its embedding failed. This picks them
up. It is resumable and idempotent: it only ever looks at rows that are still
NULL, so it can be interrupted and re-run.
"""
import asyncio
import os
import sys
import time

sys.path.insert(0, "/app")

from sqlalchemy import select

from app import recognition, similarity, storage
from app.config import settings
from app.database import async_session_factory
from app.models import Meme


async def main() -> int:
    if not recognition.available():
        print("recognition unavailable:", recognition.status()["reason"])
        return 1

    async with async_session_factory() as db:
        rows = (await db.execute(
            select(Meme.id, Meme.filename, Meme.content_hash)
            .where(Meme.embedding.is_(None))
        )).all()
        print(f"{len(rows)} memes without an embedding")
        done = failed = 0
        t0 = time.time()
        for i, (mid, filename, content_hash) in enumerate(rows, 1):
            # The hash comes back with the row because the store is sharded on
            # it (app/storage.py); a filename alone no longer says where a file is.
            path = storage.resolve(settings.UPLOAD_DIR, filename, content_hash)
            if not os.path.isfile(path):
                # Reported, never deleted: a row whose file is missing is a
                # separate problem and not this tool's to decide.
                print(f"  ! {filename} has no file on disk")
                failed += 1
                continue
            got = recognition.embed(path)
            if got is None:
                failed += 1
                continue
            meme = await db.get(Meme, mid)
            # The model id travels with the vector (contract 1.6).
            meme.embedding, meme.embedding_model = got
            done += 1
            # Committed in batches: one commit per row is 400 fsyncs, and one
            # commit at the end means an interruption loses everything.
            if i % 50 == 0:
                await db.commit()
                print(f"  {i}/{len(rows)}  {(time.time() - t0) / i * 1000:.0f} ms each")
        await db.commit()

    similarity.invalidate()
    print(f"\nembedded {done}, failed {failed}, in {time.time() - t0:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
