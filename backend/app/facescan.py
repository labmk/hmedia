"""Find faces, group them into people, and keep `meme_person` in step.

docs/architecture.md. One loop, woken three ways: at startup, after an upload
(so a photo is recognised at import, a moment after it is stored, without
making the upload wait for it), and at night, which is also when weights that
could not be fetched before are tried again.

A pass does three things, each safe to stop half way:

1. SCAN every picture whose `faces_model` is not the active model and store its faces.
2. REVIEW who the faces are (`review`): after an upload the ones that wait, at night
   and at startup every one. Nothing the machine decided earlier is evidence by itself:
   a face that got in by mistake is let go again, instead of pulling in the next one
   that resembles it. Faces that resemble nobody start new, unnamed people, once
   `MIN_CLUSTER` photos of them agree.
3. SYNC `meme_person`: a machine row for every person a face was put next to,
   none for a person no face supports any longer. A row a PERSON wrote
   (`source='human'`) is never touched, here or anywhere.

A person's decision outranks every pass: a face a person moved (`source =
'human'`) is never moved again, and a face a person said is NOT somebody
(`rejected_person_id`) is never put back next to them. Said twice of one face, it is
left alone (`NOBODY`).
"""
import asyncio
import datetime as dt
import json
import os
from typing import Optional

import numpy as np
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import delete, func, insert, or_, select, update

from app import allocator, faces, profiles, storage
from app.config import settings
from app.logging import get_logger
from app.models import Face, Meme, Person, meme_person

log = get_logger("hmedia.facescan")

# THE NUMBERS are measured on the live library with `faces.MODEL_ID`; a new embedder needs
# new ones. Two checks need no labelling: two faces in one photo are two people, and
# nobody is in a photo older than they are.
#
# A person is their LOOKS: the means of groups of readable faces that agree above LOOK.
# One mean cannot hold a child at one and at six, or with and without glasses.
LOOK = 0.5
MIN_LOOK = 3
# A look belongs to the person when a chain of looks this similar ties it to their
# main one. Strangers' looks measure under 0.4 to each other; one person's, over 0.6.
KIN = 0.5
# A face is somebody's when it is this close to one of their looks, and closer by MARGIN
# than to anybody else's: between two sisters, it waits instead of guessing.
ASSIGN = 0.47
MARGIN = 0.05
# Where a face already is counts this much, or borderline ones change hands every night.
STAY = 0.03
# Below this quality a face (a blur, a profile, a cup) may join a person and never
# shapes one.
FIT = 0.57
# An unnamed person whose main look is this close to somebody's is that somebody.
SAME = 0.7
MIN_CLUSTER = 3
ROUNDS = 4
# In `rejected_person_id`: rejected more than once, so the machine stops guessing.
NOBODY = -1
# The models leave memory after this long without a new picture.
IDLE_SECONDS = 600
NIGHT_HOUR = 3

_wake: Optional[asyncio.Event] = None
_task: Optional[asyncio.Task] = None
_stopping = False
status = {"running": False, "done": 0, "total": 0, "faces": 0, "people": 0, "moved": 0,
          "model": None, "available": False, "last": None}


def enabled() -> bool:
    return profiles.has_module("faces", settings.PROFILE)


def wake() -> None:
    if _wake is not None:
        _wake.set()


def _source_path(mime: str, filename: str, content_hash: str) -> Optional[str]:
    if mime and mime.startswith("video/"):
        return storage.stored_path(settings.THUMBNAIL_DIR, filename, content_hash)
    return storage.resolve(settings.UPLOAD_DIR, filename, content_hash)


def _unit(m: np.ndarray) -> np.ndarray:
    return m / np.maximum(np.linalg.norm(m, axis=-1, keepdims=True), 1e-9)


def _group(vecs: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(group of each vector or -1, group means) for unit vectors, best faces first.

    Leader clustering, then the means are settled by a few rounds of reassignment, so
    the result does not hang on which face came first.
    """
    sums, unit, n = np.zeros_like(vecs), np.zeros_like(vecs), 0
    for v in vecs:
        if n:
            sims = unit[:n] @ v
            g = int(sims.argmax())
            if sims[g] > LOOK:
                sums[g] += v
                unit[g] = sums[g] / np.linalg.norm(sums[g])
                continue
        sums[n] = unit[n] = v
        n += 1
    means = unit[:n]
    for last in (False, False, False, True):
        sims = vecs @ means.T
        of = np.where(sims.max(1) > LOOK, sims.argmax(1), -1)
        if last:
            return of, means
        means = _unit(np.stack([vecs[of == g].sum(0) for g in np.unique(of[of >= 0])]))


def _kin(means: np.ndarray, start: int, above: float = KIN) -> list:
    """Indices of the means tied to `start` by a chain of similarities over `above`."""
    seen, todo = {start}, [start]
    while todo:
        for h in np.nonzero(means @ means[todo.pop()] > above)[0]:
            if int(h) not in seen:
                seen.add(int(h))
                todo.append(int(h))
    return sorted(seen)


def looks(vecs: np.ndarray, quality: np.ndarray, fixed: np.ndarray) -> Optional[np.ndarray]:
    """One person's looks, the main one first, from the faces now next to them.

    The largest group of faces is who the person is, unless somebody said so by hand:
    then every group with such a face is. Groups not tied to them are other people who
    got in, and are left out, which is what lets them go.
    """
    use = quality >= FIT
    if not use.any():
        use = fixed if fixed.any() else np.ones(len(vecs), bool)
    order = np.nonzero(use)[0]
    order = order[np.argsort(-quality[order], kind="stable")]
    of, means = _group(vecs[order])
    size = np.array([(of == g).sum() for g in range(len(means))])
    hand = np.array([fixed[order][of == g].sum() for g in range(len(means))])
    keep = np.nonzero((size >= min(MIN_LOOK, size.max())) | (hand > 0))[0]
    keep = sorted(keep, key=lambda g: (-hand[g], -size[g], g))
    means, hand = means[keep], hand[keep]
    mine = set()
    for g in np.nonzero(hand)[0].tolist() or [0]:
        mine.update(_kin(means, g))
    return means[sorted(mine)]


async def pin(db, person_id: int) -> None:
    """A person said who this is (a merge): the most typical face of each of their
    looks counts as said by hand, or the next review would undo a merge of two looks
    the machine cannot tie together."""
    rows = (await db.execute(select(Face.id, Face.quality, Face.source, Face.embedding).where(
        Face.person_id == person_id, Face.model == faces.MODEL_ID).order_by(Face.id))).all()
    if not rows:
        return

    def work():
        vecs = np.stack([faces.from_blob(r[3]) for r in rows])
        means = looks(vecs, np.array([r[1] for r in rows]),
                      np.array([r[2] == "human" for r in rows]))
        return {rows[k][0] for k in (vecs @ means.T).argmax(0)}

    typical = await run_in_threadpool(work)
    await db.execute(update(Face).where(Face.id.in_(typical))
                     .values(source="human", rejected_person_id=None))


def _judge(vecs, photo, held, who, rejected, people: dict) -> tuple:
    """(person of each face or 0, best similarity of each face) against `people`'s looks.

    The faces in `held` stay where they are.
    """
    now = np.where(held, who, 0)
    if not people:
        return now, np.zeros(len(vecs))
    pids = np.array(list(people))
    sims = np.stack([(vecs @ people[p].T).max(1) for p in pids.tolist()], axis=1)
    sims[who[:, None] == pids[None]] += STAY
    sims[rejected[:, None] == pids[None]] = -1
    rows = np.arange(len(vecs))
    first = sims.argmax(1)
    best = sims[rows, first]
    sims[rows, first] = -1
    clear = (best > ASSIGN) & (best - sims.max(1) > MARGIN) & (rejected != NOBODY) & ~held
    # Nobody is in one photo twice: the closest face is theirs, the others wait.
    taken = {(m, p) for m, p in zip(photo[held].tolist(), who[held].tolist())}
    for k in np.argsort(-best, kind="stable"):
        if clear[k] and (int(photo[k]), int(pids[first[k]])) not in taken:
            now[k] = pids[first[k]]
            taken.add((int(photo[k]), int(now[k])))
    return now, best


_looks_of = {}      # person id -> (the faces it was made of, their looks)


def review(vecs, photo, quality, who, fixed, rejected, named: set, full: bool = True) -> np.ndarray:
    """Who every face is: a person id, 0 for a face that waits, or a negative number
    shared by the faces of one new person. Not `full`: only the faces that wait are asked.

    Pure numpy over the whole library, so it runs in a worker thread: on the event loop
    a pass of this size stalled hmfoto past HMC's health probe on every upload.
    """
    who = who.copy()
    held = fixed if full else who != 0

    def all_looks():
        out = {}
        for pid in np.unique(who[who != 0]).tolist():
            k = np.nonzero(who == pid)[0]
            # Unnamed and unreadable is nobody; a name is kept on whatever there is.
            if pid in named or fixed[k].any() or (quality[k] >= FIT).any():
                made_of = hash((vecs[k].tobytes(), fixed[k].tobytes()))
                if _looks_of.get(pid, (None,))[0] != made_of:
                    _looks_of[pid] = (made_of, looks(vecs[k], quality[k], fixed[k]))
                out[pid] = _looks_of[pid][1]
        return out

    people = all_looks()
    # The same person found twice, small into large and never two that have names.
    size = {p: int((who == p).sum()) for p in people}
    for pid in sorted((p for p in people if full and p not in named), key=lambda p: size[p]):
        others = [(float((people[o] @ people[pid][0]).max()), o) for o in people if o != pid]
        near = max(others, default=(0, None))
        if near[0] > SAME:
            who[(who == pid) & ~fixed] = near[1]
            if (who == pid).any():
                continue
            del people[pid]

    for _ in range(ROUNDS):
        now, best = _judge(vecs, photo, held, who, rejected, all_looks())
        moved = int((now != who).sum())
        who = now
        if moved <= len(who) // 200:
            break

    # Readable faces that resemble nobody (not the ones torn between two people).
    left = np.nonzero((who == 0) & (quality >= FIT) & (best <= ASSIGN) & (rejected != NOBODY))[0]
    if len(left):
        left = left[np.argsort(-quality[left], kind="stable")]
        of, means = _group(vecs[left])
        made, done = 0, set()
        for g in range(len(means)):
            if g in done:
                continue
            tied = _kin(means, g, SAME)
            done.update(tied)
            k = left[np.isin(of, tied)]
            if len(np.unique(photo[k])) >= MIN_CLUSTER:
                made += 1
                who[k] = -made
        if made:
            held = fixed if full else who > 0
            who, _ = _judge(vecs, photo, held, who, rejected, all_looks())
            for g in range(1, made + 1):
                if len(np.unique(photo[who == -g])) < MIN_CLUSTER:
                    who[who == -g] = 0
    return who


async def scan_one(db, meme_id: int, path: str, was: Optional[str] = None) -> int:
    """Faces of one picture, stored; returns how many there are, -1 with faces off.

    A picture an earlier embedder with the same detector has been through keeps its
    faces and who they are, and gets new vectors: the review needs yesterday's people
    to know whose name is whose.
    """
    old = (await db.execute(select(Face).where(Face.meme_id == meme_id))).scalars().all()
    if was and was.split("-")[0] == faces.MODEL_ID.split("-")[0]:
        got = await run_in_threadpool(
            faces.describe, path, [json.loads(f.landmarks) for f in old]) if old else []
        if got is None:
            return -1
        for f, g in zip(old, got):
            if g is None:
                await db.delete(f)
                continue
            f.embedding, f.quality, f.model = faces.to_blob(g[0]), g[1], faces.MODEL_ID
    else:
        got = await run_in_threadpool(faces.analyse, path)
        if got is None:
            return -1
        await db.execute(delete(Face).where(Face.meme_id == meme_id))
        for f in got:
            db.add(Face(meme_id=meme_id, source="machine",
                        x=f.box[0], y=f.box[1], w=f.box[2], h=f.box[3],
                        landmarks=json.dumps(f.landmarks), score=f.score, quality=f.quality,
                        embedding=faces.to_blob(f.embedding), model=faces.MODEL_ID))
    await db.execute(update(Meme).where(Meme.id == meme_id).values(faces_model=faces.MODEL_ID))
    return len(got)


async def review_all(db, full: bool = True) -> int:
    """Run `review` over the library and write what changed; returns how many people were made."""
    rows = (await db.execute(
        select(Face.id, Face.meme_id, Face.person_id, Face.source, Face.rejected_person_id,
               Face.quality, Face.embedding)
        .where(Face.model == faces.MODEL_ID).order_by(Face.id))).all()
    if not rows:
        return 0
    named = set((await db.execute(select(Person.id).where(
        or_(Person.name != "", Person.federated_uri.is_not(None))))).scalars())

    def work():
        who = np.array([r[2] or 0 for r in rows])
        rejected = np.array([r[4] or 0 for r in rows])
        # `reject` is a person's word too, but about who it is NOT: only `assign` fixes a face.
        fixed = np.array([r[3] == "human" for r in rows]) & (who != 0) & (rejected == 0)
        return who, review(np.stack([faces.from_blob(r[6]) for r in rows]),
                           np.array([r[1] for r in rows]), np.array([r[5] for r in rows]),
                           who, fixed, rejected, named, full)

    was, now = await run_in_threadpool(work)
    ids = np.array([r[0] for r in rows])
    moved = was != now
    made = 0
    for pid in np.unique(now[moved]).tolist():
        if pid < 0:
            person = Person(name="")
            db.add(person)
            await db.flush()
            made += 1
        to = person.id if pid < 0 else pid or None
        fids = ids[moved & (now == pid)].tolist()
        for i in range(0, len(fids), 500):
            # A correction made while the review was thinking wins over it.
            await db.execute(update(Face).where(
                Face.id.in_(fids[i:i + 500]),
                or_(Face.source != "human", Face.rejected_person_id.is_not(None)),
                or_(Face.rejected_person_id.is_(None), Face.rejected_person_id != (to or 0)))
                .values(person_id=to))
    status["moved"] = int(moved.sum())
    return made


async def sync_appearances(db) -> None:
    """`meme_person` machine rows = the people faces were placed next to.

    Hidden people are left out: they were hidden so they stop appearing.
    """
    want = {(m, p): (x, y, w, h) for m, p, x, y, w, h in (await db.execute(
        select(Face.meme_id, Face.person_id, Face.x, Face.y, Face.w, Face.h)
        .join(Person, Person.id == Face.person_id)
        .where(Person.is_hidden.is_(False))
        .order_by(Face.score))).all()}
    have = {(m, p): src for m, p, src in (await db.execute(
        select(meme_person.c.meme_id, meme_person.c.person_id, meme_person.c.source))).all()}
    for (m, p), src in have.items():
        if src == "machine" and (m, p) not in want:
            await db.execute(delete(meme_person).where(
                meme_person.c.meme_id == m, meme_person.c.person_id == p))
    for (m, p), (x, y, w, h) in want.items():
        if (m, p) not in have:
            await db.execute(insert(meme_person).values(
                meme_id=m, person_id=p, x=x, y=y, w=w, h=h, source="machine"))
    # People the machine made who have lost every face (all moved elsewhere
    # by a person) and were never named are nobody; they go.
    await db.execute(delete(Person).where(
        Person.name == "", Person.federated_uri.is_(None),
        ~Person.id.in_(select(Face.person_id).where(Face.person_id.is_not(None))),
        ~Person.id.in_(select(meme_person.c.person_id))))


async def drop_hidden_parts(db) -> None:
    """Forget the machine's faces on companions: the primary shows the same people.

    A photo is read on arrival and may be paired later (an edit's original, a Live
    Photo's clip). Its faces then counted twice for a person, and no pass read them
    again. The model mark goes too, so a part that is freed is read as new.
    """
    parts = select(Meme.id).where(Meme.companion_of.is_not(None))
    await db.execute(delete(Face).where(Face.source == "machine", Face.meme_id.in_(parts)))
    await db.execute(update(Meme).where(
        Meme.companion_of.is_not(None), Meme.faces_model.is_not(None),
        Meme.id.not_in(select(Face.meme_id))).values(faces_model=None))
    await db.commit()


async def run_once(session_factory=None, fetch: bool = True, full: bool = True) -> dict:
    if session_factory is None:
        from app.database import async_session_factory as session_factory
    if not enabled():
        return status
    if fetch and not faces.loaded():
        # Only while the models are not in memory. Every upload wakes a pass,
        # and this used to re-hash 38 MB of weights and rebuild both sessions
        # each time (2026-11-16, hmfoto OOM): weights that loaded once are
        # sha-checked already and stay loaded.
        await run_in_threadpool(faces.ensure_weights, True)
        faces.reset()
    status["available"] = faces.available()
    status["model"] = faces.MODEL_ID if status["available"] else None
    if not status["available"]:
        return status
    async with session_factory() as db:
        todo = (await db.execute(
            select(Meme.id, Meme.mime_type, Meme.filename, Meme.content_hash, Meme.faces_model)
            .where(Meme.companion_of.is_(None),
                   or_(Meme.faces_model.is_(None), Meme.faces_model != faces.MODEL_ID))
            .order_by(Meme.id.desc()))).all()
        status.update(running=True, done=0, total=len(todo))
        try:
            for mid, mime, fn, h, was in todo:
                if _stopping:
                    break
                path = _source_path(mime, fn, h)
                if path and os.path.isfile(path):
                    try:
                        await scan_one(db, mid, path, was)
                    except Exception as e:
                        log.warning("faces_scan_failed",
                                    extra={"meme_id": mid, "error": f"{type(e).__name__}: {e}"})
                        await db.execute(update(Meme).where(Meme.id == mid)
                                         .values(faces_model=faces.MODEL_ID))
                else:
                    await db.execute(update(Meme).where(Meme.id == mid)
                                     .values(faces_model=faces.MODEL_ID))
                # Per item: SQLite has one writer and an upload is waiting.
                await db.commit()
                status["done"] += 1
                await asyncio.sleep(0)
            if _stopping:
                await db.commit()
                return status
            await drop_hidden_parts(db)
            made = await review_all(db, full)
            await sync_appearances(db)
            await db.commit()
        finally:
            status["running"] = False
        status["faces"] = (await db.execute(select(func.count()).select_from(Face))).scalar_one()
        status["people"] = (await db.execute(
            select(func.count(func.distinct(Face.person_id))))).scalar_one()
        status["last"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        await run_in_threadpool(allocator.trim)
        log.info("faces_pass", extra={"scanned": status["done"], "new_people": made,
                                      "moved": status["moved"],
                                      "faces": status["faces"]})
    return status


def _until_night(now: dt.datetime) -> float:
    nxt = now.replace(hour=NIGHT_HOUR, minute=0, second=0, microsecond=0)
    if nxt <= now:
        nxt += dt.timedelta(days=1)
    return (nxt - now).total_seconds()


async def _loop() -> None:
    full = True     # the first pass after a start, then the one at night
    while not _stopping:
        wait = _until_night(dt.datetime.now())
        try:
            await asyncio.wait_for(_wake.wait(),
                                   timeout=min(wait, IDLE_SECONDS) if faces.loaded() else wait)
        except asyncio.TimeoutError:
            if faces.loaded() and wait > IDLE_SECONDS:
                faces.reset()
                await run_in_threadpool(allocator.trim)
                continue
            full = True
        _wake.clear()
        if _stopping:
            break
        try:
            await run_once(full=full)
            full = False
        except Exception as e:  # a failed pass must not kill the loop
            status["running"] = False
            log.warning("faces_pass_failed", extra={"error": f"{type(e).__name__}: {e}"})


async def start() -> None:
    global _wake, _task, _stopping
    if not enabled():
        return
    _stopping = False
    _wake = asyncio.Event()
    _task = asyncio.create_task(_loop())
    _wake.set()


async def stop() -> None:
    """As reembed.stop: let the current item finish, never cancel mid-query."""
    global _task, _wake, _stopping
    if _task is not None:
        _stopping = True
        wake()
        try:
            await asyncio.wait_for(_task, timeout=60)
        except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
            pass
    _task, _wake = None, None
