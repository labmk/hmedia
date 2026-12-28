# CSP crawl (S4a, 2026-09-27): signs in to each target, steps through onboarding,
# opens every header entry and fires every visible non-destructive data-on-*
# handler. Fails the eye on any CSP refusal or page error. mount-check parses
# served HTML only and cannot see a handler the CSP blocks at click time.
# Run in the playwright image: podman run --rm --network host -v $PWD/tools:/w:Z
#   -v /tmp/shots:/out:Z mcr.microsoft.com/playwright/python:v1.49.0-jammy
#   sh -c "pip install -q playwright==1.49.0; python3 /w/csp_crawl.py"
# Targets and the scratch account are the constants below.
import json, re
from playwright.sync_api import sync_playwright
TARGETS = [("hmfoto", "http://127.0.0.1:18172/hmfoto"), ("root", "http://127.0.0.1:18160")]
DANGER = re.compile(r"delete|remove|logout|disconnect|import|reset|revoke|restore|resolve|report|purge|wipe|setAnon|leave|ban|upload|Export|download", re.I)
out = {}
def run(engine, name, base):
    b = engine.launch(); ctx = b.new_context(viewport={"width": 1200, "height": 900}); pg = ctx.new_page()
    bad = []; clicked = {}
    pg.on("console", lambda m: bad.append("console: " + m.text[:200]) if ("Security Policy" in m.text or "Refused" in m.text) else None)
    pg.on("pageerror", lambda e: bad.append("pageerror: " + str(e)[:200]))
    ctx.request.post(base + "/api/auth/token", form={"username": "tester", "password": "scratch-pass-horse-battery-9"},
                     headers={"X-Requested-With": "XMLHttpRequest"})
    pg.goto(base + "/"); pg.wait_for_timeout(2500)
    steps = 0
    for i in range(12):
        hit = False
        for t in ("Continue", "Finish", "Done", "Start", "Skip"):
            loc = pg.get_by_role("button", name=t, exact=False)
            if loc.count() and loc.first.is_visible():
                loc.first.click(); pg.wait_for_timeout(900); hit = True; steps += 1; break
        if not hit: break
    clicked["onboarding steps"] = steps
    heads = pg.query_selector_all("header button, header a[href], nav button")
    n_heads = len(heads)
    for hi in range(n_heads):
        pg.goto(base + "/"); pg.wait_for_timeout(1500)
        hs = pg.query_selector_all("header button, header a[href], nav button")
        if hi >= len(hs) or not hs[hi].is_visible(): continue
        label = (hs[hi].get_attribute("aria-label") or hs[hi].get_attribute("title") or hs[hi].inner_text() or f"#{hi}").strip()[:30]
        try: hs[hi].click(); pg.wait_for_timeout(1200)
        except Exception as e: bad.append(f"head {label}: {str(e)[:80]}"); continue
        pg.screenshot(path=f"/out/{engine.name}-{name}-{hi}.png")
        seen = set()
        for _ in range(40):
            els = [e for e in pg.query_selector_all("[data-on-click],[data-on-change],[data-on-input]") if e.is_visible()]
            todo = None
            for e in els:
                key = (e.get_attribute("data-on-click") or e.get_attribute("data-on-change") or e.get_attribute("data-on-input"), e.get_attribute("data-args"))
                if key in seen or DANGER.search(key[0] or "") : continue
                todo = (e, key); break
            if not todo: break
            e, key = todo; seen.add(key)
            try:
                if e.get_attribute("data-on-input") and e.evaluate("el => el.tagName") in ("INPUT", "TEXTAREA"): e.fill("x")
                elif e.get_attribute("data-on-change") and e.evaluate("el => el.tagName") == "SELECT": e.select_option(index=0)
                else: e.click(timeout=2000)
                pg.wait_for_timeout(400)
                clicked[key[0]] = clicked.get(key[0], 0) + 1
            except Exception as x: pass
            pg.keyboard.press("Escape")
    out[f"{engine.name}/{name}"] = {"top-bar entries": n_heads, "delegated methods fired": len(clicked), "methods": sorted(clicked), "problems": bad}
    b.close()
with sync_playwright() as p:
    for eng in (p.chromium, p.webkit):
        for n, u in TARGETS:
            try: run(eng, n, u)
            except Exception as e: out[f"{eng.name}/{n}"] = {"crash": str(e)[:300]}
print(json.dumps(out, indent=1))
