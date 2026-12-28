"""Fill in the place of photos stored before 4.6.0 (hmedia#80).

    podman cp tools/backfill_places.py hmfoto-backend-pod-backend:/tmp/
    podman exec hmfoto-backend-pod-backend python3 /tmp/backfill_places.py --dry-run
    podman exec hmfoto-backend-pod-backend python3 /tmp/backfill_places.py

4.6.0 reads a photo's own GPS at upload and resolves it to a bundled
place key. Everything already in an archive was stored before that, and the
report was about exactly those rows: 103 photos on the live deployment
and ZERO with a place of any kind. The coordinates are still in the stored
originals, so this is recoverable without asking anybody anything.

**IT ONLY EVER FILLS AN ABSENT VALUE.** A machine may write over a machine and
nothing writes over a person (2.4.0) - and here there is no way to tell the
two apart, because `attrs` records a value and not who put it there. So the
only safe rule is to skip any row that already has one, which also makes the
tool idempotent and resumable: an interrupted run is finished by running it
again.

**Nothing leaves the machine.** `places.sqlite` is in the image; there is no
geocoder on this path and never was (the address completion was deleted in
3.0.0 for that reason).

Reports rather than guesses, in three categories that mean different things:
a file that will not decode is a separate problem, a picture with no GPS is
the normal case for anything off Telegram or a screenshot, and a coordinate
with no city within `places.NEAREST_MAX_KM` is open country - where nothing is
the honest answer.
"""
import argparse
import asyncio
import json
import sys
import time

sys.path.insert(0, "/app")

from sqlalchemy import select

from app import places, profiles, storage
from app.config import settings
from app.database import async_session_factory
from app.models import Meme


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    # REPAIRING A MACHINE'S OWN EARLIER PASS, and nothing else.
    #
    # It exists because the first run of this tool resolved every photo
    # taken in Madrid to a BARRIO - "Retiro, Spain" - which the significance
    # rule in `places.nearest` then fixed, and skipping rows that already have
    # a value meant a second run could not repair its own mistake.
    #
    # It cannot tell a machine's value from a person's, because `attrs` records
    # a value and not who wrote it. So it must not be run after anybody has
    # corrected anything by hand: use it in the same sitting as the pass it is
    # repairing, or not at all.
    ap.add_argument("--overwrite", action="store_true",
                    help="replace an existing value (repairs an earlier run "
                         "of THIS tool; never after a person has edited)")
    args = ap.parse_args()

    from app.api.memes import get_exif_gps

    fields = [f for f in profiles.get(settings.PROFILE).fields
              if f.kind == "place"]
    if not fields:
        print(f"profile {settings.PROFILE!r} has no place field - nothing to do")
        return 0
    key = fields[0].key
    if not places.available():
        print("places.sqlite is not readable - nothing to do")
        return 1

    async with async_session_factory() as db:
        rows = (await db.execute(select(Meme).order_by(Meme.id))).scalars().all()
        print(f"{len(rows)} items, filling {key!r}"
              f"{' (dry run)' if args.dry_run else ''}")

        filled = had = no_gps = no_city = unreadable = 0
        t0 = time.time()
        for m in rows:
            try:
                current = json.loads(m.attrs) if m.attrs else {}
            except (TypeError, ValueError):
                current = {}
            if current.get(key) and not args.overwrite:
                had += 1
                continue
            path = storage.resolve(settings.UPLOAD_DIR, m.filename,
                                   m.content_hash)
            if not path:
                print(f"  ! {m.id} {m.filename}: no stored file")
                unreadable += 1
                continue
            got = get_exif_gps(path)
            if not got:
                no_gps += 1
                continue
            near = places.nearest(got[0], got[1])
            if not near:
                # Open country. Nothing rather than a wrong pin.
                no_city += 1
                continue
            filled += 1
            if not args.dry_run:
                current[key] = near["key"]
                m.attrs = json.dumps(current, ensure_ascii=False)
        if not args.dry_run:
            await db.commit()

    print(f"filled {filled}, already had one {had}, no GPS {no_gps}, "
          f"no city within {places.NEAREST_MAX_KM:.0f}km {no_city}, "
          f"unreadable {unreadable}, in {time.time() - t0:.1f}s")
    # The FTS index stores attrs values, and the triggers watch `memes` - an
    # UPDATE through the ORM fires them, so there is nothing to reindex here.
    # Said out loud because the tag rename in 2.4.0 needed exactly that and
    # the difference is where the write happens: raw SQL bypasses the triggers.
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
