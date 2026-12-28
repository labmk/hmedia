/* hmedia service worker.
 *
 * Rules from hmkit design/webapp.md §5, each of which is something an app here
 * already paid for:
 *
 *  - NEVER RETHROW. Every path resolves to a Response. A worker that rethrows
 *    put "FetchEvent.respondWith received an error: TypeError: Load failed" on
 *    screen in aeroplane mode - a stack trace where a person needed a sentence.
 *  - NETWORK-FIRST MUST HAVE A DEADLINE, or it is network-only. A network that
 *    DROPS packets never rejects: no RST, no ICMP, no DNS failure - fetch()
 *    simply never settles, so the catch holding the entire offline story never
 *    runs and the browser shows a blank page for as long as the user is willing
 *    to look at it. AbortController, not Promise.race: racing leaves the
 *    original request running with nobody listening, and aborting makes fetch
 *    REJECT so the existing catch is the only failure path to maintain.
 *  - Install ONE URL AT A TIME, never addAll. addAll is atomic, so a single
 *    404 - an icon renamed between builds - throws away the whole install and
 *    leaves no offline mode at all, silently.
 *  - Never-store list for anything that must not be served stale, and the
 *    connection-light probe is on it: with the worker in the path a blocked
 *    probe still reports a healthy link, i.e. the light reads "good" with no
 *    network at all.
 *
 * MEME IMAGES ARE CACHED ONLY WHEN THE USER ASKS (SRQ-2.7.3), under a size cap
 * they choose. A cached response sits in Cache Storage on every phone that ever
 * opened the app, outlives the session and survives sign-out; filling a family
 * member's phone with the archive uninvited is not a courtesy.
 *
 * MOUNTED, THIS ORIGIN IS EVERYBODY'S (hmkit contract/spec.md §2):
 * both deployments of this same
 * image can share one HMC address, each under its own `BASE`. So every URL
 * this worker touches goes through `BASE`, every cache name is prefixed
 * `APP:` (the deployment id, not "hmedia" - decision 2), and `activate`
 * deletes only ITS OWN old cache names, never every cache on the origin.
 */
/* `__HMEDIA_BASE__`/`__HMEDIA_APP__` are substituted by the server
 * (`_substituted()` in backend/main.py) exactly like `__VERSION__` below -
 * "" and "hmedia" standalone, so every path here collapses to what it was
 * before this change existed. */
const BASE = '__HMEDIA_BASE__';
const APP = '__HMEDIA_APP__';

/* v4 (1.2.0): the shell gained the app icon, which the top-bar mark draws.
   Bumped rather than left alone so the old shell is dropped whole - an install
   that merely re-runs against the existing cache leaves every previous entry
   in place, and a shell you cannot enumerate is one you cannot reason about. */
/* THE CACHE NAME IS THE APP VERSION, and it is checked by the test suite
 * (tests/test_frontend_source.py). It used to be a hand-kept counter, and the
 * counter is what failed: it was bumped for 3.0.0 and then not for 3.0.1 or
 * 3.0.2, both of which changed app.js. Those two releases went out under the
 * shell cache 3.0.0 had installed, so every browser that had opened the app
 * kept running 3.0.0-era JavaScript while fetching the CURRENT strings from
 * /api/i18n - which produced the worst possible symptom: new wording
 * describing behaviour the running code did not have. A whole release of
 * diagnostics was invisible to the person it was written for, and the
 * operator reported it as the fix not working.
 *
 * Deriving it from VERSION rather than counting means a release cannot ship a
 * changed asset under a stale shell, because a release always moves VERSION
 * (guardrails 8b) and the test refuses a mismatch.
 *
 * `__VERSION__` is substituted by the server (`_substituted()` in backend/main.py) from
 * the VERSION file. A constant plus a test is a number that can be wrong until the test
 * runs; a substitution is a number that cannot.
 *
 * `APP:shell-<v>` / `APP:media-<v>` (decision 2): the deployment id, so
 * mount-check's static check - which flags a literal cache name not
 * prefixed `<app>:` - passes, and so a person reading Cache Storage in
 * devtools on the shared origin can tell which deployment left which cache. */
const VERSION = '__VERSION__';
const SHELL = APP + ':shell-' + VERSION;
const MEDIA = APP + ':media-' + VERSION;

const SHELL_URLS = [
  BASE + '/index.html',
  BASE + '/base.js',
  BASE + '/styles/main.css',
  BASE + '/styles/skins.css',
  BASE + '/vendor/tokens.css',
  BASE + '/vendor/netdot.css',
  BASE + '/vendor/netdot.js',
  BASE + '/vendor/icons.js',
  BASE + '/vendor/datetime.js',
  BASE + '/vendor/hm-bar.css',
  BASE + '/vendor/hm-bar.js',
  BASE + '/applog.js',
  BASE + '/utils/api.js',
  BASE + '/utils/date-picker.js',
  BASE + '/utils/album-order.js',
  /* Read by the upload view, so it is shell rather than a lazy extra: an
     index.html cached WITH the script tag and WITHOUT the script it names is
     an upload screen that throws on open, and a service worker is the
     stickiest thing we ship - it lives on the family's phones, not here. */
  BASE + '/tgexport.js',
  BASE + '/app.js',
  BASE + '/offline.html',
  /* The mark in the top bar is the app's own icon, so it is part of the shell:
     without it the one control that is always on screen renders as a broken
     image the moment there is no signal. Hashed, and `tools/make_icons.py`
     rewrites this line along with index.html and the manifest - a URL that
     exists in four files and is regenerated in three of them is the one that
     goes stale. Already BASE-prefixed by `_icon_urls()` before substitution
     (main.py), so it is used bare here. */
  '__ICON_192__',
];

/* Anything that must never be served stale. /api/ping is the connection light:
   answered from cache it reports a perfect link with the cable out, which is
   the one moment the light exists for. */
const NEVER_STORE = [
  BASE + '/api/ping', BASE + '/api/health', BASE + '/api/ready', BASE + '/api/metrics',
  BASE + '/sw.js', BASE + '/manifest.json',
];

const NETWORK_DEADLINE_MS = 6000;

/* Defaults must match the client's (utils/api.js). Off, because opt-in. */
let cachePrefs = { enabled: false, limitBytes: 0 };

function fetchWithin(request, ms) {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), ms);
  return fetch(request, { signal: ctl.signal }).finally(() => clearTimeout(timer));
}

self.addEventListener('install', (event) => {
  self.skipWaiting();
  event.waitUntil((async () => {
    const cache = await caches.open(SHELL);
    // One at a time: a single missing file must not cost the whole shell.
    for (const url of SHELL_URLS) {
      try {
        await cache.add(new Request(url, { cache: 'reload' }));
      } catch (e) {
        // Logged, not fatal. An app with 7 of 8 shell files still opens.
        console.warn('[sw] could not precache', url, e);
      }
    }
  })());
});

self.addEventListener('activate', (event) => {
  event.waitUntil((async () => {
    // ONLY THIS DEPLOYMENT'S OWN OLD CACHES (hkmit contract/spec.md §2 rule
    // 4, decision 2): mounted, the origin is everybody's, and a bare
    // "delete everything but mine" would take three other apps offline the
    // moment one of them releases a new version.
    const names = await caches.keys();
    await Promise.all(
      names.filter((n) => n.startsWith(APP + ':') && n !== SHELL && n !== MEDIA)
           .map((n) => caches.delete(n))
    );
    await self.clients.claim();
  })());
});

self.addEventListener('message', (event) => {
  const data = event.data || {};
  if (data.type === 'signout') {
    // Pages belong to an account. Purge everything THIS DEPLOYMENT holds -
    // never every cache on the origin (rule 4 again: signing out of one
    // deployment must not sign another deployment's tab out of its own
    // caches).
    event.waitUntil(caches.keys().then((ns) =>
      Promise.all(ns.filter((n) => n.startsWith(APP + ':')).map((n) => caches.delete(n)))));
  } else if (data.type === 'cache-prefs') {
    cachePrefs = { enabled: !!data.enabled, limitBytes: data.limitBytes || 0 };
    // Turning it OFF drops what is already there, immediately. A toggle that
    // only stops future caching leaves behind the data it was turned off to
    // remove (SRQ-2.7.3).
    if (!cachePrefs.enabled) event.waitUntil(caches.delete(MEDIA));
  } else if (data.type === 'cache-clear') {
    event.waitUntil(caches.delete(MEDIA));
  }
});

const ESCAPED_BASE = BASE.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
const MEME_IMAGE_RE = new RegExp('^' + ESCAPED_BASE + '/api/memes/\\d+/(file|thumbnail)$');

function isMemeImage(url) {
  return MEME_IMAGE_RE.test(url.pathname);
}

/* Keep the meme cache under the user's chosen limit, oldest first.
 *
 * Cache Storage has no size API and no LRU, so "oldest" is insertion order -
 * cache.keys() returns them in the order they were added. Good enough for the
 * job and honest about it: this is a courtesy cache, not a database. */
async function trimMemeCache() {
  if (!cachePrefs.limitBytes) return;
  const cache = await caches.open(MEDIA);
  const keys = await cache.keys();
  let total = 0;
  const sizes = [];
  for (const req of keys) {
    const res = await cache.match(req);
    const len = Number(res && res.headers.get('content-length')) || 0;
    sizes.push([req, len]);
    total += len;
  }
  for (const [req, len] of sizes) {
    if (total <= cachePrefs.limitBytes) break;
    await cache.delete(req);
    total -= len;
  }
}

self.addEventListener('fetch', (event) => {
  const request = event.request;
  if (request.method !== 'GET') return;

  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  // Never this deployment's problem: BASE-scoped, everything outside it
  // belongs to another app sharing the origin, or to HMC's own `/_hmc/`.
  if (BASE && !url.pathname.startsWith(BASE + '/') && url.pathname !== BASE) return;

  if (NEVER_STORE.some((p) => url.pathname === p || url.pathname.startsWith(p + '/'))) {
    return; // straight to the network, no worker in the path at all
  }

  // Meme images: cache-first, but ONLY if the user turned it on.
  if (isMemeImage(url)) {
    event.respondWith((async () => {
      if (cachePrefs.enabled) {
        const hit = await caches.match(request);
        if (hit) return hit;
      }
      try {
        const response = await fetchWithin(request, NETWORK_DEADLINE_MS);
        if (cachePrefs.enabled && response.ok) {
          const cache = await caches.open(MEDIA);
          await cache.put(request, response.clone());
          trimMemeCache();
        }
        return response;
      } catch (e) {
        const hit = await caches.match(request);
        // A 504 with a body, never a rethrow: an <img> that fails is a broken
        // icon, which is the honest answer here.
        return hit || new Response('', { status: 504, statusText: 'Offline' });
      }
    })());
    return;
  }

  // Every other /api/ request: network only, with a deadline and a JSON error.
  // Never cached - these are per-user answers keyed by URL, and two family
  // members share a household iPad.
  if (url.pathname.startsWith(BASE + '/api/')) {
    event.respondWith((async () => {
      try {
        return await fetchWithin(request, NETWORK_DEADLINE_MS);
      } catch (e) {
        return new Response(JSON.stringify({ detail: 'Offline', offline: true }), {
          status: 503,
          headers: { 'Content-Type': 'application/json' },
        });
      }
    })());
    return;
  }

  // Navigation: network-first with a deadline, then the cached page, then the
  // shell, then a real offline page. Four steps, all of which resolve.
  if (request.mode === 'navigate' ||
      (request.headers.get('accept') || '').includes('text/html')) {
    event.respondWith((async () => {
      try {
        const response = await fetchWithin(request, NETWORK_DEADLINE_MS);
        const cache = await caches.open(SHELL);
        cache.put(request, response.clone());
        return response;
      } catch (e) {
        return (await caches.match(request))
            || (await caches.match(BASE + '/index.html'))
            || (await caches.match(BASE + '/offline.html'))
            || new Response('<h1>Offline</h1><p>No connection, and no copy stored on this device.</p>',
                            { status: 503, headers: { 'Content-Type': 'text/html' } });
      }
    })());
    return;
  }

  // Shell assets. These are NOT content-hashed - the filenames never change
  // between releases - so they must revalidate rather than be served blind, or
  // a returning visitor keeps running the previous build indefinitely.
  event.respondWith((async () => {
    try {
      const response = await fetchWithin(request, NETWORK_DEADLINE_MS);
      if (response.ok) {
        const cache = await caches.open(SHELL);
        cache.put(request, response.clone());
      }
      return response;
    } catch (e) {
      return (await caches.match(request))
          || new Response('', { status: 504, statusText: 'Offline' });
    }
  })());
});
