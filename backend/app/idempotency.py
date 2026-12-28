"""`Idempotency-Key` on every §13 action of a deployment that declares `sync`
(hmkit contract/spec.md §16 Writes, docs/architecture.md).

A phone's outbox sends each operation with a client UUID. The answer is kept
under `(person, key)` for 30 days, and a repeat gets it back without the action
running again: a retried album create makes one album. The same key with
another method, path or body is 409 and runs nothing; a 5xx is not kept, so
the retry runs. Without the header nothing changes, as the web sends none.

A middleware rather than a wrapper per route: the actions live in two routers
(views, collections) and are named by method and path in the views document,
which is exactly what this matches on. The person is resolved as `_person`
does; a request it refuses goes on to the route, which answers 401 or 403.
"""
from __future__ import annotations

import hashlib
import json
import re

from fastapi import HTTPException
from sqlalchemy import delete, func
from sqlalchemy.exc import IntegrityError
from starlette.requests import Request

from app.database import async_session_factory
from app.models import IdempotentOp

# The views document's action paths (app/api/views.py, app/api/collections.py), and the bin's
# the albums' and the corrections' decisions (contract 1.66, 1.67 and 1.70 §17, app/api/photo_sync.py,
# app/api/photo_corrections.py).
ACTIONS = re.compile(r"^/api/hm/((items|collections)(/[^/]+(/report)?)?|photo-sync/(bin(/restore)?|albums|corrections/(decide|accept-above)))/?$")
BIN = "/api/hm/photo-sync/"
WRITES = {"POST", "PUT", "PATCH", "DELETE"}
KEEP_DAYS = 30
KEPT = ("content-type", "etag", "location")


def _enabled(path: str) -> bool:
    # Every deployment declares `sync` with its photos (app/api/carried.py); `photo_sync` with its bin.
    from app.api import photo_sync
    return photo_sync.enabled() if path.startswith(BIN) else True


async def _person_id(scope, db) -> int | None:
    from app.api.routing import _person
    try:
        return (await _person(Request(scope), db)).id
    except HTTPException:
        return None


def _json(status: int, error: str) -> tuple[int, list, bytes]:
    return status, [(b"content-type", b"application/json")], json.dumps({"error": error}).encode()


class IdempotencyMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in WRITES:
            return await self.app(scope, receive, send)
        op = next((v.decode("latin-1") for k, v in scope["headers"] if k == b"idempotency-key"), None)
        if op is None or not ACTIONS.match(scope["path"]) or not _enabled(scope["path"]):
            return await self.app(scope, receive, send)
        if not (0 < len(op) <= 200 and op.isprintable()):
            return await self._send(send, *_json(400, "malformed Idempotency-Key"))

        raw = b""
        while True:
            msg = await receive()
            raw += msg.get("body", b"")
            if not msg.get("more_body"):
                break
        asked = hashlib.sha256(b"\n".join((scope["method"].encode(), scope["path"].encode(),
                                           scope.get("query_string", b""), raw))).hexdigest()

        async with async_session_factory() as db:
            person = await _person_id(scope, db)
            done = await db.get(IdempotentOp, (person, op)) if person is not None else None
        if done is not None:
            if done.request_sha != asked:
                return await self._send(send, *_json(409, "this Idempotency-Key was used for another request"))
            headers = [(k.encode(), v.encode()) for k, v in json.loads(done.headers).items()]
            return await self._send(send, done.status, headers, done.body)

        sent = False

        async def replay():
            nonlocal sent
            if sent:
                return {"type": "http.disconnect"}
            sent = True
            return {"type": "http.request", "body": raw, "more_body": False}

        status, headers, body = 500, [], b""

        async def capture(msg):
            nonlocal status, headers, body
            if msg["type"] == "http.response.start":
                status, headers = msg["status"], list(msg.get("headers", []))
            elif msg["type"] == "http.response.body":
                body += msg.get("body", b"")

        await self.app(scope, replay, capture)
        # A bin's 409 binned nothing and is answered from a board the device re-reads, so its
        # retry under the same key must run again, not get the stale refusal back.
        if person is not None and status < 500 and not (status == 409 and scope["path"].startswith(BIN)):
            keep = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in headers
                    if k.decode("latin-1").lower() in KEPT}
            async with async_session_factory() as db:
                await db.execute(delete(IdempotentOp).where(
                    IdempotentOp.at < func.datetime("now", f"-{KEEP_DAYS} days")))
                db.add(IdempotentOp(person_id=person, op_id=op, request_sha=asked,
                                    status=status, headers=json.dumps(keep), body=body))
                try:
                    await db.commit()
                except IntegrityError:
                    # The same key raced in twice; the first answer stands.
                    await db.rollback()
        await self._send(send, status, headers, body)

    @staticmethod
    async def _send(send, status: int, headers: list, body: bytes) -> None:
        if not any(k.lower() == b"content-length" for k, _ in headers):
            headers = headers + [(b"content-length", str(len(body)).encode())]
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})
