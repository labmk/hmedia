"""Finding a picture by what is in it.

Brute force, and that is a measured choice rather than a shortcut. Every vector
is unit length (`recognition._normalise`), so cosine similarity is a plain dot
product and the whole library is ONE matrix multiply:

    402 memes   512 floats   0.8 MB     ~0.2 ms
    50,000                    98 MB     ~15 ms
    500,000                  980 MB     too much RAM, and the wrong shape

An approximate index (hnswlib, sqlite-vec, pgvector) buys nothing until the
matrix stops fitting comfortably in the container - and costs an index to
build, keep in step and back up. The crossover is written down in
`docs/architecture.md` so the next person does not have to re-derive it.

The matrix is cached in memory and rebuilt when the library changes. It is
rebuilt WHOLE rather than patched: a stale row in a search index is a wrong
answer that nothing reports, and rebuilding 50k rows costs about 40 ms.
"""
import threading
from typing import List, Optional, Tuple

import numpy as np
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import recognition
from app.logging import get_logger
from app.models import Meme

log = get_logger("hmedia.similarity")

_lock = threading.Lock()
_matrix = None      # (n, dim) float32, unit rows
_ids: List[int] = []
_stamp = None       # what the cache was built from
_built_for = None   # the model id the matrix holds - never mixed, see _ensure


def invalidate() -> None:
    """Called whenever a meme is added or removed. Cheap: the next search
    rebuilds, and searches are far rarer than uploads during an import."""
    global _matrix, _ids, _stamp, _built_for
    with _lock:
        _matrix, _ids, _stamp, _built_for = None, [], None, None


async def _ensure(db: AsyncSession) -> None:
    global _matrix, _ids, _stamp, _built_for
    model = recognition.active_model()
    if _matrix is not None and _built_for == model:
        return
    dim = recognition.dim()
    # ONLY ROWS OF THE ACTIVE MODEL (contract 1.6). A row of another model has
    # a different width, or the same width in a different space; either way a
    # dot product with the query is a number about nothing. Rows the re-embed
    # has not reached are simply not in the index yet.
    rows = (await db.execute(
        select(Meme.id, Meme.embedding)
        .where(Meme.embedding.is_not(None), Meme.embedding_model == model)
        .order_by(Meme.id)
    )).all() if model else []
    with _lock:
        _ids = [r[0] for r in rows]
        if rows:
            _matrix = np.frombuffer(b"".join(r[1] for r in rows), dtype=np.float32) \
                .reshape(len(rows), dim)
        else:
            _matrix = np.zeros((0, dim), dtype=np.float32)
        _stamp = len(rows)
        _built_for = model
    log.info("similarity_index_built", extra={"vectors": len(rows), "model": model})


# How many picture guesses to offer. NOT a threshold - see `search` below.
MAX_PICTURE_HITS = 6


async def search(db: AsyncSession, query: str, limit: int = MAX_PICTURE_HITS
                 ) -> List[Tuple[int, float]]:
    """Meme ids most like `query`, best first.

    THERE IS DELIBERATELY NO SIMILARITY THRESHOLD, and that is a measurement,
    not laziness. CLIP always produces a direction in its space, so some image
    is always the most aligned with it - and the score does not say whether the
    query meant anything. Measured on this corpus (90 memes):

        query            max    mean     std   (max-mean)/std
        cat            0.293   0.225   0.024        2.79
        money          0.247   0.226   0.013        1.54
        qwertyuiop     0.290   0.250   0.014        2.89
        флвыаопр       0.305   0.279   0.021        1.24

    Gibberish outscores "cat" on both the absolute maximum and the z-score. An
    absolute floor of 0.25 would drop `money` - a real query - and keep
    `флвыаопр`. A z-score floor ranks `qwertyuiop` above `cat`. Neither
    separates them, because the model has no notion of a meaningless query.

    RE-MEASURED 2026-09-01 on the live archive (168 vectors), because the
    operator reported that `Абырвалгомппррььтии` returns four memes. It does,
    and the numbers say why:

        query                  max    mean     std       z
        cat                  0.293   0.223   0.020    3.46
        money                0.258   0.230   0.012    2.32
        Абырвалг             0.310   0.274   0.024    1.49
        Абырвалгомппррььтии  0.304   0.272   0.026    1.24
        qwertyuiop           0.290   0.250   0.014    2.81

    The nonsense string still outscores `cat` and `money` on the absolute
    maximum, and `qwertyuiop` still beats both real Russian queries on z. Two
    corpora, two years apart in size, same conclusion: **the score does not
    know whether the query meant anything.**

    So the answer is not a cleverer number and it is not "return few" either -
    four labelled guesses for a typo is still four wrong answers. Since 2.8.0
    picture search is **opt-in**: the search box answers the words, and if the
    words match nothing it says so and offers this as a button. A reader who
    asks for it gets guesses and knows they are guesses; a reader who typed a
    typo gets nothing, which is the right answer.

    Do not add a threshold here. It has been tried twice, with measurements
    both times.
    """
    qv = recognition.embed_text(query)
    if qv is None:
        return []
    model = recognition.active_model()
    await _ensure(db)
    if _built_for != model:      # the model changed between the two lines above
        return []
    if _matrix is None or not len(_ids):
        return []

    sims = _matrix @ qv
    # argpartition, not a full sort: at 50k a sort is 5 ms of the 15 and buys
    # nothing, since only `limit` of them are ever looked at.
    k = min(limit, len(sims))
    top = np.argpartition(-sims, k - 1)[:k] if k < len(sims) else np.arange(len(sims))
    top = top[np.argsort(-sims[top])]
    return [(_ids[i], float(sims[i])) for i in top]


async def vectors(db: AsyncSession) -> Tuple[Optional[str], np.ndarray, List[int]]:
    """(model, matrix, ids): every stored vector of the active model, the
    index search uses. For `classify` (app/classify.py), which reads it and
    never changes it."""
    model = recognition.active_model()
    await _ensure(db)
    with _lock:
        if _built_for != model or _matrix is None:
            return model, np.zeros((0, recognition.dim()), dtype=np.float32), []
        return model, _matrix, list(_ids)
