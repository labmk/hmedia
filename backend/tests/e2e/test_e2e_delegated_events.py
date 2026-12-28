"""E2E: delegated events survive a real HTML attribute round trip.

Every inline `onclick=`/`onchange=`/`oninput=`/`onerror=` attribute in
app.js was converted to a delegated `data-on-<type>` + `data-args` pair
(hkmit contract/spec.md §2 rule 1, blocks/governance.md "Strict CSP") - a
strict CSP (`script-src 'self'`, no `unsafe-inline`) refuses to run an
inline handler attribute exactly as it refuses an inline <script> block.

`data-args` is a JSON array, and JSON is built entirely out of double
quotes - which is exactly the character that closes an HTML attribute
early if it is not escaped for THAT context. `app.escapeHtml()` alone is
not enough (it only escapes `&`/`<`/`>`, the rule for TEXT content, not for
an attribute VALUE); `app.escapeAttr()`/`app.dataArgs()` add the two quote
characters on top. This test proves the whole pipeline - JSON.stringify,
escapeAttr, a REAL browser parsing the resulting HTML (not a hand-rolled
unescape), JSON.parse - returns exactly what went in, for an argument that
exercises every character the pipeline has to get right: `'"<>&`.
"""
from playwright.sync_api import Page

from tests.e2e.e2e_config import BASE_URL  # noqa: F401

TRICKY = """it's "quoted" & <tagged>"""


def test_delegated_args_round_trip_through_a_real_attribute(page: Page):
    page.goto(BASE_URL, wait_until="networkidle")
    # `window.app` is created on DOMContentLoaded (app.js, bottom of the
    # file) - waiting for the login screen is proof the app booted, and
    # `escapeAttr`/`dataArgs` are instance methods, not free functions.
    page.wait_for_selector("#login-screen:not(.hidden)")

    result = page.evaluate(
        """(tricky) => {
            const json = window.app.dataArgs([tricky, 42, {nested: true}]);
            // A REAL browser attribute, parsed by the REAL HTML parser -
            // not a hand-rolled unescape that could quietly agree with
            // itself and disagree with every browser.
            const div = document.createElement('div');
            div.innerHTML = `<button data-args="${json}"></button>`;
            const raw = div.firstElementChild.getAttribute('data-args');
            const parsed = JSON.parse(raw);
            return { first: parsed[0], second: parsed[1], third: parsed[2] };
        }""",
        TRICKY,
    )
    assert result["first"] == TRICKY
    assert result["second"] == 42
    assert result["third"] == {"nested": True}


def test_a_naive_json_attribute_would_have_broken(page: Page):
    """The negative control: proves the test above is not vacuous - JSON's
    own quotes, embedded in an attribute with NO escaping beyond the plain
    text-content rule, truncate the attribute value early. If this ever
    stops failing, `escapeAttr` has stopped being necessary and the test
    above has stopped proving anything."""
    page.goto(BASE_URL, wait_until="networkidle")
    page.wait_for_selector("#login-screen:not(.hidden)")

    broke = page.evaluate(
        """(tricky) => {
            const naive = JSON.stringify([tricky]); // no escapeAttr at all
            const div = document.createElement('div');
            div.innerHTML = `<button data-args="${naive}"></button>`;
            const raw = div.firstElementChild.getAttribute('data-args');
            try {
                const parsed = JSON.parse(raw);
                return parsed[0] !== tricky;
            } catch (e) {
                return true; // truncated badly enough that it is not even JSON any more
            }
        }""",
        TRICKY,
    )
    assert broke, "an unescaped JSON attribute round-tripped by accident - check the test"
