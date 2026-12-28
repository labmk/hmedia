"""Fill in `pixel_hash`, and re-read the OCR, for memes stored before 1.5.0.

    podman cp tools/backfill_pixels.py hmeme-backend-pod-backend:/tmp/
    podman exec hmeme-backend-pod-backend python3 /tmp/backfill_pixels.py --dry-run
    podman exec hmeme-backend-pod-backend python3 /tmp/backfill_pixels.py
    podman exec hmeme-backend-pod-backend python3 /tmp/backfill_pixels.py --ocr

Two separate jobs behind one tool, because they read the same files and
decoding 700 JPEGs twice for two one-line updates is the kind of thing nobody
runs twice:

  **pixel_hash** (default) is cheap and is what makes the dedupe pass possible
  at all - a row without it is invisible to dedupe, and the route says how many
  such rows there are rather than pretending they were considered.

  **--ocr** re-reads the text with the sparse-text pass added in 1.5.0. It is
  slow (~1.2s an image, two tesseract runs), so it is opt-in.

  It **UNIONS** rather than replaces, and that is deliberate. The new read is
  better founded - two passes, filtered by tesseract's own confidence - but it
  is often SHORTER than the old one, because the old one kept whatever the
  single default pass produced including its noise. A "replace if longer" rule
  would therefore have kept the noisy text and thrown away the better read, and
  a "replace always" rule would drop any real line the confidence floor cut.
  Adding lines can only make the index find more; it cannot make it find less.

Idempotent and resumable: without `--ocr` it looks only at rows whose
`pixel_hash` is NULL, so an interrupted run is finished by running it again.
"""
import argparse
import asyncio
import sys
import time

sys.path.insert(0, "/app")

from sqlalchemy import select

from app.config import settings
from app.database import async_session_factory
from app.models import Meme
from app import storage


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--ocr", action="store_true",
                    help="also re-read the text (slow, overwrites, superset only)")
    args = ap.parse_args()

    from app.api.memes import compute_pixel_hash, extract_text_from_image

    async with async_session_factory() as db:
        q = select(Meme).order_by(Meme.id)
        if not args.ocr:
            q = q.where(Meme.pixel_hash.is_(None))
        rows = (await db.execute(q)).scalars().all()
        print(f"{len(rows)} memes to look at{' (dry run)' if args.dry_run else ''}")

        hashed = missing = ocr_better = ocr_same = 0
        t0 = time.time()
        for i, m in enumerate(rows, 1):
            path = storage.resolve(settings.UPLOAD_DIR, m.filename, m.content_hash)
            ph = compute_pixel_hash(path)
            if ph is None:
                # Reported, never deleted: a row whose file will not decode is
                # a separate problem and not this tool's to decide.
                print(f"  ! {m.id} {m.filename}: cannot decode")
                missing += 1
                continue
            if m.pixel_hash != ph:
                hashed += 1
                if not args.dry_run:
                    m.pixel_hash = ph
            if args.ocr:
                fresh = extract_text_from_image(path)
                had = [l for l in (m.ocr_text or "").splitlines() if l.strip()]
                seen = {l.casefold().strip() for l in had}
                added = [l for l in fresh.splitlines()
                         if l.strip() and l.casefold().strip() not in seen]
                if added:
                    ocr_better += 1
                    if not args.dry_run:
                        m.ocr_text = "\n".join(had + added)
                else:
                    ocr_same += 1
            if not args.dry_run and i % 50 == 0:
                await db.commit()
                print(f"  {i}/{len(rows)} ({time.time() - t0:.0f}s)")
        if not args.dry_run:
            await db.commit()

    print(f"pixel_hash set: {hashed}, undecodable: {missing}")
    if args.ocr:
        print(f"ocr gained lines: {ocr_better}, nothing new: {ocr_same}")
    print(f"{time.time() - t0:.0f}s")
    return 1 if missing else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
