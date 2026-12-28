"""What a language model is asked to do here, and what it deliberately is not.

**It is not asked for dates it can read off a path.** `2025/02. Февраль` is
parsed by `app/dating.py` - a regular expression that is exact, free, offline
and incapable of inventing a year. The model is asked about folder names the
parser could NOT read, which is a handful of questions per import rather than
one per file, and about what is IN a picture, which no parser can do.

Two jobs, two switches, because their costs differ by two orders of magnitude
and lumping them together hides that: reading a few odd folder names is five
calls, labelling an import is one per image.

**Every call goes through HMC's gateway** (`POST /_hmc/ai/run`, contract 2.20, the vendored
`app/hmai.py`). The app names a purpose (`text.label`, `vision.describe`), a job and an input; HMC
picks the model, holds the provider's key, climbs its ladder and meters the call. So this module
holds no provider URL, no request shape and no key: a model, local or cloud, is HMC's choice per
purpose, and whether a cloud model may see a picture (`vision.describe` is local-only in a
household that says so) is HMC's rule, enforced where the key is. `embed.image` and `ocr` are not
generative and stay in the app (app/recognition.py, app/ppocr.py).
"""
import asyncio
import hashlib
import json
from typing import Dict, List, Optional

from app import hmai
from app.logging import get_logger

log = get_logger("hmedia.aiassist")

# The env prefix the client reads: HMEDIA_HMC_URL and HMEDIA_HMC_APP_KEY, the two values the app
# already pulls its settings with (app/runtime.py), so a deployment gains no variable.
ENV_PREFIX = "HMEDIA"

_gateway: Optional[hmai.Gateway] = None


class AIUnavailable(Exception):
    """The model could not be reached or would not answer.

    Raised rather than returned, and caught by the IMPORT rather than by the
    caller of a single file: a model being down must not fail an import that
    was mostly about storing pictures. Labels are an enhancement; the memes
    are the job.
    """


class AIOff(AIUnavailable):
    """HMC says the purpose is `none`: the feature is off, not broken."""


def gateway() -> hmai.Gateway:
    """The one client, built on first use (the tests replace this function)."""
    global _gateway
    if _gateway is None:
        try:
            _gateway = hmai.from_env(ENV_PREFIX)
        except KeyError as e:
            raise AIUnavailable(f"HMC's gateway is not configured ({e.args[0]} is not set)") from None
    return _gateway


def job_id(kind: str, *parts) -> str:
    """A stable id of the work item, at most 128 characters: the same question asked again is
    the same job, which is how HMC counts it as one item on the meter."""
    h = hashlib.sha256()
    for p in parts:
        h.update(p if isinstance(p, bytes) else str(p).encode("utf-8"))
        h.update(b"\0")
    return f"{kind}:{h.hexdigest()[:32]}"


async def run(purpose: str, system: str, prompt: str, job: str, *,
              images: Optional[List[bytes]] = None, fmt: str = "text") -> Dict:
    """One call through the gateway: HMC's answer (`output`, `model`, ...).

    `AIOff` when the purpose is `none`; `AIUnavailable` for everything else that goes wrong (an
    answer HMC found unusable on every rung, no rung left, HMC or its provider unreachable, the
    call refused). The client blocks, so it runs on a thread.
    """
    inp: Dict = {"prompt": prompt, "format": fmt}
    if system:
        inp["system"] = system
    if images:
        inp["images"] = images
    gw = gateway()
    try:
        return await asyncio.to_thread(gw.run, purpose, inp, job)
    except hmai.NoModel as e:
        raise AIOff(str(e)) from e
    except hmai.Refused as e:
        log.warning("ai_gateway_refused", extra={"purpose": purpose, "error": str(e)[:200]})
        raise AIUnavailable(f"HMC refused the call: {e}") from e
    except hmai.Error as e:
        raise AIUnavailable(str(e)) from e


async def chat(system: str, user: str, job: str, fmt: str = "text") -> str:
    """One question about words, answered by whatever HMC runs for `text.label`."""
    got = await run("text.label", system, user, job, fmt=fmt)
    return got.get("output") or ""


def _json_object(text: str) -> dict:
    """The JSON object out of an answer. HMC already hands `format: json` as one object with any
    Markdown fence removed; this is the check that it is one."""
    try:
        answer = json.loads((text or "").strip())
    except json.JSONDecodeError as e:
        raise AIUnavailable(f"unreadable answer: {e}") from e
    if not isinstance(answer, dict):
        raise AIUnavailable("the model did not answer with an object")
    return answer


async def read_folder_dates(names: List[str]) -> Dict[str, Optional[str]]:
    """"Does this folder name say when its contents are from?"

    Asked ONCE for the whole list, not once per folder: an import has a handful
    of distinct folder paths and a hundred separate calls to answer the same
    kind of question is the difference between a cheap feature and one nobody
    turns on.

    The answer is validated back through `app/dating.py`'s own rules - a model
    that replies "spring 2025" or "2025-13" gets its answer dropped rather than
    stored. What comes back is trusted only to be a HINT; the parser is the
    thing that decides what a date is.
    """
    if not names:
        return {}
    # WORKED EXAMPLES, not a format string. The first version of this prompt
    # described the answer as `"YYYY"`, `"YYYY-MM"` or null - and qwen2.5
    # answered `{"2025": "YYYY"}`, echoing the placeholder rather than filling
    # it in. Measured against the live hmai, and caught by the config test only
    # because that test checks the ANSWER rather than whether one arrived.
    system = (
        "You read folder names from a photo archive and say what date, if any, "
        "each one refers to. Answer ONLY with a JSON object mapping every input "
        "string to a date string or to null. Use null whenever the name does "
        "not clearly state a date. Do not guess and do not explain.\n"
        "Examples:\n"
        'input: ["2019", "03. March", "2021-07-04", "holidays", "разное"]\n'
        'output: {"2019": "2019", "03. March": null, "2021-07-04": "2021-07-04",'
        ' "holidays": null, "разное": null}'
    )
    prompt = json.dumps(names, ensure_ascii=False)
    raw = await chat(system, prompt, job_id("folders", prompt), fmt="json")
    answer = _json_object(raw)
    out: Dict[str, Optional[str]] = {}
    for name in names:
        value = answer.get(name)
        out[name] = value if isinstance(value, str) else None
    return out


async def describe_image(system: str, prompt: str, image: bytes, job: str) -> Dict:
    """One question about one picture, answered by whatever HMC runs for `vision.describe`.

    The picture goes as bytes and the gateway sends it as base64; the request shape of a provider
    is HMC's problem. Returns `{"text", "model"}`: the answer's own `model` is what the page
    shows, because HMC picks it per call and a rung above `basic` may have answered.
    """
    got = await run("vision.describe", system, prompt, job, images=[image])
    return {"text": (got.get("output") or "").strip(), "model": got.get("model")}
