"""A filter the API accepts and no control can send is dead code.

`/api/search` took `category_id` and `tag` from the beginning; the timeline
never sent either, and with an empty query the timeline does not go through
search at all - so filtering by tag was unreachable from the app whatever the
API said. (It was also silently IGNORED on the FTS path until 1.2.0, which is
the same failure one level down: nothing exercised it.)

Both filters went in 5.3.0 with the tags and categories behind them. **The
rule did not**, and this file is what keeps it: every filter here has a control
in the app, and the two routes the timeline uses - `/api/memes/` with no query
and `/api/search/` with one - must answer the same question. A filter that
drops when you start typing is worse than one that is not offered.
"""
import io

from httpx import AsyncClient
from PIL import Image


def an_image(colour):
    buf = io.BytesIO()
    Image.new("RGB", (24, 24), color=colour).save(buf, format="JPEG")
    return buf.getvalue()


def auth(token):
    return {"Authorization": f"Bearer {token}"}


async def upload(client, token, name, colour, year=None):
    resp = await client.post(
        "/api/memes/", headers=auth(token),
        files={"file": (name, an_image(colour), "image/jpeg")},
        data={"year": str(year)} if year else None,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["id"]


async def test_the_timeline_can_be_filtered_by_the_heart(
    client: AsyncClient, auth_token: str
):
    """The control is the heart in the timeline bar."""
    liked = await upload(client, auth_token, "a.jpg", (200, 0, 0))
    await upload(client, auth_token, "b.jpg", (0, 200, 0))
    await client.patch(f"/api/memes/{liked}", headers=auth(auth_token),
                       json={"is_favorite": True})

    resp = await client.get("/api/memes/?favorite=true", headers=auth(auth_token))
    assert [m["id"] for m in resp.json()["memes"]] == [liked]

    # TRI-STATE, deliberately: absent is "everything", which is not the same
    # question as "the ones nobody liked".
    everything = await client.get("/api/memes/", headers=auth(auth_token))
    assert len(everything.json()["memes"]) == 2


# `test_the_timeline_can_be_filtered_by_year` lived here from the 5.3.0
# removal of the year strip until 5.7.1: `year=` had no control that could
# send it, and by this file's own opening line that made it dead code, but
# removing a route from a published API was flagged as the operator's call
# rather than a timeline fix's. The operator made that call (hmedia#99
# follow-up, 2026-09-19) - `year=` and `/api/memes/years` are gone, and this
# test went with them. The two tests below are the year control that
# replaced it: the scrubber's `since`/`until` window.


async def test_search_takes_the_same_filter(client: AsyncClient, auth_token: str):
    """One control, both paths: the timeline goes through `/api/memes` with no
    query and through `/api/search` with one, and a filter that survives typing
    is the only kind worth drawing."""
    keep = await upload(client, auth_token, "a.jpg", (200, 0, 0))
    other = await upload(client, auth_token, "c.jpg", (0, 0, 200))
    for mid in (keep, other):
        await client.patch(f"/api/memes/{mid}", headers=auth(auth_token),
                           json={"ocr_text": "чебурашка"})
    await client.patch(f"/api/memes/{keep}", headers=auth(auth_token),
                       json={"is_favorite": True})

    resp = await client.get("/api/search/?q=чебурашка&favorite=true",
                            headers=auth(auth_token))
    ids = [m["id"] for m in resp.json()]
    assert keep in ids and other not in ids


async def test_a_year_on_the_scrubber_means_the_whole_year(
    client: AsyncClient, auth_token: str
):
    """TC-TL-099: tapping 2024 shows 2024, not 2024 and everything before it.

    Reported as "clicking on 2026 will call items from September 2026, but not
    the whole year" (#99). The scrubber set `until` and left `since` null, so
    the window was open at the bottom: the newest item of the named year came
    first and the list then paged backwards through every earlier year. A stop
    names a PERIOD, so both bounds are the same string and the server's
    `until + "~"` makes it inclusive of that period's last day.
    """
    before = await upload(client, auth_token, "a.jpg", (200, 0, 0), year=2023)
    january = await upload(client, auth_token, "b.jpg", (0, 200, 0), year=2024)
    after = await upload(client, auth_token, "c.jpg", (0, 0, 200), year=2025)

    resp = await client.get("/api/memes/?since=2024&until=2024&sort_by=taken",
                            headers=auth(auth_token))
    ids = [m["id"] for m in resp.json()["memes"]]
    assert ids == [january]
    assert before not in ids and after not in ids


async def test_a_month_narrows_inside_that_year(client: AsyncClient, auth_token: str):
    """The second, explicit tap. Same expression, one segment longer - which is
    the whole point of comparing these as text: there is no separate code path
    for "is this a year or a month"."""
    await upload(client, auth_token, "a.jpg", (200, 0, 0), year=2024)

    whole = await client.get("/api/memes/?since=2024&until=2024",
                             headers=auth(auth_token))
    assert len(whole.json()["memes"]) == 1

    # Uploads land on 1 January when only a year is given (`partial_date`), so
    # a different month of the same year is empty rather than merely smaller.
    june = await client.get("/api/memes/?since=2024-06&until=2024-06",
                            headers=auth(auth_token))
    assert june.json()["memes"] == []


async def test_search_takes_the_window_too(client: AsyncClient, auth_token: str):
    """The chip above the grid names the period out loud, so a search that
    dropped the window would leave it claiming something untrue about the rows
    underneath it. Same rule as the heart, one filter later."""
    keep = await upload(client, auth_token, "a.jpg", (200, 0, 0), year=2024)
    other = await upload(client, auth_token, "c.jpg", (0, 0, 200), year=2019)
    for mid in (keep, other):
        await client.patch(f"/api/memes/{mid}", headers=auth(auth_token),
                           json={"ocr_text": "чебурашка"})

    resp = await client.get("/api/search/?q=чебурашка&since=2024&until=2024",
                            headers=auth(auth_token))
    ids = [m["id"] for m in resp.json()]
    assert keep in ids and other not in ids
