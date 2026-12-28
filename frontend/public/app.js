import { formatDateTime, formatWith, formatLocale } from './vendor/datetime.js';
import { mountDatePicker } from './utils/date-picker.js';
import * as AlbumOrder from './utils/album-order.js';

/* The widest grid a pinch reaches (hmedia#179): five across on any screen. */
const PINCH_MAX = 5;

class HMediaApp {
    constructor() {
        // Defaults until /api/version answers: a failed or slow call
        // must not make the upload screen refuse every file.
        this.uploadLimits = { maxFiles: 500, maxBytes: 0 };
        this.currentView = 'random';
        this.isOnline = navigator.onLine;
        this.isAuthenticated = false;
        this.currentUser = null;
        this.currentMemeId = null;
        this.timelineState = null;
        this.timelineQuery = '';
        this.bulkSelected = new Set();
        this.searchDebounce = null;
        this.init();
    }

    /* The icon set is hmkit's, vendored byte-identical (design/vendored.map),
     * so a glyph cannot drift between apps. Loaded as a module rather than
     * inlined: it is a shared asset and `tools/design-check` compares the file.
     *
     * If it fails to load the buttons fall back to their WORDS, not to empty
     * boxes - an icon nobody can see is worse than the label it replaced. */
    async loadIcons() {
        try {
            const mod = await import(HM_BASE + '/vendor/icons.js');
            this.icon = mod.icon;
        } catch (e) {
            console.warn('icon set unavailable', e);
            this.icon = () => '';
        }
        this.paintChrome();
    }

    /* Fill the header buttons. Every one carries its accessible NAME on the
     * button and `aria-hidden` on the glyph: a screen reader does not read a
     * row of pictures left to right, and an icon-only control that says nothing
     * is not a shorter label, it is no label. */
    paintChrome() {
        const set = (id, name, label) => {
            const el = document.getElementById(id);
            if (!el) return;
            const glyph = (this.icon && this.icon(name)) || '';
            el.innerHTML = glyph || this.escapeHtml(label);
            el.title = label;
            el.setAttribute('aria-label', label);
        };
        /* The mark carries the app's own face, not a glyph from the shared
         * set: it is the identity as well as the control, and the picture you
         * tapped on the home screen is the one that should be at the top left.
         * Its accessible name is the ACTION - "Random" - because that is what
         * activating it does; a screen reader has no use for "the app logo".
         * The URL is the hashed one `tools/make_icons.py` writes, so a new
         * drawing is a new URL and there is nothing to invalidate. */
        const mark = document.getElementById('random-btn');
        if (mark) {
            const label = api.t('nav.random');
            mark.innerHTML =
                '<img src="__ICON_192__" alt="" aria-hidden="true">';
            mark.title = label;
            mark.setAttribute('aria-label', label);
        }
        set('timeline-btn', 'feed', api.t('nav.timeline'));
        set('upload-btn', 'upload', api.t('nav.upload'));
        // `create`, not `add`: this MAKES a meme, it does not add a file, and
        // the button beside it already means "add". Two controls that differ
        // only in tint are one control (hmkit blocks/ui.md).
        //
        // This said `edit` for a release - a name written before the glyph
        // existed and never corrected - and the button rendered as the words
        // "Make a meme" instead. `glyph || label` is the right fallback and is
        // exactly why nothing complained: a missing icon degrades to a label
        // that works. tests/test_frontend_source.py checks the names now.
        set('create-btn', 'create', api.t('nav.create'));
        set('map-btn', 'map', api.t('nav.map'));
        set('people-btn', 'people', api.t('nav.people'));
        if (this.timelineBar === 'compact') this.placesAsView(set);
        set('ai-btn', 'ai', api.t('nav.ai'));
        set('account-btn', 'account',
            (this.currentUser && this.currentUser.username) || api.t('nav.account'));
        this.markActiveView();
    }

    /* Which view you are in, as a tinted pill. Colour alone cannot carry it -
     * every glyph here is currentColor, so an "active" tint on the glyph and an
     * inactive one look like two different icons rather than two states of one. */
    /* PHOTOS AND PLACES, the two views of a compact deployment
     * (hmedia#217, the same switch hmobile#151 draws). The map stops being an
     * action on the right and becomes the second tab, because with the column
     * count, Random and the ruler gone it is the only other way to look at
     * the archive - and a view is where you are, which is what the left-hand
     * tabs mean (hmkit blocks/ui.md, "Where they go"). Idempotent: paintChrome
     * runs again on every language change. */
    placesAsView(set) {
        const nav = document.querySelector('.viewicons');
        const btn = document.getElementById('map-btn');
        if (!nav) return;
        set('timeline-btn', 'feed', api.t('nav.items'));
        // The recipes archive has no map (hmedia#221): its timeline reads as the
        // noun, and the map button is gone with its module (applyModules).
        if (!btn || !this.has('map')) return;
        set('map-btn', 'map', api.t('nav.places'));
        if (btn.parentElement !== nav) nav.appendChild(btn);
        btn.classList.remove('view-action', 'hidden');
        btn.setAttribute('role', 'tab');
    }

    markActiveView() {
        const map = { random: 'random-btn', timeline: 'timeline-btn', map: 'map-btn',
                      people: 'people-btn' };
        Object.entries(map).forEach(([view, id]) => {
            const el = document.getElementById(id);
            if (!el || el.getAttribute('role') !== 'tab') return;
            const on = this.currentView === view;
            el.classList.toggle('on', on);
            el.setAttribute('aria-selected', String(on));
        });
        // The two actions belong to the two view screens. Elsewhere they are
        // verbs with no object.
        const onView = ['random', 'timeline', 'map'].includes(this.currentView)
            && (this.currentView !== 'map' || this.timelineBar === 'compact');
        document.querySelectorAll('.view-action').forEach(el => {
            el.classList.toggle('hidden', !onView);
        });
    }

    /* THE OLD STORAGE KEYS, carried over once.
     *
     * Everything the browser remembers used to be `hmeme_*`; the product is
     * hmedia now and a household running it for recipes had no business
     * finding another deployment's name in its browser storage. A bare rename
     * would have signed everybody out and reset every preference - theme,
     * text size, the cache limit - which is a fault reported as "it forgot
     * everything" and indistinguishable from a broken app.
     *
     * Runs once: after this the old keys are gone and the loop finds nothing.
     * It is safe to delete this method the day nobody has an old browser
     * profile, and not before.
     */
    migrateStorageKeys() {
        const keys = ['token', 'theme', 'locale', 'text_scale', 'grid_cols',
                      'fav_only', 'focus_always', 'reduce_motion', 'skin',
                      'cache_enabled', 'cache_limit_mb'];
        try {
            keys.forEach((k) => {
                // Built by concatenation into a NAMED VARIABLE, never a
                // template literal passed straight to localStorage: hmkit
                // tools/mount-check's static check flags any inline
                // `getItem`/`setItem`/`removeItem('literal')` (including a
                // template literal, which it reads as raw text between the
                // backticks) that does not start with `<app>:` - with no
                // exception for "this is a migration reading an OLDER name
                // on purpose". A variable argument is invisible to it.
                const oldKey = 'hmeme_' + k;
                const currentKey = 'hmedia_' + k;
                const old = localStorage.getItem(oldKey);
                if (old === null) return;
                if (localStorage.getItem(currentKey) === null) {
                    localStorage.setItem(currentKey, old);
                }
                localStorage.removeItem(oldKey);
            });
        } catch (e) { /* private mode: nothing was remembered anyway */ }
    }

    /* THE SECOND MIGRATION, deployment rather than product (hkmit contract/
     * spec.md §2 rule 3).
     *
     * Namespaced by DEPLOYMENT id (`HM_APP`, the deployment's own id), not by
     * the product name "hmedia": mounted, the two deployments share ONE
     * origin under HMC, and a `hmedia:` prefix would let both read each
     * another's locale, skin, cache limit and grid - `hmedia_theme` was fine
     * when each deployment had its own hostname and is not fine the moment
     * they do not.
     *
     * Same shape as `migrateStorageKeys` above and runs right after it, so an
     * upgrade from EITHER generation (`hmeme_*` or `hmedia_*`) lands on the
     * current name in one pass. Copies then removes the OLD key only - it
     * never touches a key it does not know about, and it never clears the
     * origin (contract/spec.md §2 rule 4).
     */
    migrateStorageNamespace() {
        const keys = ['theme', 'locale', 'text_scale', 'grid_cols',
                      'fav_only', 'focus_always', 'reduce_motion', 'skin',
                      'cache_enabled', 'cache_limit_mb', 'grouping'];
        try {
            keys.forEach((k) => {
                // See migrateStorageKeys() above for why this is a named
                // variable and never a template literal passed inline.
                const oldKey = 'hmedia_' + k;
                const old = localStorage.getItem(oldKey);
                if (old === null) return;
                const current = hmKey(k);
                if (localStorage.getItem(current) === null) {
                    localStorage.setItem(current, old);
                }
                localStorage.removeItem(oldKey);
            });
        } catch (e) { /* private mode: nothing was remembered anyway */ }
    }

    init() {
        // FIRST, so it is watching before anything else can fail. A log that
        // starts after the thing that broke is a log of the recovery.
        if (window.applog) applog.install();
        // Before anything reads a preference or a token. In THIS order: an
        // instance upgrading straight from the pre-rename `hmeme_*` names
        // must land on the current key in one pass, not stop halfway at
        // `hmedia_*` because only one migration ran.
        this.migrateStorageKeys();
        this.migrateStorageNamespace();
        // A Live Photo plays on hover or a long press (hmedia#186).
        this.livePress();
        // Grid tiles: thumbnail first, sharp copy where it shows.
        this.sharpTiles();
        // See toTop(). The browser otherwise restores the previous session's
        // scroll position when an installed PWA is relaunched, which lands you
        // part-way down a meme that is no longer there.
        try {
            if ('scrollRestoration' in history) history.scrollRestoration = 'manual';
        } catch (e) { /* not supported; toTop() still runs */ }
        // Registered here rather than after sign-in: the login page is the
        // first thing a fresh install loads, so a worker that registers only
        // once authenticated is missing exactly when the app is being added to
        // the home screen.
        if ('serviceWorker' in navigator) {
            navigator.serviceWorker.register(HM_BASE + '/sw.js', { scope: HM_BASE + '/' })
                .then(() => this.pushCachePrefs())
                .catch(() => {});
        }
        this.applyAccessPrefs();
        this.blockDoubleTapZoom();
        this.setupEventListeners();
        this.loadIcons();
        this.setupNetworkDetection();
        this.mountConnectionLight();
        this.checkAuth();
    }

    /* The connection light (hmkit design/webapp.md §6).
     *
     * On hotel wifi and mobile data through a tunnel, "nothing is happening"
     * and "the network is gone" look identical - and this app is published to
     * friends and family over WAN, so that is the normal case, not the edge.
     *
     * The module is vendored byte-identical; only its PLACEMENT is ours. It is
     * mounted here, before authentication, because the question "is it me or
     * the wifi" is one you most want answered when you cannot sign in. */
    async mountConnectionLight() {
        try {
            const { mount } = await import(HM_BASE + '/vendor/netdot.js');
            this._stopNetdot = mount({
                el: document.getElementById('netdot'),
                ping: HM_BASE + '/api/ping',
                labels: { offline: api.t('offline'), rtt: 'ping' },
            });
        } catch (e) {
            // A missing light is not a reason to fail to start.
            console.warn('connection light unavailable', e);
        }
    }

    /* ---- theme (PRQ-2.13) --------------------------------------------- */

    getTheme() {
        /* A device that chose Tron before 8.01.0 reads as System: the palette went. */
        try {
            const t = localStorage.getItem(hmKey('theme'));
            return t === 'light' || t === 'dark' ? t : 'system';
        }
        catch (e) { return 'system'; }
    }

    setTheme(theme) {
        try { localStorage.setItem(hmKey('theme'), theme); } catch (e) {}
        this.applyTheme();
    }

    /* The palette HMC set for the household (`hm/theme`), or null when each
     * device decides. Read from the version route; cached so base.js paints
     * it before the first frame on the next load. */
    getHouseholdTheme() {
        if (this.householdTheme !== undefined) return this.householdTheme;
        try { return localStorage.getItem(hmKey('household_theme')) || null; }
        catch (e) { return null; }
    }

    applyHouseholdTheme(theme) {
        this.householdTheme = ['light', 'dark'].includes(theme) ? theme : null;
        try {
            if (this.householdTheme) localStorage.setItem(hmKey('household_theme'), this.householdTheme);
            else localStorage.removeItem(hmKey('household_theme'));
        } catch (e) { /* private mode: it repaints correctly, just not early */ }
        this.applyTheme();
    }

    applyTheme() {
        // `system` writes NO attribute, so prefers-color-scheme decides. An
        // explicit choice wins in BOTH directions - a user who wants light on
        // a phone set to dark must get light. The household palette, when
        // HMC sets one, wins over the device's own choice.
        const theme = this.getHouseholdTheme() || this.getTheme();
        if (theme === 'system') {
            document.documentElement.removeAttribute('data-theme');
        } else {
            document.documentElement.setAttribute('data-theme', theme);
        }
    }

    /* ---- offline cache (SRQ-2.7.3) ------------------------------------ */

    getCachePrefs() {
        // OFF by default. A cached response sits in Cache Storage on every
        // phone that ever opened the app, outlives the session and survives
        // sign-out; filling a family member's phone uninvited is not a
        // courtesy, so it is asked for rather than assumed.
        try {
            return {
                enabled: localStorage.getItem(hmKey('cache_enabled')) === '1',
                limitMb: parseInt(localStorage.getItem(hmKey('cache_limit_mb')) || '100', 10),
            };
        } catch (e) {
            return { enabled: false, limitMb: 100 };
        }
    }

    setCachePrefs({ enabled, limitMb }) {
        try {
            localStorage.setItem(hmKey('cache_enabled'), enabled ? '1' : '0');
            localStorage.setItem(hmKey('cache_limit_mb'), String(limitMb));
        } catch (e) {}
        this.pushCachePrefs();
    }

    pushCachePrefs() {
        const { enabled, limitMb } = this.getCachePrefs();
        const sw = navigator.serviceWorker && navigator.serviceWorker.controller;
        if (sw) {
            sw.postMessage({ type: 'cache-prefs', enabled, limitBytes: limitMb * 1024 * 1024 });
        }
    }

    async cacheUsageBytes() {
        // The browser's own accounting, not ours. navigator.storage.estimate()
        // is the only number that includes what the worker actually stored.
        try {
            const est = await navigator.storage.estimate();
            return est.usage || 0;
        } catch (e) {
            return 0;
        }
    }

    /* WHAT THIS DEPLOYMENT IS, read from /api/version, which answers without
     * a person (it also carries the build number). Everything below is a fact
     * about the deployment, not about whoever is signed in: one image is
     * deployed several times and the nav belongs to the deployment. A failed
     * request leaves every default as it was. */
    async loadDeployment() {
        try {
            const r = await fetch(HM_BASE + '/api/version', { cache: 'no-store' });
            const body = await r.json();
            // WHAT THIS DEPLOYMENT OFFERS. Read here rather than assumed.
            this.modules = Array.isArray(body.modules) ? body.modules : null;
            // HOW MUCH CHROME THE TIMELINE CARRIES (hmedia#217): "compact" is
            // HMfoto's four icons and no scrubber, and Places beside the
            // photos as the second view. An older server says nothing,
            // which is the bar every archive always had.
            this.timelineBar = body.timeline_bar === 'compact' ? 'compact' : 'full';
            // THE LABELS (6.44.0): Art and Food on HMfoto, one button each.
            // An older server says nothing, which is no buttons.
            this.labels = Array.isArray(body.labels) ? body.labels : [];
            // The upload ceilings, from the server. A browser copy of a limit
            // goes stale the day somebody raises it, and the number is per
            // deployment: a photos archive takes a 48 MP JPEG that a
            // memes one is right to refuse.
            this.uploadLimits = {
                maxFiles: body.max_files_per_batch || 500,
                maxBytes: body.max_file_size || 0,
            };
            this.profileFieldList = Array.isArray(body.fields) ? body.fields : [];
            this.isPhotoArchive = body.profile === 'photos';
            // WHAT THIS DEPLOYMENT IS CALLED. The static files carry a
            // placeholder the server fills in, so the first paint is already
            // right; this is for the things drawn later.
            this.appName = body.app_name || 'HMedia';
            // HOW THE TIMELINE OPENS, decided by the deployment. The reader's
            // own choice lives in their browser and wins; this is only the
            // default, the same shape as the column count.
            this.groupingDefault = body.grouping || 'none';
            // WHETHER THERE IS AN OCR TO CORRECT. The description box is
            // drawn on every deployment; the words-on-the-picture box only
            // where a machine reads them, because an empty "text on it" box
            // over a photo asks a question about pictures that have no
            // words. `!== false` so an older server, which says nothing,
            // behaves as it always did.
            this.runsOcr = body.runs_ocr !== false;
            // THE RU/EN BUTTON is the memes profile's alone (hmedia#132):
            // the language of the words on a picture is what a meme is.
            this.offersLangFilter = body.profile === 'memes';
            this.applySkin(body.skin);
            // `'theme' in body`: an older server says nothing, and nothing
            // it never said is undone.
            if ('theme' in body) this.applyHouseholdTheme(body.theme);
            this.applyModules();
        } catch (e) { /* the defaults stand */ }
    }

    /* A module this deployment does not have is ABSENT, not disabled.
     *
     * A greyed control is a promise the deployment did not make, and a person
     * cannot tell it apart from something broken. `null` means the question
     * was never answered - an older server, or a failed request - and then
     * nothing is hidden, because hiding the app's own screens on a network
     * blip is far worse than showing one that 404s.
     */
    has(module) {
        return !this.modules || this.modules.includes(module);
    }

    /* The deployment's skin, corrected against what index.html applied from
     * the last visit. Stored so the next load paints it before the first
     * frame - see the inline script there. */
    applySkin(skin) {
        const el = document.documentElement;
        if (!skin || skin === 'default') el.removeAttribute('data-skin');
        else el.setAttribute('data-skin', skin);
        try { localStorage.setItem(hmKey('skin'), skin || 'default'); }
        catch (e) { /* private mode: it repaints correctly, just not early */ }
    }

    /* EVERY control that opens a module, not just the one that was noticed.
     *
     * This method hid one button and nothing else, so hmart and hmfood -
     * whose profiles declare no `create` module - drew the meme editor's
     * button anyway. That is the "advertised capability with nothing behind
     * it" failure the paintings profile has a comment about, arriving from
     * the other direction: not a module list naming something unbuilt, but a
     * control for a module this deployment does not have.
     *
     * A table, so adding a module means adding a row rather than remembering
     * this method exists. `timeline` and `random` are in it too: they are as
     * optional as anything else, and a deployment that declares neither would
     * otherwise keep two buttons that lead nowhere.
     *
     * `upload-btn` is deliberately ABSENT. Uploading is not a module - no
     * profile declares it, because an archive you cannot put anything into is
     * not an archive - and putting it in this table hid the button on every
     * deployment at once. A test asserts every module named here is one some
     * profile actually declares, so the next row cannot make that mistake
     * silently.
     */
    applyModules() {
        const MODULE_BUTTONS = {
            'random-btn': 'random',
            'timeline-btn': 'timeline',
            'create-btn': 'create',
            'ai-btn': 'ai',
            'map-btn': 'map',
            'people-btn': 'faces',
        };
        // REMOVED, not hidden (hmedia#280): a button that no step of any journey
        // reveals is not drawn at all. The listeners were attached before this
        // runs (loadDeployment is async), and every reader of these ids tolerates
        // a missing one.
        for (const [id, module] of Object.entries(MODULE_BUTTONS)) {
            const btn = document.getElementById(id);
            if (!btn) continue;
            if (this.has(module)) btn.hidden = false;
            else btn.remove();
        }
    }

    setupEventListeners() {
        this.loadDeployment();
        this.measureHeader();
        // The header re-wraps on rotation and on a window being dragged
        // narrower, and everything positioned below it moves with it.
        window.addEventListener('resize', () => this.measureHeader());
        this.startVersionWatch();
        document.getElementById('random-btn').addEventListener('click', () => this.loadView('random'));
        document.getElementById('timeline-btn').addEventListener('click', () => this.loadView('timeline'));
        document.getElementById('upload-btn').addEventListener('click', () => this.loadView('upload'));
        document.getElementById('create-btn').addEventListener('click', () => this.loadView('create'));
        const mapBtn = document.getElementById('map-btn');
        if (mapBtn) mapBtn.addEventListener('click', () => this.loadView('map'));
        const peopleBtn = document.getElementById('people-btn');
        if (peopleBtn) peopleBtn.addEventListener('click', () => this.loadView('people'));
        document.getElementById('ai-btn').addEventListener('click', () => this.loadView('ai'));
        document.getElementById('account-btn').addEventListener('click', (e) => {
            e.stopPropagation();
            this.toggleAccountMenu();
        });
        // Anywhere else closes it. A menu that only closes by pressing the
        // button that opened it is a menu people leave open.
        document.addEventListener('click', (e) => {
            this.closeAccountMenu();
            // The wrench is wired by the delegated dispatcher on this same
            // document: without this the press that opens it would close it.
            if (!(e.target && e.target.closest && e.target.closest('.tools-wrap'))) this.closeToolsMenu();
        });
        document.addEventListener('keydown', (e) => {
            if (e.key !== 'Escape') return;
            this.closeAccountMenu();
            const tools = document.getElementById('tools-menu');
            if (tools && !tools.classList.contains('hidden')) {
                this.closeToolsMenu();
                const btn = document.getElementById('tools-btn');
                if (btn) btn.focus();
            }
        });
        window.addEventListener('popstate', (event) => { if (event.state && event.state.view) this.loadView(event.state.view, false); });
        // The Back link is a real <a href="#timeline">, so it has to be honoured
        // as a link. Without this the href works only as a fallback and the
        // in-app case does nothing, which is the worst of both.
        window.addEventListener('hashchange', () => {
            const view = location.hash.replace('#', '');
            const linked = /^meme\/(\d+)$/.exec(view);
            if (linked && this.isAuthenticated) { this.openMeme(parseInt(linked[1], 10)); return; }
            const album = /^album\/(\d+)$/.exec(view);
            if (album && this.isAuthenticated) { this.openAlbumLink(album[1]); return; }
            if (view && this.isAuthenticated) this.loadView(view, false);
        });
    }

    setupNetworkDetection() {
        const offlineIndicator = document.getElementById('offline-indicator');
        window.addEventListener('online', () => { this.isOnline = true; offlineIndicator.classList.add('hidden'); if (this.isAuthenticated) this.loadView(this.currentView); });
        window.addEventListener('offline', () => { this.isOnline = false; offlineIndicator.classList.remove('hidden'); });
    }

    /* ASK THE SERVER, rather than looking for a token in storage.
     *
     * This used to gate on `localStorage.hmeme_token` being present, which
     * made the stored copy load-bearing. The session cookie is what actually
     * carries a session across a page load - it is `HttpOnly`, it is sent
     * automatically, and it is the only thing an `<img>` can present - so the
     * honest question is "does the server still know me", and `/auth/me`
     * answers it.
     *
     * It is also more correct than what it replaces: a token that had expired
     * still looked like a session to the old check, so the app drew itself and
     * then failed on its first real request. */
    async checkAuth() {
        try {
            const user = await api.getMe();
            this.currentUser = user;
            this.isAuthenticated = true;
            const loc = this.getLocale();
            await api.loadTranslations(loc);
            this.applyLocaleLang(loc);
            this.showMainApp();
        } catch (error) {
            // A 401 has already sent the browser to HMC (handleSessionExpired).
            // 403 from `/auth/me` is "signed in to HMC, no grant here": a
            // DIFFERENT thing from not being signed in at all, and sending that
            // person back to HMC's sign-in would loop. Anything else is the
            // server not answering.
            if (this._leaving) return;
            // Unless the server says `regrant`: the token predates a grant,
            // so one fresh HMC sign-in, after which a real refusal comes
            // back without it (hmkit blocks/governance.md, hmkit#540).
            if (error && error.status === 403 && error.regrant) { this.toHmcLogin(); return; }
            const loc = this.getLocale();
            try { await api.loadTranslations(loc); this.applyLocaleLang(loc); } catch (e) { /* English stands */ }
            this.showNoAccess(error && error.status === 403 ? 'grant' : 'unreachable');
        }
    }

    /* The current locale, migration-safe (see `migrateStorageNamespace`):
     * this can run before that migration has, on a deployment upgraded from
     * before it existed. */
    getLocale() {
        try {
            // OLD_HMEDIA_/OLD_PRE_RENAME_ come from base.js (a classic script's
            // top-level `var` is visible to every script after it) - see
            // its comment for why a variable, never a literal, is the
            // argument here.
            return localStorage.getItem(hmKey('locale'))
                || localStorage.getItem(OLD_HMEDIA_ + 'locale')
                || localStorage.getItem(OLD_PRE_RENAME_ + 'locale')
                || 'en';
        } catch (e) { return 'en'; }
    }

    /* HMC SIGNS PEOPLE IN (hmedia#281). This app has no sign-in form and no
     * credential of its own: a person without a session is sent to HMC's
     * sign-in with the page they were on as `next`, and HMC sends them back.
     * `/_hmc/` is HMC's own prefix (hmkit contract/spec.md §2 rule 2), the one
     * root-relative URL a mounted app may use, never put through HM_BASE.
     *
     * One redirect per ten seconds. If HMC says "signed in" and this app says
     * "401" (a key or audience that does not match), the browser would bounce
     * between the two for ever; the second time round the person is told
     * instead. */
    toHmcLogin() {
        if (this._leaving) return;
        this._leaving = true;
        let recent = false;
        try {
            const at = parseInt(sessionStorage.getItem(hmKey('hmc_login_at')) || '0', 10);
            recent = Date.now() - at < 10000;
            if (!recent) sessionStorage.setItem(hmKey('hmc_login_at'), String(Date.now()));
        } catch (e) { /* private mode: no loop guard, as every other app */ }
        if (recent) { this._leaving = false; this.showNoAccess('unreachable'); return; }
        const here = location.pathname + location.search + location.hash;
        location.assign('/_hmc/login?next=' + encodeURIComponent(here));
    }

    /* The one page a person can be stopped on: signed in to HMC with no entry
     * for this app (`grant`), or the server did not answer sensibly
     * (`unreachable`, with a retry). Everything else of the app stays hidden. */
    showNoAccess(kind) {
        document.getElementById('main-app').classList.add('hidden');
        // Drawn now, from the template: it is not in the page the rest of the time.
        if (!document.getElementById('noaccess-screen')) {
            document.getElementById('app').prepend(
                document.getElementById('noaccess-tpl').content.cloneNode(true));
        }
        this.applyTranslations();
        const msg = document.getElementById('noaccess-msg');
        if (msg) msg.textContent = api.t(kind === 'grant' ? 'auth.hmc_no_grant' : 'auth.unreachable');
        const retry = document.getElementById('noaccess-retry');
        if (retry) {
            // style, not the `hidden` class: `.btn` sets its own display and outranks it.
            retry.style.display = kind === 'grant' ? 'none' : '';
            retry.onclick = () => location.reload();
        }
    }

    showMainApp() {
        const stopped = document.getElementById('noaccess-screen');
        if (stopped) stopped.remove();
        document.getElementById('main-app').classList.remove('hidden');
        this.applyTranslations();
        this.paintChrome();
        // A link from HMC (contract 1.8 `resolve`, backend/app/routing.py)
        // names one item: `#meme/<id>`. Opened over the random view, so Back
        // has somewhere to go.
        const linked = /^#meme\/(\d+)$/.exec(location.hash);
        if (linked) { this.currentView = 'random'; this.openMeme(parseInt(linked[1], 10)); return; }
        const album = /^#album\/(\d+)$/.exec(location.hash);
        if (album) { this.openAlbumLink(album[1]); return; }
        // One person (`resolve` of a person uri, docs/architecture.md).
        const person = /^#person\/(\d+)$/.exec(location.hash);
        if (person && this.has('faces')) { this.openPersonLink(parseInt(person[1], 10)); return; }
        this.loadView('random');
    }

    /* Behind the account button: who you are, then the three things that are
     * about YOU rather than about the memes. They were top-level nav items and
     * crowded the one row a phone has.
     *
     * Built on open rather than at sign-in, because `role` can change under you
     * - an admin demoting themselves, or a session that outlived the change -
     * and a menu rendered once keeps offering Administration to somebody the
     * server will refuse. */
    toggleAccountMenu() {
        const menu = document.getElementById('account-menu');
        const btn = document.getElementById('account-btn');
        if (!menu || !btn) return;
        if (!menu.classList.contains('hidden')) return this.closeAccountMenu();
        this.closeToolsMenu();

        const item = (icon, label, action) =>
            `<button class="account-item" role="menuitem" data-action="${action}">` +
            `${(this.icon && this.icon(icon, { size: 18 })) || ''}` +
            `<span>${this.escapeHtml(label)}</span></button>`;

        menu.innerHTML =
            `<div class="account-who">${this.escapeHtml(this.currentUser?.username || '')}</div>` +
            // Account, About, App settings (admins), Reload, Sign out (hmkit 7.04.0
            // blocks/ui.md "Behind the account button"). Describe and Remove dust
            // are the wrench's (toggleToolsMenu). App settings is HMC's page for
            // this deployment, which HMC opens to its admins only.
            item('settings', api.t('nav.account'), 'settings') +
            item('wiki', api.t('nav.about'), 'about') +
            (this.currentUser?.role === 'admin' ? item('settings', api.t('nav.app_settings'), 'app-settings') : '') +
            // RELOAD, and it is here because the gesture that used to do
            // this is gone. Installed there is no address bar and no reload
            // button, so without a control in the app a stale shell has no
            // way back - which has happened twice.
            item('random', api.t('nav.reload'), 'reload') +
            item('logout', api.t('nav.logout'), 'logout');

        menu.querySelectorAll('.account-item').forEach(el => {
            el.addEventListener('click', (e) => {
                e.stopPropagation();
                const what = el.dataset.action;
                this.closeAccountMenu();
                if (what === 'logout') this.handleLogout();
                else if (what === 'app-settings') location.href = '/_hmc/registry/' + encodeURIComponent(HM_APP);
                else if (what === 'reload') {
                    if (window.applog) applog.push('info', 'reload from the menu');
                    location.reload();
                } else this.loadView(what);
            });
        });

        menu.classList.remove('hidden');
        btn.setAttribute('aria-expanded', 'true');
    }

    closeAccountMenu() {
        const menu = document.getElementById('account-menu');
        const btn = document.getElementById('account-btn');
        if (menu) menu.classList.add('hidden');
        if (btn) btn.setAttribute('aria-expanded', 'false');
    }

    /* Sign out is HMC's: a POST to /_hmc/logout ends the hm_access and
     * hm_refresh cookies and HMC answers with its own page. A real form post,
     * not fetch(), so the browser follows the redirect and the cookies go with
     * it. Same-origin and root-relative on purpose (contract/spec.md §2). */
    handleLogout() {
        // Pages and images belong to an account. Two family members share a
        // household iPad, so leaving one person's archive in the cache for the
        // next one to open is a real disclosure, not a tidiness issue.
        const sw = navigator.serviceWorker && navigator.serviceWorker.controller;
        if (sw) sw.postMessage({ type: 'signout' });
        this.isAuthenticated = false;
        this.currentUser = null;
        this._leaving = true;
        const form = document.createElement('form');
        form.method = 'post';
        form.action = '/_hmc/logout';
        form.hidden = true;
        document.body.appendChild(form);
        form.submit();
    }

    handleSessionExpired() {
        // Called by the API client on any 401: the access cookie lasts a few
        // minutes and <hm-bar> renews it, so a 401 that reaches here is a
        // session that really ended. Back to HMC, and HMC returns here.
        this.isAuthenticated = false;
        this.currentUser = null;
        this.toHmcLogin();
    }

    loadView(view, pushState = true) {
        if (!this.isAuthenticated) { this.toHmcLogin(); return; }
        // A deployment WITHOUT Random (HMfoto, hmedia#217) opens on its
        // timeline. Every "go home" in this file says 'random' - the landing
        // view, the end of onboarding, Back to the random card, a stale
        // bookmark - and this is the one place that knows there is none.
        if (view === 'random' && !this.has('random')) view = 'timeline';
        // OPENING Random or the timeline (and its search) starts with the
        // favourites filter OFF (operator, hmtree#96, about this app): a
        // filter left on from last time hid most of the archive with nothing
        // on screen saying why. Coming BACK from a meme is not opening, so the
        // restore paths keep what the person had.
        if ((view === 'random' || view === 'timeline') && view !== this.currentView
                && !this._restore && this._returnRandomId == null) {
            this.timelineFavourite = false;
            // The label buttons are filters like the heart: off on opening.
            this.timelineLabel = null;
            // An album is opened from the timeline, so opening the timeline
            // anew shows the whole archive again; Back from a photo keeps it.
            this._timelineAlbum = null;
            this._timelinePerson = null;
        }
        // A link to one album (openAlbumLink) is the exception, and so is a
        // person opened from the People menu.
        if (this._linkedAlbum && view === 'timeline') { this._timelineAlbum = this._linkedAlbum; }
        this._linkedAlbum = null;
        if (this._linkedPerson && view === 'timeline') { this._timelinePerson = this._linkedPerson; }
        this._linkedPerson = null;
        this.currentView = view;
        this.markActiveView();
        if (pushState) history.pushState({ view }, '', `#${view}`);
        const mainContent = document.getElementById('main-content');
        // The upload screen's paste handler is on the DOCUMENT, so leaving the
        // screen has to take it off: otherwise pasting on the timeline builds
        // a FileList for an input that is no longer in the page, and every
        // view visited since would stack another listener.
        if (this._pasteHandler) {
            document.removeEventListener('paste', this._pasteHandler);
            this._pasteHandler = null;
        }
        mainContent.innerHTML = `<div class="loading">${api.t('common.loading')}</div>`;
        // A new screen starts at its top. Without this, opening a meme from
        // half-way down the timeline drew the detail view already scrolled.
        //
        // UNLESS WE ARE COMING BACK. `goBack` sets `_restore`, and going to
        // the top here would be a scroll the restore then has to undo -
        // visible as a jump, and on a slow page it wins, which is the bug
        // this exists to prevent showing up again in a different costume.
        if (!this._restore) this.toTop();
        // ...and focus goes with it. This is a single-page app: navigating
        // replaces the contents of <main>, so without moving focus a keyboard
        // user is silently returned to the top of the document and a screen
        // reader announces nothing - the page simply changes under them.
        this.announceView(view);
        switch (view) {
            case 'random':
                // Back from an item opened out of this screen re-opens THAT
                // item. Anything else is "back" taking you somewhere new.
                if (this._returnRandomId) {
                    const id = this._returnRandomId;
                    this._returnRandomId = null;
                    api.getMeme(id).then(m => this.showRandom(m))
                                   .catch(() => this.loadRandomMeme());
                } else {
                    this.loadRandomMeme();
                }
                break;
            // 'search' is kept as an ALIAS, not a view. The service worker
            // may hold a cached page pointing at it, and a bookmark outlives a
            // nav button - so it lands on the timeline with the box focused
            // rather than on nothing at all.
            case 'search': this.loadTimeline().then(() => this.toggleSearch(true)); break;
            case 'timeline': this.loadTimeline(); break;
            case 'upload': this.loadUploadForm(); break;
            case 'create': this.loadCreate(); break;
            case 'caption': this.loadCaptionQueue(); break;
            case 'ai': this.loadAiView(); break;
            case 'settings': this.loadSettings(); break;
            case 'about': this.loadAboutView(); break;
            case 'map': this.loadMapView(); break;
            case 'people': this.loadPeopleView(); break;
            case 'bulk': this.loadBulkView(); break;
            case 'corrections': this.loadCorrectionsView(); break;
            case 'meme-detail': this.loadMemeDetail(); break;
            default: if (this.has('random')) this.loadRandomMeme(); else this.loadTimeline();
        }
    }

    /* ---- opening at the top -----------------------------------------
     *
     * Reported as: installed, the random view sometimes opens already scrolled
     * down a couple of lines. That is the browser RESTORING the scroll
     * position of the previous session - `history.scrollRestoration` defaults
     * to `auto`, and a standalone PWA relaunches into the same history entry
     * it was closed on, so it faithfully puts you back where you were in a
     * meme you are never going to see again (the next one is random).
     *
     * Two halves, and both are needed. `scrollRestoration = 'manual'` in
     * `init()` stops the browser doing it. This scrolls to the top after the
     * render - twice, because the restore can land AFTER the first paint:
     * once now, and once on the next frame, when the card has a height. It is
     * `'auto'` behaviour rather than smooth, since an app opening with a
     * visible animated scroll looks like a bug of its own.
     */
    toTop() {
        try {
            window.scrollTo(0, 0);
            requestAnimationFrame(() => window.scrollTo(0, 0));
        } catch (e) { /* nothing to scroll */ }
    }

    /* ---- reading preferences ------------------------------------------
     *
     * **These are the OPT-IN half of accessibility, and it is the smaller
     * half.** Everything that is correctness - focus moving with the view, a
     * visible focus ring, accessible names, the document language, contrast -
     * is on for everybody and always was going to be: an app that is only
     * usable once you have found a switch is not usable by the person who
     * needs the switch, because finding it is the thing they cannot do.
     *
     * What belongs here is preference: how big the text is, whether the focus
     * ring shows for a mouse as well as a keyboard, whether things move.
     * Those trade off against each other and against screen space, and there
     * is no correct answer to apply on somebody's behalf.
     *
     * Kept per device rather than per account, like the theme and the column
     * count: it is a statement about this screen and these eyes, and the same
     * person on a laptop and a phone wants different answers.
     */
    getAccessPrefs() {
        const read = (k, d) => {
            try { return localStorage.getItem(k) || d; } catch (e) { return d; }
        };
        return {
            textScale: read(hmKey('text_scale'), '100'),
            focusAlways: read(hmKey('focus_always'), '0') === '1',
            reduceMotion: read(hmKey('reduce_motion'), '0') === '1',
        };
    }

    setAccessPref(key, value) {
        try { localStorage.setItem(key, String(value)); } catch (e) { /* private mode */ }
        this.applyAccessPrefs();
    }

    /* The three text-size buttons used to call `setAccessPref` AND
     * `loadSettings` from two chained statements in one `onclick` - a
     * delegated handler is one method name, so this is that pair, kept
     * together. `loadSettings` redraws the row so `aria-pressed` moves to
     * whichever button was just chosen. */
    setTextScale(key, value) {
        this.setAccessPref(key, value);
        this.loadSettings();
    }

    applyAccessPrefs() {
        const p = this.getAccessPrefs();
        const root = document.documentElement;
        root.setAttribute('data-text-scale', p.textScale);
        // Attributes rather than classes, and REMOVED rather than set to a
        // falsy value: `[data-focus-always]` in CSS is true for `="0"` too.
        if (p.focusAlways) root.setAttribute('data-focus-always', '');
        else root.removeAttribute('data-focus-always');
        if (p.reduceMotion) root.setAttribute('data-reduce-motion', '');
        else root.removeAttribute('data-reduce-motion');
    }

    /* The OS setting still wins where it is set: this only ever ADDS the
     * preference, never removes it. Somebody who has asked their phone for
     * less motion has already answered this question. */
    prefersReducedMotion() {
        if (this.getAccessPrefs().reduceMotion) return true;
        return !!(window.matchMedia
                  && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
    }

    /* ---- telling somebody the screen changed --------------------------
     *
     * Two things, and they are not the same job. FOCUS goes to <main> so the
     * next Tab starts inside the new screen rather than back at the top bar;
     * the LIVE REGION says which screen it is, because moving focus to a
     * container announces the container, not the change.
     *
     * `preventScroll`, or the browser scrolls the focused element into view
     * and undoes `toTop()` a frame later.
     */
    announceView(view) {
        const main = document.getElementById('main-content');
        // NOT ON THE FIRST SCREEN. Focus management is for a NAVIGATION - it
        // puts you where the thing you just asked for is. On the first render
        // nobody has navigated, and moving focus into <main> there skips the
        // whole top of the document: the skip link is first in the DOM, so a
        // keyboard user who has just loaded the app can no longer reach it
        // going forwards. Found by the harness pressing a real Tab.
        if (main && this._viewsShown) {
            try { main.focus({ preventScroll: true }); } catch (e) { main.focus(); }
        }
        this._viewsShown = (this._viewsShown || 0) + 1;
        const say = document.getElementById('view-announce');
        if (!say) return;
        const name = api.t(`nav.${view}`);
        // Cleared first: setting a live region to the text it already holds
        // announces nothing, and going to the timeline twice is a real thing
        // to do.
        say.textContent = '';
        setTimeout(() => { say.textContent = name && !name.startsWith('nav.') ? name : view; }, 60);
    }

    /* The document's language follows the interface language.
     *
     * A screen reader picks its VOICE from `<html lang>`, so a Russian
     * interface announced as `lang="en"` is read out letter by letter in an
     * English voice - which is not a small thing when half this household's
     * memes are Russian. */
    applyLocaleLang(locale) {
        try { document.documentElement.lang = formatLocale(locale); } catch (e) {}
    }

    formatCount(value) {
        return new Intl.NumberFormat(formatLocale(api.locale)).format(value);
    }

    /* ---- one at a time, and a way back ------------------------------
     *
     * `_randomTrail` is the items this session has been shown, oldest first.
     * Asked for as: the random screen needs a previous button - and it is not
     * a nicety. The whole point of the screen is that it hands you something
     * you were not looking for, so the ONE thing you cannot afford is losing
     * it by pressing "another" a beat too early: there is no search that will
     * find it again, because you never knew what it was.
     *
     * The trail is in memory and not in localStorage on purpose. It is about
     * this sitting; a Previous button that walks back into what you were
     * shown last Tuesday is a history, which is a different feature and one
     * nobody asked for.
     */
    async loadRandomMeme() {
        try {
            if (!this.isOnline) {
                document.getElementById('main-content').innerHTML =
                    `<div class="error">${api.t('common.error')}: ${api.t('offline')}</div>`;
                return;
            }
            const favourite = this.favouriteOnly();
            const meme = await api.getRandomMeme({ favourite, lang: this.langFilter() });
            if (!meme.id && favourite) {
                // Favourites only, and there are none: say so, and offer the
                // way out on the same screen, not "upload some" - the archive
                // is not empty, the filter is (hmedia#126).
                document.getElementById('main-content').innerHTML =
                    `<div class="empty-state"><h2>${api.t('random.no_favourites')}</h2>
                        <button class="btn btn-primary" data-on-click="toggleFavouriteFilter">${api.t('timeline.all')}</button></div>`;
                return;
            }
            if (!meme.id) {
                document.getElementById('main-content').innerHTML = `<div class="empty-state"><h2>${api.t('empty.no_memes')}</h2><p>${api.t('empty.upload_some')}</p><button class="btn btn-primary" data-on-click="loadView" data-args="${this.dataArgs(['upload'])}">${api.t('nav.upload')}</button></div>`;
                return;
            }
            this._randomTrail = this._randomTrail || [];
            // A REPEAT DOES NOT GROW THE TRAIL. The server picks at random
            // over a small archive, so the same item comes up twice within a
            // few presses, and pushing it again would make Previous take two
            // presses to move - which reads as a broken button.
            if (this._randomTrail[this._randomTrail.length - 1] !== meme.id) {
                this._randomTrail.push(meme.id);
            }
            this._randomAt = this._randomTrail.length - 1;
            this.showRandom(meme);
        } catch (error) {
            document.getElementById('main-content').innerHTML =
                `<div class="error">${api.t('common.error')}: ${error.message}</div>`;
        }
    }

    /* Step back along the trail. Fetched by id rather than kept as an object:
     * the heart may have been pressed on it in between, and showing a stale
     * copy is how a toggle appears to un-toggle itself. */
    async randomPrevious() {
        const trail = this._randomTrail || [];
        if (this._randomAt == null || this._randomAt < 1) return;
        try {
            const meme = await api.getMeme(trail[this._randomAt - 1]);
            this._randomAt -= 1;
            this.showRandom(meme);
        } catch (e) {
            // Gone - deleted while we were looking at something else. Drop it
            // from the trail and try the one before, rather than leaving a
            // button that fails silently every time it is pressed.
            trail.splice(this._randomAt - 1, 1);
            this._randomAt = Math.max(0, this._randomAt - 1);
            if (this._randomAt >= 1) return this.randomPrevious();
            this.flash(api.t('random.gone'), 'error');
        }
    }

    /* Draw ONE item in the random view. Also what `goBack` lands on, which is
     * the other half of the report: back from an item you opened out of the
     * random screen used to hand you a DIFFERENT random item. */
    showRandom(meme) {
        const at = this._randomAt || 0;
        this.currentMemeId = meme.id;
        document.getElementById('main-content').innerHTML =
            `<div class="random-view">${this.renderMemeCard(meme, { size: 'display' })}
                <div class="random-nav">
                    <!-- THREE COLUMNS, so the dice stays dead centre however
                         wide each side is: RU/EN and back on the left, the
                         heart on the right (hmedia#126, #132). -->
                    <div class="random-side random-side-left">
                        <button class="btn btn-round lang-filter-btn" id="lang-filter-btn" hidden
                                data-on-click="cycleLangFilter"></button>
                        <button class="btn btn-round" id="random-prev" data-on-click="randomPrevious"
                                ${at < 1 ? 'disabled' : ''}
                                title="${api.t('random.previous')}"
                                aria-label="${api.t('random.previous')}"><span aria-hidden="true">👈</span></button>
                    </div>
                    <button class="btn btn-primary btn-round btn-another" data-on-click="loadRandomMeme"
                            title="${api.t('random.another')}"
                            aria-label="${api.t('random.another')}"><span aria-hidden="true">🎲</span></button>
                    <!-- The timeline's heart filter, the SAME setting: one
                         "favourites only" per device, so turning it on in one
                         view is not silently undone by the other (hmedia#126). -->
                    <div class="random-side random-side-right">
                        <button class="btn btn-round" id="fav-filter-btn"
                                aria-pressed="false" data-on-click="toggleFavouriteFilter"></button>
                    </div>
                </div>
            </div>`;
        this.paintFavouriteFilter();
        this.paintLangFilter();
        this.toTop();
    }

    /* ---- the timeline ------------------------------------------------
     *
     * One screen, not two. Search used to be its own nav item with its own
     * grid and its own renderer, which meant two places drew the same cards
     * and only one of them ever got a fix. The box lives at the top of the
     * timeline now, empty means "everything", and typing filters what is
     * already in front of you.
     */

    /* How many memes across. The DEFAULT depends on the width; the CONTROL
     * does not - the same rule as hmtrip's map toggle. Kept per viewer in
     * localStorage because it is a preference about this screen on this
     * device, not about the account.
     *
     * A desktop cycles 1 → 3 → 6 and STARTS AT 1. One wide column is a reading
     * view - a meme is the content, not a thumbnail in a contact sheet - and
     * three was the old default only because three was the smallest offered.
     * The first entry is the default (`getGridCols`), so the order is the
     * decision. A phone keeps 1 → 2; there is no room for a third choice and
     * nothing to choose between. */
    gridSizes() {
        /* THE SET IS A SKIN AXIS (styles/skins.css), read as a token rather
         * than written here, so the density of an archive is declared where
         * the rest of its look is and JavaScript holds no per-profile table.
         * `default` declares neither and gets the values below - which are
         * the memes app as it stands, and the reference has to stay
         * recognisable.
         *
         * The FIRST entry is the default (`getGridCols`), so the order is the
         * decision: `gallery` leads with 2 because two paintings side by side
         * is a hang and six is a contact sheet, `album` leads with 4 because
         * the pictures are the page. A value the app does not offer is
         * dropped rather than trusted - a typo in a token must not put a
         * control into a state it cannot cycle out of. */
        const wide = window.matchMedia('(min-width: 700px)').matches;
        const fallback = wide ? [1, 3, 6] : [1, 2];
        let declared = '';
        try {
            declared = getComputedStyle(document.documentElement)
                .getPropertyValue(wide ? '--grid-cols-wide' : '--grid-cols-narrow');
        } catch (e) { /* nothing to read from */ }
        const cols = (declared || '').trim().split(/[\s,]+/)
            .map(n => parseInt(n, 10))
            .filter(n => Number.isInteger(n) && n >= 1 && n <= 8);
        return cols.length ? cols : fallback;
    }

    /* ---- dividing the timeline up ------------------------------------
     *
     * Asked for as: a day and a month view, on every deployment, with a
     * switch in administration. So there are two settings and they are not
     * the same setting - the deployment's DEFAULT (an admin decides how this
     * archive opens, because a photo library is a diary and a meme feed
     * is a stream) and the reader's own choice, kept per device, which wins.
     * Same rule as the column count and hmtrip's map toggle: what the
     * deployment decides is the default, not the control.
     */
    groupings() { return ['none', 'day', 'month']; }

    getGrouping() {
        try {
            const stored = localStorage.getItem(hmKey('grouping'));
            if (this.groupings().includes(stored)) return stored;
        } catch (e) { /* private mode */ }
        return this.groupings().includes(this.groupingDefault)
            ? this.groupingDefault : 'none';
    }

    setGrouping(value) {
        if (!this.groupings().includes(value)) return;
        try { localStorage.setItem(hmKey('grouping'), value); } catch (e) {}
        this.paintGroupingButton();
        // A REDRAW, not a re-request. The grouping is a way of laying out the
        // rows already in hand, but the ORDER has to change with it - a list
        // ordered by upload and grouped by capture repeats the same day every
        // few cards - so the list does restart. That is why this is a button
        // and not a live toggle over the existing grid.
        this.restartTimeline(this.timelineQuery || '');
    }

    cycleGrouping() {
        const all = this.groupings();
        this.setGrouping(all[(all.indexOf(this.getGrouping()) + 1) % all.length]);
    }

    paintGroupingButton() {
        const btn = document.getElementById('grouping-btn');
        if (!btn) return;
        const now = this.getGrouping();
        const glyph = btn.classList.contains('btn-icon') && this.icon && this.icon('headings');
        if (glyph) btn.innerHTML = glyph; else btn.textContent = api.t(`grouping.${now}`);
        const label = api.t('grouping.button').replace('{what}', api.t(`grouping.${now}`));
        btn.title = label;
        btn.setAttribute('aria-label', label);
        btn.setAttribute('aria-pressed', String(now !== 'none'));
    }

    /* NEWEST FIRST OR OLDEST FIRST (6.42.0). Kept per viewer, in localStorage
     * like the grouping beside it, and wrapped: private mode throws on access.
     * `desc` is the default - a library is read from now backwards. */
    getOrder() {
        try {
            const stored = localStorage.getItem(hmKey('order'));
            if (stored === 'asc' || stored === 'desc') return stored;
        } catch (e) { /* private mode */ }
        return 'desc';
    }

    setOrder(value) {
        if (value !== 'asc' && value !== 'desc') return;
        try { localStorage.setItem(hmKey('order'), value); } catch (e) {}
        // A RESTART, not a reorder in place: the cursor held is a position in
        // the other direction, and the server would refuse to carry on from it.
        this.restartTimeline(this.timelineQuery || '');
    }

    toggleOrder() {
        this.setOrder(this.getOrder() === 'desc' ? 'asc' : 'desc');
    }

    paintOrderButton() {
        const btn = document.getElementById('order-btn');
        if (!btn) return;
        const now = this.getOrder();
        /* The arrow is drawn here, not taken from the shared icon set: that
           file is vendored byte-identical from hmkit and has no sort arrow
           yet. Same box and `currentColor` as every glyph in it. */
        const path = now === 'desc'
            ? 'M20 12l-1.41-1.41L13 16.17V4h-2v12.17l-5.58-5.59L4 12l8 8 8-8z'
            : 'M4 12l1.41 1.41L11 7.83V20h2V7.83l5.58 5.59L20 12l-8-8-8 8z';
        btn.innerHTML = `<svg class="ic" viewBox="0 0 24 24" width="20" height="20" fill="currentColor"`
            + ` aria-hidden="true" focusable="false"><path d="${path}"/></svg>`;
        const label = api.t(now === 'desc' ? 'timeline.order_newest' : 'timeline.order_oldest');
        btn.title = label;
        btn.setAttribute('aria-label', label);
        // A search ranks and an album has its own order: the button would
        // promise a direction the list does not have.
        const fixed = !!(this.timelineQuery || this._timelineAlbum);
        btn.disabled = fixed;
    }

    /* The heading a card belongs under, and the key that groups them.
     *
     * `taken` is the EXIF or post date where there is one and the upload date
     * where there is not - the same expression the server orders and counts
     * by (`app/api/memes.py`, TAKEN). Two definitions of "when" is how a month
     * heading ends up over a card from a different month. */
    takenOf(meme) {
        return meme.file_created_at || meme.uploaded_at || '';
    }

    groupKeyOf(meme, mode) {
        const taken = this.takenOf(meme);
        if (!taken) return '';
        return mode === 'day' ? taken.slice(0, 10) : taken.slice(0, 7);
    }

    groupLabelOf(key, mode) {
        if (!key) return api.t('grouping.undated');
        // A BARE YEAR IS A KEY TOO, since the scrubber's stops are years.
        // Without this, `new Date(Date.UTC(2026, NaN, 1))` is an Invalid Date
        // and the flash after a jump says "Invalid Date".
        if (key.length === 4) return key;
        // Built from the key rather than from a Date, because `2026-09` has no
        // day and `new Date('2026-09')` is UTC midnight - which in a western
        // timezone is August, so a month heading would name the month before.
        const [y, m, d] = key.split('-');
        const month = formatWith(new Date(Date.UTC(Number(y), Number(m) - 1, 1)),
            api.locale, { month: 'long', timeZone: 'UTC' });
        return mode === 'day' ? `${Number(d)} ${month} ${y}` : `${month} ${y}`;
    }

    /* ---- the scrubber on the right edge -------------------------------
     *
     * Asked for as: a timeline on the right you can drag with a finger. This
     * is the iOS Photos and Immich control, and the reason it needs a design
     * rather than a scrollbar is that **the list is not all there**. The
     * timeline loads a page at a time, so at any moment the document is a few
     * hundred pixels of a twenty-year archive: a control that mapped its own
     * height onto the document's would be scrubbing through whatever happened
     * to be loaded, which is the top of the list and nothing else.
     *
     * So it does not scroll. It **restarts the list at a month**, using the
     * date window the server takes (`since`/`until`), and it lays its labels
     * out from the histogram - months the archive actually has, in proportion
     * to how much is in each. Dragging through three years of nothing does
     * not take three years of thumb, because those years are not on the
     * strip: a period with nothing in it cannot be scrubbed onto, which also
     * means an empty screen is never something the control can produce.
     *
     * It is DRAWN ONLY WHERE IT EARNS ITS PLACE: two periods is a strip with
     * one thing to choose, and 44px of a phone's narrowest dimension for
     * that is worse than nothing. A search or a filter narrows the archive,
     * so the strip is rebuilt with the same filters - a scrubber counting the
     * whole archive over a filtered timeline points at the wrong places.
     */
    async loadScrubber() {
        const strip = document.getElementById('scrubber');
        if (!strip) return;
        try {
            // ALWAYS BY MONTH, whatever the grouping. The strip is a way
            // through the archive, not a second view of the headings: a day
            // strip over three years is a thousand stops, which is a smear
            // with a thumb on it.
            const r = await api.request(
                '/memes/histogram?by=month' +
                (this.timelineFavourite ? '&favorite=true' : '') +
                (this.timelineLabel ? '&label=' + encodeURIComponent(this.timelineLabel) : '') +
                (this.langFilter() ? '&lang=' + this.langFilter() : ''));
            const months = r.buckets || [];
            if (months.length < 3) { strip.hidden = true; return; }

            /* YEARS ARE THE STOPS AND MONTHS HANG OFF THEM (operator, #88).
             *
             * A flat list of months is right for two years and useless for
             * ten: thirty stops in 600px is three pixels each, and the labels
             * have to be thinned until most of the strip is unlabelled. Years
             * are what somebody navigates by - "the Spain photos" is a
             * year before it is a month - so the year is the mark and its
             * months are what appears when you are actually in it.
             *
             * THE LABEL RULES ARE THE OTHER HALF OF THE REPORT: a year is
             * shown "only starting from 2 years", and a month only where
             * there are two of them. One of anything is not a choice, and a
             * label over a strip with nothing to choose is furniture.
             */
            const byYear = new Map();
            months.forEach(b => {
                const y = b.key.slice(0, 4);
                if (!byYear.has(y)) byYear.set(y, { key: y, count: 0, months: [] });
                const row = byYear.get(y);
                row.count += b.count;
                row.months.push(b);
            });
            const years = [...byYear.values()];
            this._scrub = months;
            this._scrubYears = years;

            strip.hidden = false;
            strip.setAttribute('aria-hidden', 'false');
            const showYear = years.length >= 2;
            strip.innerHTML = years.map(y => {
                const showMonth = y.months.length >= 2;
                return `<div class="scrub-year" data-year="${y.key}">
                    <button class="scrub-stop scrub-y" data-key="${y.key}"
                        title="${y.key} · ${y.count}"
                        aria-label="${y.key}">${showYear ? `<span>${y.key}</span>` : ''}</button>
                    <div class="scrub-months">${y.months.map(m => `
                        <button class="scrub-stop scrub-m" data-key="${this.escapeHtml(m.key)}"
                            title="${this.escapeHtml(this.groupLabelOf(m.key, 'month'))} · ${m.count}"
                            aria-label="${this.escapeHtml(this.groupLabelOf(m.key, 'month'))}">${
                            showMonth ? `<span>${this.escapeHtml(
                                this.groupLabelOf(m.key, 'month').split(' ')[0].slice(0, 3))}</span>` : ''
                        }</button>`).join('')}</div>
                </div>`;
            }).join('');
            this.bindScrubber(strip, 'month');
        } catch (e) {
            // A strip that cannot load is not worth an error over the thing it
            // points at. The timeline is the content.
            strip.hidden = true;
        }
    }

    bindScrubber(strip, mode) {
        if (strip.dataset.bound === mode) return;
        strip.dataset.bound = mode;
        /* ONE HANDLER FOR MOUSE AND FINGER. Pointer events, so there is no
           second implementation for touch and no chance of the two drifting -
           and `setPointerCapture` so a drag that leaves the strip sideways,
           which is most drags on a phone, keeps reporting. */
        const stopAt = (y) => {
            const stops = [...strip.querySelectorAll('.scrub-stop')];
            if (!stops.length) return null;
            // The stop whose box contains y, or the nearest end. Measured
            // rather than computed from an index, because the stops are laid
            // out by flex and their heights are not equal once the labelled
            // ones carry a word.
            let best = stops[0], bestD = Infinity;
            for (const el of stops) {
                const r = el.getBoundingClientRect();
                const d = y < r.top ? r.top - y : y > r.bottom ? y - r.bottom : 0;
                if (d < bestD) { best = el; bestD = d; }
                if (d === 0) break;
            }
            return best;
        };
        let live = null;
        const show = (el) => {
            if (!el || el === live) return;
            live = el;
            // Dragging onto a year opens its months, so a second, smaller
            // movement lands on one. Without it the months are only reachable
            // by scrolling to the year first, which is the long way round to
            // the control that exists to avoid scrolling.
            const holder = el.closest('.scrub-year');
            if (holder) this.openScrubYear(holder.dataset.year);
            strip.querySelectorAll('.scrub-stop.on').forEach(
                n => n.classList.remove('on'));
            el.classList.add('on');
            // THE LABEL FOLLOWS THE THUMB, because under a finger the strip
            // itself is not visible. Same reason iOS draws one.
            let bub = document.getElementById('scrub-label');
            if (!bub) {
                bub = document.createElement('div');
                bub.id = 'scrub-label';
                bub.className = 'scrub-label';
                document.body.appendChild(bub);
            }
            const r = el.getBoundingClientRect();
            bub.textContent = el.getAttribute('aria-label') || '';
            bub.style.top = `${Math.round(r.top + r.height / 2)}px`;
            bub.hidden = false;
        };
        const done = () => {
            const bub = document.getElementById('scrub-label');
            if (bub) bub.hidden = true;
            if (live) this.jumpTo(live.dataset.key, mode);
            live = null;
        };
        strip.addEventListener('pointerdown', (e) => {
            strip.setPointerCapture(e.pointerId);
            show(stopAt(e.clientY));
            e.preventDefault();
        });
        strip.addEventListener('pointermove', (e) => {
            if (!live) return;
            show(stopAt(e.clientY));
        });
        strip.addEventListener('pointerup', done);
        strip.addEventListener('pointercancel', done);
        // AND IT WORKS FROM A KEYBOARD, because it is a row of buttons: each
        // stop is focusable and activating one jumps, with no pointer at all.
        strip.addEventListener('click', (e) => {
            const el = e.target.closest('.scrub-stop');
            if (el) this.jumpTo(el.dataset.key, mode);
        });
    }

    /* WHICH YEAR IS ON SCREEN, so the strip opens that one.
     *
     * "Subbullets as month which are seen when scrolling" - the months of the
     * year you are actually in, not all of them at once. Driven by the topmost
     * CARD rather than by a heading, because headings only exist when the
     * timeline is grouped and this control is drawn either way.
     *
     * Throttled with `requestAnimationFrame`: this runs on scroll, and a
     * `getBoundingClientRect` per card per scroll event is how a smooth list
     * starts to stutter on a phone.
     */
    followScrubber() {
        if (this._scrubTick) return;
        this._scrubTick = requestAnimationFrame(() => {
            this._scrubTick = null;
            const strip = document.getElementById('scrubber');
            if (!strip || strip.hidden) return;
            const cards = document.querySelectorAll('#timeline-grid .meme-card');
            let year = null;
            for (const card of cards) {
                const r = card.getBoundingClientRect();
                if (r.bottom > 0) {
                    year = (card.dataset.taken || '').slice(0, 4);
                    break;
                }
            }
            this.openScrubYear(year);
        });
    }

    openScrubYear(year) {
        const strip = document.getElementById('scrubber');
        if (!strip || !year) return;
        if (strip.dataset.openYear === year) return;
        strip.dataset.openYear = year;
        strip.querySelectorAll('.scrub-year').forEach(el => {
            el.classList.toggle('on', el.dataset.year === year);
        });
    }

    /* Restart the timeline inside one year or month.
     *
     * A WINDOW, NOT A SCROLL. The list is re-requested with `since`/`until`
     * so what comes back is that period - which is what makes this work over
     * an archive that is not loaded, and what makes the first screenful after
     * a jump correct rather than a guess.
     *
     * A YEAR MEANS THE YEAR (operator, #99). This set `until` alone and left
     * `since` null, so the window was open at the bottom: tapping 2026 put
     * the newest month of 2026 at the top and then went on paging backwards
     * through 2025, 2024 and everything before. Reported exactly that way -
     * "clicking on 2026 will call items from September 2026, but not the
     * whole year".
     *
     * A stop names a PERIOD, so BOTH bounds come from it and they are the
     * same string. The server already compares these as text against the ISO
     * column, and `until + "~"` is already inclusive of the whole named year
     * or month (`app/api/memes.py`), so `since=2026` / `until=2026` is
     * exactly 2026 with no date arithmetic and no second code path for "is
     * this a year or a month". Narrowing to September is then a second,
     * explicit tap on a month stop, which is what the report asked for.
     *
     * IT IS A WINDOW, SO THERE HAS TO BE A WAY OUT OF IT. `clearJump` existed
     * with no caller for as long as the window was open-ended, because an
     * open-ended window needs no escape - you could always keep scrolling.
     * Closing it at the bottom is what makes the chip below the bar
     * load-bearing rather than decoration: without it, a tap on a year is a
     * filter a reader cannot remove.
     */
    jumpTo(key, mode) {
        if (!key) return;
        this._timelineSince = key;
        this._timelineUntil = key;
        this.toTop();
        this.restartTimeline(this.timelineQuery || '');
        this.paintJump();
        this.markScrubStop(key);
        this.flash(this.groupLabelOf(key, mode));
    }

    /* Out of the window and back to the whole archive. */
    clearJump() {
        this._timelineSince = null;
        this._timelineUntil = null;
        this._timelineAlbum = null;
        this._timelinePerson = null;
        this.paintJump();
        this.markScrubStop(null);
        this.restartTimeline(this.timelineQuery || '');
    }

    /* WHICH PERIOD IS BEING SHOWN, and the way out of it.
     *
     * Named rather than implied. A bounded list looks exactly like an archive
     * that has run out - the loader says the archive has run out either way - so
     * without this a reader who tapped a year has no way to tell a window
     * from the end of the world, and no way back. The chip carries the period
     * in words and a button that clears it.
     */
    paintJump() {
        const bar = document.getElementById('timeline-jump');
        if (!bar) return;
        const key = this._timelineUntil;
        const album = this._timelineAlbum;
        const person = this._timelinePerson;
        this.paintAlbumsRow();
        const strip = document.getElementById('scrubber');
        if (strip && album) strip.hidden = true;
        bar.hidden = !key && !album && !person;
        if (bar.hidden) { bar.innerHTML = ''; return; }
        if (person && !album) { bar.innerHTML = this.personBar(person); return; }
        const what = album ? album.title : this.groupLabelOf(key, 'month');
        // An album is renamed and deleted where it is named (hmedia#262).
        const edit = album ? `
            <button class="btn btn-sm" id="album-rename-btn" data-on-click="renameAlbum">${
                this.escapeHtml(api.t('albums.rename'))}</button>
            <button class="btn btn-sm btn-danger" id="album-delete-btn" data-on-click="deleteAlbum">${
                this.escapeHtml(api.t('albums.delete'))}</button>` : '';
        bar.innerHTML = `
            <span class="jump-what">${this.escapeHtml(
                api.t('timeline.window').replace('{what}', what))}</span>
            <button class="btn btn-sm" data-on-click="clearJump">${
                this.escapeHtml(api.t('timeline.window_clear'))}</button>${edit}`;
    }

    /* ---- people (faces, docs/architecture.md) ---------------------------
     *
     * The People menu is a grid of faces with a name field under each, as in
     * iOS Photos and Immich: named people first, then the ones the machine
     * grouped and nobody has named, each by how many photos they are in.
     * Typing a name is the whole act of naming; the field saves on change.
     * Tapping a face opens the TIMELINE filtered to that person, with its
     * dates and headings, rather than a second kind of grid.
     *
     * Two people may share a name, so a name already used is not merged
     * silently: the server reports it and the person is asked.
     *
     * Every name field offers the names already given, narrowed as one types
     * (hmedia#264): picking one is how a second group of the same person is
     * named, and the merge question follows. A <datalist>, as the album
     * field's, so the browser's own suggestion list does the narrowing.
     */
    faceSrc(faceId) {
        return `${HM_BASE}/api/faces/${encodeURIComponent(faceId)}/crop`;
    }

    peopleNames() {
        const names = new Map();
        for (const p of this._people || []) {
            const n = (p.name || '').trim();
            if (n && !names.has(n.toLocaleLowerCase())) names.set(n.toLocaleLowerCase(), n);
        }
        return [...names.values()].sort((a, b) => a.localeCompare(b));
    }

    peopleDatalist() {
        return `<datalist id="people-names">${this.peopleNames().map(n =>
            `<option value="${this.escapeHtml(n)}"></option>`).join('')}</datalist>`;
    }

    paintPeopleNames() {
        const list = document.getElementById('people-names');
        if (list) list.outerHTML = this.peopleDatalist();
    }

    async loadPeopleView() {
        const main = document.getElementById('main-content');
        main.innerHTML = `<div class="people-view"><p class="muted">${
            this.escapeHtml(api.t('timeline.loading'))}</p></div>`;
        let menu, st;
        try {
            [menu, st] = await Promise.all([api.request('/faces/people'),
                                            api.request('/faces/status')]);
        } catch (e) {
            main.innerHTML = `<div class="error">${this.escapeHtml(e.message)}</div>`;
            return;
        }
        if (this.currentView !== 'people') return;
        this._people = menu.people;
        const scanning = st.running && st.total
            ? `<p class="muted">${this.escapeHtml(api.t('people.scanning')
                .replace('{done}', st.done).replace('{total}', st.total))}</p>` : '';
        const tiles = menu.people.map(p => `
            <div class="person-tile">
                <button type="button" class="person-face" data-on-click="openPerson"
                        data-args="${this.dataArgs([p.id])}"
                        aria-label="${this.escapeHtml(p.name || api.t('people.unnamed'))}">
                    ${p.cover_face_id ? `<img src="${this.faceSrc(p.cover_face_id)}" alt="" loading="lazy">` : ''}
                </button>
                <input class="person-name" type="text" maxlength="120" autocomplete="off"
                       list="people-names" value="${this.escapeHtml(p.name)}"
                       placeholder="${this.escapeHtml(api.t('people.unnamed'))}"
                       aria-label="${this.escapeHtml(api.t('people.name'))}"
                       data-on-change="renamePerson" data-args="${this.dataArgs([p.id, {__from: 'value'}])}">
                <span class="person-count">${this.escapeHtml(this.formatCount(p.photo_count))}</span>
            </div>`).join('');
        main.innerHTML = `
            <div class="people-view">
                <h2>${this.escapeHtml(api.t('people.title'))}</h2>
                ${scanning}
                ${menu.people.length ? `<div class="people-grid">${tiles}</div>`
                    : `<p class="muted">${this.escapeHtml(api.t('people.empty'))}</p>`}
                ${this.peopleDatalist()}
            </div>`;
    }

    openPerson(id) {
        const p = (this._people || []).find(x => x.id === id) || { id, name: '' };
        this._linkedPerson = { id: p.id, name: p.name };
        this._timelineSince = null;
        this._timelineUntil = null;
        this.loadView('timeline');
    }

    async openPersonLink(id) {
        let menu = null;
        try { menu = await api.request('/faces/people'); } catch (e) { menu = null; }
        this._people = menu ? menu.people : [];
        if (!this._people.some(p => p.id === id)) { this.loadView('timeline'); return; }
        this.openPerson(id);
    }

    async renamePerson(id, value) {
        const name = (value || '').trim();
        let r;
        try {
            r = await api.request(`/faces/people/${id}/name`,
                                  { method: 'PUT', body: JSON.stringify({ name }) });
        } catch (e) { this.flash(e.message); return; }
        const mine = (this._people || []).find(x => x.id === id);
        if (mine) mine.name = r.name;
        this.paintPeopleNames();
        if (this._timelinePerson && this._timelinePerson.id === id) this._timelinePerson.name = r.name;
        if (r.same_name && r.same_name.length
                && confirm(api.t('people.merge_q').replace('{name}', r.name))) {
            try {
                await api.request(`/faces/people/${id}/merge`,
                                  { method: 'POST', body: JSON.stringify({ into: r.same_name[0] }) });
            } catch (e) { this.flash(e.message); return; }
            if (this.currentView === 'people') this.loadPeopleView();
            else if (this._timelinePerson) {
                this._timelinePerson = { id: r.same_name[0], name: r.name };
                this.paintJump();
                this.restartTimeline('');
            }
        }
    }

    /* The chip above a person's timeline: their name, editable here too, a
     * way to hide a stranger, and the way back to everything. */
    personBar(person) {
        return `
            ${this.peopleDatalist()}
            <input class="person-name jump-name" type="text" maxlength="120" autocomplete="off"
                   list="people-names" value="${this.escapeHtml(person.name || '')}"
                   placeholder="${this.escapeHtml(api.t('people.unnamed'))}"
                   aria-label="${this.escapeHtml(api.t('people.name'))}"
                   data-on-change="renamePerson" data-args="${this.dataArgs([person.id, {__from: 'value'}])}">
            <button class="btn btn-sm" data-on-click="hidePerson"
                    data-args="${this.dataArgs([person.id])}">${this.escapeHtml(api.t('people.hide'))}</button>
            <button class="btn btn-sm" data-on-click="clearJump">${
                this.escapeHtml(api.t('timeline.window_clear'))}</button>`;
    }

    async hidePerson(id) {
        try {
            await api.request(`/faces/people/${id}/hidden`,
                              { method: 'PUT', body: JSON.stringify({ hidden: true }) });
        } catch (e) { this.flash(e.message); return; }
        this.loadView('people');
    }

    /* Who is in this photo, under it: a chip per person, from a face the
     * machine found or from somebody's own tagging. The chip opens the
     * person; its ✕ says "not in this photo", which the server keeps (the
     * face is never put back with them). Absent where the deployment has no
     * faces. */
    peopleChips(r, memeId, removable) {
        const face = id => (r.faces.find(f => f.person_id === id) || {}).id;
        return r.people.map(p => `
            <span class="person-chip">
                <button type="button" class="chip-open" data-on-click="openPerson"
                        data-args="${this.dataArgs([p.id])}">
                    ${face(p.id) ? `<img src="${this.faceSrc(face(p.id))}" alt="" loading="lazy">` : ''}
                    <span>${this.escapeHtml(p.name || api.t('people.unnamed'))}</span>
                </button>
                ${removable ? `<button type="button" class="chip-x"
                        aria-label="${this.escapeHtml(api.t('people.not_here'))}"
                        title="${this.escapeHtml(api.t('people.not_here'))}"
                        data-on-click="removeFromPhoto" data-args="${this.dataArgs([memeId, p.id])}">✕</button>` : ''}
            </span>`).join('');
    }

    async drawPeopleTags(memeId) {
        if (!this.has('faces')) return;
        let r;
        try { r = await api.request(`/faces/of/${memeId}`); } catch (e) { return; }
        if (this.currentMemeId !== memeId) return;
        const host = document.querySelector('.meme-detail .meme-info');
        if (!host || !r.people.length) return;
        this._photoPeople = r.people;
        const chips = this.peopleChips(r, memeId, !!(this.currentMeme && this.currentMeme.can_edit));
        const div = document.createElement('div');
        div.className = 'people-tags';
        div.setAttribute('aria-label', api.t('people.in_photo'));
        div.innerHTML = chips;
        host.prepend(div);
    }

    /* The same names over the full-screen viewer, at the bottom where the
     * thumb is, as Photos shows them. Opening one leaves the viewer for the
     * person's timeline; "not in this photo" is on the details screen, where
     * a correction is a deliberate act rather than a stray tap on a swipe. */
    async drawViewerPeople(dlg, memeId) {
        if (!this.has('faces')) return;
        let r;
        try { r = await api.request(`/faces/of/${memeId}`); } catch (e) { return; }
        if (!dlg.open || !r.people.length) return;
        const div = document.createElement('div');
        div.className = 'viewer-people people-tags';
        div.setAttribute('aria-label', api.t('people.in_photo'));
        div.innerHTML = this.peopleChips(r, memeId, false);
        div.addEventListener('click', () => this.closeViewer(), true);
        dlg.appendChild(div);
    }

    async removeFromPhoto(memeId, personId) {
        const keep = (this._photoPeople || []).filter(p => p.id !== personId).map(p => ({ person_id: p.id }));
        try {
            await api.request(`/people/appearances/${memeId}`,
                              { method: 'PUT', body: JSON.stringify(keep) });
        } catch (e) { this.flash(e.message); return; }
        document.querySelectorAll('.meme-detail .people-tags').forEach(el => el.remove());
        this.drawPeopleTags(memeId);
    }

    /* ---- albums (hmedia#233 step B) ----------------------------------
     *
     * An album is the timeline in another order, not a screen of its own: the
     * same grid, cards, selection and Back, with the chapter names where the
     * date headings would be. The server puts the photos in order and says
     * which chapter starts at each, so a heading lands on the same photo the
     * phones and HMC show (`collections._shown`).
     *
     * Covers, newest album first, in one row that scrolls sideways inside
     * itself: the page never does (hmkit blocks/ui.md, 375px).
     */
    async loadAlbumsRow() {
        this._albums = [];
        this.paintAlbumsRow();
        if (!this.has('collections')) return;
        try {
            const r = await api.request('/hm/collections?limit=50');
            this._albums = (r.items || []).filter(a => a.count > 0);
        } catch (e) {
            // A row that cannot load is not worth an error over the timeline.
            this._albums = [];
        }
        this.paintAlbumsRow();
    }

    paintAlbumsRow() {
        const row = document.getElementById('albums-row');
        if (!row) return;
        const albums = this._albums || [];
        row.hidden = !albums.length || !!this._timelineAlbum
            || !!this._timelineUntil || !!this.timelineQuery;
        if (row.hidden) { row.innerHTML = ''; return; }
        row.setAttribute('aria-label', api.t('albums.title'));
        row.innerHTML = albums.map(a => `
            <button type="button" class="album-tile" data-on-click="openAlbum"
                    data-args='${this.escapeHtml(JSON.stringify([a.id]))}'>
                <img src="${HM_BASE}/${this.escapeHtml(a.cover || '')}" alt="" loading="lazy">
                <span class="album-title">${this.escapeHtml(a.title)}</span>
                <span class="album-count">${this.escapeHtml(this.formatCount(a.count))}</span>
            </button>`).join('');
    }

    openAlbum(id) {
        const album = (this._albums || []).find(a => a.id === String(id));
        if (album) this.showAlbum(album);
    }

    /* A link names one album: `#album/<id>`, which is what `resolve` answers
     * for a collection uri, so HMC's /_hmc/open lands here (HMCrunchy's "Open
     * the album" after Publish). Read by id, not from the covers row: that row
     * shows the newest fifty and the link may be to an older one. An album
     * that is gone or empty for this reader opens the plain timeline. Away
     * from the timeline, loadView would clear the album on the way in, so it
     * is handed over in `_linkedAlbum` instead. */
    async openAlbumLink(id) {
        let album = null;
        try { album = await api.request(`/hm/collections/${encodeURIComponent(id)}`); } catch (e) { album = null; }
        if (!album || !album.count) { this.loadView('timeline', false); return; }
        if (this.currentView === 'timeline') { this.showAlbum(album); return; }
        this._linkedAlbum = { id: album.id, title: album.title };
        this._timelineSince = null;
        this._timelineUntil = null;
        this.loadView('timeline', false);
    }

    showAlbum(album) {
        this._timelineAlbum = { id: album.id, title: album.title };
        this._timelineSince = null;
        this._timelineUntil = null;
        this.markScrubStop(null);
        this.toTop();
        this.restartTimeline('');
        this.paintJump();
    }

    /* ---- albums made and edited by hand (hmedia#262) -----------------
     *
     * The same routes the views declare, so the web and the phones edit an
     * album one way. Rename and reorder read the album first and send its
     * revision as If-Match: an album changed in between is refused (412) and
     * reloaded, never overwritten. The server keeps every photo this reader
     * cannot see where it was, and only the owner or an admin may change an
     * album; a 403 says so in words.
     */
    albumError(e) {
        this.flash(e && e.status === 403 ? api.t('albums.not_yours') : ((e && e.message) || api.t('bulk.failed')),
                   'error');
    }

    async renameAlbum() {
        const album = this._timelineAlbum;
        if (!album) return;
        const name = prompt(api.t('albums.rename_prompt'), album.title);
        if (name === null || !name.trim() || name.trim() === album.title) return;
        try {
            const path = `/hm/collections/${encodeURIComponent(album.id)}`;
            const { etag } = await api.request(path, { etag: true });
            const got = await api.request(path, {
                method: 'PATCH', headers: { 'If-Match': etag }, body: { title: name.trim() } });
            album.title = got.title;
            this.paintJump();
            this.loadAlbumsRow();
        } catch (e) { this.albumError(e); }
    }

    async deleteAlbum() {
        const album = this._timelineAlbum;
        if (!album) return;
        if (!confirm(api.t('albums.delete_confirm').replace('{name}', album.title))) return;
        try {
            await api.request(`/hm/collections/${encodeURIComponent(album.id)}`, { method: 'DELETE' });
            this.flash(api.t('albums.deleted'), 'ok');
            this.toggleSelectMode(false);
            this.clearJump();
            this.loadAlbumsRow();
        } catch (e) { this.albumError(e); }
    }

    /* The selection in the order it is on the screen, not the order it was
     * tapped: an album filled from a day keeps that day's order. */
    selectedInOrder() {
        const sel = this.selected || new Set();
        return [...document.querySelectorAll('#timeline-grid .meme-card[data-id]')]
            .map(c => Number(c.dataset.id)).filter(id => sel.has(id));
    }

    /* Add to album: an existing album, or a new one named here. */
    async addSelectedToAlbum() {
        const ids = this.selectedInOrder().map(String);
        if (!ids.length) return;
        let albums = [];
        try { albums = (await api.request('/hm/collections?limit=200')).items || []; } catch (e) { albums = []; }
        const dlg = document.createElement('dialog');
        dlg.className = 'modify album-pick';
        dlg.innerHTML = `
            <h3>${this.escapeHtml(api.t('albums.add_title').replace('{n}', String(ids.length)))}</h3>
            <form method="dialog">
              <div class="album-pick-list">${albums.map(a => `
                <button class="btn" value="a:${this.escapeHtml(a.id)}">${this.escapeHtml(a.title)}</button>`).join('')}
              </div>
              <label class="bulkfield">
                <span>${this.escapeHtml(api.t('albums.new_name'))}</span>
                <input name="title" type="text" maxlength="200" autocomplete="off">
              </label>
              <div class="saveBar">
                <button value="new" class="btn btn-primary">${this.escapeHtml(api.t('albums.new'))}</button>
                <button value="cancel" class="btn" formnovalidate>${api.t('common.cancel')}</button>
              </div>
            </form>`;
        document.body.appendChild(dlg);
        dlg.showModal();
        dlg.addEventListener('close', async () => {
            const pick = dlg.returnValue || '';
            const title = (new FormData(dlg.querySelector('form')).get('title') || '').toString().trim();
            dlg.remove();
            try {
                let name;
                if (pick.startsWith('a:')) {
                    const album = albums.find(a => a.id === pick.slice(2));
                    await api.request('/hm/collections/add', { method: 'POST', body: { ids, album: album.id } });
                    name = album.title;
                } else if (pick === 'new' && title) {
                    name = (await api.request('/hm/collections', {
                        method: 'POST', body: { title, items: ids } })).title;
                } else {
                    return;
                }
                this.flash(api.t('albums.added').replace('{name}', name), 'ok');
                this.toggleSelectMode(false);
                this.loadAlbumsRow();
            } catch (e) { this.albumError(e); }
        });
    }

    /* In album: remove the selection, or move it. A move is one PUT of the
     * whole order with the album's revision; a chapter stays on the photo
     * it started at. */
    openInAlbum() {
        const album = this._timelineAlbum;
        if (!album || !this.selectedInOrder().length) return;
        const dlg = document.createElement('dialog');
        dlg.className = 'modify album-pick';
        const b = (v, key, cls = 'btn') =>
            `<button value="${v}" class="${cls}">${this.escapeHtml(api.t(key))}</button>`;
        dlg.innerHTML = `
            <h3>${this.escapeHtml(album.title)}</h3>
            <form method="dialog">
              <div class="album-pick-list">
                ${b('start', 'albums.move_start')}${b('earlier', 'albums.move_earlier')}
                ${b('later', 'albums.move_later')}${b('end', 'albums.move_end')}
                ${b('remove', 'albums.remove', 'btn btn-danger')}
              </div>
              <div class="saveBar">${b('cancel', 'common.cancel')}</div>
            </form>`;
        document.body.appendChild(dlg);
        dlg.showModal();
        dlg.addEventListener('close', () => {
            const how = dlg.returnValue;
            dlg.remove();
            if (how && how !== 'cancel') this.changeAlbum(how);
        });
    }

    async changeAlbum(how) {
        const album = this._timelineAlbum;
        const sel = this.selectedInOrder().map(String);
        try {
            if (how === 'remove') {
                await api.request('/hm/collections/remove', { method: 'POST', body: { ids: sel, album: album.id } });
            } else {
                const path = `/hm/collections/${encodeURIComponent(album.id)}`;
                const { data, etag } = await api.request(path, { etag: true });
                const order = data.items.map(u => u.split('/').pop());
                const chapter = {};
                for (const line of data.chapters || []) {
                    const m = /^(\d+):\s*(.*)$/.exec(line);
                    if (m) chapter[order[Number(m[1]) - 1]] = m[2];
                }
                const items = AlbumOrder.move(order, new Set(sel), how);
                const chapters = items.map((id, n) => (chapter[id] ? `${n + 1}: ${chapter[id]}` : null))
                    .filter(Boolean);
                await api.request(path, {
                    method: 'PUT', headers: { 'If-Match': etag }, body: { title: data.title, items, chapters } });
            }
            this.flash(api.t('albums.changed'), 'ok');
            this.toggleSelectMode(false);
            this.restartTimeline('');
            this.loadAlbumsRow();
        } catch (e) {
            this.albumError(e);
            if (e && e.status === 412) this.restartTimeline('');
        }
    }

    /* The stop that is chosen stays lit, so the strip says where you are.
     *
     * Separate from `.scrub-year.on`, which `openScrubYear` drives off the
     * SCROLL position: one is "the year you are looking at", the other is
     * "the period you asked for", and they are not the same fact. Conflating
     * them made the chosen stop move under a thumb that was only scrolling.
     */
    markScrubStop(key) {
        const strip = document.getElementById('scrubber');
        if (!strip) return;
        strip.querySelectorAll('.scrub-stop.on').forEach(n => n.classList.remove('on'));
        if (!key) return;
        const el = strip.querySelector(`.scrub-stop[data-key="${key}"]`);
        if (el) el.classList.add('on');
        this.openScrubYear(key.slice(0, 4));
    }

    getGridCols() {
        const sizes = this.gridSizes();
        try {
            const stored = parseInt(localStorage.getItem(hmKey('grid_cols')), 10);
            // A PINCH STEPS THROUGH 1..5 (hmedia#179), so a count it left
            // behind is kept even where the button does not offer it.
            if (sizes.includes(stored)
                || (Number.isInteger(stored) && stored >= 1 && stored <= PINCH_MAX)) return stored;
        } catch (e) { /* private mode */ }
        return sizes[0];
    }

    /* THE TILE A SKIN ASKS FOR (hmedia#179), read from `--grid-tile` like the
     * column counts are read from `--grid-cols-*`: CSS cannot branch on a
     * token's value, so the grid publishes it as `data-tile`. `bare` is the
     * picture alone, square corners, the heart as a mark over it and the bar
     * gone; `flush` is the card with its bar, square and touching the next
     * one (memes, 6.17.1); anything else is the card as it stands. */
    gridTile() {
        let v = '';
        try {
            v = getComputedStyle(document.documentElement).getPropertyValue('--grid-tile');
        } catch (e) { /* nothing to read from */ }
        v = (v || '').trim();
        return (v === 'bare' || v === 'flush') ? v : 'card';
    }

    setGridCols(cols) {
        try { localStorage.setItem(hmKey('grid_cols'), String(cols)); } catch (e) {}
        const grid = document.getElementById('timeline-grid');
        if (grid) {
            grid.style.setProperty('--cols', cols);
            // The COUNT, as an attribute, because the separator rule below is
            // only right at one-across: `.meme-card + .meme-card` follows DOM
            // order, which is visual order in one column and is a line above
            // the second and third card of every ROW in a grid. Reported as
            // "the memes merge visually", which is a one-column complaint.
            grid.dataset.cols = String(cols);
            grid.dataset.tile = this.gridTile();
        }
        const btn = document.getElementById('grid-size-btn');
        if (btn) {
            btn.textContent = `${cols}`;
            btn.setAttribute('aria-label', api.t('timeline.columns').replace('{n}', cols));
            btn.title = btn.getAttribute('aria-label');
        }
    }

    toggleGridCols() {
        const sizes = this.gridSizes();
        const next = sizes[(sizes.indexOf(this.getGridCols()) + 1) % sizes.length];
        this.setGridCols(next);
    }

    /* ---- selecting several, and doing one thing to them -----------------
     *
     * Reported as: bulk editing should not be a menu item. It should act on
     * what is on the screen, including a search you have just refined - the
     * iOS Photos shape. A nav item opened a second, empty search and asked
     * you to find the same pictures again, which is why it went.
     *
     * SELECTION IS A MODE, not a checkbox on every card. A grid permanently
     * covered in checkboxes is a grid that is harder to look at every day, to
     * make one occasional job easier; the mode is off by default and one tap
     * away, and leaving it is the same tap.
     *
     * WHAT IS SELECTED IS WHAT YOU CAN SEE. `selectAllOnScreen` takes the
     * loaded cards, not "everything matching the query" - the timeline pages,
     * so the second is a number nobody has looked at, and an edit applied to
     * rows a person has not seen is the thing this whole feature has to avoid.
     */
    toggleSelectMode(on = null) {
        // A button wired by `data-on-click` with no `data-args` hands its
        // event in as the first argument (`_delegatedDispatch`), and an event
        // is truthy: Done and the select button set the mode to the event and
        // never left it (hmedia#178). Only a boolean is a decision.
        if (typeof on !== 'boolean') on = null;
        this.selectMode = on === null ? !this.selectMode : on;
        if (!this.selectMode) { this.selected = new Set(); this._pickedGroups = new Set(); }
        const grid = document.getElementById('timeline-grid');
        const bar = document.getElementById('select-bar');
        const btn = document.getElementById('select-btn');
        if (grid) grid.classList.toggle('selecting', this.selectMode);
        if (bar) bar.hidden = !this.selectMode;
        this.measureHeader();
        if (btn) btn.setAttribute('aria-pressed', String(this.selectMode));
        if (!this.selectMode) {
            document.querySelectorAll('.meme-card.picked, .group-head.picked')
                .forEach(c => c.classList.remove('picked'));
        }
        this.paintSelectCount();
    }

    toggleCard(id, card) {
        this.selected = this.selected || new Set();
        this.setPicked(card, !this.selected.has(id));
        this.paintSelectCount();
        this.paintGroupPicks(card.dataset.group);
    }

    /* One card, one state. Everything that picks - a tap, a group, a drag -
     * goes through here, so the Set and the class cannot disagree. */
    setPicked(card, on) {
        const id = Number(card.dataset.id);
        if (!id) return;
        this.selected = this.selected || new Set();
        if (on) { this.selected.add(id); card.classList.add('picked'); }
        else { this.selected.delete(id); card.classList.remove('picked'); }
    }

    /* A GROUP IS TICKED WHEN EVERY LOADED CARD IN IT IS, and not by a flag
     * of its own - unpicking one card of a ticked day has to untick the
     * day, and a flag would have to be told. `_pickedGroups` only remembers
     * which ticks to extend to a page that lands later. */
    paintGroupPicks(onlyKey = null) {
        this._pickedGroups = this._pickedGroups || new Set();
        const heads = onlyKey
            ? document.querySelectorAll(`#timeline-grid .group-head[data-key="${CSS.escape(onlyKey)}"]`)
            : document.querySelectorAll('#timeline-grid .group-head');
        heads.forEach(head => {
            const key = head.dataset.key;
            const cards = document.querySelectorAll(
                `#timeline-grid .meme-card[data-group="${CSS.escape(key)}"]`);
            const all = cards.length > 0 && [...cards].every(c => c.classList.contains('picked'));
            head.classList.toggle('picked', all);
            head.querySelector('.group-pick')?.setAttribute('aria-pressed', String(all));
            if (all) this._pickedGroups.add(key); else this._pickedGroups.delete(key);
        });
    }

    /* TICK A WHOLE DAY OR MONTH (#116).
     *
     * The grid pages, so the group may run on past the last loaded card.
     * Selecting only the loaded part would tick a heading over a day that is
     * half chosen, so it loads on until the next heading appears or the
     * archive ends - those cards are then on the screen, below, which keeps
     * "what is selected is what you can see" true. Bounded: a month of a
     * busy archive can be thousands, and past the bound it says how many it
     * took rather than pretending it took them all. */
    async toggleGroup(key) {
        if (!this.selectMode) return;
        const inGroup = () => [...document.querySelectorAll(
            `#timeline-grid .meme-card[data-group="${CSS.escape(key)}"]`)];
        const head = document.querySelector(
            `#timeline-grid .group-head[data-key="${CSS.escape(key)}"]`);
        if (head && head.classList.contains('picked')) {
            inGroup().forEach(c => this.setPicked(c, false));
            this.paintSelectCount();
            this.paintGroupPicks(key);
            return;
        }
        const state = this.timelineState;
        const open = () => {
            const cards = document.querySelectorAll('#timeline-grid .meme-card[data-group]');
            const last = cards[cards.length - 1];
            return last && last.dataset.group === key;
        };
        let pages = 0;
        while (state && state.hasMore && open() && pages < 25) {
            if (state.loading) { await new Promise(r => setTimeout(r, 100)); continue; }
            await this.loadMoreTimelineMemes();
            pages += 1;
        }
        const cards = inGroup();
        cards.forEach(c => this.setPicked(c, true));
        this.paintSelectCount();
        this.paintGroupPicks(key);
        if (state && state.hasMore && open()) {
            this.flash(api.t('select.group_capped')
                .replace('{n}', String(cards.length))
                .replace('{what}', this.groupLabelOf(key, state.grouping)), 'warn');
        }
    }

    selectAllOnScreen() {
        this.selected = this.selected || new Set();
        document.querySelectorAll('#timeline-grid .meme-card[data-id]')
            .forEach(card => this.setPicked(card, true));
        this.paintSelectCount();
        this.paintGroupPicks();
    }

    paintSelectCount() {
        const n = (this.selected && this.selected.size) || 0;
        const el = document.getElementById('select-count');
        if (el) el.textContent = String(n);
        const modify = document.getElementById('modify-btn');
        if (modify) modify.disabled = n === 0;
        // Albums (hmedia#262): Add to album wherever albums exist, In album
        // only inside one.
        const toAlbum = document.getElementById('select-album-btn');
        if (toAlbum) {
            toAlbum.hidden = !this.has('collections');
            toAlbum.disabled = n === 0;
            toAlbum.textContent = api.t('albums.add');
        }
        const inAlbum = document.getElementById('select-inalbum-btn');
        if (inAlbum) {
            inAlbum.hidden = !this._timelineAlbum;
            inAlbum.disabled = n === 0;
            inAlbum.textContent = api.t('albums.in');
        }
        const del = document.getElementById('select-del-btn');
        if (del) {
            del.disabled = n === 0;
            del.textContent = api.t('select.delete').replace('{n}', String(n));
        }
        const bar = document.getElementById('select-bar');
        if (bar) {
            // BY ID, not by position. This read the first three buttons off
            // the bar, so adding a fourth would have been fine and adding one
            // in the MIDDLE would silently relabel two of them - and the
            // delete button is the one that must never wear another button's
            // word.
            // hmedia#141: these two were found by `[onclick*=...]`, and the
            // strict-CSP change (S4a) renamed every onclick to data-on-click,
            // so they matched nothing and the bar showed two empty buttons.
            const all = document.getElementById('select-all-btn');
            const mod = document.getElementById('modify-btn');
            const done = document.getElementById('select-done-btn');
            if (all) all.textContent = api.t('select.all');
            if (mod) mod.textContent = api.t('select.modify').replace('{n}', String(n));
            if (done) done.textContent = api.t('common.cancel');
            // A longer count can wrap the bar onto a second line.
            this.measureHeader();
        }
    }

    /* DELETE WHAT IS SELECTED, and there is no undo.
     *
     * Two things make this different from the single delete in the detail
     * view, and both are about the quantity:
     *
     *   - the confirmation says the NUMBER, because "are you sure" over a
     *     selection somebody made forty taps ago is a question about a count
     *     they can no longer see;
     *   - the count goes to the SERVER and is checked there, so if the
     *     selection moved between the confirmation and the press - a page
     *     finished loading, another tab changed something - the request
     *     refuses rather than deleting a different set than the one confirmed.
     *
     * The server also decides what may go, per item: an admin may delete
     * anything and anybody else only their own uploads. What it refuses it
     * reports, and this says so - deleting eleven of fourteen and saying
     * "done" is indistinguishable from deleting fourteen.
     */
    async deleteSelected() {
        const ids = [...(this.selected || [])];
        if (!ids.length) return;
        const choice = await this.confirmPhotoDelete(api.t('select.delete_confirm').replace('{n}', String(ids.length)));
        if (choice === null) return;
        try {
            const r = await api.request('/bulk/delete', {
                method: 'POST',
                body: JSON.stringify({ ids, confirm_count: ids.length, device: choice }),
            });
            let msg = api.t('select.deleted').replace('{n}', String(r.deleted));
            if (r.refused) {
                msg += ' ' + api.t('select.delete_refused')
                    .replace('{n}', String(r.refused));
            }
            this.flash(msg, r.refused ? 'warn' : 'ok');
            this.toggleSelectMode(false);
            this.restartTimeline(this.timelineQuery || '');
        } catch (e) {
            this.flash(e.message || api.t('bulk.failed'), 'error');
        }
    }

    /* MODIFY offers the profile's own fields plus the date, and nothing else.
     *
     * Not a general editor: what a person wants to fix across a hundred
     * photos is when they were taken and where - the two things a camera
     * either got wrong or never recorded. Everything else is per-picture and
     * belongs in the detail view.
     *
     * EVERY FIELD KIND, not just `place`/`line`/`number` (hmedia#97,
     * 2026-09-19). The filter used to stop there, which was invisible while
     * `photos` - one `place` field - was the only profile with `bulk`: a
     * `flag` (`own_work`) or a `text` field (`ingredients`, `method`,
     * `provenance`) silently never appeared here, though it always saved
     * fine through `/bulk/attrs` (`attrs.coerce` is generic over every
     * kind - only this sheet was not). `flag` now draws the same
     * leave/yes/no `<select>` the full bulk-editor page
     * (`loadBulkView`) already used; `text` draws the same single-line
     * input as `line` and `number` do here - a bulk-edit sheet is not
     * the place for a four-row textarea, and the full page makes the
     * same call.
     */
    openModify() {
        const ids = [...(this.selected || [])];
        if (!ids.length) return;
        const fields = this.profileFieldList || [];
        const dlg = document.createElement('dialog');
        dlg.className = 'modify';
        dlg.innerHTML = `
            <h3>${api.t('select.modify').replace('{n}', String(ids.length))}</h3>
            <form method="dialog" id="modify-form">
              <label class="bulkfield">
                <span>${api.t('select.when')}</span>
                <div class="date-picker" data-date-picker>
                    <input type="text" data-date-display inputmode="numeric" autocomplete="off"
                        placeholder="dd.mm.yyyy" aria-label="${this.escapeHtml(api.t('select.when'))}">
                    <input type="hidden" name="__when">
                    <button type="button" class="btn" data-date-toggle aria-expanded="false"
                        aria-controls="modify-calendar">${api.t('date.choose')}</button>
                    <div class="date-calendar" id="modify-calendar" data-date-calendar hidden></div>
                </div>
                <span class="muted">${api.t('select.when_note')}</span>
              </label>
              ${(this.labels || []).length ? `
                <label class="bulkfield">
                  <span>${api.t('label.set')}</span>
                  <select name="__label">
                    <option value="">${api.t('bulk.leave')}</option>
                    ${this.labels.map(l => `<option value="${this.escapeAttr(l)}">${
                        this.escapeHtml(this.labelName(l))}</option>`).join('')}
                    <option value="__none">${api.t('label.none')}</option>
                  </select>
                </label>` : ''}
              ${fields.map(f => `
                <label class="bulkfield">
                  <span>${this.escapeHtml(api.t(f.label_key))}</span>
                  ${f.kind === 'flag'
                    ? `<select name="${this.escapeHtml(f.key)}">
                         <option value="">${api.t('bulk.leave')}</option>
                         <option value="true">${api.t('common.yes')}</option>
                         <option value="false">${api.t('common.no')}</option>
                       </select>`
                    : `<input name="${this.escapeHtml(f.key)}"
                              type="${f.kind === 'number' ? 'number' : 'text'}"
                              placeholder="${this.escapeHtml(api.t('bulk.leave'))}">`}
                </label>`).join('')}
              <div class="saveBar">
                <button value="apply" class="btn btn-primary">${api.t('common.save')}</button>
                <button value="cancel" class="btn" formnovalidate>${api.t('common.cancel')}</button>
              </div>
            </form>`;
        document.body.appendChild(dlg);
        mountDatePicker(dlg.querySelector('[data-date-picker]'), {
            lang: () => api.locale,
            invalid: api.t('date.invalid'),
        });
        dlg.showModal();
        dlg.addEventListener('close', async () => {
            const form = dlg.querySelector('#modify-form');
            const apply = dlg.returnValue === 'apply';
            const data = new FormData(form);
            dlg.remove();
            if (!apply) return;
            const attrs = {};
            for (const f of fields) {
                // A flag's `<select>` has no notion of "trim" - its value is
                // already '', 'true' or 'false', and the empty one means
                // leave-alone exactly like every other field here.
                const v = (data.get(f.key) || '').toString().trim();
                if (v) attrs[f.key] = v;
            }
            const when = (data.get('__when') || '').toString().trim();
            const body = { ids };
            if (Object.keys(attrs).length) body.attrs = attrs;
            if (when) body.when = when;
            // The shelf: a label, or "No label" which is "" to the server.
            const label = (data.get('__label') || '').toString();
            if (label) body.label = label === '__none' ? '' : label;
            if (!body.attrs && !body.when && body.label === undefined) {
                this.flash(api.t('bulk.nothing'), 'warn'); return;
            }
            try {
                const r = await api.request('/bulk/attrs', { method: 'POST', body });
                let msg = api.t('bulk.done').replace('{n}', String(r.changed));
                if (r.refused && r.refused.length) {
                    msg += ' ' + api.t('bulk.refused').replace('{keys}', r.refused.join(', '));
                }
                this.flash(msg, r.refused && r.refused.length ? 'warn' : 'ok');
                this.toggleSelectMode(false);
                this.restartTimeline(this.timelineQuery || '');
            } catch (e) {
                this.flash(api.t('bulk.failed'), 'error');
            }
        });
    }

    /* The bar every archive grew up with. */
    fullTimelineBar() {
        return `
            <div class="timeline-bar">
                <input type="search" id="timeline-search" class="timeline-search"
                       placeholder="${api.t('search.placeholder')}"
                       aria-label="${api.t('search.placeholder')}"
                       value="${this.escapeHtml(this.timelineQuery || '')}">
                <button id="grid-size-btn" class="btn btn-icon" data-on-click="toggleGridCols"></button>
                <!-- THE HEART FILTER, beside the size control because both are
                     about what this screen shows rather than about any one
                     meme. A toggle: pressing it again is the way back out. -->
                <button id="fav-filter-btn" class="btn btn-icon"
                        aria-pressed="false" data-on-click="toggleFavouriteFilter"></button>
                ${this.labelButtons()}
                <!-- RU/EN (hmedia#132), beside the heart: both narrow what
                     this screen shows. Memes profile only. -->
                <button id="lang-filter-btn" class="btn btn-icon lang-filter-btn" hidden
                        data-on-click="cycleLangFilter"></button>
                <!-- SELECT, and it lives HERE rather than in the nav.
                     Editing several at once is not a place you navigate to; it
                     is something you do to what is already on the screen - and
                     the screen you want it on is the one you have just
                     narrowed with the search box two controls to the left.
                     A separate menu item would open a second, empty search and
                     ask you to find them again. -->
                <button id="select-btn" class="btn btn-icon" hidden
                        aria-pressed="false" data-on-click="toggleSelectMode"></button>
                <!-- FLAT, BY DAY, OR BY MONTH. A cycle rather than a select,
                     like the column count beside it: three states, and the
                     way out of one is the control that got you into it. It
                     carries the current WORD rather than a glyph, because
                     "day" and "month" are not shapes anybody has learnt. -->
                <button id="grouping-btn" class="btn btn-sm"
                        aria-pressed="false" data-on-click="cycleGrouping"></button>
                <!-- NEWEST FIRST OR OLDEST FIRST: one arrow, pointing the way
                     the list runs. Kept per viewer; disabled while a search
                     or an album decides the order itself. -->
                <button id="order-btn" class="btn btn-icon"
                        data-on-click="toggleOrder"></button>
                ${this.toolsButton()}
            </div>`;
    }

    /* HMFOTO'S BAR (hmedia#217, hmobile#151): four equal icons in one row -
     * search, heart, headings, select - and nothing else. The search field is
     * not drawn until the magnifier is pressed (or there is a query to show):
     * a library is browsed far more often than it is searched, and an empty
     * field was the widest thing in the one row a phone has. The column count
     * went because pinch already does it, and the scrubber because scrolling
     * a photo library is how people move through it - hmobile dropped both. */
    compactTimelineBar() {
        const q = this.timelineQuery || '';
        return `
            <div class="timeline-bar timeline-bar-compact">
                <button id="search-toggle-btn" class="btn btn-icon"
                        aria-controls="timeline-search" aria-expanded="${q ? 'true' : 'false'}"
                        data-on-click="toggleSearch"></button>
                <input type="search" id="timeline-search" class="timeline-search"
                       placeholder="${api.t('search.placeholder')}"
                       aria-label="${api.t('search.placeholder')}"
                       value="${this.escapeHtml(q)}" ${q ? '' : 'hidden'}>
                <button id="fav-filter-btn" class="btn btn-icon"
                        aria-pressed="false" data-on-click="toggleFavouriteFilter"></button>
                <button id="grouping-btn" class="btn btn-icon"
                        aria-pressed="false" data-on-click="cycleGrouping"></button>
                <button id="order-btn" class="btn btn-icon"
                        data-on-click="toggleOrder"></button>
                <button id="select-btn" class="btn btn-icon" hidden
                        aria-pressed="false" data-on-click="toggleSelectMode"></button>
                <!-- ART AND FOOD (6.44.0), after search, heart, headings and
                     select: the shelves hmart and hmfood used to be. -->
                ${this.labelButtons()}
                ${this.toolsButton()}
            </div>`;
    }

    /* ---- the wrench (8.03.0) -----------------------------------------------
     *
     * The LAST icon of the bar, holding the operations a person starts on the
     * archive and nothing else: Describe and Remove dust (
     * "keep only describe and remove the dust in the wrench, bring the rest back
     * as it was before, wrench shall be just last icon in that line"). 8.02.0 had
     * moved every filter, grouping, order, size and select in here too; a filter
     * behind a closed dropdown took two taps and showed only a dot, so they are
     * loose in the bar again, as before. Built on open, like the account menu. */
    toolsButton() {
        return `<div class="tools-wrap">
                    <button id="tools-btn" class="btn btn-icon" aria-haspopup="menu"
                            aria-expanded="false" aria-controls="tools-menu"
                            data-on-click="toggleToolsMenu"></button>
                    <div id="tools-menu" class="account-menu tools-menu hidden" role="menu"></div>
                </div>`;
    }

    paintToolsButton() {
        const btn = document.getElementById('tools-btn');
        if (!btn) return;
        const label = api.t('nav.tools');
        btn.innerHTML = (this.icon && this.icon('tools', { size: 18 })) || this.escapeHtml(label);
        btn.title = label;
        btn.setAttribute('aria-label', label);
    }

    toolsItems() {
        const icon = (name) => (this.icon && this.icon(name, { size: 18 })) || '';
        const items = [{ id: 'caption', icon: icon('edit'), label: api.t('nav.caption') }];
        if (this.has('corrections')) items.push({ id: 'corrections', icon: icon('art'), label: api.t('nav.corrections') });
        return items;
    }

    toggleToolsMenu() {
        const menu = document.getElementById('tools-menu');
        const btn = document.getElementById('tools-btn');
        if (!menu || !btn) return;
        if (!menu.classList.contains('hidden')) return this.closeToolsMenu();
        this.closeAccountMenu();
        menu.innerHTML = this.toolsItems().map(it =>
            `<button class="account-item tools-item" role="menuitem" data-tool="${this.escapeAttr(it.id)}">`
            + `${it.icon}<span>${this.escapeHtml(it.label)}</span></button>`).join('');
        menu.querySelectorAll('.tools-item').forEach(el => {
            el.addEventListener('click', (e) => {
                e.stopPropagation();
                this.closeToolsMenu();
                this.loadView(el.dataset.tool);
            });
        });
        menu.classList.remove('hidden');
        btn.setAttribute('aria-expanded', 'true');
        // Anchored to the wrench's right edge (CSS); pulled back inside the screen
        // when the wrench sits far enough left that it would run off (8.02.0 did).
        menu.style.right = '';
        const r = menu.getBoundingClientRect();
        if (r.left < 8) menu.style.right = `${r.left - 8}px`;
    }

    closeToolsMenu() {
        const menu = document.getElementById('tools-menu');
        const btn = document.getElementById('tools-btn');
        if (menu) menu.classList.add('hidden');
        if (btn) btn.setAttribute('aria-expanded', 'false');
    }

    /* THE LABEL BUTTONS (6.44.0, docs/architecture.md): one per label of the
     * deployment, each a filter like the heart. ONE AT A TIME: pressing Food
     * while Art is lit moves to Food, pressing the lit one shows everything.
     * Nothing is ever on two shelves, so "Art and Food" would always be empty.
     * The timeline and the Places view share the one setting. */
    labelButtons() {
        return (this.labels || []).map(l => `
                <button id="label-${this.escapeAttr(l)}-btn" class="btn btn-icon label-filter-btn"
                        aria-pressed="false" data-on-click="toggleLabelFilter"
                        data-args="${this.dataArgs([l])}"></button>`).join('');
    }

    labelName(l) {
        const key = 'label.' + l;
        const got = api.t(key);
        return got && got !== key ? got : l;
    }

    paintLabelFilter() {
        for (const l of this.labels || []) {
            const btn = document.getElementById(`label-${l}-btn`);
            if (!btn) continue;
            const on = this.timelineLabel === l;
            btn.innerHTML = (this.icon && this.icon(l, { size: 18 })) || this.escapeHtml(this.labelName(l));
            btn.classList.toggle('on', on);
            btn.setAttribute('aria-pressed', String(on));
            const label = on ? api.t('timeline.all')
                : api.t('timeline.label_only').replace('{name}', this.labelName(l));
            btn.setAttribute('aria-label', label);
            btn.title = label;
        }
    }

    toggleLabelFilter(label) {
        if (typeof label !== 'string') return;
        this.timelineLabel = this.timelineLabel === label ? null : label;
        this.paintLabelFilter();
        if (this.currentView === 'map') this.loadMapView();
        else this.restartTimeline(this.timelineQuery || '');
    }

    /* Open the field, or close it - and closing a field with a query in it
     * clears the query, because a filter you can no longer see is the
     * favourites-left-on bug (hmtree#96) in a new place. */
    toggleSearch(open = null) {
        const box = document.getElementById('timeline-search');
        if (!box) return;
        // The delegated click hands its EVENT in, and an event is truthy:
        // the magnifier opened the field and never closed it (the hmedia#178
        // trap, met again in its first harness run). Only a boolean decides.
        if (typeof open !== 'boolean') open = null;
        const show = open === null ? box.hidden : open;
        box.hidden = !show;
        if (show) box.focus();
        else if (box.value) { box.value = ''; this.restartTimeline(''); }
        this.paintSearchToggle();
    }

    paintSearchToggle() {
        const btn = document.getElementById('search-toggle-btn');
        const box = document.getElementById('timeline-search');
        if (!btn || !box) return;
        const open = !box.hidden;
        const label = api.t(open ? 'search.close' : 'search.open');
        btn.innerHTML = (this.icon && this.icon(open ? 'close' : 'search')) || this.escapeHtml(label);
        btn.title = label;
        btn.setAttribute('aria-label', label);
        btn.setAttribute('aria-expanded', String(open));
    }

    async loadTimeline() {
        const mainContent = document.getElementById('main-content');
        if (!this.isOnline) { mainContent.innerHTML = `<div class="error">${api.t('offline')}</div>`; return; }
        // No <h2>Timeline</h2>: the nav already says which view this is, and
        // on a phone the header cost a line of the scarcest dimension there is
        // to repeat a word that was already on screen.
        const compact = this.timelineBar === 'compact';
        mainContent.innerHTML = `
            ${compact ? this.compactTimelineBar() : this.fullTimelineBar()}
            <div id="select-bar" class="selectbar" hidden>
                <span id="select-count" class="pl-count">0</span>
                <button class="btn" id="select-all-btn" data-on-click="selectAllOnScreen"></button>
                <button class="btn btn-primary" id="modify-btn" data-on-click="openModify"></button>
                <button class="btn" id="select-done-btn" data-on-click="toggleSelectMode"></button>
                <button class="btn" id="select-album-btn" data-on-click="addSelectedToAlbum" hidden></button>
                <button class="btn" id="select-inalbum-btn" data-on-click="openInAlbum" hidden></button>
                <!-- DELETE, past a divider and in the destructive colour
                     (operator, 5.1.0). The bulk module's own docstring used to
                     refuse this and the sentence it refused it with is still
                     the danger: putting it behind the same button as "set the
                     year" is how somebody deletes an archive meaning to tidy
                     it. So it is not that button - it is the far end of the
                     bar, past the separator, never the neighbour of the one
                     people press without looking. -->
                <span class="bar-sep" aria-hidden="true"></span>
                <button class="btn btn-danger" id="select-del-btn"
                        data-on-click="deleteSelected"></button>
            </div>
            <!-- WHICH PERIOD THE SCRUBBER PUT US IN, and the way out.
                 Under the bar rather than in it: it is not a control you
                 reach for, it is a statement about what you are looking at
                 that happens to carry a button. Hidden until there is a
                 window, so the ordinary timeline is not a line shorter for a
                 message saying "everything". -->
            <div id="timeline-jump" class="jumpbar" hidden></div>
            <!-- ALBUMS (hmedia#233 step B): hmfoto only, and only over the
                 whole archive. Inside a window, a search or an album it would
                 be a second answer to "what am I looking at". -->
            <nav id="albums-row" class="albums-row" hidden></nav>
            <div id="timeline-grid" class="meme-grid"></div>
            <div id="timeline-loader" class="loading">${api.t('timeline.loading')}</div>
            <!-- THE SCRUBBER, on the right edge. Drawn only where there is
                 enough archive for it to be worth a thumb - see loadScrubber.
                 NO BACKTICKS IN HERE: this comment is inside a template
                 literal, and one backtick closes the string and deletes the
                 app (test_no_backtick_inside_an_html_comment). -->
            ${compact ? '' : '<div id="scrubber" class="scrubber" hidden aria-hidden="true"></div>'}`;

        this.setGridCols(this.getGridCols());
        this.paintSearchToggle();
        this.paintToolsButton();
        this.paintFavouriteFilter();
        this.paintLabelFilter();
        this.paintLangFilter();
        this.paintGroupingButton();
        this.paintOrderButton();
        // The control appears only where the deployment has the module - the
        // routes 404 without it, so a button would be one that cannot work.
        const selBtn = document.getElementById('select-btn');
        if (selBtn) {
            selBtn.hidden = !this.has('bulk');
            // A RADIO TARGET, NOT A PLUS. This drew
            // `add`, and a plus on a screen full of items reads as "put
            // another one in" - the opposite of what it does. The ring is
            // also the shape the cards themselves then wear, so the control
            // and its result say the same thing. Glyph from hmkit 2.5.0
            // rather than drawn here.
            const glyph = (this.icon && this.icon('select')) || '';
            selBtn.innerHTML = glyph || this.escapeHtml(api.t('select.select'));
            selBtn.title = api.t('select.select');
            selBtn.setAttribute('aria-label', api.t('select.select'));
        }
        this.selectMode = false;
        this.selected = new Set();
        this._pickedGroups = new Set();
        this.paintSelectCount();
        this.paintJump();

        const box = document.getElementById('timeline-search');
        let debounce = null;
        box.addEventListener('input', () => {
            clearTimeout(debounce);
            debounce = setTimeout(() => this.restartTimeline(box.value.trim()), 300);
        });
        if (compact) {
            box.addEventListener('keydown', (e) => {
                if (e.key === 'Escape') { e.preventDefault(); this.toggleSearch(false); }
            });
        }

        this.setupHoverPreview();
        this.setupSelectGestures();
        this.setupPinch();
        this.loadScrubber();
        this.loadAlbumsRow();
        if (!this._scrubFollow) {
            this._scrubFollow = () => this.followScrubber();
            // ON THE WINDOW, once, for the life of the app: the grid is
            // replaced on every query and a listener per render is a listener
            // per render for ever. `followScrubber` returns immediately when
            // there is no strip.
            window.addEventListener('scroll', this._scrubFollow, { passive: true });
        }
        await this.restartTimeline(this.timelineQuery || '');
        // ...and if we got here by pressing Back, put the reader back where
        // they were. Called once, and it drives its own loop: the card may be
        // on page four.
        await this.applyRestore();
    }

    /* A new query is a new list, not a filter over the old one - so the state
     * is replaced rather than mutated, and every in-flight page from the
     * previous query is discarded by its generation number. Without that, a
     * slow page 3 of "cat" arrives after page 1 of "dog" and appends cats to a
     * list of dogs. */
    /* ---- browsing by year, and where it went ---------------------------
     *
     * THERE WAS A SECOND YEAR CONTROL HERE AND IT HAD BEEN DEAD SINCE 5.3.0.
     * `loadYears` drew a strip of year chips into `#timeline-years`; that
     * element belonged to the curated section, which went with the categories
     * and the tags. Nothing has rendered it since, so the function fetched
     * /api/memes/years on EVERY timeline load, found no box, and returned -
     * a request per open for a control nobody could see, and `timelineYear`
     * was permanently null underneath it.
     *
     * It is not being revived, because the scrubber is the year control now
     * and two of them would be two answers to the same question - the thing
     * 5.6.0 spent a release removing. The scrubber's year stop bounds the
     * list to that year (`jumpTo`), which is what the chips did, in the place
     * a reader already reaches for.
     *
     * /api/memes/years and the `year=` query parameter had no caller left
     * in the app from the moment `loadYears` and this comment's own history
     * were written down - they stayed served because removing a route from a
     * published API is the operator's call, not a side effect of a timeline
     * fix. Flagged in #112 (hmedia#99's PR); the operator made that call on
     * 2026-09-19: both are gone in 5.7.1.
     */

    /* NOT KEPT (hmtree#96): it was stored per device like the column count,
     * and the operator asked for it off whenever a view opens. It lives in
     * memory for the view it was turned on in; loadView turns it off. The
     * old stored key is removed once so it cannot come back. */
    toggleFavouriteFilter() {
        this.timelineFavourite = !this.favouriteOnly();
        this.paintFavouriteFilter();
        // The random view shares the setting: a new pick from the new pool,
        // since the one on screen may not be in it (hmedia#126).
        if (this.currentView === 'random') this.loadRandomMeme();
        else this.restartTimeline(this.timelineQuery || '');
    }

    /* Off until turned on in this view. Both views ask this. */
    favouriteOnly() {
        if (this.timelineFavourite === undefined) {
            this.timelineFavourite = false;
            try { localStorage.removeItem(hmKey('fav_only')); } catch (e) { /* private mode */ }
        }
        return !!this.timelineFavourite;
    }

    paintFavouriteFilter() {
        this.favouriteOnly();
        const btn = document.getElementById('fav-filter-btn');
        if (!btn) return;
        btn.innerHTML = (this.icon && this.icon('favorite', { size: 18 })) || '\u2665';
        btn.classList.toggle('on', !!this.timelineFavourite);
        btn.setAttribute('aria-pressed', String(!!this.timelineFavourite));
        const label = api.t(this.timelineFavourite ? 'timeline.all' : 'timeline.favourites');
        btn.setAttribute('aria-label', label);
        btn.title = label;
    }

    /* RU/EN (hmedia#132): Ru/En (everything) -> Ru -> En -> Ru/En. KEPT per
     * device, unlike the heart: a reader's languages
     * do not change between one view and the next. A meme with no words is
     * shown under all three, one with both under all three too. */
    langFilter() {
        if (!this.offersLangFilter) return null;
        try {
            const v = localStorage.getItem(hmKey('lang_filter'));
            return v === 'ru' || v === 'en' ? v : null;
        } catch (e) { return null; }
    }

    cycleLangFilter() {
        const next = { null: 'ru', ru: 'en', en: null }[String(this.langFilter())];
        try {
            if (next) localStorage.setItem(hmKey('lang_filter'), next);
            else localStorage.removeItem(hmKey('lang_filter'));
        } catch (e) { /* private mode: it lasts for this view */ }
        this.paintLangFilter();
        if (this.currentView === 'random') this.loadRandomMeme();
        else this.restartTimeline(this.timelineQuery || '');
    }

    paintLangFilter() {
        const btn = document.getElementById('lang-filter-btn');
        if (!btn) return;
        btn.hidden = !this.offersLangFilter;
        const v = this.langFilter();
        btn.textContent = v ? v.toUpperCase() : 'RU/EN';
        btn.classList.toggle('on', !!v);
        const label = api.t('timeline.lang_' + (v || 'all'));
        btn.setAttribute('aria-label', label);
        btn.title = label;
    }

    /* Re-run the same query, this time asking the pictures. */
    searchByPicture() {
        this._searchPictures = true;
        this.restartTimeline(this.timelineQuery || '', { keepPictures: true });
    }

    async restartTimeline(query, opts = {}) {
        this.timelineQuery = query;
        // Typing searches the archive, so it leaves the album.
        if (query && this._timelineAlbum) { this._timelineAlbum = null; this.paintJump(); }
        if (query && this._timelinePerson) { this._timelinePerson = null; this.paintJump(); }
        else this.paintAlbumsRow();
        // A NEW QUERY IS A NEW QUESTION. Without this, one press of "search by
        // picture" would leave guesses switched on for everything typed after
        // it, which is the behaviour being removed.
        if (!opts.keepPictures) this._searchPictures = false;
        const grouping = this.getGrouping();
        this.timelineState = {
            skip: 0, cursor: null, limit: 40, loading: false, hasMore: true,
            // HOW THIS LIST IS DIVIDED, captured when the list starts. Read
            // once rather than per page, so switching the control mid-scroll
            // cannot produce a list half ordered one way and half the other.
            grouping,
            // Only an album pages by OFFSET now, so "a full page with no
            // cursor" does not mean the end for it - it means every time.
            // The dated list (grouped or not) pages by a keyset on
            // (taken, id) in either direction.
            offsetPaged: !!this._timelineAlbum,
            // WHICH WAY THE LIST READS, captured with the list for the same
            // reason as `grouping`: a cursor is a position in ONE ordering,
            // and switching the button mid-scroll must not send page 3 of
            // the newest-first list to the oldest-first one.
            order: this.getOrder(),
            // The open album's id: its own order and its chapter headings.
            album: this._timelineAlbum ? this._timelineAlbum.id : null,
            // One person's photos (the People menu), on the dated timeline.
            person: this._timelinePerson ? this._timelinePerson.id : null,
            // The window the scrubber put us in, if any.
            since: this._timelineSince || null,
            until: this._timelineUntil || null,
            query,
            favourite: this.timelineFavourite || null,
            label: this.timelineLabel || null,
            lang: this.langFilter(),
            // Opt-in, and reset by every new query: asking for guesses once
            // must not turn them on for everything typed afterwards.
            pictures: this._searchPictures || false,
            generation: (this.timelineState?.generation || 0) + 1,
        };
        this.paintOrderButton();
        const grid = document.getElementById('timeline-grid');
        if (grid) { grid.innerHTML = ''; this.paintGhosts(grid, this.timelineState); }
        const loader = document.getElementById('timeline-loader');
        if (loader) { loader.textContent = api.t('timeline.loading'); loader.style.display = 'block'; }
        await this.loadMoreTimelineMemes();
        this.setupInfiniteScroll();
    }

    async loadMoreTimelineMemes() {
        const state = this.timelineState;
        if (!state || state.loading || !state.hasMore) return;
        state.loading = true;
        state.failed = false;
        const mine = state.generation;
        const loader = document.getElementById('timeline-loader');
        if (loader) loader.style.display = 'block';
        try {
            /* Search still pages by offset, the timeline by cursor: FTS orders
             * by rank, and a keyset over bm25 needs the rank inside the cursor
             * or page 2 quietly repeats page 1. A search result set is bounded
             * anyway, which is what makes the offset there harmless. */
            let memes;
            let nextCursor = null;
            if (state.query) {
                /* THE WINDOW SURVIVES TYPING. Search goes through a
                   different route, and a filter that drops when you start
                   typing is worse than one that is not offered
                   (test_timeline_filters.py says so first). The chip above
                   the grid names the period out loud now, so a search that
                   ignored it would leave that chip lying about the rows
                   underneath it. */
                memes = await api.searchMemes(state.query,
                                              { skip: state.skip, limit: state.limit,
                                                favorite: state.favourite, lang: state.lang,
                                                label: state.label,
                                                since: state.since, until: state.until,
                                                pictures: state.pictures || null });
            } else if (state.album) {
                const page = await api.getMemes({
                    collection: state.album, skip: state.skip, limit: state.limit });
                memes = page.memes;
            } else {
                /* ALWAYS ORDERED BY THE DATE THE PICTURE IS FROM (6.42.0).
                   This used to order by UPLOAD unless grouped or windowed, and
                   a phone upload of an old camera roll then listed by when it
                   arrived: years of photos in one afternoon's order. It
                   also meant switching grouping changed the order under the
                   reader. `taken` is the EXIF or post date where there is one
                   and the upload date where there is not, and it pages by a
                   KEYSET on (taken, id) in both directions, so the headings
                   (which depend on order only) and the date window need no
                   second code path. `skip` is not sent: the cursor carries
                   the position. */
                const page = await api.getMemes({
                    sort_by: 'taken', order: state.order || 'desc',
                    cursor: state.cursor,
                    limit: state.limit,
                    favorite: state.favourite, lang: state.lang, label: state.label,
                    since: state.since, until: state.until, person: state.person });
                memes = page.memes;
                nextCursor = page.next_cursor;
            }
            // A page that belongs to a query nobody is looking at any more.
            if (this.timelineState !== state || state.generation !== mine) return;

            /* The SERVER decides whether there is more, and only the search
             * path has to guess. A short page is the end for both; a full page
             * with no cursor is the end too, and inferring it from the length
             * alone would ask for one more page than exists every time. */
            if (memes.length < state.limit) state.hasMore = false;
            else if (!state.query && !state.offsetPaged && !nextCursor) state.hasMore = false;
            state.cursor = nextCursor;
            state.skip += memes.length;
            const grid = document.getElementById('timeline-grid');
            if (grid) {
                const fragment = document.createDocumentFragment();
                memes.forEach(meme => {
                    /* A HEADING WHEN THE GROUP CHANGES, and the last key is
                       kept on the STATE rather than in this function: the
                       boundary between two days usually falls in the middle
                       of a page, but it can also fall exactly between two
                       pages, and a local variable would draw the heading
                       again at the top of the next one. */
                    if (state.album) {
                        // A CHAPTER starts here. No ring: a chapter is the
                        // album's own order, not a period to select by.
                        if (meme.chapter) {
                            const head = document.createElement('h3');
                            head.className = 'chapter-head';
                            head.textContent = meme.chapter;
                            fragment.appendChild(head);
                        }
                    } else if (state.grouping && state.grouping !== 'none') {
                        const key = this.groupKeyOf(meme, state.grouping);
                        if (key !== state.lastGroupKey) {
                            state.lastGroupKey = key;
                            const head = document.createElement('h3');
                            head.className = 'group-head';
                            head.dataset.key = key;
                            const label = this.groupLabelOf(key, state.grouping);
                            const text = document.createElement('span');
                            text.textContent = label;
                            head.appendChild(text);
                            /* A WHOLE DAY OR MONTH IN ONE TAP (#116), and the
                               ring sits on the right of the heading, level
                               with the rings on the cards under it. Drawn
                               always and shown only while selecting, like
                               theirs. */
                            const pick = document.createElement('button');
                            pick.type = 'button';
                            pick.className = 'group-pick';
                            pick.setAttribute('aria-label',
                                api.t('select.group').replace('{what}', label));
                            pick.title = pick.getAttribute('aria-label');
                            pick.addEventListener('click', () => this.toggleGroup(key));
                            head.appendChild(pick);
                            fragment.appendChild(head);
                        }
                    }
                    const div = document.createElement('div');
                    div.innerHTML = this.renderMemeCard(meme);
                    const card = div.firstElementChild;
                    if (!card) return;
                    // The id on the card is what selection works from, and it
                    // is set here rather than inside the card markup so the
                    // detail view and the other grids are untouched.
                    card.dataset.id = meme.id;
                    // THE DATE, on the card itself. The scrubber needs to know
                    // which year is on screen and the card is the only thing
                    // that knows - a second map keyed by id would be a second
                    // copy of the page to keep in step with the DOM.
                    card.dataset.taken = this.takenOf(meme) || '';
                    if (!state.album && state.grouping && state.grouping !== 'none') {
                        card.dataset.group = this.groupKeyOf(meme, state.grouping);
                    }
                    // CAPTURE, so a tap in select mode never reaches the link
                    // underneath. Without it the first tap opens the picture
                    // and the selection is lost along with the screen.
                    card.addEventListener('click', (e) => {
                        if (!this.selectMode) return;
                        e.preventDefault();
                        e.stopPropagation();
                        this.toggleCard(meme.id, card);
                    }, true);
                    if (this.selected && this.selected.has(meme.id)) card.classList.add('picked');
                    // A page landing inside a day that is already ticked
                    // belongs to that day: the tick said "all of it".
                    else if (this.selectMode && card.dataset.group
                             && this._pickedGroups && this._pickedGroups.has(card.dataset.group)) {
                        this.selected.add(meme.id);
                        card.classList.add('picked');
                    }
                    fragment.appendChild(card);
                });
                grid.querySelectorAll(':scope > .tile-ghost').forEach(g => g.remove());
                grid.appendChild(fragment);
                this.paintGhosts(grid, state);
                if (this.selectMode) { this.paintSelectCount(); this.paintGroupPicks(); }
            }
            if (!state.hasMore && loader) {
                if (state.skip === 0 && state.query && !state.pictures) {
                    /* NOTHING MATCHED THE WORDS, and that is an answer.
                     * Picture search used to run automatically here, so a typo
                     * came back with four memes - CLIP returns its nearest
                     * neighbours for any input at all and cannot tell a
                     * meaningless query from a real one (measured twice, see
                     * app/similarity.py). It is offered now instead of
                     * performed: a reader who asks for guesses knows they are
                     * guesses. Same shape as the AI's empty answer. */
                    loader.innerHTML = `${this.escapeHtml(api.t('search.no_results'))}
                        <div class="bulk-bar cardbar" style="justify-content:center">
                            <button class="btn" data-on-click="searchByPicture">${
                                api.t('search.try_pictures')}</button>
                        </div>`;
                    /* A CHANGE OF PICTURE-SEARCH MODEL re-indexes the archive in
                     * the background (6.05.0): until it is done, picture search
                     * covers only the rows already redone, and a reader who
                     * gets a short answer should be told why. Asked after the
                     * fact and best-effort - the line is a courtesy, and the
                     * button above must not wait for it. */
                    api.request('/ai/status').then(st => {
                        const r = st && st.purposes && st.purposes['embed.image']
                            && st.purposes['embed.image'].reindex;
                        if (r && r.running && loader.isConnected) {
                            loader.insertAdjacentHTML('beforeend', `<div class="muted">${
                                this.escapeHtml(api.t('search.reindexing')
                                    .replace('{done}', r.done).replace('{total}', r.total))}</div>`);
                        }
                    }).catch(() => {});
                } else {
                    loader.textContent = state.skip === 0
                        ? (state.query ? api.t('search.no_results') : api.t('timeline.empty'))
                        : api.t('timeline.end');
                }
            }
        } catch (error) {
            const grid = document.getElementById('timeline-grid');
            if (grid) grid.querySelectorAll(':scope > .tile-ghost').forEach(g => g.remove());
            if (loader) loader.textContent = `${api.t('common.error')}: ${error.message}`;
            // Not retried from here: a failing server would be asked again
            // every frame. Scrolling away and back asks once more, as before.
            state.failed = true;
        } finally {
            state.loading = false;
        }
        /* STILL NEAR THE END? LOAD AGAIN. IntersectionObserver reports a
           CHANGE: a sentinel that was inside the margin before the page landed
           and is still inside it after reports nothing, and the list waited
           for the reader to scroll away and back. On a dense grid one page is
           a few rows, so this was most flicks. */
        if (state.hasMore && !state.failed && this.timelineState === state) {
            const loaderEl = this.timelineEdge();
            if (loaderEl && loaderEl.getBoundingClientRect().top < window.innerHeight * 3) {
                requestAnimationFrame(() => this.loadMoreTimelineMemes());
            }
        }
    }

    /* EMPTY TILES FOR THE PAGE THAT IS COMING (as the
     * phone app does): one page of grey squares after the last real tile,
     * so a flick runs on into tiles that fill in rather than stopping dead at
     * a "Loading" line and waiting. `.tile-ghost`, not `.meme-card`: selection,
     * the scrubber and every count read `.meme-card`, and a ghost is none of
     * those. Removed before each page is appended and redrawn after it. */
    paintGhosts(grid, state) {
        if (!grid || !state || !state.hasMore) return;
        const frag = document.createDocumentFragment();
        for (let i = 0; i < state.limit; i++) {
            const g = document.createElement('div');
            g.className = 'tile-ghost';
            g.setAttribute('aria-hidden', 'true');
            frag.appendChild(g);
        }
        grid.appendChild(frag);
        if (this._timelineObserver) this._timelineObserver.observe(grid.querySelector(':scope > .tile-ghost'));
    }

    /* WHERE "NEAR THE END" IS MEASURED FROM: the first ghost while there are
     * ghosts, else the loader line. On hmfoto's real library (operator,
     * 2026-12-09) tiles are drawn large, a page of forty ghosts is taller than
     * three screens, and a flick that stopped inside them left the loader
     * below the observer's margin: grey squares that never filled until the
     * reader scrolled on. The first ghost is in view whenever any ghost is. */
    timelineEdge() {
        return document.querySelector('#timeline-grid > .tile-ghost')
            || document.getElementById('timeline-loader');
    }

    /* THE SENTINEL MUST KEEP ITS BOX.
     *
     * This used to end with `loader.style.display = 'none'` whenever there was
     * more to come - and an element with `display:none` has no box, so
     * IntersectionObserver can never report it as intersecting again. The
     * observer therefore fired exactly once and the timeline stopped dead at
     * the first page, which is the reported "only loads twenty, no next page".
     * It stays in the flow; only its TEXT changes. */
    setupInfiniteScroll() {
        const loader = document.getElementById('timeline-loader');
        if (!loader) return;
        if (this._timelineObserver) this._timelineObserver.disconnect();
        this._timelineObserver = new IntersectionObserver((entries) => {
            entries.forEach(entry => { if (entry.isIntersecting) this.loadMoreTimelineMemes(); });
        // Two screens ahead rather than a fixed 600px: on a dense photo grid
        // 600px is three rows and a flick covers a dozen.
        }, { rootMargin: '200% 0px' });
        this._timelineObserver.observe(loader);
        const ghost = document.querySelector('#timeline-grid > .tile-ghost');
        if (ghost) this._timelineObserver.observe(ghost);
    }

    /* ---- drag and paste ----------------------------------------------
     *
     * The picker was the only way in. Both of these put files into the SAME
     * `<input type="file">` rather than keeping a parallel list, so everything
     * downstream - the count, the 100-file ceiling, the per-file rows, the
     * submit handler - is untouched and cannot disagree about what is about to
     * be sent. `DataTransfer` is the only way to write a FileList.
     *
     * **On iOS neither of these fires**, which is why the zone is a `<label
     * for>` first and a drop target second: tapping it opens the picker with
     * no JavaScript at all. An enhancement that is the only route to a feature
     * is not an enhancement.
     */
    bindDropzone() {
        const zone = document.getElementById('dropzone');
        const input = document.getElementById('file');
        if (!zone || !input) return;

        const add = (files) => {
            const list = Array.from(files || []).filter(
                f => f && (f.type.startsWith('image/') || f.type.startsWith('video/')));
            if (!list.length) return;
            const dt = new DataTransfer();
            // Keep what was already chosen: dropping a second file after
            // picking three must not throw the three away.
            Array.from(input.files || []).forEach(f => dt.items.add(f));
            list.forEach(f => dt.items.add(f));
            input.files = dt.files;
            // Assigning `.files` does NOT fire `change`, so the "x chosen"
            // row would stay hidden after a drop - the one path where the
            // person has the least other feedback that anything happened.
            if (this._paintChosen) this._paintChosen();
            // `change` does not fire when files are set from script, and the
            // count under the zone is drawn from it.
            input.dispatchEvent(new Event('change', { bubbles: true }));
        };

        // Every one of the four, or the browser navigates to the dropped file
        // and the page is gone - taking anything already picked with it.
        ['dragenter', 'dragover', 'dragleave', 'drop'].forEach(name => {
            zone.addEventListener(name, (e) => { e.preventDefault(); e.stopPropagation(); });
        });
        ['dragenter', 'dragover'].forEach(name =>
            zone.addEventListener(name, () => zone.classList.add('over')));
        ['dragleave', 'drop'].forEach(name =>
            zone.addEventListener(name, () => zone.classList.remove('over')));
        zone.addEventListener('drop', (e) => add(e.dataTransfer && e.dataTransfer.files));

        // The whole document, not the zone: nobody aims at a target before
        // pressing ctrl-V, and a paste that only works while a particular box
        // has focus is one people conclude does not work.
        //
        // The `paste` EVENT, never `navigator.clipboard.read()` - that does
        // not exist on an insecure origin, and this app answers on plain HTTP
        // over the LAN. The event carries the files regardless.
        this._pasteHandler = (e) => {
            const items = (e.clipboardData && e.clipboardData.files) || [];
            if (items.length) { e.preventDefault(); add(items); }
        };
        document.addEventListener('paste', this._pasteHandler);

        this.paintPasteButton(add);

        input.addEventListener('change', () => {
            const n = (input.files || []).length;
            const hint = zone.querySelector('.dropzone-hint');
            if (hint) {
                hint.textContent = n
                    ? api.t('upload.n_selected').replace('{n}', n)
                    : api.t('upload.drop_hint');
            }
        });
    }

    /* ---- pasting where the paste event never fires --------------------
     *
     * iOS is the case. It delivers no `paste` event to the document unless
     * something editable has focus, and nobody focuses a box before pasting a
     * meme they have just copied out of a chat - so the desktop gesture is
     * simply absent there. `navigator.clipboard.read()` is the route that
     * works, and it needs a user gesture, which is why this is a button and
     * not something that happens on load.
     *
     * **It is drawn only where it can work.** The async clipboard API does not
     * exist on an insecure origin, and this app answers over plain http on the
     * LAN and https through the tunnel - so the same phone gets the button on
     * one address and not on the other. That is confusing enough to be worth a
     * sentence, which is what `#paste-note` is for: a control that is missing
     * with an explanation beats one that is present and silently inert.
     */
    paintPasteButton(add) {
        const btn = document.getElementById('paste-btn');
        const note = document.getElementById('paste-note');
        if (!btn) return;
        this._pasteAdd = add;
        const canRead = !!(navigator.clipboard && navigator.clipboard.read);
        btn.hidden = !canRead;
        if (note) {
            note.hidden = canRead;
            // Only over http, and named as the reason rather than left as a
            // mystery: `window.isSecureContext` is exactly the condition.
            note.textContent = canRead ? '' : api.t('upload.paste_insecure');
        }
    }

    async pasteFromClipboard() {
        const add = this._pasteAdd;
        if (!add || !(navigator.clipboard && navigator.clipboard.read)) return;
        try {
            const items = await navigator.clipboard.read();
            const files = [];
            for (const item of items) {
                // The FIRST image or video type each item offers. An item
                // carries several representations of one thing - a screenshot
                // is offered as PNG and as TIFF - and taking them all would
                // upload the same picture twice under two names.
                const type = item.types.find(
                    t => t.startsWith('image/') || t.startsWith('video/'));
                if (!type) continue;
                const blob = await item.getType(type);
                const ext = type.split('/')[1].split('+')[0];
                files.push(new File([blob], `pasted-${Date.now()}-${files.length}.${ext}`,
                                    { type }));
            }
            if (!files.length) {
                this.flash(api.t('upload.paste_nothing'), 'error');
                return;
            }
            add(files);
        } catch (e) {
            // Safari refuses without a gesture it recognises, and every
            // browser refuses if the reader declines the permission prompt.
            // Both are the person's business, not an error to bury in a log.
            this.flash(api.t('upload.paste_denied'), 'error');
        }
    }

    /* WHAT IS CHOSEN, SAID OUT LOUD, AND THE BUTTON THAT ACTS ON IT.
     *
     * A file input reports its selection in text the browser draws its own
     * way, and a drop zone reports nothing at all - so after picking 300
     * photos the screen looked exactly as it had before, and the only way
     * to find out whether anything was selected was to press upload and see.
     *
     * The submit button is DISABLED until something is chosen, for the same
     * reason: a button that is always live tells you nothing about the state
     * of the form, and pressing it was the only way to read that state.
     */
    bindChosen() {
        const input = document.getElementById('file');
        const row = document.getElementById('chosen');
        const count = document.getElementById('chosen-count');
        const clear = document.getElementById('chosen-clear');
        const submit = document.getElementById('upload-submit');
        if (!input || !row) return;

        const paint = () => {
            const n = input.files ? input.files.length : 0;
            const bytes = Array.from(input.files || []).reduce((a, f) => a + f.size, 0);
            row.hidden = n === 0;
            if (count) {
                count.textContent = api.t('upload.chosen')
                    .replace('{n}', String(n))
                    .replace('{size}', this.humanSize(bytes));
            }
            if (clear) clear.textContent = api.t('upload.clear');
            if (submit) {
                submit.disabled = n === 0;
                submit.textContent = n
                    ? api.t('upload.submit_n').replace('{n}', String(n))
                    : api.t('upload.submit');
            }
        };
        input.addEventListener('change', paint);
        if (clear) {
            clear.addEventListener('click', () => {
                // `input.value = ''` is the only thing that actually clears a
                // file input; assigning `files` does nothing in any browser.
                input.value = '';
                paint();
            });
        }
        this._paintChosen = paint;
        paint();
    }

    humanSize(bytes) {
        if (!bytes) return '0 B';
        const units = ['B', 'KB', 'MB', 'GB'];
        let n = bytes, i = 0;
        while (n >= 1024 && i < units.length - 1) { n /= 1024; i += 1; }
        return `${n < 10 && i ? n.toFixed(1) : Math.round(n)} ${units[i]}`;
    }

    loadUploadForm() {
        const mainContent = document.getElementById('main-content');
        if (!this.isOnline) { mainContent.innerHTML = `<div class="error">${api.t('offline')}</div>`; return; }
        mainContent.innerHTML = `
            <div class="upload-form">
                <h2>${api.t('upload.title')}</h2>
                <form id="upload-form">
                    <!-- FOUR DOORS INTO AN UPLOAD, and a phone can only use
                         some of them.
                         - TAP the zone: it is a label pointing at the input,
                           so it opens the
                           picker. This is the ONLY one that works on iOS, and
                           it is therefore the one that is drawn large and
                           reads as the primary control.
                         - DRAG a file onto it: desktop.
                         - PASTE anywhere on this screen: desktop, and the
                           natural gesture for a meme - you copied it out of a
                           chat. iOS Safari fires no paste event carrying
                           files, so it is an enhancement, never the only route.
                         - The accept list takes VIDEO as well as images. It
                           said image slash star, which on a phone means the gallery
                           offers photos and greys out every clip - so
                           video would have been unreachable from the device
                           most of it is shot on, whatever the server accepted. -->
                    <div class="form-group">
                        <label class="dropzone" id="dropzone" for="file">
                            ${(this.icon && this.icon('upload', { size: 28 })) || ''}
                            <span class="dropzone-main">${api.t('upload.select_file')}</span>
                            <span class="dropzone-hint">${api.t('upload.drop_hint')}</span>
                        </label>
                        <input type="file" id="file" name="file"
                               accept="image/*,video/mp4,video/webm,video/quicktime,video/3gpp,.mp4,.m4v,.mov,.webm,.3gp"
                               multiple>
                        <!-- PASTE, ON A PHONE. The document-level paste
                             listener below is a desktop gesture: iOS fires no
                             paste event unless something editable has focus, and
                             nobody focuses a box before pasting a meme. The
                             async clipboard API is the route that works there,
                             and it needs a real tap (a user gesture) - so it
                             needs a button.

                             It is drawn ONLY where it can work. The async
                             clipboard reader does not exist on an
                             insecure origin, and this app answers over plain
                             http on the LAN and https through the tunnel - so
                             the same phone has the button on one address and
                             not on the other. A button that is always there
                             and silently does nothing is worse than one that
                             is honestly absent, and the note says which. -->
                        <button type="button" class="btn paste-btn" id="paste-btn" hidden
                                data-on-click="pasteFromClipboard">
                            ${api.t('upload.paste')}</button>
                        <p class="cache-usage paste-note" id="paste-note" hidden></p>
                    </div>
                    <!-- AS MUCH OF THE DATE AS IS KNOWN.
                         Three fields, not one date input, because a native
                         date input demands all three or none - and the whole
                         point here is that a meme is often only placeable to a
                         year. You may fill in a PREFIX: year; year and month;
                         all three. A month without a year is refused rather
                         than being helpfully completed with the current one,
                         which would file memes under whenever the upload
                         happened - the failure this field exists to fix. -->
                    <div class="form-group">
                        <label for="up-year">${api.t('upload.when')}</label>
                        <div class="date-row">
                            <input type="number" id="up-day" class="year-input" min="1" max="31"
                                   step="1" inputmode="numeric" placeholder="${api.t('upload.day')}"
                                   aria-label="${api.t('upload.day')}">
                            <input type="number" id="up-month" class="year-input" min="1" max="12"
                                   step="1" inputmode="numeric" placeholder="${api.t('upload.month')}"
                                   aria-label="${api.t('upload.month')}">
                            <input type="number" id="up-year" class="year-input" min="1970" max="2100"
                                   step="1" inputmode="numeric" placeholder="${api.t('upload.year')}"
                                   aria-label="${api.t('upload.year')}">
                        </div>
                        <p class="cache-usage">${api.t('upload.when_note')}</p>
                    </div>
                    <!-- WHAT IS CHOSEN, SAID OUT LOUD.
                         A file input reports its selection in text the browser
                         draws in its own way and a drop zone reports nothing at
                         all, so after picking 300 photos the screen looked
                         exactly as it had before - and the only way to find out
                         whether anything was selected was to press upload. -->
                    <div id="chosen" class="chosen" hidden>
                        <span id="chosen-count"></span>
                        <button type="button" class="btn btn-sm" id="chosen-clear"></button>
                    </div>
                    <button type="submit" class="btn btn-success" id="upload-submit"
                            disabled>${api.t('upload.submit')}</button>
                </form>
                <div id="upload-progress"></div>
                <div id="upload-result"></div>
                ${this.tgImportPanel()}
            </div>
        `;
        this.bindDropzone();
        this.bindTgImport();
        this.bindChosen();
        document.getElementById('upload-form').addEventListener('submit', async (e) => {
            e.preventDefault();
            const fileInput = document.getElementById('file');
            const progressDiv = document.getElementById('upload-progress');
            const resultDiv = document.getElementById('upload-result');
            if (!fileInput.files.length) { resultDiv.innerHTML = `<div class="error">${api.t('upload.select_some')}</div>`; return; }

            /* WHEN THE MEMES ARE FROM, as much of it as was typed.
             *
             * This was referenced and never declared - `uploadMemeBatch(..., 3,
             * when)` since 1.6.0, with no `when` anywhere - so the submit
             * handler threw `ReferenceError: when is not defined` after
             * rendering the progress rows and before sending a single byte.
             * **Web upload was dead from 1.6.0 to 2.7.1**, and it failed in the
             * worst possible shape: the file rows appear, every one of them
             * sits at "Pending" forever, and nothing is said. Reported as
             * "upload isn't working, at all".
             *
             * A PREFIX is valid - year, or year and month, or all three - which
             * is why this is built by hand rather than from a date input. A
             * month or a day WITHOUT a year is dropped rather than helpfully
             * completed with the current one, which would file memes under
             * whenever the upload happened: the exact failure the field exists
             * to fix. */
            const when = {};
            const num = (id) => {
                const el = document.getElementById(id);
                const v = el && el.value.trim();
                return v ? parseInt(v, 10) : null;
            };
            const year = num('up-year');
            if (year) {
                when.year = year;
                const month = num('up-month');
                if (month) {
                    when.month = month;
                    const day = num('up-day');
                    if (day) when.day = day;
                }
            }

            let files = Array.from(fileInput.files);

            // Over the batch ceiling: take the first 100 and SAY SO, rather
            // than refusing the whole selection. Somebody who has just picked
            // 340 photos out of a gallery does not want to be sent back
            // to do it again in smaller groups - they want the first hundred
            // filed and to be told where the line fell.
            // The ceiling comes from the SERVER (/api/settings/limits), not
            // from a literal here: it is per deployment, and a browser copy of
            // it goes stale the day somebody raises it.
            const ceiling = this.uploadLimits.maxFiles || 500;
            let truncated = 0;
            if (files.length > ceiling) {
                truncated = files.length - ceiling;
                files = files.slice(0, ceiling);
            }
            // Held, not just shown. This notice used to be written here and
            // then destroyed by `resultDiv.innerHTML = html` at the end of the
            // run - so the one sentence saying "your other 47 files were NOT
            // sent" was on screen only while the upload was still going, and
            // gone by the time anybody read the result. Somebody who picked
            // 147 photos saw "Upload complete: 100" and no reason to
            // think anything was missing. Measured: 147 picked, 100 uploaded,
            // the number left out named nowhere afterwards.
            const truncatedNotice = truncated
                ? `<div class="error">${api.t('upload.truncated')
                    .replace('{shown}', ceiling).replace('{total}', ceiling + truncated)}</div>`
                : '';
            resultDiv.innerHTML = truncatedNotice;
            /* THE PROGRESS DOES NOT SCROLL.
             *
             * A row per file is right while a file is moving and wrong for the
             * other four hundred: picking 500 photos produced 500 rows,
             * so the three that were actually uploading were somewhere below
             * the fold and the answer to "is it working" required scrolling.
             *
             * So: ONE overall bar, measured in BYTES rather than in files -
             * a 40 MB video and a 2 MB photo are not the same fraction of
             * the job, and counting files makes the bar jump and then stall.
             * Under it, only what is in flight. A finished row is removed;
             * what happened to it is in the summary at the end, which is where
             * somebody looks for it.
             */
            const totalBytes = files.reduce((n, f) => n + f.size, 0) || 1;
            const sent = new Array(files.length).fill(0);
            progressDiv.innerHTML = `
                <div class="upload-overall">
                    <div class="progress-bar big"><div class="progress-fill" id="upload-overall-bar"></div></div>
                    <div class="upload-overall-line">
                        <span id="upload-overall-pct">0%</span>
                        <span id="upload-overall-count" class="muted"></span>
                    </div>
                </div>
                <div id="upload-active"></div>`;
            const activeDiv = document.getElementById('upload-active');
            const overallBar = document.getElementById('upload-overall-bar');
            const overallPct = document.getElementById('upload-overall-pct');
            const overallCount = document.getElementById('upload-overall-count');
            let finished = 0;

            const paintOverall = () => {
                const done = sent.reduce((a, b) => a + b, 0);
                const pct = Math.min(100, Math.round(done / totalBytes * 100));
                if (overallBar) overallBar.style.width = pct + '%';
                if (overallPct) overallPct.textContent = pct + '%';
                if (overallCount) {
                    overallCount.textContent = api.t('upload.overall')
                        .replace('{done}', String(finished))
                        .replace('{total}', String(files.length));
                }
            };
            const rowFor = (i) => {
                let row = document.getElementById(`upload-file-${i}`);
                if (!row && activeDiv) {
                    row = document.createElement('div');
                    row.className = 'upload-file-item';
                    row.id = `upload-file-${i}`;
                    row.innerHTML = `
                        <div class="upload-file-info">
                            <span class="upload-file-name">${this.escapeHtml(files[i].name)}</span>
                            <span class="upload-file-size">(${(files[i].size / 1024).toFixed(1)} KB)</span>
                            <span class="upload-file-status" id="upload-status-${i}"></span>
                        </div>
                        <div class="progress-bar"><div class="progress-fill" id="upload-bar-${i}"></div></div>`;
                    activeDiv.appendChild(row);
                }
                return row;
            };
            paintOverall();

            const results = await api.uploadMemeBatch(files, (idx, pct, state, reason) => {
                // BYTES, not files: a 40 MB video and a 2 MB photo are
                // not the same fraction of the job, and a bar counting files
                // jumps and then stalls on the big one.
                sent[idx] = files[idx].size * (Math.max(0, Math.min(100, pct)) / 100);

                if (state === 'uploading') {
                    const row = rowFor(idx);
                    const bar = document.getElementById(`upload-bar-${idx}`);
                    const status = document.getElementById(`upload-status-${idx}`);
                    if (bar) bar.style.width = pct + '%';
                    if (status) {
                        status.textContent = pct + '%';
                        status.className = 'upload-file-status uploading';
                    }
                } else {
                    // FINISHED ROWS ARE REMOVED, not greyed. What happened to
                    // this file is in the summary below, grouped by reason —
                    // which is where somebody looks for it, and which does not
                    // require scrolling past four hundred done rows to reach.
                    sent[idx] = files[idx].size;
                    finished += 1;
                    const row = document.getElementById(`upload-file-${idx}`);
                    if (row) row.remove();
                }
                paintOverall();
            }, 3, when);

            const ok = results.filter(r => r.status === 'ok').length;
            const dup = results.filter(r => r.status === 'duplicate').length;
            const failed = results.filter(r => r.status === 'error');

            const parts = [`${api.t('upload.complete')}: ${ok}`];
            if (dup) parts.push(`${dup} ${api.t('upload.already_have')}`);
            // The truncation notice goes FIRST and outlives the run: what did
            // not get sent is more urgent than what did.
            let html = truncatedNotice + `<div class="success">${parts.join(' · ')}</div>`;

            if (failed.length) {
                // Group by reason. Ninety identical "File type not allowed"
                // lines is a wall nobody reads; "90 files: File type not
                // allowed" is the sentence that tells you what happened.
                const byReason = {};
                failed.forEach(r => { (byReason[r.error] = byReason[r.error] || []).push(r.filename); });
                const rows = Object.entries(byReason).map(([reason, names]) =>
                    `<li><strong>${names.length}</strong> ${this.escapeHtml(reason)}` +
                    `<br><span class="upload-file-size">${this.escapeHtml(names.slice(0, 5).join(', '))}` +
                    `${names.length > 5 ? ` +${names.length - 5}` : ''}</span></li>`
                ).join('');
                html += `<div class="error"><strong>${failed.length} ${api.t('common.error')}</strong>` +
                        `<ul class="upload-errors">${rows}</ul></div>`;
            }
            // Kept for the diagnostics package: outcomes and REASONS, never
            // the filenames.
            this.lastUploadSummary = {
                at: new Date().toISOString(),
                selected: files.length + truncated,
                attempted: files.length,
                ok, duplicates: dup, failed: failed.length,
                reasons: failed.reduce((acc, r) => {
                    acc[r.error] = (acc[r.error] || 0) + 1; return acc;
                }, {}),
            };
            resultDiv.innerHTML = html;
            fileInput.value = '';
        });
    }

    /* NO BROWSER GESTURES, AND NONE OF OUR OWN EITHER (operator, 5.0.0).
     *
     * This used to install a pull-to-refresh, for a reason that was real: an
     * installed PWA has no address bar, no reload button and no gesture at
     * all, so a screen that has gone stale had no way back - and that is not
     * hypothetical, two releases went out under a stale shell.
     *
     * IT WENT BECAUSE IT COLLIDED. The scrubber is a vertical drag on the
     * right edge and the pull was a vertical drag anywhere at the top of the
     * page, so with the timeline scrolled to the top the same finger movement
     * meant two things, and the browser had to guess. A gesture that is right
     * except when another control is on screen is not right.
     *
     * WHAT REPLACES IT, because the reason it existed does not go away: a
     * Reload item in the account menu. A control you can see beats a gesture
     * you have to be told about - which is the same argument that removed the
     * bot's undiscoverable `/photos` mode in hmtrip - and it is reachable
     * from every screen, at rest, with no timing and no threshold.
     *
     * The rest of the policy is in `styles/main.css` under "no gestures".
     */

    /* Double-tap zoom, killed a second way.
     *
     * `touch-action: manipulation` in the stylesheet is the one that matters;
     * this is the belt. Older WebKit honours the CSS inconsistently on
     * elements it considers zoomable - a full-width `<img>` is exactly that -
     * and the cost of the second line is nothing, because a double click on a
     * page of pictures means nothing here anyway. hmtree carries the same
     * pair for the same reason.
     */
    blockDoubleTapZoom() {
        if (this._dblBound) return;
        this._dblBound = true;
        document.addEventListener('dblclick', (e) => e.preventDefault(),
                                  { passive: false });
    }

    /* ABOUT, and it answers three questions a support message cannot.
     *
     * "Which version are you on" is the first thing asked of any report and
     * the hardest thing to find in an installed PWA - there is no address bar
     * and no menu to look in. It is read from the UNAUTHENTICATED /api/version
     * for the reason that route is unauthenticated at all: a version you can
     * only see once signed in is the one you cannot quote when the thing that
     * is broken is signing in.
     *
     * The other two are what this is and how to use it. They live here rather
     * than in a repository README because the person who needs them is holding
     * a phone, not a checkout.
     */
    async loadAboutView() {
        this.currentView = 'about';
        const main = document.getElementById('main-content');
        let v = {};
        try {
            // no-store, like the other reader of this route: a cached version
            // string is worse than none, because it is confidently wrong about
            // the one fact every report starts with.
            const r = await fetch(HM_BASE + '/api/version', { cache: 'no-store' });
            if (r.ok) v = await r.json();
        } catch (e) {
            if (window.applog) applog.fault('about/version', e);
        }
        const row = (k, val) =>
            `<div class="tg-stat"><span>${this.escapeHtml(k)}</span>` +
            `<strong>${this.escapeHtml(String(val))}</strong></div>`;

        main.innerHTML = `
            <div class="about-view">
                <h2>${api.t('about.title')}</h2>
                <p class="about-lede">${api.t('about.what')}</p>
                <div class="tg-summary">
                    ${row(api.t('about.version'), v.version || '—')}
                    ${row(api.t('about.installed'),
                          window.matchMedia('(display-mode: standalone)').matches
                              ? api.t('about.yes') : api.t('about.no'))}
                    ${row(api.t('about.licence'), 'MIT')}
                    ${row(api.t('about.data'), 'GeoNames (CC BY 4.0), Unicode CLDR, Natural Earth')}
                </div>

                <details class="fold" open>
                    <summary>${api.t('about.howto')}</summary>
                    <div class="fold-body about-howto">${api.t('about.howto_body')}</div>
                </details>

                <details class="fold">
                    <summary>${api.t('about.privacy')}</summary>
                    <div class="fold-body">${api.t('about.privacy_body')}</div>
                </details>
            </div>`;
        this.applyTranslations();
    }

    /* IMPORTING A TELEGRAM EXPORT, FOLDER AND ALL.
     *
     * Why a folder and not a zip: a real channel export is 8.7 GB across
     * 19,053 media files. Zipping it costs that much disk again for no
     * compression (JPEG and MP4 are already compressed), sends one request
     * that the Cloudflare edge refuses above 100 MB, and turns any single
     * failure into a dead 8.7 GB upload. File by file, each request is small,
     * a failure is one named file, and the run is RESUMABLE for free - the
     * archive deduplicates on pixel hash, so starting it again skips whatever
     * already landed.
     *
     * The measured cost is the analysis, not the bytes: OCR and CLIP are
     * about 0.86s per image, so this is a start-it-and-leave-it job of a
     * couple of hours, not a progress bar anybody watches.
     */
    tgImportPanel() {
        // webkitdirectory is desktop-only: iOS Safari cannot offer a folder at
        // all. Drawn only where it works, because a control that is present
        // and silently does nothing is worse than one that is honestly absent
        // - and an 8.7 GB export lives on a desktop in any case.
        const supported = 'webkitdirectory' in document.createElement('input');
        if (!supported) return '';
        return `
            <div class="tg-import" id="tg-import">
                <h3>${api.t('tgimport.title')}</h3>
                <p class="cache-usage">${api.t('tgimport.intro')}</p>
                <label class="dropzone" for="tg-folder">
                    ${(this.icon && this.icon('upload', { size: 28 })) || ''}
                    <span class="dropzone-main">${api.t('tgimport.choose')}</span>
                    <span class="dropzone-hint">${api.t('tgimport.choose_hint')}</span>
                </label>
                <input type="file" id="tg-folder" webkitdirectory directory multiple>
                <div id="tg-summary"></div>
                <div id="tg-run"></div>
            </div>
        `;
    }

    bindTgImport() {
        const input = document.getElementById('tg-folder');
        if (!input) return;
        input.addEventListener('change', () => this.tgFolderPicked(input));
    }

    /* Read the export's own HTML and say what is in there BEFORE anything is
     * sent. An import of this size is not something to start by accident, and
     * the summary is also the check that the right folder was picked: a wrong
     * one reports no messages rather than uploading a holiday album. */
    async tgFolderPicked(input) {
        const summary = document.getElementById('tg-summary');
        const run = document.getElementById('tg-run');
        run.innerHTML = '';
        const files = Array.from(input.files || []);
        if (!files.length) { summary.innerHTML = ''; return; }

        summary.innerHTML = `<p class="cache-usage">${api.t('tgimport.reading')}</p>`;

        const htmlFiles = files.filter(f => /(^|\/)messages\d*\.html$/i.test(f.webkitRelativePath || f.name));
        if (!htmlFiles.length) {
            summary.innerHTML = `<div class="error">${api.t('tgimport.not_an_export')}</div>`;
            return;
        }

        // The root is taken from where the HTML actually sits rather than
        // assumed to be the first path segment, so an export nested one level
        // down still resolves its own media paths.
        const anyHtml = htmlFiles[0].webkitRelativePath || '';
        const root = anyHtml.slice(0, anyHtml.lastIndexOf('/') + 1);

        let parsed;
        try {
            const texts = await Promise.all(htmlFiles.map(f => f.text()));
            parsed = window.tgexport.parse(texts);
        } catch (e) {
            summary.innerHTML = `<div class="error">${this.escapeHtml(String(e.message || e))}</div>`;
            return;
        }

        // Index every picked file by the path the HTML would name it with.
        const byKey = new Map();
        files.forEach((f) => {
            const rel = (f.webkitRelativePath || f.name);
            if (root && rel.indexOf(root) === 0) {
                byKey.set(window.tgexport.key(rel.slice(root.length)), f);
            }
        });

        // Only what the export actually presented as a message. That excludes
        // the avatars, the thumbnails and the stickers without a single
        // filename rule, because the HTML already says which files were memes.
        const queue = [];
        let missing = 0;
        parsed.byPath.forEach((meta, path) => {
            const file = byKey.get(path);
            // The PATH is carried, not just the File. A File handle can go
            // stale (see tgImportStart); the path is what survives, and it is
            // what lets a retry re-bind to a fresh handle after the folder is
            // picked again.
            if (file) queue.push({ file, meta, path });
            else missing += 1;
        });

        this.tgQueue = queue;
        this.tgStats = parsed.stats;

        if (!queue.length) {
            summary.innerHTML = `<div class="error">${api.t('tgimport.no_media')}</div>`;
            return;
        }

        const st = parsed.stats;
        const fav = queue.filter(q => q.meta.favorite).length;
        const cap = queue.filter(q => q.meta.caption).length;
        const undated = queue.filter(q => !q.meta.when).length;
        const bytes = queue.reduce((a, q) => a + q.file.size, 0);
        const hours = (queue.length * 0.86 / 3 / 3600);

        const line = (label, value) =>
            `<div class="tg-stat"><span>${label}</span><strong>${value}</strong></div>`;

        summary.innerHTML =
            `<div class="tg-summary">` +
            line(api.t('tgimport.found'), this.formatCount(queue.length)) +
            line(api.t('tgimport.favourites'), this.formatCount(fav)) +
            line(api.t('tgimport.captions'), this.formatCount(cap)) +
            line(api.t('tgimport.size'), (bytes / 1073741824).toFixed(1) + ' GB') +
            line(api.t('tgimport.estimate'), hours < 1
                ? Math.max(1, Math.round(hours * 60)) + ' min'
                : hours.toFixed(1) + ' h') +
            (st.earliest ? line(api.t('tgimport.range'),
                this.tgStamp(st.earliest) + ' – ' + this.tgStamp(st.latest)) : '') +
            (undated ? line(api.t('tgimport.undated'), this.formatCount(undated)) : '') +
            (missing ? line(api.t('tgimport.unmatched'), this.formatCount(missing)) : '') +
            `</div>` +
            `<button type="button" class="btn btn-success" id="tg-start">` +
            `${api.t('tgimport.start')}</button>`;

        document.getElementById('tg-start')
            .addEventListener('click', () => this.tgImportStart());
    }

    tgStamp(n) {
        const y = Math.floor(n / 10000), m = Math.floor(n / 100) % 100, d = n % 100;
        return `${String(d).padStart(2, '0')}.${String(m).padStart(2, '0')}.${y}`;
    }

    /* Get the bytes, and say precisely what happened if we cannot.
     *
     * TWO THINGS, and the second is why this is not just a slice() check.
     *
     * (1) A DOMException's NAME is the diagnosis and the first version of
     *     this threw it away, replacing it with one friendly sentence that
     *     covered four unrelated causes. `NotFoundError` means the file moved
     *     or was deleted. `NotReadableError` means the bytes are not
     *     available to us - macOS TCC withholding Files-and-Folders access,
     *     an iCloud Drive placeholder that has been evicted under Optimize
     *     Mac Storage, a sleeping or unmounted volume. `SecurityError` means
     *     the sandbox refused. Those want four different answers from the
     *     person reading the message, so the name and message are kept and
     *     shown, and the friendly sentence is the wrapper rather than the
     *     replacement.
     *
     * (2) It RETRIES, because the commonest macOS cause is not permanent. A
     *     dataless iCloud placeholder faults in on demand: the first read
     *     fails or times out while the file is still being fetched, and a
     *     read a moment later succeeds. Declaring the folder lost on the
     *     first refusal turns a slow folder into an impossible one.
     *
     * The whole file is read, not one byte, and the BYTES are what gets
     * uploaded. Checking one byte and then handing the File to FormData left
     * the actual send able to fail on its own - which is how an empty body
     * reached the server 16,540 times. If the read here succeeds there are
     * bytes in hand, so the request cannot be empty.
     */
    async tgReadBytes(file) {
        const DELAYS = [0, 250, 1000];
        let last = null;
        for (const wait of DELAYS) {
            if (wait) await new Promise(r => setTimeout(r, wait));
            try {
                if (file.size === 0) {
                    const e = new Error('the file is empty (0 bytes)');
                    e.name = 'EmptyFile';
                    throw e;
                }
                const buf = await file.arrayBuffer();
                if (!buf || buf.byteLength === 0) {
                    const e = new Error('the read returned nothing');
                    e.name = 'EmptyRead';
                    throw e;
                }
                return new File([buf], file.name, { type: file.type });
            } catch (e) {
                last = e;
                // A file that is genuinely empty will be empty next time too.
                if (e.name === 'EmptyFile') break;
            }
        }
        // THE SIZE IS PART OF THE DIAGNOSIS, not decoration. A directory entry
        // that reports the right size while the bytes refuse to come is a file
        // whose DATA is not on this machine - a copy still in progress, a
        // network volume, a cloud placeholder. A size of 0 is a different
        // fault entirely. Without it the two are one message.
        const err = new Error(
            `${api.t('tgimport.unreadable')} ` +
            `(${last && last.name ? last.name : 'Error'}: ` +
            `${last && last.message ? last.message : 'no detail'}; ` +
            `${file.size} bytes claimed)`);
        err.unreadable = true;
        throw err;
    }

    /* The run itself.
     *
     * NO PER-FILE ROW. The ordinary upload form draws one element per file,
     * which is right for a dozen photos off a phone and impossible for
     * nineteen thousand: the DOM alone would outweigh the pictures. What is
     * drawn instead is the state a person actually acts on - how far along,
     * how long is left, and every failure in full - plus a short tail of what
     * is happening right now, so a working import never looks frozen.
     *
     * `only` runs a subset (the failures of a previous run). Everything else
     * is identical, because a retry that takes a different path through the
     * code is a retry that can succeed where the real thing fails.
     */
    async tgImportStart(only) {
        const queue = only && only.length ? only : (this.tgQueue || []);
        if (!queue.length) return;
        const run = document.getElementById('tg-run');
        const startBtn = document.getElementById('tg-start');
        if (startBtn) startBtn.disabled = true;

        this.tgAbort = false;
        const state = { ok: 0, dup: 0, err: 0, done: 0, started: Date.now() };
        const failures = [];
        const recent = [];
        /* THE CIRCUIT BREAKER, and it is the whole lesson from the first real
         * import of this dataset.
         *
         * A browser can lose the folder mid-run: the File objects a directory
         * picker hands over are handles, not bytes, and once the backing store
         * is gone every one of them is dead - permanently, and for the whole
         * selection at once. What that looked like was 16,540 consecutive
         * failures reading `file: Field required`, because a File that cannot
         * be read is still appended to the FormData and still sent, just with
         * nothing in it. Sixteen thousand pointless round trips, an hour of
         * OCR capacity spent on empty bodies, and a message naming a server
         * field rather than the actual problem.
         *
         * So: stop after a short run of them, and say what happened. A run
         * that cannot succeed should end in seconds, not in an hour.
         */
        let consecutiveUnreadable = 0;
        const UNREADABLE_LIMIT = 25;
        this.tgHandlesLost = false;

        run.innerHTML = `
            <div class="tg-run">
                <div class="progress-bar"><div class="progress-fill" id="tg-bar"></div></div>
                <p class="tg-counts" id="tg-counts"></p>
                <button type="button" class="btn btn-danger" id="tg-stop">${api.t('tgimport.stop')}</button>
                <ul class="tg-recent" id="tg-recent"></ul>
                <div id="tg-failures"></div>
            </div>`;
        document.getElementById('tg-stop')
            .addEventListener('click', () => { this.tgAbort = true; });

        const paint = () => {
            const pct = Math.round(state.done / queue.length * 100);
            const bar = document.getElementById('tg-bar');
            if (!bar) return;
            bar.style.width = pct + '%';
            const elapsed = (Date.now() - state.started) / 1000;
            const rate = state.done / Math.max(elapsed, 1);
            const left = rate > 0 ? (queue.length - state.done) / rate : 0;
            const eta = left > 3600 ? (left / 3600).toFixed(1) + ' h'
                      : Math.max(0, Math.round(left / 60)) + ' min';
            document.getElementById('tg-counts').textContent =
                `${this.formatCount(state.done)} / ${this.formatCount(queue.length)} · ` +
                `${state.ok} ${api.t('upload.done')} · ${state.dup} ${api.t('upload.already_have')} · ` +
                `${state.err} ${api.t('common.error')} · ${eta}`;
            const list = document.getElementById('tg-recent');
            if (list) list.innerHTML = recent.slice(-8).reverse()
                .map(n => `<li>${this.escapeHtml(n)}</li>`).join('');
        };
        paint();

        // Three at a time, which is what the estimate above is based on and
        // about half the box's cores: the OCR is CPU-bound and this machine is
        // also serving the family the app while it runs.
        const CONCURRENCY = 3;
        let cursor = 0;
        const worker = async () => {
            while (!this.tgAbort) {
                const i = cursor++;
                if (i >= queue.length) return;
                const entry = queue[i];
                const { file, meta } = entry;
                let failed = null;
                let unreadable = false;

                // The bytes, with retries, and the real reason if they will
                // not come (see tgReadBytes).
                let payload = null;
                try {
                    payload = await this.tgReadBytes(file);
                } catch (e) {
                    unreadable = true;
                    failed = e.message;
                }

                if (!failed) {
                    try {
                        const fields = {};
                        if (meta.when) {
                            fields.year = meta.when.year;
                            fields.month = meta.when.month;
                            fields.day = meta.when.day;
                        }
                        if (meta.caption) fields.caption = meta.caption.slice(0, 4000);
                        if (meta.favorite) fields.favorite = 'true';
                        if (meta.messageId) fields.tg_message_id = meta.messageId;
                        const res = await api.requestWithProgress('/memes/', payload, null, fields);
                        if (res && res.duplicate) state.dup += 1; else state.ok += 1;
                        recent.push(file.name);
                        consecutiveUnreadable = 0;
                    } catch (e) {
                        failed = e.message || 'Upload failed';
                        // The server's own way of saying the body arrived with
                        // no file in it. Counted with the unreadable ones,
                        // because it is the same fault seen from the far end.
                        if (/field required/i.test(failed)) unreadable = true;
                    }
                }

                if (failed) {
                    state.err += 1;
                    failures.push({ name: file.name, path: entry.path, reason: failed });
                    // Logged with its INDEX, because where in the run a failure
                    // starts is half the diagnosis - a run that dies at the
                    // same ordinal every time is a different problem from one
                    // that dies at the same file.
                    if (window.applog) {
                        applog.push('error', `import #${i}: ${failed}`,
                                    { size: file.size });
                    }
                    if (unreadable) {
                        consecutiveUnreadable += 1;
                        if (consecutiveUnreadable >= UNREADABLE_LIMIT) {
                            this.tgHandlesLost = true;
                            this.tgAbort = true;
                        }
                    } else {
                        consecutiveUnreadable = 0;
                    }
                }
                state.done += 1;
                // Repainting on every file is nineteen thousand layouts. The
                // tail is what makes it look alive, so it is cheap and often
                // rather than exact.
                if (state.done % 5 === 0 || state.done === queue.length) paint();
            }
        };
        if (window.applog) applog.push('info', `import started: ${queue.length} files`);
        await Promise.all(Array.from({ length: Math.min(CONCURRENCY, queue.length) }, worker));
        paint();
        if (window.applog) {
            applog.push('info', `import finished: ${state.ok} stored, ${state.dup} already had, ` +
                                `${state.err} failed, breaker=${!!this.tgHandlesLost}`);
        }

        // WHAT FAILED IS KEPT, so it can be run again on its own. Relying on
        // the archive's deduplication to make a re-run cheap only works for
        // the files that got IN; the ones that failed are exactly the ones a
        // second full pass would have to discover all over again.
        this.tgFailed = failures;

        const failBox = document.getElementById('tg-failures');
        if (failBox) failBox.innerHTML = '';

        if (this.tgHandlesLost && failBox) {
            // The environment goes next to the reason, because the reason on
            // its own does not say WHICH browser refused - and the answer
            // differs between them. One screenshot should be enough to act
            // on; a round trip asking "which browser?" is a day.
            const ua = navigator.userAgent || '';
            const engine = /Firefox/.test(ua) ? 'Firefox'
                         : /Chrome|Chromium|Edg/.test(ua) ? 'Chrome'
                         : /Safari/.test(ua) ? 'Safari' : 'unknown browser';
            failBox.innerHTML =
                `<div class="error"><strong>${api.t('tgimport.handles_lost')}</strong>` +
                `<br><span class="upload-file-size">${this.escapeHtml(engine)} · ` +
                `${this.escapeHtml(navigator.platform || '')}</span></div>`;
        }

        // EVERY failure, grouped by reason. The oversized videos land here as
        // one group with a count, which is the honest outcome of keeping the
        // size limit rather than something the run has to hide.
        if (failures.length && failBox) {
            const byReason = {};
            failures.forEach(f => { (byReason[f.reason] = byReason[f.reason] || []).push(f.name); });
            const rows = Object.entries(byReason).map(([reason, names]) =>
                `<li><strong>${names.length}</strong> ${this.escapeHtml(reason)}` +
                `<br><span class="upload-file-size">${this.escapeHtml(names.slice(0, 5).join(', '))}` +
                `${names.length > 5 ? ' +' + (names.length - 5) : ''}</span></li>`).join('');
            failBox.innerHTML +=
                `<div class="error"><strong>${failures.length} ${api.t('common.error')}</strong>` +
                `<ul class="upload-errors">${rows}</ul></div>` +
                `<button type="button" class="btn" id="tg-retry">` +
                `${api.t('tgimport.retry').replace('{n}', failures.length)}</button>`;
            const retry = document.getElementById('tg-retry');
            if (retry) retry.addEventListener('click', () => this.tgRetryFailed());
        }

        const stop = document.getElementById('tg-stop');
        if (stop) stop.remove();
        this.flash(this.tgAbort ? api.t("tgimport.stopped") : api.t("tgimport.finished"));
        if (startBtn) startBtn.disabled = false;
    }

    /* Run again, over the failures only.
     *
     * Re-bound against the CURRENT queue by path rather than reusing the File
     * objects that failed: when the cause was the browser losing the folder,
     * those handles are dead for good and retrying them is guaranteed to fail
     * exactly as before. Pick the folder again and this picks up the fresh
     * handles; the entries it cannot find any more are reported rather than
     * dropped silently.
     */
    tgRetryFailed() {
        const failed = this.tgFailed || [];
        if (!failed.length) return;
        const byPath = new Map((this.tgQueue || []).map(q => [q.path, q]));
        const again = [];
        let gone = 0;
        failed.forEach(f => {
            const entry = byPath.get(f.path);
            if (entry) again.push(entry); else gone += 1;
        });
        if (!again.length) {
            this.flash(api.t('tgimport.repick'), 'error');
            return;
        }
        if (gone) this.flash(api.t('tgimport.some_gone').replace('{n}', gone), 'error');
        // RETURNED, not fired and forgotten: a caller that cannot await the
        // retry cannot tell whether it worked, and the first thing to try was
        // a harness reading the failure list a moment before the run replaced
        // it - reporting the retry as a total failure while it was still
        // running successfully.
        return this.tgImportStart(again);
    }

    /* Ask AI (SRQ-2.6.3, SRQ-2.6.4, SRQ-2.11.4).
     *
     * Two buttons, not one, because the two routes answer different questions
     * and always did - one returns a meme you own, the other a suggestion that
     * may not exist. Every answer carries its origin in words, from the
     * `source` field the server sends. There was no AI view here at all before
     * this, so the two API methods in utils/api.js had never been called. */
    async loadAiView() {
        const mainContent = document.getElementById('main-content');
        mainContent.innerHTML = `
            <div class="settings-page">
                <h2>${api.t('nav.ai')}</h2>
                <p class="cache-usage">${api.t('ai.explain')}</p>
                <div class="form-group">
                    <input type="text" id="ai-prompt" placeholder="${api.t('ai.placeholder')}" autocomplete="off">
                </div>
                <div class="form-row">
                    <button class="btn btn-primary" id="ai-own">${api.t('ai.from_archive')}</button>
                    <button class="btn" id="ai-web">${api.t('ai.from_internet')}</button>
                </div>
                <div id="ai-result"></div>
            </div>`;

        const ask = async (fn) => {
            const prompt = document.getElementById('ai-prompt').value.trim();
            const box = document.getElementById('ai-result');
            if (!prompt) { box.innerHTML = `<div class="error">${api.t('ai.need_prompt')}</div>`; return; }
            box.innerHTML = `<div class="loading">${api.t('common.loading')}</div>`;
            try {
                const data = await fn(prompt);
                box.innerHTML = this.renderAiResult(data);
            } catch (error) {
                box.innerHTML = `<div class="error">${this.escapeHtml(error.message)}</div>`;
            }
        };
        document.getElementById('ai-own').addEventListener('click', () => ask((p) => api.getAiMemeFromDb(p)));
        document.getElementById('ai-web').addEventListener('click', () => ask((p) => api.getAiMemeFromInternet(p)));
    }

    /* The provenance badge. The label is not decoration: a meme from the
     * archive is a thing you own and can open, a suggestion from the internet
     * is neither, and presenting them identically invites the reader to trust
     * the second as much as the first. */
    renderAiResult(data) {
        const source = data.source || 'no_answer';
        const label = api.t(`ai.source.${source}`);
        const badge = `<span class="ai-source" data-source="${this.escapeHtml(source)}">${this.escapeHtml(label)}</span>`;
        const note = data.ai_response
            ? `<p class="cache-usage">${this.escapeHtml(data.ai_response)}</p>` : '';

        // From the internet: a title, a description and a search link. There is
        // no image, and pretending otherwise would be the whole confusion.
        if (source === 'internet') {
            const m = data.meme || {};
            return `<div class="meme-detail-info">
                ${badge}
                <h3>${this.escapeHtml(m.title || '')}</h3>
                <p>${this.escapeHtml(m.description || '')}</p>
                ${m.search_url ? `<p><a class="back-link" href="${this.escapeHtml(m.search_url)}" target="_blank" rel="noopener noreferrer">${api.t('ai.open_search')} ↗</a></p>` : ''}
                ${note}
            </div>`;
        }

        const m = data.meme || {};
        // NO RESULT IS NO RESULT (2.7.0). This used to be unreachable, because
        // the server answered an unavailable model with a random meme; now it
        // is the honest empty answer, and it says what happened and offers the
        // two things that do work rather than leaving a dead end.
        if (!m.id) {
            return `<div class="meme-detail-info ai-empty">
                ${badge}
                <p>${this.escapeHtml(data.ai_response || api.t('ai.no_answer'))}</p>
                <div class="bulk-bar cardbar">
                    <button class="btn" data-on-click="loadView" data-args="${this.dataArgs(['timeline'])}">${api.t('ai.try_search')}</button>
                    ${this.has('random') ? `<button class="btn" data-on-click="loadView" data-args="${this.dataArgs(['random'])}">${api.t('random.another')}</button>` : ''}
                </div>
            </div>`;
        }
        return `<div class="meme-detail-info">
            ${badge}
            <img src="${HM_BASE}/api/memes/${m.id}/thumbnail?o=1${this.corrQ(m)}" alt="${this.escapeHtml(m.original_filename || '')}" class="meme-detail-img">
            ${note}
            <button class="btn btn-primary" data-on-click="openMeme" data-args="${this.dataArgs([m.id])}">${api.t('meme.open')}</button>
        </div>`;
    }

    async loadSettings() {
        const mainContent = document.getElementById('main-content');
        const currentLocale = localStorage.getItem(hmKey('locale')) || 'en';
        // Governed: the buttons show the household palette, read-only.
        const household = this.getHouseholdTheme();
        const theme = household || this.getTheme();
        const cache = this.getCachePrefs();
        const access = this.getAccessPrefs();
        mainContent.innerHTML = `
            <div class="settings-page">
                <h2>${api.t('settings.title')}</h2>
                <div class="settings-section">
                    <h3>${api.t('settings.language')}</h3>
                    <div class="form-group">
                        <select id="locale-select">
                            <option value="en" ${currentLocale === 'en' ? 'selected' : ''}>English</option>
                            <option value="de" ${currentLocale === 'de' ? 'selected' : ''}>Deutsch</option>
                            <option value="ru" ${currentLocale === 'ru' ? 'selected' : ''}>Русский</option>
                        </select>
                        <button class="btn btn-primary btn-sm" style="margin-top:0.5rem" id="save-locale">${api.t('common.save')}</button>
                    </div>
                </div>
                <div class="settings-section">
                    <h3>${api.t('settings.appearance')}</h3>
                    <div class="theme-toggle" role="group" aria-label="${api.t('settings.appearance')}">
                        ${['system', 'light', 'dark'].map(v => `<button type="button" data-theme-choice="${v}"
                            aria-pressed="${theme === v}" ${household ? 'disabled' : ''}>${api.t('settings.theme_' + v)}</button>`).join('')}
                    </div>
                    ${household ? `<p class="cache-usage">${api.t('settings.theme_managed')}</p>` : ''}
                </div>
                <!-- READING AND ACCESS. The opt-in half of accessibility, and
                     deliberately the smaller half: focus moving with the view,
                     a visible focus ring, accessible names, the document
                     language and the measured contrast are on for everybody.
                     What is here is preference, where there is no correct
                     answer to apply on somebody's behalf. -->
                <div class="settings-section">
                    <h3>${api.t('settings.access')}</h3>
                    <div class="cache-control">
                        <div class="cache-row">
                            <span>${api.t('settings.text_size')}</span>
                            <div class="theme-toggle" role="group"
                                 aria-label="${api.t('settings.text_size')}">
                                <button type="button" data-text-scale="100"
                                    aria-pressed="${access.textScale === '100'}"
                                    data-on-click="setTextScale" data-args="${this.dataArgs([hmKey('text_scale'),'100'])}">${
                                    api.t('settings.text_normal')}</button>
                                <button type="button" data-text-scale="115"
                                    aria-pressed="${access.textScale === '115'}"
                                    data-on-click="setTextScale" data-args="${this.dataArgs([hmKey('text_scale'),'115'])}">${
                                    api.t('settings.text_bigger')}</button>
                                <button type="button" data-text-scale="130"
                                    aria-pressed="${access.textScale === '130'}"
                                    data-on-click="setTextScale" data-args="${this.dataArgs([hmKey('text_scale'),'130'])}">${
                                    api.t('settings.text_biggest')}</button>
                            </div>
                        </div>
                        <div class="cache-row">
                            <label for="a11y-focus">
                                <input type="checkbox" id="a11y-focus" ${access.focusAlways ? 'checked' : ''}
                                    data-on-change="setAccessPref" data-args="${this.dataArgs([hmKey('focus_always'), {__from:"checkedBit"}])}">
                                <span>${api.t('settings.focus_always')}</span>
                            </label>
                        </div>
                        <div class="cache-row">
                            <label for="a11y-motion">
                                <input type="checkbox" id="a11y-motion" ${access.reduceMotion ? 'checked' : ''}
                                    data-on-change="setAccessPref" data-args="${this.dataArgs([hmKey('reduce_motion'), {__from:"checkedBit"}])}">
                                <span>${api.t('settings.reduce_motion')}</span>
                            </label>
                        </div>
                    </div>
                </div>
                <div class="settings-section">
                    <h3>${api.t('settings.offline')}</h3>
                    <div class="cache-control">
                        <div class="cache-row">
                            <label for="cache-enabled">
                                <input type="checkbox" id="cache-enabled" ${cache.enabled ? 'checked' : ''}>
                                <span>${api.t('settings.offline_enable')}</span>
                            </label>
                            <select id="cache-limit" aria-label="${api.t('settings.offline_limit')}" ${cache.enabled ? '' : 'disabled'}>
                                ${[50, 100, 250, 500].map(mb => `<option value="${mb}" ${cache.limitMb === mb ? 'selected' : ''}>${mb} MB</option>`).join('')}
                            </select>
                        </div>
                        <div class="cache-meter"><span id="cache-bar" style="width:0%"></span></div>
                        <div class="cache-usage" id="cache-usage">…</div>
                    </div>
                </div>
                <div class="settings-section">
                    <h3>${api.t('settings.account')}</h3>
                    <!-- The account is HMC's: sign-in, passphrase and removal
                         are there. Your data export stays, it is this app's
                         content. -->
                    ${this.managedNote('/_hmc/account')}

                    <hr class="sep">
                    <button class="btn" id="export-me">${api.t('settings.download_my_data')}</button>

                </div>
                <!-- NO ADMINISTRATION HERE OR ANYWHERE IN THE APP (HMC#557). Status,
                     text recognition and every household control are nodes HMC
                     draws in Settings › Apps; this page is a
                     person's own. -->
                <!-- SIGN OUT, AT THE BOTTOM OF THE PAGE.
                     It is also the last item in the account menu, and that is
                     not a duplicate: this page is where somebody ends up when
                     they came to change something about their account, and
                     from the bottom of it the menu is a scroll and two taps
                     away. Same rule as hmkit's "Save sits at the bottom of ALL
                     the folds" - the action belongs where the task ends. -->
                <div class="settings-section">
                    <button class="btn btn-danger" data-on-click="handleLogout">
                        ${api.t('nav.logout')}</button>
                </div>
            </div>
        `;

        // -- my account -------------------------------------------------

        const exportBtn = document.getElementById('export-me');
        if (exportBtn) exportBtn.addEventListener('click', async () => {
            this.clearFlash();
            exportBtn.disabled = true;
            const was = exportBtn.textContent;
            exportBtn.textContent = api.t('common.loading');
            try {
                const { blob, filename } = await api.downloadOwnData();
                // The zip cannot be a plain link: the route needs the bearer
                // token and a link sends only cookies. An object URL, and
                // revoked late - Safari cancels an in-flight download if it is
                // revoked immediately (the same trap as the diagnostics file).
                const url = URL.createObjectURL(blob);
                const a = document.createElement('a');
                a.href = url; a.download = filename;
                document.body.appendChild(a); a.click(); a.remove();
                setTimeout(() => URL.revokeObjectURL(url), 30000);
                this.flash(filename);
            } catch (err) { this.flash(err.message, 'error'); }
            finally { exportBtn.disabled = false; exportBtn.textContent = was; }
        });

        // -- theme ------------------------------------------------------
        mainContent.querySelectorAll('[data-theme-choice]').forEach((btn) => {
            btn.addEventListener('click', () => {
                this.setTheme(btn.dataset.themeChoice);
                mainContent.querySelectorAll('[data-theme-choice]').forEach((b) => {
                    b.setAttribute('aria-pressed', String(b === btn));
                });
            });
        });

        // -- offline cache ----------------------------------------------
        const cacheBox = document.getElementById('cache-enabled');
        const cacheLimit = document.getElementById('cache-limit');
        const renderUsage = async () => {
            const used = await this.cacheUsageBytes();
            const limit = parseInt(cacheLimit.value, 10) * 1024 * 1024;
            const mb = (n) => (n / (1024 * 1024)).toFixed(1);
            document.getElementById('cache-usage').textContent =
                `${mb(used)} MB / ${cacheLimit.value} MB`;
            document.getElementById('cache-bar').style.width =
                `${Math.min(100, limit ? (used / limit) * 100 : 0)}%`;
        };
        const applyCache = async () => {
            cacheLimit.disabled = !cacheBox.checked;
            this.setCachePrefs({
                enabled: cacheBox.checked,
                limitMb: parseInt(cacheLimit.value, 10),
            });
            await renderUsage();
        };
        cacheBox.addEventListener('change', applyCache);
        cacheLimit.addEventListener('change', applyCache);
        renderUsage();
        document.getElementById('save-locale').addEventListener('click', async () => {
            const locale = document.getElementById('locale-select').value;
            localStorage.setItem(hmKey('locale'), locale);
            api.setLocale(locale);
            await api.updatePreferences({ interface_locale: locale });
            await api.loadTranslations(locale);
            this.applyLocaleLang(locale);
            this.applyTranslations();
            this.loadSettings();
        });
    }

    /* REPORT: one field, and it opens in place.
     *
     * Not a modal. A person reporting a picture is looking at the picture, and
     * a dialog that covers it makes them describe from memory something that
     * was on screen a moment ago. It sits under the buttons, with the meme
     * still visible above it. */
    openReport(memeId) {
        const box = document.getElementById('report-box');
        if (!box) return;
        if (box.dataset.open === '1') { box.innerHTML = ''; box.dataset.open = '0'; return; }
        box.dataset.open = '1';
        box.innerHTML = `
            <div class="report-form">
                <label for="report-body">${api.t('report.label')}</label>
                <textarea id="report-body" rows="3" maxlength="2000"
                          placeholder="${api.t('report.placeholder')}"></textarea>
                <div class="bulk-bar">
                    <button class="btn btn-primary" data-on-click="sendReport" data-args="${this.dataArgs([memeId])}">${api.t('report.send')}</button>
                </div>
            </div>`;
        const t = document.getElementById('report-body');
        if (t) t.focus();
    }

    async sendReport(memeId) {
        const t = document.getElementById('report-body');
        const body = (t && t.value || '').trim();
        if (!body) return;
        try {
            await api.request(`/memes/${memeId}/report`, {
                method: 'POST', body: JSON.stringify({ body }),
            });
            const box = document.getElementById('report-box');
            /* The form is REPLACED by the thank-you rather than closed. A form
             * that vanishes on submit leaves somebody wondering whether it
             * sent, and the commonest response to that is to send it again. */
            if (box) { box.innerHTML = `<p class="admin-note">${api.t('report.thanks')}</p>`; box.dataset.open = '0'; }
        } catch (e) { this.flash(e.message, 'error'); }
    }


    /* THE MEME CREATOR.
     *
     * Two ways to a background and neither is first: search by keyword, or
     * bring your own (a file, a link, or a plain colour). They answer
     * different situations - "I want the Drake one" and "I already have the
     * picture" - so one being the default would be wrong half the time.
     *
     * Everything is drawn in the browser. The server has no font stack worth
     * the name, and the person is looking at the result while they make it. */

    /* Colour on the SAME kind of slider as size, because they are the same
     * kind of decision and two different controls for "how does the text look"
     * is two things to learn. A native colour input opens an operating-system
     * picker with an eyedropper and a hex field, which is a lot of machinery
     * for a choice between white and yellow.
     *
     * White and black FIRST: they are what a meme is set in, and a hue wheel
     * cannot produce either. The rest is a spectrum at full saturation, which
     * is what a slider is good at. */
    static CAPTION_COLOURS = [
        '#ffffff', '#000000',
        '#e53935', '#fb8c00', '#fdd835', '#43a047',
        '#00acc1', '#1e88e5', '#5e35b1', '#d81b60',
    ];

    /* Room UNDER the picture, so a caption can sit below it rather than on it.
     * Sized for the largest font the slider offers plus a line's leading, so
     * the biggest text still fits without being cropped - measuring it against
     * the CURRENT font would make the strip resize under the text as it grew,
     * which moves everything else while somebody is dragging.
     *
     * It is TRIMMED ON SAVE when nothing is in it: a white bar under every
     * meme that never used one is a worse default than a strip that appears
     * when it is wanted. */
    static SKIRT = Math.round(96 * 1.6);

    loadCreate() {
        const main = document.getElementById('main-content');
        if (!this.isOnline) { main.innerHTML = `<div class="error">${api.t('offline')}</div>`; return; }
        this._bg = null;
        this._caps = [
            { text: '', x: 0.5, y: 0.10, colour: 0 },
            { text: '', x: 0.5, y: 0.90, colour: 0 },
        ];
        this._drag = null;
        main.innerHTML = `
            <div class="create-page">
                <h2>${api.t('create.title')}</h2>

                <div class="create-sources">
                    <section class="create-source">
                        <h4>${api.t('create.search')}</h4>
                        <div class="bulk-bar">
                            <input type="search" id="bg-q" class="timeline-search"
                                   placeholder="${api.t('create.search_ph')}"
                                   aria-label="${api.t('create.search_ph')}">
                            <button class="btn" data-on-click="searchBackgrounds">${api.t('create.find')}</button>
                        </div>
                        <div id="bg-grid" class="bg-grid"></div>
                    </section>
                    <section class="create-source">
                        <h4>${api.t('create.own')}</h4>
                        <div class="form-group">
                            <input type="file" id="bg-file" accept="image/*" data-on-change="useOwnBackground" data-args="${this.dataArgs(['file'])}">
                        </div>
                        <div class="bulk-bar">
                            <input type="url" id="bg-url" class="timeline-search"
                                   placeholder="https://…" aria-label="${api.t('create.link')}">
                            <button class="btn" data-on-click="useOwnBackground" data-args="${this.dataArgs(['url'])}">${api.t('create.fetch')}</button>
                        </div>
                        <!-- KEEP IT FOR NEXT TIME. Imgflip and memegen carry
                             about 300 templates between them and not one with
                             a Cyrillic name, so the templates this family
                             actually uses can only ever come from this family.
                             Anybody may add one, not just an admin: a library
                             only an admin can grow is one that does not. -->
                        <div class="bulk-bar" id="keep-row" hidden>
                            <input type="text" id="keep-name" class="timeline-search"
                                   placeholder="${api.t('create.keep_name')}"
                                   aria-label="${api.t('create.keep_name')}">
                            <button class="btn" data-on-click="keepTemplate">${api.t('create.keep')}</button>
                        </div>
                    </section>
                </div>

                <div id="create-error"></div>

                <div class="create-editor">
                    <canvas id="meme-canvas" width="800" height="800"></canvas>
                    <div class="create-fields">
                        <div id="cap-list"></div>
                        <button class="btn btn-sm" id="cap-add" data-on-click="addCaption">
                            ${api.t('create.add_field')}</button>
                        <p class="cache-usage">${api.t('create.drag_note')}</p>
                        <div class="bulk-bar cardbar">
                            <button class="btn btn-primary" data-on-click="saveCreated">${api.t('create.save')}</button>
                            <!-- SAVING TO THE DEVICE IS ENTIRELY CLIENT-SIDE:
                                 canvas to blob to a download or the share sheet. -->
                            <button class="btn" data-on-click="exportCreated">${api.t('create.export')}</button>
                        </div>
                    </div>
                </div>
            </div>`;
        this.measureHeader();
        this.renderCaptionFields();
        this.bindCanvasDrag();
        this.drawMeme();
        document.getElementById('bg-q')
            .addEventListener('keydown', (e) => { if (e.key === 'Enter') this.searchBackgrounds(); });
        this.searchBackgrounds();
    }

    /* Three at most. A fourth is not a feature anybody asked for and every one
     * of them is a row of controls beside a canvas that is already the widest
     * thing on the page. */
    addCaption() {
        if (this._caps.length >= 3) return;
        this._caps.push({ text: '', x: 0.5, y: 0.5, colour: 0, rot: 0 });
        this.renderCaptionFields();
        this.drawMeme();
    }

    removeCaption(i) {
        this._caps.splice(i, 1);
        if (!this._caps.length) this._caps.push({ text: '', x: 0.5, y: 0.5, colour: 0, rot: 0 });
        this.renderCaptionFields();
        this.drawMeme();
    }

    renderCaptionFields() {
        const box = document.getElementById('cap-list');
        if (!box) return;
        const palette = HMediaApp.CAPTION_COLOURS;
        box.innerHTML = this._caps.map((c, i) => `
            <div class="cap-row">
                <div class="form-group">
                    <label for="cap-t-${i}">${api.t('create.line')} ${i + 1}</label>
                    <input type="text" id="cap-t-${i}" value="${this.escapeHtml(c.text)}"
                           data-on-input="setCaption" data-args="${this.dataArgs([i, 'text', {__from:"value"}])}">
                </div>
                <div class="cap-sliders">
                    <label class="cap-slider">
                        <span>${api.t('create.size')}</span>
                        <input type="range" min="24" max="96" value="${c.size || 56}"
                               data-on-input="setCaption" data-args="${this.dataArgs([i, 'size', {__from:"valueNumber"}])}">
                    </label>
                    <label class="cap-slider">
                        <span>${api.t('create.colour')}</span>
                        <input type="range" min="0" max="${palette.length - 1}" value="${c.colour}"
                               data-on-input="setCaption" data-args="${this.dataArgs([i, 'colour', {__from:"valueNumber"}])}">
                        <i class="cap-swatch" id="cap-sw-${i}"
                           style="background:${palette[c.colour]}"></i>
                    </label>
                    <!-- A SLIDER AS WELL AS THE HANDLE. The handle is the
                         direct way and needs a pointer and a steady hand; this
                         one is reachable with a keyboard, lands on exact
                         values, and is how you undo a drag that went too far.
                         Same reasoning as the map's globe: the control does
                         not depend on how you got here. -->
                    <label class="cap-slider">
                        <span>${api.t('create.rotation')}</span>
                        <input type="range" min="-180" max="180" step="1"
                               value="${Math.round(((c.rot || 0) * 180) / Math.PI)}"
                               aria-label="${api.t('create.rotation')}"
                               data-on-input="setCaptionRotation" data-args="${this.dataArgs([i, {__from:"value"}])}">
                        <i class="cap-deg" id="cap-rv-${i}">${
                            Math.round(((c.rot || 0) * 180) / Math.PI)}°</i>
                    </label>
                </div>
                ${this._caps.length > 1
                    ? `<button class="btn btn-sm btn-danger" data-on-click="removeCaption" data-args="${this.dataArgs([i])}"
                               aria-label="${api.t('create.remove_field')}"
                               title="${api.t('create.remove_field')}">×</button>` : ''}
            </div>`).join('');
    }

    /* STRAIGHT IS A SPECIAL CASE and has to be reachable with a finger.
     * Within four degrees of any right angle the rotation snaps to it -
     * "nearly level" is a mistake every time, and without a snap a dragged
     * caption is never quite straight again. */
    _snap(rad) {
        const step = Math.PI / 2;
        const near = Math.round(rad / step) * step;
        return Math.abs(rad - near) < 0.07 ? near : rad;
    }

    setCaptionRotation(i, degrees) {
        const cap = this._caps[i];
        if (!cap) return;
        cap.rot = this._snap((parseFloat(degrees) || 0) * Math.PI / 180);
        this._sel = i;
        this._pulse(true);
        this.drawMeme();
        const out = document.getElementById(`cap-rv-${i}`);
        if (out) out.textContent = `${Math.round((cap.rot * 180) / Math.PI)}°`;
    }

    setCaption(i, key, value) {
        if (!this._caps[i]) return;
        this._caps[i][key] = value;
        if (key === 'colour') {
            const sw = document.getElementById(`cap-sw-${i}`);
            if (sw) sw.style.background = HMediaApp.CAPTION_COLOURS[value];
        }
        this.drawMeme();
    }

    /* DRAGGING, in canvas coordinates rather than screen ones.
     *
     * The canvas is displayed scaled (`max-width:100%`), so a pointer position
     * has to be divided by that scale or the text jumps away from the finger
     * on any screen narrower than 800px - which is every phone, i.e. the case
     * this is for. `getBoundingClientRect` gives the displayed size and the
     * canvas knows its own; the ratio between them is the whole correction.
     *
     * Pointer events, not mouse events: one set of handlers for a finger, a
     * pen and a mouse, and `setPointerCapture` keeps the drag alive when the
     * finger leaves the canvas - which it does constantly when you are
     * dragging something to the very edge. */
    bindCanvasDrag() {
        const c = document.getElementById('meme-canvas');
        if (!c) return;
        const at = (e) => {
            const r = c.getBoundingClientRect();
            return { x: (e.clientX - r.left) * (c.width / r.width),
                     y: (e.clientY - r.top) * (c.height / r.height) };
        };
        c.addEventListener('pointerdown', (e) => {
            const p = at(e);

            // THE HANDLE FIRST. It sits above the box and can overlap the
            // caption above it; testing the text first would make the handle
            // unreachable exactly when two captions are close together, which
            // is when you most want to turn one of them.
            const h = this._handleAt;
            if (this._sel !== null && this._sel !== undefined && h
                && Math.hypot(p.x - h.x, p.y - h.y) < 26) {
                this._mode = 'rotate';
                c.setPointerCapture(e.pointerId);
                e.preventDefault();
                return;
            }

            let best = null, bestD = Infinity;
            this._caps.forEach((cap, i) => {
                if (!cap.text) return;
                const dx = p.x - cap.x * c.width, dy = p.y - cap.y * c.height;
                const d = Math.hypot(dx, dy);
                // A generous radius: the hit target is the line of text, and a
                // pixel-exact one is unusable with a finger.
                if (d < bestD && d < Math.max(60, (cap.size || 56))) { best = i; bestD = d; }
            });
            if (best === null) {
                // Tapping the picture puts the box away. Somewhere to click to
                // deselect is the other half of having a selection at all.
                if (this._sel !== null) { this._sel = null; this._pulse(false); this.drawMeme(); }
                return;
            }
            this._sel = best;
            this._drag = best;
            this._mode = 'move';
            this.renderCaptionFields();
            this._pulse(true);
            c.setPointerCapture(e.pointerId);
            e.preventDefault();
        });
        c.addEventListener('pointermove', (e) => {
            if (this._drag === null) return;
            const p = at(e);
            const cap = this._caps[this._drag];
            if (this._mode === 'rotate') {
                // The angle from the caption's own anchor to the finger, with
                // the zero pointing UP because that is where the handle rests -
                // so the handle stays under the finger rather than jumping a
                // quarter turn the moment it is grabbed.
                const ang = Math.atan2(p.y - cap.y * c.height, p.x - cap.x * c.width)
                            + Math.PI / 2;
                cap.rot = this._snap(ang);
                this.renderCaptionFields();
            } else {
                cap.x = Math.min(1, Math.max(0, p.x / c.width));
                cap.y = Math.min(1, Math.max(0, p.y / c.height));
            }
            this.drawMeme();
        });
        const stop = () => { this._drag = null; this._mode = null; };
        c.addEventListener('pointerup', stop);
        c.addEventListener('pointercancel', stop);
    }

    /* The canvas is the picture plus a skirt underneath. Everything is drawn
     * against the FULL height, so a caption dragged below the image lands on
     * the white and is legible there without any special case. */
    drawMeme() {
        const c = document.getElementById('meme-canvas');
        if (!c) return;
        const ctx = c.getContext('2d');
        const bg = this._bg;
        const w = 800;
        const imgH = bg
            ? Math.round(800 * (bg.naturalHeight / bg.naturalWidth)) || 800
            : 800;
        c.width = w;
        c.height = imgH + HMediaApp.SKIRT;
        this._imgH = imgH;

        ctx.fillStyle = '#ffffff';
        ctx.fillRect(0, 0, c.width, c.height);
        if (bg) ctx.drawImage(bg, 0, 0, w, imgH);
        else {
            ctx.fillStyle = '#e9eaec';
            ctx.fillRect(0, 0, w, imgH);
        }

        ctx.textAlign = 'center';
        // Where each caption ended up, in canvas pixels. Recorded while
        // drawing rather than recomputed for the hit test: the box has to be
        // the one that was actually painted, or the handle sits somewhere the
        // text is not (hmkit blocks/testing.md - a DOM node is not a pixel,
        // and neither is a remembered constant).
        this._capBoxes = [];
        this._caps.forEach((cap, i) => {
            if (!cap.text) { this._capBoxes.push(null); return; }
            const size = cap.size || 56;
            const rot = cap.rot || 0;
            ctx.font = `700 ${size}px Impact, "Arial Black", system-ui, sans-serif`;
            ctx.lineWidth = Math.max(2, size / 12);
            ctx.strokeStyle = '#000';
            ctx.fillStyle = HMediaApp.CAPTION_COLOURS[cap.colour] || '#fff';

            // WRAPPED AGAINST THE UNROTATED WIDTH. A line that fits across the
            // picture still fits when the block is turned; measuring against
            // the rotated extent would re-wrap the text every few degrees,
            // which reads as the words rearranging themselves as you drag.
            const lines = this._wrapText(ctx, cap.text.toUpperCase(), c.width - 40);
            const cx = cap.x * c.width, cy = cap.y * c.height;
            const lineH = size * 1.1;
            const wide = Math.max(...lines.map(l => ctx.measureText(l).width));

            ctx.save();
            ctx.translate(cx, cy);
            ctx.rotate(rot);
            let y = -((lines.length - 1) * lineH) / 2;
            for (const line of lines) {
                // The outline is not decoration: white text on a light
                // photo is invisible, and a generator that produces
                // unreadable memes on half its backgrounds is one nobody uses
                // twice. Black text gets it too - it is what separates the
                // letters from a dark picture.
                ctx.strokeText(line, 0, y);
                ctx.fillText(line, 0, y);
                y += lineH;
            }
            ctx.restore();

            this._capBoxes.push({
                cx, cy, rot,
                w: wide + size * 0.4,
                h: lines.length * lineH + size * 0.3,
            });
        });

        this._drawSelection(ctx);
    }

    /* THE SELECTION BOX: sides, corners and a rotation arrow above it.
     *
     * Drawn on the canvas rather than as DOM overlaid on it, because the
     * canvas is scaled by CSS to whatever width the screen gives it - an
     * overlay would need the same transform applied by hand and would drift
     * from the thing it is meant to be around at every width but one.
     *
     * The dashes travel, which is what makes it read as "this is selected"
     * rather than as part of the picture. Stopped for anybody who has asked
     * for reduced motion, and stopped entirely when nothing is selected: a
     * canvas redrawing sixty times a second on a phone for a decoration is a
     * battery cost with no reader. */
    _drawSelection(ctx) {
        const i = this._sel;
        const box = (this._capBoxes || [])[i === undefined ? -1 : i];
        if (!box) return;

        const dpr = 1;
        ctx.save();
        ctx.translate(box.cx, box.cy);
        ctx.rotate(box.rot);

        const hw = box.w / 2, hh = box.h / 2;
        ctx.lineWidth = 2 * dpr;
        ctx.strokeStyle = '#ff543a';
        ctx.setLineDash([10, 7]);
        ctx.lineDashOffset = -(this._selPhase || 0);
        ctx.strokeRect(-hw, -hh, box.w, box.h);

        // Corners, solid, so the shape is legible in a still screenshot and
        // for anybody the moving dashes are switched off for.
        ctx.setLineDash([]);
        ctx.fillStyle = '#ff543a';
        const k = 7;
        [[-hw, -hh], [hw, -hh], [-hw, hh], [hw, hh]].forEach(([x, y]) => {
            ctx.fillRect(x - k / 2, y - k / 2, k, k);
        });

        // The rotation handle, on a stalk above the box.
        const armY = -hh - 34;
        ctx.beginPath();
        ctx.moveTo(0, -hh);
        ctx.lineTo(0, armY + 11);
        ctx.stroke();
        ctx.beginPath();
        ctx.arc(0, armY, 11, 0, Math.PI * 2);
        ctx.fillStyle = '#ff543a';
        ctx.fill();
        // An arrow curling round it, so the handle says what it does rather
        // than being a dot you discover by dragging.
        ctx.beginPath();
        ctx.strokeStyle = '#fff';
        ctx.lineWidth = 2;
        ctx.arc(0, armY, 5.5, Math.PI * 0.6, Math.PI * 2.1);
        ctx.stroke();
        ctx.beginPath();
        ctx.fillStyle = '#fff';
        ctx.moveTo(4.0, armY - 6.5);
        ctx.lineTo(9.0, armY - 4.0);
        ctx.lineTo(3.6, armY - 1.0);
        ctx.closePath();
        ctx.fill();

        ctx.restore();
        this._handleAt = {
            x: box.cx + Math.sin(box.rot) * (box.h / 2 + 34),
            y: box.cy - Math.cos(box.rot) * (box.h / 2 + 34),
        };
    }

    /* One frame loop for the travelling dashes, started only while something
     * is selected. */
    _pulse(on) {
        const reduce = this.prefersReducedMotion();
        if (this._pulseId) { cancelAnimationFrame(this._pulseId); this._pulseId = null; }
        if (!on || reduce) return;
        const step = () => {
            this._selPhase = ((this._selPhase || 0) + 0.6) % 17;
            this.drawMeme();
            this._pulseId = requestAnimationFrame(step);
        };
        this._pulseId = requestAnimationFrame(step);
    }

    _wrapText(ctx, text, max) {
        const words = text.split(/\s+/).filter(Boolean);
        const lines = [];
        let line = '';
        for (const w of words) {
            const next = line ? `${line} ${w}` : w;
            if (ctx.measureText(next).width > max && line) { lines.push(line); line = w; }
            else line = next;
        }
        if (line) lines.push(line);
        return lines;
    }

    /* The skirt is trimmed when nothing was put in it. A white bar under every
     * meme that never used one is a worse default than a strip that appears
     * when it is wanted - and the person who dragged a caption down there
     * clearly wants it kept. */
    _rendered() {
        const c = document.getElementById('meme-canvas');
        const used = this._caps.some(cap => cap.text && cap.y * c.height > this._imgH);
        if (used) return c;
        const out = document.createElement('canvas');
        out.width = c.width; out.height = this._imgH;
        out.getContext('2d').drawImage(c, 0, 0);
        return out;
    }

    _blob() {
        return new Promise((res, rej) => this._rendered().toBlob(
            (b) => b ? res(b) : rej(new Error('could not render')), 'image/png'));
    }

    /* TAKE IT AWAY WITH YOU.
     *
     * `navigator.share` with a file is what gives an iPhone the sheet people
     * expect - Save to Photos, Copy, Messages - and there is no way to reach
     * Photos from a web page otherwise. It needs a SECURE CONTEXT, so it is
     * absent over plain http on the LAN, and `canShare` must be asked about
     * the actual files rather than merely existing: Safari has shipped
     * `share` without file support before, and a `share` that rejects looks to
     * the person like a button that does nothing.
     *
     * The download link is the fallback and is what desktop wants anyway. */
    async exportCreated() {
        const err = document.getElementById('create-error');
        err.innerHTML = '';
        try {
            const blob = await this._blob();
            const file = new File([blob], 'meme.png', { type: 'image/png' });
            if (navigator.canShare && navigator.canShare({ files: [file] })) {
                await navigator.share({ files: [file] });
                return;
            }
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = 'meme.png';
            document.body.appendChild(a);
            a.click();
            a.remove();
            // Late, because Safari cancels an in-flight download when the
            // object URL is revoked - the same lesson as the data export.
            setTimeout(() => URL.revokeObjectURL(url), 30000);
        } catch (e) {
            // A cancelled share sheet rejects with AbortError, and telling
            // somebody their deliberate "cancel" failed is noise.
            if (e && e.name === 'AbortError') return;
            err.innerHTML = `<div class="error">${this.escapeHtml(e.message)}</div>`;
        }
    }

    async searchBackgrounds() {
        const grid = document.getElementById('bg-grid');
        const q = (document.getElementById('bg-q') || {}).value || '';
        grid.innerHTML = `<p class="cache-usage">…</p>`;
        try {
            const r = await api.request(`/create/backgrounds?q=${encodeURIComponent(q.trim())}`);
            grid.innerHTML = r.backgrounds.map((b, i) => b.kind === 'colour'
                ? `<button class="bg-swatch" style="background:${b.colour}"
                           title="${this.escapeHtml(b.name)}" aria-label="${this.escapeHtml(b.name)}"
                           data-on-click="pickBackground" data-args="${this.dataArgs([i])}"></button>`
                /* The THUMBNAIL where there is one - an Openverse result can
                 * be a 4000px original, and twenty of those is a grid that
                 * takes a minute to appear on a phone. The licence and the
                 * creator are in the tooltip because `by` and `by-sa` want
                 * credit, and a chooser that knows and does not say has made
                 * the decision for you. */
                : b.kind === 'mine'
                ? `<span class="bg-thumb bg-mine" title="${this.escapeHtml(
                            [b.name, b.keywords].filter(Boolean).join(' · '))}">
                       <img src="${this.escapeHtml(b.url)}" alt="" loading="lazy"
                            data-on-click="pickBackground" data-args="${this.dataArgs([i])}">
                       <span class="bg-lic">${this.escapeHtml(api.t('create.mine'))}</span>
                       ${b.can_delete ? `<button class="bg-del"
                            aria-label="${api.t('create.remove_field')}"
                            data-on-click="removeTemplate" data-args="${this.dataArgs([b.id])}" data-stop>×</button>` : ''}
                   </span>`
                : `<button class="bg-thumb" title="${this.escapeHtml(
                            [b.name, b.licence, b.creator].filter(Boolean).join(' · '))}"
                           aria-label="${this.escapeHtml(b.name)}" data-on-click="pickBackground" data-args="${this.dataArgs([i])}">
                       <img src="${this.escapeHtml(b.thumb || b.url)}" alt="" loading="lazy">
                       ${b.licence ? `<span class="bg-lic">${this.escapeHtml(b.licence)}</span>` : ''}
                   </button>`).join('')
                || `<p class="admin-note">${api.t('create.none')}</p>`;
            this._bgList = r.backgrounds;
        } catch (e) { grid.innerHTML = `<div class="error">${this.escapeHtml(e.message)}</div>`; }
    }

    /* The chosen background is fetched BY THE SERVER and handed back as a data
     * URL. A canvas that has drawn an image from another origin is tainted and
     * `toBlob` throws - so the picture has to arrive same-origin, and that is
     * also the only reason the server fetches a link at all. */
    async pickBackground(i) {
        const b = (this._bgList || [])[i];
        if (!b) return;
        const form = new FormData();
        if (b.kind === 'colour') form.append('colour', b.colour);
        else if (b.kind === 'mine') {
            /* Already ours and already same-origin, so it does not go back out
             * through the fetcher - and it must not: `check_public_url` refuses
             * an address on this network, which is exactly what this is. */
            const res = await fetch(b.url, { headers: api.token
                ? { Authorization: `Bearer ${api.token}` } : {} });
            form.append('file', await res.blob(), 'template.png');
        } else form.append('url', b.url);
        await this._loadBackground(form);
    }

    async useOwnBackground(how) {
        const form = new FormData();
        if (how === 'file') {
            const f = document.getElementById('bg-file');
            if (!f || !f.files.length) return;
            form.append('file', f.files[0]);
        } else {
            const u = document.getElementById('bg-url');
            if (!u || !u.value.trim()) return;
            form.append('url', u.value.trim());
        }
        await this._loadBackground(form);
    }

    async _loadBackground(form) {
        const err = document.getElementById('create-error');
        err.innerHTML = '';
        try {
            const r = await api.requestForm('/create/background', form);
            await new Promise((resolve, reject) => {
                const img = new Image();
                img.onload = () => { this._bg = img; resolve(); };
                img.onerror = () => reject(new Error('could not draw that image'));
                img.src = r.data_url;
            });
            this._bgBlob = await (await fetch(r.data_url)).blob();
            const keep = document.getElementById('keep-row');
            if (keep) keep.hidden = false;
            this.drawMeme();
        } catch (e) {
            err.innerHTML = `<div class="error">${this.escapeHtml(e.message)}</div>`;
        }
    }

    /* Keep the CHOSEN background, not the finished meme: a template is the
     * blank thing you write on, and saving one with somebody's caption already
     * burnt into it makes it useless for the next person. */
    async keepTemplate() {
        const err = document.getElementById('create-error');
        const nameEl = document.getElementById('keep-name');
        const name = (nameEl && nameEl.value || '').trim();
        if (!this._bgBlob || !name) {
            err.innerHTML = `<div class="error">${this.escapeHtml(api.t('create.keep_needs_name'))}</div>`;
            return;
        }
        try {
            const form = new FormData();
            form.append('file', this._bgBlob, 'template.png');
            form.append('name', name);
            await api.requestForm('/create/templates', form);
            nameEl.value = '';
            this.flash(api.t('create.kept'));
            this.searchBackgrounds();
        } catch (e) { err.innerHTML = `<div class="error">${this.escapeHtml(e.message)}</div>`; }
    }

    async removeTemplate(id) {
        if (!confirm(api.t('create.remove_confirm'))) return;
        try {
            await api.request(`/create/templates/${id}`, { method: 'DELETE' });
            this.searchBackgrounds();
        } catch (e) { this.flash(e.message, 'error'); }
    }

    async saveCreated() {
        const err = document.getElementById('create-error');
        err.innerHTML = '';
        try {
            const blob = await this._blob();
            const form = new FormData();
            form.append('file', blob, 'created.png');
            // The caption goes with it, so the archive indexes what we TYPED
            // rather than what tesseract makes of our own rendering.
            form.append('caption', this._caps.map(c => c.text).filter(Boolean).join('\n'));
            const r = await api.requestForm('/create/', form);
            this.flash(r.duplicate ? api.t('create.duplicate') : api.t('create.saved'));
            this.openMeme(r.id);
        } catch (e) {
            err.innerHTML = `<div class="error">${this.escapeHtml(e.message)}</div>`;
        }
    }


    /* IS THIS PAGE STILL THE ONE THAT IS DEPLOYED? (hmkit design/webapp.md 5b)
     *
     * An installed PWA has no address bar and therefore no reload button. A
     * phone that added this app in July runs July's JavaScript against
     * September's API, and the way that shows up is not "it looks old" - it is
     * a blank list or a silent 400, reported as "it stopped working".
     *
     * The version comes from the API, never from a meta tag: iOS keeps the
     * <head> an installed app was installed with, so a version baked into the
     * document is the version from the day it went on the home screen and can
     * never change - which is exactly the mismatch this exists to detect. */
    startVersionWatch() {
        // Recorded ONCE. Comparing against the last thing seen instead would
        // make a deploy that happens twice in a minute flicker the banner.
        this._loadedVersion = null;
        const check = () => this.checkVersion();

        this.checkVersion().then(() => {
            /* The trigger that matters: a phone app is not closed, it is put
             * in a pocket. The next time somebody looks at it is the moment to
             * ask, and it costs one request per return rather than one every
             * thirty seconds forever. */
            document.addEventListener('visibilitychange', () => {
                if (document.visibilityState === 'visible') check();
            });
            // For the desktop tab that never loses visibility. Half an hour.
            setInterval(check, 30 * 60 * 1000);
            if (navigator.serviceWorker) {
                // Fires when a new worker takes over, i.e. exactly when the
                // shell changed underneath this page.
                navigator.serviceWorker.addEventListener('controllerchange', check);
            }
        });
    }

    async checkVersion() {
        try {
            // no-store: a version endpoint answered from a cache can never
            // report a change, and this is the one route where that is fatal
            // rather than merely stale.
            const r = await fetch(HM_BASE + '/api/version', { cache: 'no-store' });
            const { version } = await r.json();
            if (!version) return;
            if (!this._loadedVersion) { this._loadedVersion = version; return; }
            if (version !== this._loadedVersion) this.showUpdateBanner(version);
        } catch (e) { /* offline is not out of date */ }
    }

    /* OFFERED, NEVER TAKEN. An app that reloads itself throws away whatever was
     * being typed, at the least predictable moment - because the longest
     * anybody has been on a page is halfway through a form. The banner is
     * persistent and blocks nothing. */
    showUpdateBanner(version) {
        if (document.getElementById('update-banner')) return;
        const el = document.createElement('div');
        el.id = 'update-banner';
        el.className = 'update-banner';
        el.setAttribute('role', 'status');
        el.innerHTML =
            `<span>${this.escapeHtml(api.t('update.available'))}</span>` +
            `<button class="btn btn-sm btn-primary" id="update-reload">${
                this.escapeHtml(api.t('update.reload'))}</button>`;
        document.body.appendChild(el);
        document.getElementById('update-reload').addEventListener('click', () => {
            /* Plain reload. The service worker serves navigation
             * network-first (sw.js), so this fetches the new document; with a
             * cache-first worker this button would change nothing, which is
             * worse than not offering it. */
            location.reload();
        });
    }


    /* ---- the caption queue -------------------------------------------
     *
     * OCR finds nothing on a large share of a real archive - a photo, a
     * wordless reaction image. Those are invisible to text search forever
     * unless somebody types something, and since 2.4.0 somebody can.
     *
     * ONE AT A TIME. The job is unbounded and nobody finishes it in a sitting;
     * one picture and a box is a two-minute habit, a wall of two hundred is a
     * chore you close. The count is shown because a queue with no visible end
     * is one nobody starts - and because it going down is the only reward
     * here.
     *
     * "It has no words" is an ANSWER, not a skip: saving an empty box marks the
     * meme as looked at (`text_source` becomes `human`) and it does not come
     * back. Without that the queue would hand the same wordless picture to
     * everybody, for ever.
     */
    async loadCaptionQueue() {
        const main = document.getElementById('main-content');
        if (!this.isOnline) { main.innerHTML = `<div class="error">${api.t('offline')}</div>`; return; }
        try {
            const { meme, remaining } = await api.request('/memes/needs-text');
            if (!meme) {
                main.innerHTML = `<div class="empty-state">
                    <h2>${api.t('caption.done_title')}</h2>
                    <p>${api.t('caption.done_note')}</p>
                    <button class="btn btn-primary" data-on-click="loadView" data-args="${this.dataArgs(['timeline'])}">${
                        api.t('nav.timeline')}</button></div>`;
                return;
            }
            this._captionMeme = meme;
            // The detail page's toggles act on `currentMeme` (setItemLabel).
            this.currentMeme = meme;
            main.innerHTML = `
                <div class="meme-detail">
                    <a class="back-link" href="#timeline"
                       data-on-click="loadView" data-args="${this.dataArgs(['timeline'])}" data-prevent>← ${api.t('meme.back')}</a>
                    <p class="cache-usage">${api.t('caption.remaining')
                        .replace('{n}', remaining)}</p>
                    ${this.cardShell({
                        media: this.cardMedia(meme, { playable: true,
                                                      size: 'display' }),
                        cls: 'card-open',
                        body: `
                            <!-- FAVOURITE, FOOD, ART while describing:
                                 the same toggles as the detail page, so a picture is sorted
                                 in the one pass that looks at it. -->
                            <div class="meme-flags caption-toggles">
                                ${this.favouriteButton(meme, { big: true })}
                                ${this.labelToggles(meme)}
                            </div>
                            ${this.textField('cap-q-text', api.t('meme.ocr_text'), '', {
                                rows: 3, placeholder: api.t('caption.placeholder'),
                                note: api.t('caption.note'),
                            })}
                            <div class="bulk-bar cardbar">
                                <button class="btn btn-primary" data-on-click="saveCaptionQueue">${
                                    api.t('common.save')}</button>
                                <button class="btn" data-on-click="saveCaptionQueue" data-args="${this.dataArgs([true])}">${
                                    api.t('caption.no_words')}</button>
                                <span class="bar-sep" aria-hidden="true"></span>
                                <button class="btn" data-on-click="openMeme" data-args="${this.dataArgs([meme.id])}">${
                                    api.t('caption.open')}</button>
                            </div>
                            <div id="cap-q-error"></div>`,
                    })}
                </div>`;
            const box = document.getElementById('cap-q-text');
            if (box) box.focus();
            this.toTop();
        } catch (e) {
            main.innerHTML = `<div class="error">${this.escapeHtml(e.message)}</div>`;
        }
    }

    async saveCaptionQueue(noWords = false) {
        // Save has no `data-args`, so it receives the event here, which is
        // truthy and threw the typed caption away as "no words" (the
        // hmedia#178 shape). Only the second button passes `true`.
        noWords = noWords === true;
        const meme = this._captionMeme;
        if (!meme) return;
        const text = noWords ? '' : ((document.getElementById('cap-q-text') || {}).value || '');
        if (!noWords && !text.trim()) {
            // Nothing typed and the other button not pressed: that is somebody
            // who has not decided, and saving would silently mark the meme
            // done. The button they want is the one beside it.
            const err = document.getElementById('cap-q-error');
            if (err) err.innerHTML = `<div class="error">${api.t('caption.type_or_skip')}</div>`;
            return;
        }
        try {
            // `ocr_text: ''` is a deliberate empty, not an omission - it marks
            // `text_source` human, which is what takes the meme out of the
            // queue for good.
            await api.request(`/memes/${meme.id}`, {
                method: 'PATCH', body: JSON.stringify({ ocr_text: text.trim() }),
            });
            this.loadCaptionQueue();
        } catch (e) {
            const err = document.getElementById('cap-q-error');
            if (err) err.innerHTML = `<div class="error">${this.escapeHtml(e.message)}</div>`;
        }
    }

    /* ---- the map -----------------------------------------------------
     *
     * A painting has TWO places and they are different facts: where it hangs
     * now, and where you stood in front of it. A list sorted by either one
     * answers "which paintings are in Vienna"; only a map answers "where have
     * we actually been", which is the question a family archive gets asked.
     *
     * DRAWN, NOT LOADED. No tile service - which would tell somebody else
     * which places the family is looking at, once per pan - and no map
     * library, which is ~800 KB and a CDN in the CSP for a scatter of dots.
     * `vendor/world.json` is 53 KB of Natural Earth outlines (public domain),
     * fetched only when this view opens, and the projection is four
     * characters: x = lon + 180, y = 90 - lat.
     *
     * The outlines are SVG paths rather than a canvas, so a pin is a real
     * element with a real hit area - `elementFromPoint` sees it, the render
     * harness can measure it, and it is reachable by keyboard. hmtree paid
     * for that lesson: a canvas is not a picture and a DOM node is not a
     * pixel.
     */
    async loadMapView() {
        const main = document.getElementById('main-content');
        let data, world;
        try {
            [data, world] = await Promise.all([
                api.request(`/map/points?lang=${encodeURIComponent(api.locale || 'en')}` +
                            (this.timelineLabel ? `&label=${encodeURIComponent(this.timelineLabel)}` : '')),
                this._world(),
            ]);
        } catch (e) {
            /* SAY WHICH FAILURE THIS WAS, and never attribute it to the
               deployment unless the deployment said so.
               
               This catch printed "the map is not available on this
               deployment" for ANY failure, and what it was actually catching
               for a release was a 404 on /api/api/map/points - the call
               below repeated a prefix the client already adds (see
               `test_no_api_call_repeats_the_api_prefix`, which now refuses
               it). So a wiring bug read as a property of the deployment,
               which is the one message guaranteed to stop anybody looking.
               
               `has('map')` is the deployment's own answer, from
               /api/version. Anything else is an error, and it says so. */
            if (!this.has('map')) {
                main.innerHTML = `<div class="empty">${api.t('map.unavailable')}</div>`;
            } else {
                main.innerHTML = `<div class="error">${api.t('common.error')}: ${
                    this.escapeHtml(e.message)}</div>`;
            }
            return;
        }

        const points = data.points || [];
        // ART AND FOOD on the Places view too (6.44.0): the same buttons and
        // the same setting as the timeline's, narrowing the pins. Drawn on an
        // empty map as well, or a label with no places would be a dead end.
        const labelBar = (this.labels || []).length
            ? `<div class="timeline-bar timeline-bar-compact map-labels">${this.labelButtons()}</div>` : '';
        if (!points.length) {
            // An empty map is not a broken one, and it has to say which field
            // is empty - "no places yet" on a screen with two place fields
            // leaves you guessing which one you never filled in.
            main.innerHTML = `${labelBar}<div class="empty">${api.t('map.empty')}</div>`;
            this.paintLabelFilter();
            return;
        }

        // FIT TO THE DATA, not to the world. A family archive is a dozen pins
        // over one continent, and a whole-world view draws them on top of each
        // other - the same mistake hmtrip made merging stops in degrees
        // instead of pixels.
        const pad = 8;
        const xs = points.map(p => p.lon + 180), ys = points.map(p => 90 - p.lat);
        let x0 = Math.max(0, Math.min(...xs) - pad), x1 = Math.min(360, Math.max(...xs) + pad);
        let y0 = Math.max(0, Math.min(...ys) - pad), y1 = Math.min(180, Math.max(...ys) + pad);
        // A single pin gives a zero-size box, which renders as nothing.
        if (x1 - x0 < 20) { const c = (x0 + x1) / 2; x0 = Math.max(0, c - 10); x1 = Math.min(360, c + 10); }
        if (y1 - y0 < 12) { const c = (y0 + y1) / 2; y0 = Math.max(0, c - 6); y1 = Math.min(180, c + 6); }
        const vb = `${x0} ${y0} ${x1 - x0} ${y1 - y0}`;
        // Pins are drawn in the same user units as the map, so they shrink
        // when the box is wide. Scale them back, or a world view has pins the
        // size of Portugal.
        const r = Math.max(0.5, (x1 - x0) / 90);

        const fields = data.fields || [];
        const strip = fields.length > 1 ? `
            <div class="mapfields">
              <button class="chip on" data-field="">${api.t('map.all')}</button>
              ${fields.map(f => `<button class="chip" data-field="${this.escapeHtml(f.key)}">${this.escapeHtml(api.t(f.label_key))}</button>`).join('')}
            </div>` : '';

        main.innerHTML = `
          <div class="mapview">
            ${labelBar}
            ${strip}
            <div class="mapbox">
            <svg class="worldmap" viewBox="${vb}" role="img"
                 aria-label="${this.escapeHtml(api.t('map.title'))}" preserveAspectRatio="xMidYMid meet">
              <g class="land">${world.paths.map(d => `<path d="${d}"/>`).join('')}</g>
              ${this._homeMarkup(data.home, { x0, x1, y0, y1 }, r)}
              <g class="pins">${points.map(p => `
                <a class="pin" href="#map" data-place="${this.escapeHtml(p.key)}"
                   tabindex="0" role="button"
                   aria-label="${this.escapeHtml(p.label)} — ${p.count}">
                  <circle cx="${p.lon + 180}" cy="${90 - p.lat}" r="${r}"/>
                </a>`).join('')}</g>
            </svg>
            ${this._mapTools()}
            </div>
            <div id="map-items" class="mapitems"></div>
          </div>`;

        this.paintLabelFilter();
        this._fitHomeCircle(main.querySelector('.worldmap'), x1 - x0, y1 - y0);
        const zoom = this._panZoom(main.querySelector('.worldmap'), [x0, y0, x1 - x0, y1 - y0], r);

        // NO PLACES LIST (8.03.0: "remove the places list
        // from map view, rather make the map bigger and more alike to mobile
        // app view"). The map takes the screen's height, as the phone's does;
        // two cities that overlap come apart with the pinch and the zoom tools.
        const open = (key) => {
            const point = points.find(p => p.key === key);
            if (point) this._showPlace(point);
        };
        main.querySelectorAll('[data-place]').forEach(el => {
            el.addEventListener('click', (e) => { e.preventDefault(); open(el.dataset.place); });
        });
        main.querySelectorAll('.mapfields .chip').forEach(chip => {
            chip.addEventListener('click', () => {
                this._mapField = chip.dataset.field || '';
                this.loadMapView(false);
            });
        });
        // Arrived from an item's detail map: that place, centred and open.
        const focus = this._mapFocus && points.find(p => p.key === this._mapFocus);
        this._mapFocus = null;
        if (focus) {
            zoom.centre(focus.lon + 180, 90 - focus.lat, 20);
            this._showPlace(focus);
        }
    }

    /* The household's home (contract 1.35, ref `hm/location`), drawn under the
     * pins: a house and, when the true place may be some distance away, a
     * translucent circle of that radius.
     *
     * NEVER MOVES THE VIEW. The map is fitted to the places in the archive; home
     * is drawn only if it falls inside that box, so opening the map does not
     * suddenly zoom out to a house that has nothing to do with the photos.
     * Nothing at precision `none` or while HMC has not pushed one (the server
     * sends `home: null` then).
     *
     * THE RADIUS IS METRES, THE MAP IS DEGREES. One degree of latitude is
     * 111,320 m; a degree of longitude shrinks by cos(lat), so the circle is an
     * ellipse in these user units and a circle on screen. The ellipse is
     * dropped again once the scale is known (`_fitHomeCircle`) if it is only a
     * few pixels across: a speck around the house says nothing the house does
     * not. All colours are tokens; there is no network request. */
    _homeMarkup(home, box, r) {
        if (!home || !Number.isFinite(home.lat) || !Number.isFinite(home.lon)
            || home.precision === 'none') return '';
        const cx = home.lon + 180, cy = 90 - home.lat;
        if (cx < box.x0 || cx > box.x1 || cy < box.y0 || cy > box.y1) return '';
        const label = this.escapeHtml(api.t('map.home'));
        const ry = home.radius_m / 111320;
        const rx = ry / Math.max(0.01, Math.cos(home.lat * Math.PI / 180));
        const f = (n) => +n.toFixed(4);
        const roof = [[0, -1.7], [1.7, -0.2], [1.1, -0.2], [1.1, 1.2], [-1.1, 1.2], [-1.1, -0.2], [-1.7, -0.2]]
            .map(([dx, dy]) => `${f(cx + dx * r)},${f(cy + dy * r)}`).join(' ');
        return `<g class="home" role="img" aria-label="${label}">
                  <title>${label}</title>
                  <ellipse class="home-area" cx="${f(cx)}" cy="${f(cy)}" rx="${f(rx)}" ry="${f(ry)}"/>
                  <g class="home-sym" data-x="${f(cx)}" data-y="${f(cy)}">
                    <polygon class="home-mark" points="${roof}"/>
                    <text class="home-label" x="${f(cx)}" y="${f(cy + 3.2 * r)}" font-size="${f(1.9 * r)}"
                          text-anchor="middle">${label}</text>
                  </g>
                </g>`;
    }

    /* Keep the radius circle only when it is at least a few pixels across at
     * the scale the browser actually drew. `meet` means the smaller of the two
     * axis scales applies. Hidden, not removed: a zoom reruns this and a
     * circle too small at the fitted view is worth showing once zoomed in. */
    _fitHomeCircle(svg, vbw, vbh) {
        const area = svg && svg.querySelector('.home-area');
        if (!area) return;
        const box = svg.getBoundingClientRect();
        const scale = Math.min(box.width / vbw, box.height / vbh);
        const ry = parseFloat(area.getAttribute('ry'));
        if (scale * ry >= 4) area.removeAttribute('display');
        else area.setAttribute('display', 'none');
    }

    /* The outline file, fetched once per session and kept.
     *
     * Not in the service worker's precache: it is 53 KB that only this view
     * needs, and the shell has to stay small enough to install on a bad
     * connection. */
    async _world() {
        if (this._worldCache) return this._worldCache;
        const r = await fetch(HM_BASE + '/vendor/world.json', { cache: 'force-cache' });
        if (!r.ok) throw new Error('world outline unavailable');
        this._worldCache = await r.json();
        return this._worldCache;
    }

    /* ---- the hand moves the map (hmedia#229, hmkit design/style.md) ----
     *
     * Pinch zooms around the fingers, one finger or the mouse drags, a
     * double tap zooms in, ctrl/cmd-wheel zooms around the cursor (a trackpad
     * pinch sends exactly that) and +, - and Reset do it by keyboard. A PLAIN
     * WHEEL IS NEVER TAKEN: this map sits in the middle of a page, and one
     * that eats the wheel traps the scroll. `touch-action: none` is on the map
     * only, so a finger beside it still scrolls.
     *
     * Only the viewBox moves, clamped to the world and to MIN_W degrees. The
     * pins and the house are in user units, so they are scaled back by the
     * zoom and keep their size on screen; the home circle is geography and
     * grows, and its few-pixels check reruns.
     *
     * A TAP STILL OPENS A PLACE. A move under 6 px is a tap; more, or a second
     * finger, is a gesture, and the click it ends in is swallowed before it
     * reaches a pin. The pointer is captured only once a gesture starts:
     * captured from the press, every click lands on the SVG and no pin ever
     * opens. `setPointerCapture` throws for a pointer already gone (and for a
     * synthetic one in a test), hence the try. */
    _panZoom(svg, fit, r) {
        const MIN_W = 0.5;
        const aspect = fit[2] / fit[3];
        const maxW = Math.min(360, 180 * aspect);
        const clampW = (w) => Math.max(MIN_W, Math.min(maxW, w));
        const ptrs = new Map();
        let g = null, moved = false, swallow = false, tap = null;
        const now = () => { const b = svg.viewBox.baseVal; return [b.x, b.y, b.width, b.height]; };
        const put = (x, y, w) => {
            w = clampW(w);
            const h = w / aspect;
            x = Math.max(0, Math.min(360 - w, x));
            y = Math.max(0, Math.min(180 - h, y));
            svg.setAttribute('viewBox', `${x} ${y} ${w} ${h}`);
            const z = w / fit[2];
            svg.querySelectorAll('.pin circle').forEach(c => c.setAttribute('r', r * z));
            svg.querySelectorAll('.home-sym').forEach(s => {
                const hx = s.dataset.x, hy = s.dataset.y;
                s.setAttribute('transform', `translate(${hx} ${hy}) scale(${z}) translate(${-hx} ${-hy})`);
            });
            this._fitHomeCircle(svg, w, h);
        };
        // Zoom by s keeping the world point (px, py) where it is on screen.
        const zoomAt = (px, py, s) => {
            const [x, y, w] = now(), w2 = clampW(w / s), k = w / w2;
            put(px - (px - x) / k, py - (py - y) / k, w2);
        };
        const world = (cx, cy) => new DOMPoint(cx, cy).matrixTransform(svg.getScreenCTM().inverse());
        const mid = () => {
            const ps = [...ptrs.values()];
            return [ps.reduce((a, p) => a + p[0], 0) / ps.length, ps.reduce((a, p) => a + p[1], 0) / ps.length];
        };
        const spread = () => {
            const ps = [...ptrs.values()];
            return ps.length > 1 ? Math.hypot(ps[0][0] - ps[1][0], ps[0][1] - ps[1][1]) : 0;
        };
        const begin = () => {
            const m = mid();
            return { vb: now(), k: svg.getScreenCTM().a, mid: m, at: world(m[0], m[1]), dist: spread() };
        };
        const capture = () => ptrs.forEach((_, id) => {
            try { svg.setPointerCapture(id); } catch (_) { /* a pointer already gone */ }
        });
        svg.addEventListener('pointerdown', (e) => {
            if (e.button > 0) return;
            ptrs.set(e.pointerId, [e.clientX, e.clientY, e.clientX, e.clientY]);
            if (ptrs.size === 1) { moved = false; swallow = false; }
            else { moved = true; capture(); }
            g = begin();
        });
        svg.addEventListener('pointermove', (e) => {
            const p = ptrs.get(e.pointerId);
            if (!p || !g) return;
            p[0] = e.clientX; p[1] = e.clientY;
            if (!moved && Math.hypot(p[0] - p[2], p[1] - p[3]) > 6) { moved = true; capture(); }
            if (!moved) return;
            const m = mid();
            const [x, y, w] = g.vb;
            const w2 = clampW(w / (g.dist ? spread() / g.dist : 1)), s = w / w2, ks = g.k * s;
            put(g.at.x - (g.at.x - x) / s - (m[0] - g.mid[0]) / ks,
                g.at.y - (g.at.y - y) / s - (m[1] - g.mid[1]) / ks, w2);
        });
        const lift = (e) => {
            if (!ptrs.delete(e.pointerId)) return;
            if (ptrs.size) { g = begin(); return; }   // one finger of a pinch lifted: go on as a drag
            g = null;
            swallow = moved;
            if (moved || e.type === 'pointercancel') { tap = null; return; }
            // Double tap: two taps close in time and place zoom in where they were.
            if (tap && e.timeStamp - tap.t < 350 && Math.hypot(e.clientX - tap.x, e.clientY - tap.y) < 30) {
                const at = world(e.clientX, e.clientY);
                zoomAt(at.x, at.y, 2);
                swallow = true;
                tap = null;
            } else {
                tap = { t: e.timeStamp, x: e.clientX, y: e.clientY };
            }
        };
        svg.addEventListener('pointerup', lift);
        svg.addEventListener('pointercancel', lift);
        svg.addEventListener('click', (e) => {
            if (!swallow) return;
            swallow = false;
            e.preventDefault();
            e.stopPropagation();
        }, true);
        svg.addEventListener('wheel', (e) => {
            if (!(e.ctrlKey || e.metaKey)) return;
            e.preventDefault();
            const at = world(e.clientX, e.clientY);
            zoomAt(at.x, at.y, Math.exp(-e.deltaY / 100));
        }, { passive: false });
        const tools = svg.parentElement && svg.parentElement.querySelector('.mapzoom');
        if (tools) tools.addEventListener('click', (e) => {
            const b = e.target.closest('button');
            if (!b) return;
            e.preventDefault();
            if (b.hasAttribute('data-reset')) { put(fit[0], fit[1], fit[2]); return; }
            const [x, y, w, h] = now();
            zoomAt(x + w / 2, y + h / 2, b.dataset.zoom === 'in' ? 2 : 0.5);
        });
        return {
            // Centre on a world point at width w (degrees), or the nearest the clamps allow.
            centre: (px, py, w) => { w = clampW(w); put(px - w / 2, py - w / aspect / 2, w); },
        };
    }

    _mapTools() {
        return `<div class="mapzoom" role="group" aria-label="${this.escapeHtml(api.t('map.zoom'))}">
                  <button type="button" data-zoom="in" aria-label="${this.escapeHtml(api.t('map.zoom_in'))}">+</button>
                  <button type="button" data-zoom="out" aria-label="${this.escapeHtml(api.t('map.zoom_out'))}">\u2212</button>
                  <button type="button" data-reset>${this.escapeHtml(api.t('map.reset'))}</button>
                </div>`;
    }

    /* ---- the item's place on a small map (hmedia#229) -------------------
     *
     * Under the fields, when the item has a place and the deployment the map
     * module. The Places map's own renderer: the world outline, a pin per
     * place field, the house when it falls in the box. No tiles, no library,
     * no third-party request. Fitted like a single pin on the Places map.
     * Tapping the place opens the Places view on it; the map pans and zooms
     * like that one. Home comes from /api/map/home, once per screen. */
    _detailMapSlot(meme) {
        if (!this.has('map')) return '';
        return this._detailPlaces(meme).length ? '<div class="detailmap" id="detail-map"></div>' : '';
    }

    _detailPlaces(meme) {
        return Object.values(meme.places || {})
            .filter(p => p && Number.isFinite(p.lat) && Number.isFinite(p.lon));
    }

    async _drawDetailMap(meme) {
        const slot = document.getElementById('detail-map');
        if (!slot) return;
        let world, home = null;
        try {
            [world, home] = await Promise.all([
                this._world(),
                api.request('/map/home').then(d => d.home).catch(() => null),
            ]);
        } catch (e) {
            slot.remove();          // no outline, no map: the fields above say where
            return;
        }
        if (!slot.isConnected || this.currentMemeId !== meme.id) return;
        const pts = this._detailPlaces(meme);
        const xs = pts.map(p => p.lon + 180), ys = pts.map(p => 90 - p.lat);
        const cx = (Math.min(...xs) + Math.max(...xs)) / 2, cy = (Math.min(...ys) + Math.max(...ys)) / 2;
        const w = Math.max(20, Math.max(...xs) - Math.min(...xs) + 16);
        const h = Math.max(12, Math.max(...ys) - Math.min(...ys) + 16, w * 0.6);
        const x0 = Math.max(0, Math.min(360 - w, cx - w / 2)), y0 = Math.max(0, Math.min(180 - h, cy - h / 2));
        const box = { x0, x1: x0 + w, y0, y1: y0 + h };
        const r = Math.max(0.5, w / 90);
        slot.innerHTML = `<div class="mapbox">
            <svg class="worldmap" viewBox="${x0} ${y0} ${w} ${h}" role="img"
                 aria-label="${this.escapeHtml(api.t('map.title'))}" preserveAspectRatio="xMidYMid meet">
              <g class="land">${world.paths.map(d => `<path d="${d}"/>`).join('')}</g>
              ${this._homeMarkup(home, box, r)}
              <g class="pins">${pts.map(p => `
                <a class="pin" href="#map" data-place="${this.escapeHtml(p.key)}" tabindex="0" role="button"
                   aria-label="${this.escapeHtml(p.label)}">
                  <circle cx="${p.lon + 180}" cy="${90 - p.lat}" r="${r}"/>
                </a>`).join('')}</g>
            </svg>
            ${this._mapTools()}
          </div>`;
        const svg = slot.querySelector('.worldmap');
        this._fitHomeCircle(svg, w, h);
        this._panZoom(svg, [x0, y0, w, h], r);
        slot.querySelectorAll('[data-place]').forEach(el => {
            el.addEventListener('click', (e) => {
                e.preventDefault();
                this._mapFocus = el.dataset.place;
                this.loadView('map');
            });
        });
    }

    async _showPlace(point) {
        const box = document.getElementById('map-items');
        if (!box) return;
        box.innerHTML = `<h3>${this.escapeHtml(point.label)} <span class="pl-count">${point.count}</span></h3>
                         <div class="loading">${api.t('common.loading')}</div>`;
        const shots = [];
        for (const id of (point.ids || [])) {
            shots.push(`<a class="mapthumb" href="#meme-detail" data-id="${id}">
                          <img src="${HM_BASE}/api/memes/${id}/thumbnail?o=1" alt="" loading="lazy">
                        </a>`);
        }
        box.innerHTML = `<h3>${this.escapeHtml(point.label)} <span class="pl-count">${point.count}</span></h3>
                         <div class="mapgrid">${shots.join('')}</div>` +
            (point.count > (point.ids || []).length
                ? `<p class="muted">${api.t('map.more')}</p>` : '');
        box.querySelectorAll('.mapthumb').forEach(a => {
            a.addEventListener('click', (e) => {
                e.preventDefault();
                this.openMeme(Number(a.dataset.id));
            });
        });
        // The map fills the screen now (8.03.0): bring the place's pictures up.
        box.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }

    /* ---- bulk edit ---------------------------------------------------
     *
     * You come back from a museum with thirty photos. Every one shares
     * `where_seen`, most share the artist, several share the year. Setting
     * that thirty times by hand is not tedium - it is why the fields stay
     * empty, and a field nobody fills is a field the search cannot use.
     * hmtree's map was empty for the whole life of the feature for exactly
     * this reason: the only way to record a place was to type a latitude.
     *
     * WHAT THIS SCREEN CANNOT DO, and it matters that it is structural: there
     * is no delete and no hide here. Those are admin bulk actions with their
     * own confirmation. Putting them behind the same button as "set the year"
     * is how somebody deletes an archive meaning to tidy it.
     *
     * EMPTY IS NOT THE SAME AS UNTOUCHED. A field left blank is not sent at
     * all; clearing one is a deliberate tick. Without that distinction a bulk
     * edit wipes every field it was not asked about, thirty rows at a time.
     */
    async loadBulkView() {
        const main = document.getElementById('main-content');
        const fields = this.profileFieldList || [];
        if (!fields.length) {
            main.innerHTML = `<div class="empty">${api.t('bulk.nofields')}</div>`;
            return;
        }

        this._bulkPicked = this._bulkPicked || new Set();
        main.innerHTML = `
          <div class="bulkview">
            <h2>${api.t('bulk.title')}</h2>
            <p class="muted">${api.t('bulk.help')}</p>
            <div class="bulkbar">
              <input type="search" id="bulk-q" placeholder="${this.escapeHtml(api.t('bulk.search'))}">
              <button class="btn" id="bulk-find">${api.t('bulk.find')}</button>
              <span id="bulk-count" class="pl-count">0</span>
            </div>
            <div id="bulk-grid" class="bulkgrid"></div>
            <form id="bulk-form" class="bulkform" hidden>
              ${fields.map(f => `
                <label class="bulkfield">
                  <span>${this.escapeHtml(api.t(f.label_key))}</span>
                  ${f.kind === 'flag'
                    ? `<select name="${this.escapeHtml(f.key)}">
                         <option value="">${api.t('bulk.leave')}</option>
                         <option value="true">${api.t('common.yes')}</option>
                         <option value="false">${api.t('common.no')}</option>
                       </select>`
                    : `<input name="${this.escapeHtml(f.key)}"
                              type="${f.kind === 'number' ? 'number' : 'text'}"
                              placeholder="${this.escapeHtml(api.t('bulk.leave'))}">`}
                  <label class="bulkclear">
                    <input type="checkbox" name="clear:${this.escapeHtml(f.key)}">
                    ${api.t('bulk.clear')}
                  </label>
                </label>`).join('')}
              <div class="saveBar">
                <button type="submit" class="btn btn-primary" id="bulk-apply"></button>
                <button type="button" class="btn" id="bulk-cancel">${api.t('common.cancel')}</button>
              </div>
            </form>
            <div id="bulk-result" class="flash" hidden></div>
          </div>`;

        const grid = document.getElementById('bulk-grid');
        const form = document.getElementById('bulk-form');
        const countEl = document.getElementById('bulk-count');
        const apply = document.getElementById('bulk-apply');

        const repaint = () => {
            const n = this._bulkPicked.size;
            countEl.textContent = String(n);
            form.hidden = n === 0;
            apply.textContent = api.t('bulk.apply').replace('{n}', String(n));
        };

        const find = async () => {
            const q = document.getElementById('bulk-q').value.trim();
            grid.innerHTML = `<div class="loading">${api.t('common.loading')}</div>`;
            const r = await api.request(`/search/?q=${encodeURIComponent(q)}&limit=60`);
            const items = r.results || r.memes || [];
            if (!items.length) { grid.innerHTML = `<div class="empty">${api.t('search.none')}</div>`; return; }
            grid.innerHTML = items.map(m => `
              <label class="bulkcell${this._bulkPicked.has(m.id) ? ' on' : ''}" data-id="${m.id}">
                <input type="checkbox" ${this._bulkPicked.has(m.id) ? 'checked' : ''}>
                <img src="${HM_BASE}/api/memes/${m.id}/thumbnail?o=1${this.corrQ(m)}" alt="" loading="lazy">
              </label>`).join('');
            grid.querySelectorAll('.bulkcell').forEach(cell => {
                cell.querySelector('input').addEventListener('change', (e) => {
                    const id = Number(cell.dataset.id);
                    if (e.target.checked) this._bulkPicked.add(id); else this._bulkPicked.delete(id);
                    cell.classList.toggle('on', e.target.checked);
                    repaint();
                });
            });
            repaint();
        };

        document.getElementById('bulk-find').addEventListener('click', find);
        document.getElementById('bulk-q').addEventListener('keydown', (e) => {
            if (e.key === 'Enter') { e.preventDefault(); find(); }
        });
        document.getElementById('bulk-cancel').addEventListener('click', () => {
            this._bulkPicked.clear();
            grid.querySelectorAll('.bulkcell').forEach(c => {
                c.classList.remove('on'); c.querySelector('input').checked = false;
            });
            repaint();
        });

        form.addEventListener('submit', async (e) => {
            e.preventDefault();
            const data = new FormData(form);
            const attrs = {};
            for (const f of fields) {
                // The tick wins: clearing is explicit, so it is checked first
                // and a value typed beside it is ignored rather than silently
                // deciding which of two instructions the person meant.
                if (data.get(`clear:${f.key}`)) { attrs[f.key] = ''; continue; }
                const v = (data.get(f.key) || '').toString().trim();
                if (v !== '') attrs[f.key] = v;
            }
            const body = { ids: [...this._bulkPicked] };
            if (Object.keys(attrs).length) body.attrs = attrs;
            if (!body.attrs) {
                this.flash(api.t('bulk.nothing'), 'warn');
                return;
            }
            apply.disabled = true;
            try {
                const r = await api.request('/bulk/attrs', { method: 'POST', body });
                // REPORT WHAT WAS REFUSED. Dropping thirty edits and answering
                // 200 is indistinguishable from working.
                let msg = api.t('bulk.done').replace('{n}', String(r.changed));
                if (r.refused && r.refused.length) msg += ' ' + api.t('bulk.refused').replace('{keys}', r.refused.join(', '));
                this.flash(msg, r.refused && r.refused.length ? 'warn' : 'ok');
                this._bulkPicked.clear();
                repaint();
                find();
            } catch (err) {
                this.flash(api.t('bulk.failed'), 'error');
            } finally {
                apply.disabled = false;
            }
        });

        repaint();
        find();
    }

    /* A message that survives the re-render it triggers.
     *
     * Every "did it work?" answer in the admin page was written into a div
     * inside #main-content and immediately followed by a loadXView() that
     * replaced #main-content wholesale. The node the message was written into
     * was detached before the browser ever painted it, so a SUCCESSFUL user
     * creation reported nothing - which is how "the account was created" and
     * "the button is broken" came to look the same. #flash lives outside the
     * region the views own, so nothing a view does can take it away.
     */
    clearFlash() {
        const el = document.getElementById('flash');
        if (!el) return;
        clearTimeout(this._flashTimer);
        el.classList.add('hidden');
        el.textContent = '';
    }

    /* Where the flash sits is MEASURED, never assumed.
     *
     * The header wraps: on a 390px phone it is 243px tall, not the 56px the
     * stylesheet used to add up. So the message was painted behind it and
     * "change passphrase" looked like a button that did nothing - the request
     * returned 200 and the element had the right text, it just was not on
     * screen. The header is `position: sticky; top: 0`, so its rect's `bottom`
     * IS the offset we need, at any width and any number of wrapped rows. */
    /* HOW TALL THE HEADER IS, as a CSS variable, because it is not a constant.
     *
     * It WRAPS: on a 390px phone it has been 243px where the stylesheet
     * guessed 56, which is how every flash message in the app came to be
     * painted behind it. Anything else that has to sit below it needs the same
     * number - the editor's canvas is sticky on a phone and slid straight
     * under the header until this existed, so a press aimed at the top of the
     * picture was swallowed by the bar above it.
     *
     * Measured rather than declared, in one place, and re-measured on resize
     * and rotation because that is when the wrapping changes. */
    measureHeader() {
        const header = document.querySelector('.header');
        const below = header ? Math.max(0, header.getBoundingClientRect().bottom) : 0;
        document.documentElement.style.setProperty('--header-h', `${below}px`);
        // The select bar sticks under the header and the day heads stick
        // under the bar (HMC#294), so its height is measured like the
        // header's: it wraps on a phone, and 0 while it is hidden.
        const bar = document.getElementById('select-bar');
        const barH = bar && !bar.hidden ? bar.offsetHeight : 0;
        document.documentElement.style.setProperty('--selectbar-h', `${barH}px`);
        return below;
    }

    positionFlash() {
        const el = document.getElementById('flash');
        if (!el || el.classList.contains('hidden')) return;
        el.style.top = `${this.measureHeader() + 12}px`;
    }

    /* THREE SECONDS, OR A TAP - for every message, errors included.
     *
     * An error used to stay up until something replaced it, on the reasoning
     * that it is the half the reader has to act on. In practice it meant a
     * message like "There is no picture on the clipboard" sat on the screen
     * indefinitely, over the thing you were trying to look at, with no way to
     * put it away.
     *
     * The dismissal is the part that makes the short life fair: nothing is
     * waiting on you to finish reading, and anything you missed you can make
     * happen again. Tap, click, or Escape.
     */
    flash(message, kind = 'success', ms = 3000) {
        const el = document.getElementById('flash');
        if (!el) return;
        clearTimeout(this._flashTimer);
        el.className = `flash ${kind}`;
        el.textContent = message;
        el.classList.remove('hidden');
        this.positionFlash();
        // Re-measured while it is up: the header re-wraps on rotation, and a
        // message pinned to a stale height is the bug again in slow motion.
        if (!this._flashResize) {
            this._flashResize = () => this.positionFlash();
            window.addEventListener('resize', this._flashResize);
            if (window.visualViewport) {
                window.visualViewport.addEventListener('resize', this._flashResize);
            }
        }
        // Every kind, including errors. The messages a reader must ACT on are
        // also written into the form they belong to (`#meme-edit-error`
        // and the rest), which is where
        // somebody looks when they are fixing something - the flash is the
        // notification, not the record.
        this._flashTimer = setTimeout(() => this.clearFlash(), ms);

        // ...or a tap. Bound once, on the element, so it survives every
        // re-render of the page beneath it - the flash lives OUTSIDE
        // #main-content precisely because it has to outlive those.
        if (!this._flashDismiss) {
            this._flashDismiss = () => this.clearFlash();
            el.addEventListener('click', this._flashDismiss);
            // Keyboard: the element is focusable, and Escape works from
            // anywhere, because the reader will not have tabbed to a message
            // that appeared while they were typing somewhere else.
            el.addEventListener('keydown', (e) => {
                if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); this.clearFlash(); }
            });
            document.addEventListener('keydown', (e) => {
                if (e.key === 'Escape') this.clearFlash();
            });
        }
        el.tabIndex = 0;
        el.title = api.t('common.dismiss');
    }

    /* One icon-only row action. The NAME is not optional: `title` for a
     * pointer, `aria-label` for a screen reader. Three word-labelled buttons
     * per row were most of the 850px this table used to be.
     *
     * `method`/`args` (a delegated `data-on-click`, hkmit contract/spec.md
     * §2 rule 1) replaced a raw `onclick` STRING a caller used to build by
     * hand: one path (`this.dataArgs`) escapes every argument, once. */
    /* "MANAGED BY HMC" (HMC#45): a section HMC holds is
     * labelled, never removed - it stays readable here and links to where HMC
     * shows or edits it. The words are hmtrip's and hmbi's, so the three apps
     * read the same. HMC is the only way in (hmedia#281), so it is always. */
    managedNote(href) {
        return `<p class="admin-note managed-note">${api.t('admin.managed_by_hmc')}. `
            + `<a href="${this.escapeHtml(href)}">${api.t('admin.open_in_hmc')}</a></p>`;
    }

    /* ---- ONE CARD, everywhere ----------------------------------------
     *
     * The timeline and the curated section drew their own card each: `.meme-card` with a
     * full-width picture, and `.gold-card` with a 120px thumbnail in a grid
     * beside its words. Two components for the same idea - a meme, with things
     * known about it - so they disagreed about the picture, the button labels,
     * the button sizes and the order of the actions, and a fix to one never
     * reached the other.
     *
     * `cardMedia` and `cardShell` are the whole of it. A screen that needs
     * something extra puts it in `body`; it does not get a second card.
     * (hmkit blocks/ui.md, "One element for one idea, in every view".)
     */
    /* `size` decides which SCALED COPY the card asks for, and every caller
     * gets one: `card` (640px) in a grid, `display` (1280px) on the screens
     * that show one picture. The route falls back to the original where
     * scaling is pointless - a small file, a video - so there is no fallback
     * here and no `onerror` retry, which is how an app ends up fetching every
     * picture twice. See `app/renditions.py` for the measurements; the short
     * version is that hmfoto's timeline was pulling 4.5 MB per card. */
    cardMedia(m, { toggleClipId = null, viewId = null, badges = '', playable = false,
                   size = 'card' } = {}) {
        const alt = this.escapeHtml(m.original_filename || m.title || '');
        // The only caller of `toggleClipId` ever passed one call
        // (`app.toggleClip(id)`); a delegated `data-on-click` replaces the
        // raw `onclick` string this used to build by hand.
        // A GRID TILE OPENS THE VIEWER (hmedia#179): a tap on any picture,
        // still or clip, is the same tap. The clip plays there, with room.
        const tap = viewId != null ? ['openViewer', viewId]
            : toggleClipId != null ? ['toggleClip', toggleClipId] : null;
        const click = tap
            ? ` data-on-click="${tap[0]}" data-args="${this.dataArgs([tap[1]])}"` : '';
        /* The stored shape, as a custom property (see the poster below for why
           not an inline aspect-ratio). The playable clip needs it as much as
           the poster: without it a <video> is 300x150 until its metadata
           arrives, and iOS does not fetch metadata before a tap, so a portrait
           clip sat as a small poster inside a wide black strip until it was
           played (hmedia#133). */
        const ratio = (m.width && m.height) ? ` style="--nat-ratio:${m.width}/${m.height}"` : '';
        if (m.is_video && playable) {
            /* THE CLIP ITSELF, on the one screen with room to watch it. It
               carries controls because a video without them is a picture that
               moves, and `playsinline` because without it iOS takes the video
               full screen on play and leaves the app - the same one-way trip
               out of an installed PWA that hmtrip's PDF viewer exists to
               avoid. The poster is the frame the server already took, so
               there is something to look at before the first byte arrives. */
            return `<div class="meme-card-media"${ratio}>
                <video controls playsinline preload="metadata"
                       poster="${HM_BASE}/api/memes/${m.id}/thumbnail?o=1">
                    <source src="${HM_BASE}/api/memes/${m.id}/file" type="${this.escapeHtml(m.mime_type || 'video/mp4')}">
                </video>
                ${badges}</div>`;
        }
        if (m.is_video) {
            /* THE POSTER IS SHAPED BY THE MEME, not by a fixed ratio. It used
               to be `aspect-ratio: 4/3` with `object-fit: cover`, which crops -
               and a meme is exactly the kind of picture where the cropped part
               is the joke. The real ratio is already stored, so it is stated;
               where it is not known the box simply takes the picture's own
               height, like every other card here. */
            /* THE SHAPE IS A CUSTOM PROPERTY, NOT AN INLINE `aspect-ratio`.
               An inline declaration beats every stylesheet rule at every
               specificity, so with the shape written directly the media
               aspect policy a skin sets (styles/skins.css) could only have
               won by `!important`. As a property it inherits and is read by
               the shared rule as the FALLBACK inside `var()`, so a cropping
               skin wins with no specificity fight at all. */
            /* THE PLAY BADGE IS A BUTTON, and it plays the clip HERE.
               It was `pointer-events: none` - decoration over a card whose
               whole surface opened the details view - so the one control that
               looks like it starts the video was the one thing that could not.
               Reported as "details and video start icon compete for the tap",
               and they were not competing: the icon was not in the running.
               `stopPropagation`, or playing also opens the details underneath. */
            return `<div class="meme-card-media"${click}${ratio}>
                <img src="${HM_BASE}/api/memes/${m.id}/thumbnail?o=1${this.corrQ(m)}" alt="${alt}" loading="lazy"
                     class="meme-poster"
                     data-on-error="imgLoadFailed">
                <button class="meme-play" title="${api.t('meme.play')}"
                        aria-label="${api.t('meme.play')}"
                        data-on-click="${tap ? tap[0] : 'toggleClip'}" data-args="${this.dataArgs([m.id])}" data-stop>${
                    (this.icon && this.icon('play', { size: 28 })) || '\u25b6'}</button>
                ${m.duration_s ? `<span class="meme-dur">${this.clock(m.duration_s)}</span>` : ''}
                ${badges}</div>`;
        }
        /* LOW FIRST, SHARP WHERE IT SHOWS ("do not wait
           when hitting not loaded yet tiles", as the phone app does). A grid
           tile starts on the 200px thumbnail, ~6 KB, so a page of forty is
           there before the thumb stops moving; `sharpTiles` swaps in the
           `card` rendition (~120 KB) only for a tile that is near the screen
           AND drawn wider than the thumbnail can fill. Eager, not lazy: the
           page is appended two screens ahead on purpose, and Safari's lazy
           threshold would hold the thumbnails back until the tile was already
           in view, which is the blank square this replaces. */
        const sharp = !m.url && size === 'card';
        const src = m.url || (sharp
            ? `${HM_BASE}/api/memes/${m.id}/thumbnail?o=1${this.corrQ(m)}`
            : `${HM_BASE}/api/memes/${m.id}/view?size=${size}${this.corrQ(m)}`);
        const sharpAttr = sharp
            ? ` data-sharp="${HM_BASE}/api/memes/${m.id}/view?size=card${this.corrQ(m)}" decoding="async"`
            : ' loading="lazy"';
        /* A LIVE PHOTO (hmedia#186): the still, a LIVE mark, and its 2-3 s
           motion played muted over it on hover (pointer) or long-press
           (touch), as Photos does. `data-motion` is all the card carries; the
           <video> is made on demand by `livePress`, so a grid of a hundred
           Live Photos fetches no motion until somebody asks for one. */
        const liveAttr = m.motion_id ? ` data-motion="${HM_BASE}/api/memes/${m.id}/motion"` : '';
        const liveMark = m.motion_id
            ? `<span class="meme-live" title="${api.t('meme.live')}">LIVE</span>` : '';
        return `<div class="meme-card-media"${click}${liveAttr}>
            <img src="${src}" alt="${alt}"${sharpAttr}
                 data-on-error="imgLoadFailed">
            ${liveMark}${badges}</div>`;
    }

    /* The second half of "low first" (see cardMedia): one observer for every
     * grid in the app, fed by a MutationObserver so no grid has to remember to
     * register its tiles. The sharp copy is decoded off-screen and swapped in
     * only once it is ready, so the tile never blanks between the two; if it
     * fails the thumbnail simply stays. 240 device pixels is the thumbnail's
     * short edge with some slack: at five across on a phone the thumbnail is
     * already enough and the 120 KB would be spent on nothing. */
    sharpTiles() {
        if (this._sharpBound || !window.IntersectionObserver) return;
        this._sharpBound = true;
        const io = new IntersectionObserver((entries) => {
            entries.forEach((en) => {
                if (!en.isIntersecting) return;
                const img = en.target;
                io.unobserve(img);
                const want = img.dataset.sharp;
                if (!want || img.clientWidth * (window.devicePixelRatio || 1) <= 240) return;
                const pre = new Image();
                pre.src = want;
                (pre.decode ? pre.decode() : Promise.resolve())
                    .then(() => { if (img.isConnected) { img.src = want; delete img.dataset.sharp; } })
                    .catch(() => {});
            });
        }, { rootMargin: '50% 0px' });
        const watch = (root) => {
            if (root.matches && root.matches('img[data-sharp]')) io.observe(root);
            if (root.querySelectorAll) root.querySelectorAll('img[data-sharp]').forEach(i => io.observe(i));
        };
        watch(document);
        new MutationObserver((ms) => ms.forEach(m => m.addedNodes.forEach(watch)))
            .observe(document.body, { childList: true, subtree: true });
    }

    /* The motion of a Live Photo, over its still (hmedia#186). One listener
     * set for the whole document, bound once in `livePress()`: hover plays
     * with a mouse, a 350 ms press plays on touch, and leaving or lifting
     * stops it. A long press must not also open the detail, so the click
     * that follows a played press is swallowed.
     *
     * ON A PHONE THERE IS NO HOVER, so the card in focus plays (operator,
     * 2026-10-30): once scrolling settles, the Live tile nearest the middle
     * of the screen, once each time focus moves to it. The detail view plays it
     * once on opening. Neither runs when somebody asked for less motion. */
    livePress() {
        if (this._liveBound) return;
        this._liveBound = true;
        let timer = null, played = null;
        // `pressed`: only a touch press swallows the click after it. A hover
        // is not a press, and swallowing its click left a Live photo that a
        // mouse could never open in the viewer (hmedia#179).
        const start = (box, pressed = false) => {
            if (!box || box.querySelector('video.meme-live-motion')) return;
            const v = document.createElement('video');
            v.className = 'meme-live-motion';
            v.muted = true; v.playsInline = true; v.autoplay = true;
            v.setAttribute('muted', ''); v.setAttribute('playsinline', '');
            v.src = box.dataset.motion;
            // Shown only once it plays: until its first frame the video is a
            // black box over the still, on a slow link for seconds (hmedia#278).
            v.addEventListener('playing', () => v.classList.add('playing'), { once: true });
            v.addEventListener('ended', () => v.remove());
            box.appendChild(v);
            if (pressed) played = box;
        };
        const stop = () => {
            clearTimeout(timer); timer = null;
            document.querySelectorAll('video.meme-live-motion').forEach(v => v.remove());
        };
        const boxOf = (e) => e.target.closest && e.target.closest('[data-motion]');
        document.addEventListener('pointerover', (e) => {
            if (e.pointerType === 'mouse' && boxOf(e)) start(boxOf(e));
        });
        document.addEventListener('pointerout', (e) => {
            const box = boxOf(e);
            if (e.pointerType === 'mouse' && box && !box.contains(e.relatedTarget)) stop();
        });
        document.addEventListener('pointerdown', (e) => {
            const box = boxOf(e);
            if (e.pointerType === 'mouse' || !box) return;
            played = null;
            timer = setTimeout(() => start(box, true), 350);
        });
        ['pointerup', 'pointercancel'].forEach(t => document.addEventListener(t, (e) => {
            if (e.pointerType !== 'mouse') stop();
        }));
        document.addEventListener('click', (e) => {
            if (played && played.contains(e.target)) { e.stopPropagation(); e.preventDefault(); played = null; }
        }, true);
        // iOS: no callout menu over a still that plays on a press.
        document.addEventListener('contextmenu', (e) => { if (boxOf(e)) e.preventDefault(); });
        this._livePlay = (box) => { if (!this.prefersReducedMotion()) start(box); };
        if (!window.IntersectionObserver || !window.matchMedia
            || !window.matchMedia('(hover: none)').matches) return;
        // The visible Live tiles; after scrolling settles, the one nearest the
        // middle of the screen is "in focus". Nearest, not inside a middle
        // band: the first row of a short timeline never reaches the middle.
        const seen = new Set();
        let focused = null, settle = null;
        const pick = () => {
            if (document.documentElement.classList.contains('viewer-open')) return;
            let best = null, dist = Infinity;
            seen.forEach((b) => {
                if (!b.isConnected) { seen.delete(b); return; }
                const r = b.getBoundingClientRect();
                const d = Math.abs(r.top + r.height / 2 - innerHeight / 2);
                if (d < dist) { best = b; dist = d; }
            });
            if (best === focused) return;
            if (focused) focused.querySelectorAll('video.meme-live-motion').forEach(v => v.remove());
            focused = best;
            if (best) this._livePlay(best);
        };
        const later = () => { clearTimeout(settle); settle = setTimeout(pick, 250); };
        const vis = new IntersectionObserver((entries) => {
            entries.forEach((en) => en.isIntersecting ? seen.add(en.target) : seen.delete(en.target));
            later();
        });
        const watch = (root) => {
            if (root.matches && root.matches('.meme-card-media[data-motion]')) vis.observe(root);
            if (root.querySelectorAll) root.querySelectorAll('.meme-card-media[data-motion]').forEach(b => vis.observe(b));
        };
        watch(document);
        window.addEventListener('scroll', later, { passive: true, capture: true });
        new MutationObserver((ms) => ms.forEach(m => m.addedNodes.forEach(watch)))
            .observe(document.body, { childList: true, subtree: true });
    }

    /* THE HEART, on the card and in the detail view.
     *
     * A toggle, so it says which way it points rather than relying on colour
     * alone: filled and full-strength when it is on, hairline and quiet when
     * it is off (hmkit blocks/ui.md). The accessible name changes with it -
     * "Favourite" and "Not a favourite" are different states and a screen
     * reader gets told which, rather than being read the same word twice.
     */
    favouriteButton(meme, { big = false, bar = false } = {}) {
        const on = !!meme.is_favorite;
        return `<button class="meme-fav${on ? ' on' : ''}${big ? ' big' : ''}${bar ? ' in-bar' : ''}"
            title="${api.t(on ? 'meme.unfavourite' : 'meme.favourite')}"
            aria-pressed="${on}"
            aria-label="${api.t(on ? 'meme.unfavourite' : 'meme.favourite')}"
            data-on-click="toggleFavourite" data-args="${this.dataArgs([meme.id])}" data-stop>${
            (this.icon && this.icon('favorite', { size: big ? 22 : 18 })) || '\u2665'}</button>`;
    }

    /* SHARE (hmedia#131; hmkit blocks/mobile.md, "Sharing a file from a page").
     *
     * Between the heart and the details. A tap opens a small menu rather than
     * the share sheet, for two reasons. WebKit's navigator.share needs the
     * tap's user activation and a fetch of a 50 MB clip can outlast it, so the
     * original is fetched WHILE the menu is open and the menu's item is the
     * second tap, with the bytes in hand. And there are two places to send it:
     * the OS sheet, or (governed only) HMC's send table. HMobile needs nothing
     * of its own: it supplies navigator.share where WebKit lacks it.
     */
    shareButton(meme, { big = false } = {}) {
        const label = api.t('share.button');
        return `<button class="meme-share${big ? ' big' : ''}" type="button"
            title="${label}" aria-label="${label}" aria-haspopup="dialog"
            data-on-click="openShare" data-args="${this.dataArgs([meme.id, meme.original_filename || '', meme.motion_id || null, meme.original_id || null])}" data-stop>${
            (this.icon && this.icon('share', { size: big ? 22 : 20 })) || '\u21aa'}</button>`;
    }

    /* The name the file goes out under: the one it arrived with, else
     * item-<id> with the extension its type implies, so the receiver sees a
     * real extension either way. */
    shareName(id, given, type) {
        given = String(given || '').split('/').pop();
        if (/\.[A-Za-z0-9]{2,5}$/.test(given)) return given;
        const ext = { 'image/jpeg': 'jpg', 'image/png': 'png', 'image/gif': 'gif',
            'image/webp': 'webp', 'image/heic': 'heic', 'video/mp4': 'mp4',
            'video/webm': 'webm' }[type] || 'bin';
        return `item-${id}.${ext}`;
    }

    async openShare(memeId, given, motionId = null, originalId = null) {
        const url = `${HM_BASE}/api/memes/${memeId}/file`;
        // A Live Photo and an edit offer their parts too (hmedia#186).
        const parts = { motion: !!motionId, original: !!originalId };
        const canFiles = !!(navigator.share && navigator.canShare);
        const governed = !!(this.currentUser && this.currentUser.governed);
        const dlg = document.createElement('dialog');
        dlg.className = 'share-menu';
        dlg.innerHTML = `
            <h3>${api.t('share.button')}</h3>
            <p class="muted share-state" role="status">${api.t('share.loading')}</p>
            <div class="share-actions">
              ${canFiles ? `<button type="button" class="btn btn-primary" data-act="os" disabled>${api.t('share.os')}</button>` : ''}
              <a class="btn" data-act="download" href="${url}" download hidden>${api.t('share.download')}</a>
              ${parts.motion ? `<a class="btn" href="${HM_BASE}/api/memes/${memeId}/motion" download>${api.t('share.download_motion')}</a>` : ''}
              ${parts.original ? `<a class="btn" href="${HM_BASE}/api/memes/${memeId}/original" download>${api.t('share.download_original')}</a>` : ''}
              ${governed ? `<button type="button" class="btn" data-act="hm" disabled>${api.t('share.hm')}</button>` : ''}
              <button type="button" class="btn" data-act="cancel">${api.t('common.cancel')}</button>
            </div>`;
        document.body.appendChild(dlg);
        dlg.addEventListener('close', () => dlg.remove());
        dlg.querySelector('[data-act="cancel"]').addEventListener('click', () => dlg.close());
        dlg.showModal();
        const state = dlg.querySelector('.share-state');
        const os = dlg.querySelector('[data-act="os"]');
        const hm = dlg.querySelector('[data-act="hm"]');
        const dl = dlg.querySelector('[data-act="download"]');
        let file;
        try {
            const r = await fetch(url, { credentials: 'same-origin' });
            if (!r.ok) throw new Error(String(r.status));
            const blob = await r.blob();
            const type = (blob.type || 'application/octet-stream').split(';')[0];
            file = new File([blob], this.shareName(memeId, given, type), { type });
        } catch (e) {
            state.textContent = api.t('share.failed');
            dl.hidden = false;
            return;
        }
        state.textContent = '';
        // canShare is asked about THIS file: a browser may share pictures and
        // refuse clips, or refuse past a size. Where it says no, Download.
        const shareable = canFiles && navigator.canShare({ files: [file] });
        if (os) { os.disabled = !shareable; os.hidden = !shareable; }
        dl.hidden = shareable;
        if (os && shareable) {
            os.addEventListener('click', async () => {
                try {
                    await navigator.share({ files: [file] });
                    dlg.close();
                } catch (e) {
                    // AbortError is the person closing the sheet: not a failure.
                    if (e && e.name !== 'AbortError') { state.textContent = api.t('share.failed'); dl.hidden = false; }
                }
            });
        }
        if (hm) {
            hm.disabled = false;
            hm.addEventListener('click', () => this.sendToHmc(file));
        }
    }

    /* A REAL FORM POST, not fetch(): /_hmc/share answers with HMC's send
     * table as a page, and the browser has to navigate to it. The file goes in
     * through DataTransfer, the one way to put bytes into a file input. */
    sendToHmc(file) {
        const form = document.createElement('form');
        form.method = 'post';
        form.enctype = 'multipart/form-data';
        form.action = '/_hmc/share';
        form.hidden = true;
        const input = document.createElement('input');
        input.type = 'file';
        input.name = 'file';
        const dt = new DataTransfer();
        dt.items.add(file);
        input.files = dt.files;
        form.appendChild(input);
        document.body.appendChild(form);
        form.submit();
    }

    /* Optimistic, and it puts it back if the server disagrees.
     *
     * A heart that waits for a round trip before it fills in feels broken on a
     * phone, and this is the control people press most often. The card is
     * redrawn from the SERVER's answer, so a refusal is visible rather than
     * silently disagreed with. */
    async toggleFavourite(memeId) {
        const btns = document.querySelectorAll(
            `.meme-card[data-meme-id="${memeId}"] .meme-fav, .meme-detail .meme-fav, dialog.viewer .meme-fav`);
        const wanted = !(btns[0] && btns[0].classList.contains('on'));
        btns.forEach(b => b.classList.toggle('on', wanted));
        try {
            const saved = await api.request(`/memes/${memeId}`, {
                method: 'PATCH', body: JSON.stringify({ is_favorite: wanted }),
            });
            btns.forEach(b => {
                b.classList.toggle('on', !!saved.is_favorite);
                b.setAttribute('aria-pressed', String(!!saved.is_favorite));
                const label = api.t(saved.is_favorite ? 'meme.unfavourite' : 'meme.favourite');
                b.setAttribute('aria-label', label);
                b.title = label;
            });
            document.querySelectorAll(`.meme-card[data-meme-id="${memeId}"]`)
                .forEach(c => c.classList.toggle('is-fav', !!saved.is_favorite));
            const seen = this._seenMemes && this._seenMemes.get(memeId);
            if (seen) seen.is_favorite = !!saved.is_favorite;
            if (this.currentMeme && this.currentMeme.id === memeId) {
                this.currentMeme.is_favorite = !!saved.is_favorite;
                const lbl = document.querySelector('.fav-label');
                if (lbl) {
                    lbl.textContent = api.t(saved.is_favorite
                        ? 'meme.is_favourite' : 'meme.not_favourite');
                }
            }
            // If the timeline is showing only favourites, a meme that has just
            // stopped being one does not belong on it any more.
            if (this.timelineFavourite && !saved.is_favorite) {
                const card = document.querySelector(`.meme-card[data-meme-id="${memeId}"]`);
                if (card) card.remove();
            }
        } catch (e) {
            btns.forEach(b => b.classList.toggle('on', !wanted));
            this.flash(e.message, 'error');
        }
    }

    /* Seconds as a clock. `0:07`, `1:05`, `12:30` - never `0:7`, and never a
     * bare number of seconds, which reads as a count of something. */
    clock(seconds) {
        const s = Math.max(0, Math.round(seconds || 0));
        const m = Math.floor(s / 60);
        return `${m}:${String(s % 60).padStart(2, '0')}`;
    }

    /* Play the clip where it is, without leaving the timeline.
     *
     * The poster is replaced rather than overlaid: an overlay would need the
     * card's exact box, which is whatever the column count and the meme's own
     * ratio make it. The <video> takes the poster's place and inherits it.
     *
     * `autoplay` is safe here because it is MUTED - a browser refuses an
     * unmuted autoplay and, worse, refuses it silently, so the tap would
     * appear to do nothing. Sound is one tap away on the controls, and a feed
     * that starts talking because somebody scrolled is the reason that rule
     * exists.
     */
    /* A TAP ON A CLIP STARTS IT, AND THE NEXT TAP STOPS IT (hmedia#116).
     *
     * No native controls in the grid: with `controls` a tap on iOS shows the
     * control bar instead of pausing, so the one gesture the operator asked
     * for would do something else. The detail view keeps the full player,
     * which is where scrubbing and the volume belong.
     *
     * UNMUTED, because the tap is the gesture: a `play()` called inside a
     * click handler may have sound, and without controls there would be no
     * way to turn it on afterwards. If the engine still refuses, it retries
     * muted rather than leaving a tap that appears to do nothing.
     *
     * The card is found by `data-meme-id` and the media box keeps its own
     * onclick, so the clip is the target of the next tap too. */
    toggleClip(memeId) {
        const card = document.querySelector(`.meme-card[data-meme-id="${memeId}"]`);
        const media = card && card.querySelector('.meme-card-media');
        if (!media) return;
        let v = media.querySelector('video:not(.meme-preview)');
        if (v) {
            if (v.paused || v.ended) {
                if (v.ended) v.currentTime = 0;
                v.play().catch(() => {});
            } else {
                v.pause();
            }
            return;
        }
        // A hover preview is muted and looping; the real clip replaces it.
        const preview = media.querySelector('video.meme-preview');
        if (preview) {
            preview.pause();
            preview.removeAttribute('src');
            try { preview.load(); } catch (e) { /* nothing to abort */ }
            preview.remove();
            media.classList.remove('is-previewing');
        }
        v = document.createElement('video');
        v.playsInline = true;
        v.setAttribute('playsinline', '');
        v.preload = 'auto';
        v.poster = `${HM_BASE}/api/memes/${memeId}/thumbnail?o=1`;
        v.src = `${HM_BASE}/api/memes/${memeId}/file`;
        const poster = media.querySelector('img.meme-poster');
        if (poster) poster.hidden = true;
        media.insertBefore(v, media.firstChild);
        media.classList.add('is-playing');
        // The badge comes back while it is stopped, so a paused clip still
        // says it is a clip and not a still.
        v.addEventListener('pause', () => media.classList.add('is-paused'));
        v.addEventListener('play', () => media.classList.remove('is-paused'));
        v.play().catch(() => {
            v.muted = true;
            v.play().catch(() => {});
        });
    }

    /* ---- a long press starts choosing; a sideways drag chooses a run -----
     *
     * Both asked in hmedia#116 as "evaluate, or plan it for a native app",
     * and both turned out to be possible in the browser:
     *
     * LONG PRESS (450ms, under the 500ms at which Android opens its image
     * menu) turns selection on and picks the card under the finger. The iOS
     * callout and the image drag are switched off on the grid in CSS, or the
     * press opens "Save image" instead.
     *
     * DRAG picks every card between where it started and where the finger is,
     * in reading order, like Photos: moving back un-picks what the finger has
     * left, restoring each card to what it was before the drag. It starts on
     * a SIDEWAYS move only, because a vertical one is the scroll - the grid
     * carries `touch-action: pan-y` while selecting, so a sideways start is
     * delivered to us and a vertical one still scrolls. After a long press the
     * finger may go any way: nothing has scrolled yet, and a non-passive
     * touchmove stops it from starting. Near the top or bottom edge the page
     * scrolls on its own so a run can be longer than a screen.
     *
     * What the browser cannot do is the HAPTIC tick iOS gives on both - Safari
     * has no vibration API. That is the native-app spillover (hmedia#120);
     * Android gets `navigator.vibrate`, where it exists.
     *
     * Delegated on the grid, once per grid, like the hover preview. */
    setupSelectGestures() {
        const grid = document.getElementById('timeline-grid');
        if (!grid || this._gestureBound === grid) return;
        this._gestureBound = grid;
        const HOLD_MS = 450, SLOP = 10, EDGE = 70;
        let press = null;       // { id, x, y, card, timer, fired }
        let drag = null;        // { cards, anchor, mode, before, lo, hi, x, y, raf }
        const cardAt = (x, y) => {
            const el = document.elementFromPoint(x, y);
            const card = el && el.closest && el.closest('#timeline-grid .meme-card[data-id]');
            return card || null;
        };
        const tick = () => { try { navigator.vibrate && navigator.vibrate(8); } catch (e) { /* none */ } };
        const paint = () => {
            if (!drag) return;
            const card = cardAt(drag.x, drag.y);
            if (card) {
                const i = drag.cards.indexOf(card);
                if (i >= 0) {
                    const lo = Math.min(drag.anchor, i), hi = Math.max(drag.anchor, i);
                    const from = Math.min(lo, drag.lo), to = Math.max(hi, drag.hi);
                    for (let k = from; k <= to; k++) {
                        const c = drag.cards[k];
                        const inside = k >= lo && k <= hi;
                        this.setPicked(c, inside ? drag.mode : drag.before.has(Number(c.dataset.id)));
                    }
                    drag.lo = lo; drag.hi = hi;
                    this.paintSelectCount();
                }
            }
        };
        const scrollLoop = () => {
            if (!drag) return;
            const h = window.innerHeight;
            const dy = drag.y < EDGE ? -(EDGE - drag.y) / 4
                     : drag.y > h - EDGE ? (drag.y - (h - EDGE)) / 4 : 0;
            if (dy) { window.scrollBy(0, dy); paint(); }
            drag.raf = requestAnimationFrame(scrollLoop);
        };
        const startDrag = (card) => {
            const cards = [...grid.querySelectorAll('.meme-card[data-id]')];
            const anchor = cards.indexOf(card);
            if (anchor < 0) return;
            const was = card.classList.contains('picked');
            drag = {
                cards, anchor, before: new Set(this.selected || []),
                // After a long press the anchor was just picked, so the run
                // continues in that direction; otherwise it flips the anchor.
                mode: press && press.fired ? was : !was,
                lo: anchor, hi: anchor, x: press.x, y: press.y, raf: 0,
            };
            this.setPicked(card, drag.mode);
            this.paintSelectCount();
            this._swallowClick = true;
            drag.raf = requestAnimationFrame(scrollLoop);
        };
        const end = () => {
            if (press && press.timer) clearTimeout(press.timer);
            press = null;
            if (drag) {
                cancelAnimationFrame(drag.raf);
                drag = null;
                this.paintSelectCount();
                this.paintGroupPicks();
            }
        };
        // A SECOND FINGER IS A PINCH (hmedia#179), not a press or a drag.
        const fingers = new Set();
        const lift = (e) => { fingers.delete(e.pointerId); end(); };
        grid.addEventListener('pointerdown', (e) => {
            end();
            this._swallowClick = false;
            if (e.pointerType === 'touch') fingers.add(e.pointerId);
            if (fingers.size > 1) return;
            if (e.pointerType === 'mouse' && e.button !== 0) return;
            if (!this.has('bulk')) return;
            const card = e.target.closest && e.target.closest('.meme-card[data-id]');
            // ANYWHERE ON THE CARD, buttons included: a clip's play badge
            // sits in the middle of its picture, which is exactly where a
            // thumb lands. A short tap still reaches the button; only a press
            // that outlasts the hold is ours, and its click is swallowed.
            if (!card) return;
            press = { id: e.pointerId, x: e.clientX, y: e.clientY, card, fired: false, timer: 0 };
            press.timer = setTimeout(() => {
                if (!press) return;
                press.fired = true;
                if (!this.selectMode) this.toggleSelectMode(true);
                if (!press.card.classList.contains('picked')) {
                    this.setPicked(press.card, true);
                    this.paintSelectCount();
                    this.paintGroupPicks(press.card.dataset.group);
                }
                this._swallowClick = true;
                tick();
            }, HOLD_MS);
        });
        grid.addEventListener('pointermove', (e) => {
            if (fingers.size > 1) { end(); return; }
            if (!press || e.pointerId !== press.id) return;
            if (drag) { drag.x = e.clientX; drag.y = e.clientY; paint(); return; }
            const dx = e.clientX - press.x, dy = e.clientY - press.y;
            if (Math.abs(dx) < SLOP && Math.abs(dy) < SLOP) return;
            if (press.fired || (this.selectMode && Math.abs(dx) > Math.abs(dy))) {
                clearTimeout(press.timer);
                startDrag(press.card);
                if (drag) {
                    try { grid.setPointerCapture(e.pointerId); } catch (err) { /* touch */ }
                    drag.x = e.clientX; drag.y = e.clientY; paint();
                }
                return;
            }
            // Moved before the hold finished, and not sideways in select
            // mode: that was a scroll, not a press.
            end();
        });
        grid.addEventListener('pointerup', lift);
        grid.addEventListener('pointercancel', lift);
        // NON-PASSIVE, or iOS ignores the preventDefault and scrolls anyway.
        grid.addEventListener('touchmove', (e) => {
            if (drag || (press && press.fired)) e.preventDefault();
        }, { passive: false });
        // Android opens the image menu on a long press; ours has already
        // answered it.
        grid.addEventListener('contextmenu', (e) => {
            if (press && press.fired) e.preventDefault();
        });
        // CAPTURE ON THE GRID runs before the card's own capture handler, so
        // the click that ends a press or a drag does not toggle the card back.
        grid.addEventListener('click', (e) => {
            if (!this._swallowClick) return;
            this._swallowClick = false;
            e.preventDefault();
            e.stopPropagation();
        }, true);
    }

    /* ---- the full-screen viewer (hmedia#179) ----------------------------
     *
     * Asked from HMobile on the phone: a tap on a tile opens it full screen,
     * favourite, share and details lie over it, and a swipe in any direction
     * closes it. A modal <dialog>: the top layer covers the page and its
     * bars, Escape closes it natively, focus stays inside it, and the share
     * menu (also a modal dialog, opened later) stacks above it.
     *
     * A SWIPE IS A MOVE OF 60px BETWEEN DOWN AND UP, in any direction. Not
     * on a button, and not from the bottom of a clip, where the player's own
     * scrubber is: dragging it would otherwise close what is being watched.
     * `touch-action: none` on the dialog, or iOS turns the move into a
     * scroll and cancels the pointer before it is lifted.
     */
    async openViewer(memeId) {
        if (this.selectMode) return;
        const id = Number(memeId);
        let meme = this._seenMemes && this._seenMemes.get(id);
        if (!meme) {
            try { meme = await api.getMeme(id); } catch (e) { this.flash(e.message, 'error'); return; }
        }
        this.closeViewer();
        const alt = this.escapeHtml(meme.original_filename || meme.title || '');
        const motion = meme.motion_id ? ` data-motion="${HM_BASE}/api/memes/${id}/motion"` : '';
        const media = meme.is_video
            ? `<video controls playsinline autoplay preload="auto"
                      poster="${HM_BASE}/api/memes/${id}/thumbnail?o=1"
                      src="${HM_BASE}/api/memes/${id}/file"></video>`
            : `<img src="${HM_BASE}/api/memes/${id}/view?size=display${this.corrQ(meme)}" alt="${alt}">`;
        const dlg = document.createElement('dialog');
        dlg.className = 'viewer';
        dlg.dataset.memeId = String(id);
        // The dialog takes the focus, not its first button: a ring round the
        // heart on every open says "press me", and Escape works either way.
        dlg.setAttribute('autofocus', '');
        dlg.tabIndex = -1;
        dlg.setAttribute('aria-label', alt || api.t('meme.info'));
        dlg.innerHTML = `
            <div class="viewer-media"${meme.is_video ? '' : motion}>${media}${meme.motion_id && !meme.is_video
                ? `<span class="meme-live" title="${api.t('meme.live')}">LIVE</span>` : ''}</div>
            <div class="viewer-bar">
                ${this.favouriteButton(meme, { bar: true })}
                ${this.shareButton(meme)}
                <button class="card-info" type="button"
                        title="${api.t('meme.info')}" aria-label="${api.t('meme.info')}"
                        data-on-click="viewerInfo" data-args="${this.dataArgs([id])}" data-stop>${
                    (this.icon && this.icon('info', { size: 22 })) || 'i'}</button>
            </div>`;
        document.body.appendChild(dlg);
        dlg.addEventListener('close', () => {
            const v = dlg.querySelector('video');
            if (v) { v.pause(); v.removeAttribute('src'); try { v.load(); } catch (e) { /* none */ } }
            dlg.remove();
            document.documentElement.classList.remove('viewer-open');
            if (this._viewer === dlg) this._viewer = null;
        });
        let s = null;
        dlg.addEventListener('pointerdown', (e) => {
            s = null;
            if (e.pointerType === 'mouse' && e.button !== 0) return;
            if (e.target.closest('button, a')) return;
            if (e.target.tagName === 'VIDEO') {
                const r = e.target.getBoundingClientRect();
                if (e.clientY > r.bottom - 64) return;
            }
            s = { id: e.pointerId, x: e.clientX, y: e.clientY };
        });
        dlg.addEventListener('pointerup', (e) => {
            if (!s || e.pointerId !== s.id) return;
            const moved = Math.hypot(e.clientX - s.x, e.clientY - s.y);
            s = null;
            if (moved >= 60) dlg.close();
        });
        dlg.addEventListener('pointercancel', () => { s = null; });
        document.documentElement.classList.add('viewer-open');
        this._viewer = dlg;
        dlg.showModal();
        this.drawViewerPeople(dlg, id);
        // A Live Photo moves once when it opens, as Photos does (livePress).
        if (motion && !meme.is_video && this._livePlay) this._livePlay(dlg.querySelector('.viewer-media'));
    }

    closeViewer() {
        if (this._viewer && this._viewer.open) this._viewer.close();
    }

    viewerInfo(memeId) {
        this.closeViewer();
        this.openMeme(memeId);
    }

    /* ---- a pinch changes the column count (hmedia#179) ----------------
     *
     * Two fingers apart is fewer, bigger tiles; together is more, smaller
     * ones, one step at a time between 1 and 5, measured from where the
     * last step happened so one long pinch can walk several. The page itself
     * must never scale: HMobile fixes the viewport, and the page claims the
     * gesture as well, so a desktop Safari or a plain mobile browser does not
     * zoom either. WebKit reports a pinch as `gesture*` events with `scale`;
     * elsewhere it is two touches, and their distance is the scale. WebKit
     * sends both, so where `gesture*` exists the touches are only cancelled.
     *
     * The tile under the fingers stays under them: the grid reflows around a
     * new column count and would otherwise leave you somewhere else.
     */
    setupPinch() {
        const grid = document.getElementById('timeline-grid');
        if (!grid || this._pinchBound === grid) return;
        this._pinchBound = grid;
        const STEP = 1.3;
        const gestures = 'ongesturestart' in window;
        let ref = 0, cx = 0, cy = 0;
        const apply = (scale) => {
            if (!ref) return;
            const r = scale / ref;
            if (r < STEP && r > 1 / STEP) return;
            const cur = this.getGridCols();
            // Apart: one fewer, from wherever it is (a 6 from the button
            // becomes 5). Together: one more, up to 5 and never down to it.
            const next = r >= STEP ? Math.max(1, Math.min(cur, PINCH_MAX + 1) - 1)
                                   : (cur >= PINCH_MAX ? cur : cur + 1);
            ref = scale;
            if (next === cur) return;
            const el = document.elementFromPoint(cx, cy);
            const card = el && el.closest && el.closest('.meme-card');
            const before = card ? card.getBoundingClientRect().top : 0;
            this.setGridCols(next);
            if (card) window.scrollBy(0, card.getBoundingClientRect().top - before);
        };
        if (gestures) {
            grid.addEventListener('gesturestart', (e) => {
                e.preventDefault(); ref = 1; cx = e.clientX; cy = e.clientY;
            });
            grid.addEventListener('gesturechange', (e) => { e.preventDefault(); apply(e.scale); });
            grid.addEventListener('gestureend', (e) => { e.preventDefault(); ref = 0; });
        }
        const dist = (t) => Math.hypot(t[0].clientX - t[1].clientX, t[0].clientY - t[1].clientY);
        grid.addEventListener('touchstart', (e) => {
            if (e.touches.length !== 2 || gestures) return;
            ref = dist(e.touches);
            cx = (e.touches[0].clientX + e.touches[1].clientX) / 2;
            cy = (e.touches[0].clientY + e.touches[1].clientY) / 2;
        }, { passive: true });
        // NON-PASSIVE, or the browser ignores the preventDefault and zooms.
        grid.addEventListener('touchmove', (e) => {
            if (e.touches.length < 2) return;
            e.preventDefault();
            if (!gestures) apply(dist(e.touches));
        }, { passive: false });
        grid.addEventListener('touchend', (e) => {
            if (e.touches.length < 2 && !gestures) ref = 0;
        });
    }

    /* ---- hovering a clip plays it -----------------------------------
     *
     * Asked as a question: can the video or gif start on hover? Yes, and only
     * where hovering is a thing that exists. `(hover: hover) and (pointer:
     * fine)` is the whole gate - on a touch screen the browser SYNTHESISES a
     * hover from the first tap, so without it the first tap on a phone would
     * start the clip instead of opening the item, which is the tap this app
     * spent 2.6.0 getting right.
     *
     * It differs from pressing the play badge in three ways, all of them
     * because nobody asked for it: no controls, no sound (muted, and a
     * browser refuses an unmuted autoplay SILENTLY), and the poster comes
     * back when the pointer leaves - a hover preview that leaves a played-out
     * video behind is a card that has quietly changed under you. The badge
     * still exists and still gives you the real player.
     *
     * Delegated on the grid rather than bound per card: the timeline appends
     * pages for as long as somebody scrolls, and a listener per card is a
     * listener per card for ever.
     */
    setupHoverPreview() {
        const grid = document.getElementById('timeline-grid');
        if (!grid) return;
        let fine = false;
        try {
            fine = window.matchMedia('(hover: hover) and (pointer: fine)').matches;
        } catch (e) { /* no matchMedia, no preview */ }
        if (!fine || this._hoverBound === grid) return;
        this._hoverBound = grid;
        grid.addEventListener('mouseover', (e) => {
            if (this.selectMode) return;
            const media = e.target.closest && e.target.closest('.meme-card-media');
            if (!media || media.classList.contains('is-playing')) return;
            if (media.querySelector('video')) return;
            const poster = media.querySelector('img.meme-poster');
            if (!poster) return;                      // a still is a still
            const card = media.closest('.meme-card');
            const id = card && (card.dataset.id || card.dataset.memeId);
            if (!id) return;
            const clip = document.createElement('video');
            clip.muted = true;
            clip.autoplay = true;
            clip.loop = true;
            clip.playsInline = true;
            clip.className = 'meme-preview';
            clip.poster = `${HM_BASE}/api/memes/${id}/thumbnail?o=1`;
            clip.src = `${HM_BASE}/api/memes/${id}/file`;
            media.classList.add('is-previewing');
            media.appendChild(clip);
        });
        grid.addEventListener('mouseout', (e) => {
            const media = e.target.closest && e.target.closest('.meme-card-media');
            if (!media || !media.classList.contains('is-previewing')) return;
            // `mouseout` fires when the pointer moves onto a CHILD, and the
            // video we just added is one - so leaving must be verified
            // against where the pointer actually went, or the preview stops
            // the instant it starts.
            if (e.relatedTarget && media.contains(e.relatedTarget)) return;
            const clip = media.querySelector('video.meme-preview');
            if (clip) {
                clip.pause();
                // `removeAttribute('src')` then `load()`: dropping the node
                // alone leaves the fetch running in some engines, and a
                // scroll past twenty clips would keep twenty downloads going.
                clip.removeAttribute('src');
                try { clip.load(); } catch (err) { /* nothing to abort */ }
                clip.remove();
            }
            media.classList.remove('is-previewing');
        });
    }

    cardShell({ media, body = '', cls = '', attrs = '', corner = '', top = '', bottom = '' }) {
        return `<article class="meme-card${cls ? ' ' + cls : ''}"${attrs ? ' ' + attrs : ''}>
            ${top}
            ${media}
            ${bottom}
            ${body ? `<div class="meme-info">${body}</div>` : ''}
            ${corner}
        </article>`;
    }

    renderMemeCard(meme, { size = 'card' } = {}) {
        if (!meme || !meme.id) return '';
        // What the viewer opens with, without a round trip (hmedia#179).
        (this._seenMemes || (this._seenMemes = new Map())).set(meme.id, meme);
        // `can_delete` comes from the SERVER (memes.may_delete), not from a
        // role check here: the button and the route that refuses it have to be
        // one rule, and the client used to compute its own - drawing an
        // admin-only button that always 403'd for the person who uploaded it.
        const canDelete = meme.can_delete;
        // Only render the strip if there is something to put in it. With the
        // filename gone, a card with nothing to say was drawing an empty
        // white band under every picture - a box that exists to hold nothing.
        const labels = [
            // WHY this meme is in front of you. A result found by what the
            // picture looks like is a different kind of answer from one found
            // by the words on it - the first can be wrong in ways the second
            // cannot - and this app already labels its AI answers for the same
            // reason. Only on picture matches: putting "text" on the other
            // ninety per cent would be noise.
            ...(meme.match === 'picture'
                ? [`<span class="tag tag-picture" title="${api.t('search.by_picture_note')}">${api.t('search.by_picture')}</span>`]
                : []),
        ];
        const badges = [
            meme.is_hidden ? `<span class="meme-badge">${api.t('meme.hidden')}</span>` : '',
            meme.source === 'archive'
                ? `<span class="meme-mom" title="${api.t('meme.mom_note')}">MoM</span>` : '',
        ].join('');

        /* NO FILENAME. A stored name like 20260829_190221_307637_PNG_image_36.png
           is the one thing on this card that says nothing about the meme: a
           storage detail, the widest string here, and at one-across on a phone
           it was the first thing under every picture. What is left is what
           the card can say about the picture itself. */
        /* ONE LINE BELOW (hmedia#116; the line above went 2026-10-15).
         *
         * The heart, the ring that says whether this one is chosen (only
         * while selecting), and the way to the details. There is NO DATE on
         * the card: grouped by day it repeated the heading on every card, and
         * the details carry it. The ring moved here with it, so starting a
         * selection adds nothing above the picture and no card moves under
         * the finger that long-pressed it. The picture itself no longer opens the details on
         * a tap: a tap on a clip plays it, and a surface that means "play"
         * on one card and "open" on the next is a surface nobody can
         * predict. So the details are a button, the same on every card.
         *
         * The heart left the corner for the bar, which also ends the fight
         * with iOS's unmute badge over the top-right of a playing clip
         * (#110): nothing of ours is drawn over the picture any more. */
        //
        // A `bare` tile (hmfoto) has no bar: its heart, share and details are the
        // viewer's, one tap on the picture away, and CSS drew these three and then
        // hid them on every tile. They are not rendered at all (hmedia#280): three
        // controls on each of two hundred cards that no step of any journey reaches.
        const bare = size === 'card' && this.gridTile() === 'bare';
        const bottom = `<div class="card-bar card-bottom">
                ${bare ? '' : this.favouriteButton(meme, { bar: true })}
                <span class="card-pick" aria-hidden="true"></span>
                ${bare ? '' : this.shareButton(meme)}
                ${bare ? '' : `<button class="card-info" type="button"
                        title="${api.t('meme.info')}" aria-label="${api.t('meme.info')}"
                        data-on-click="openMeme" data-args="${this.dataArgs([meme.id])}" data-stop>${
                    (this.icon && this.icon('info', { size: 20 })) || 'i'}</button>`}
            </div>`;
        return this.cardShell({
            bottom,
            media: this.cardMedia(meme, {
                // A clip plays and stops on a tap; a still does nothing.
                toggleClipId: meme.is_video ? meme.id : null,
                // A grid tile opens the full-screen viewer; the random
                // screen's one picture (`display`) keeps playing in place.
                viewId: size === 'card' ? meme.id : null,
                badges,
                // A grid cell takes `card`; the random screen shows ONE
                // picture the size of the window and passes `display`. Same
                // card, same markup, a different scaled copy.
                size,
            }),
            body: labels.length ? `<div class="meme-tags">${labels.join('')}</div>` : '',
            cls: [meme.is_hidden ? 'is-hidden-meme' : '', meme.is_favorite ? 'is-fav' : '']
                .filter(Boolean).join(' '),
            attrs: `data-meme-id="${meme.id}"`,
            // THE HEART AS A MARK, for a `bare` tile only (CSS): a
            // favourite says so over the picture, and it is not a control -
            // the viewer is where it is changed (hmedia#179).
            corner: `<span class="card-fav-mark" aria-hidden="true">${
                (this.icon && this.icon('favorite', { size: 18 })) || '\u2665'}</span>`,
            // THE HEART IS ON THE BOTTOM BAR NOW (#116); before that it was
            // the corner, and before that the corner was the bin.
            //
            // Deleting is rare and permanent; liking is frequent and free.
            // The one control every card carried was the destructive one -
            // the thing you do least, in the easiest place to hit by accident
            // while scrolling a feed on a phone. Delete moved to the detail
            // view, which is a deliberate journey and already asks for
            // confirmation; the heart is the thing people actually reach
            // for. (Operator, 2026-09-01.)
        });
    }

    /* ---- ONE SET OF FIELDS, and one action bar ------------------------
     *
     * Two screens ask for different things - the caption queue wants one box
     * and the item screen wants every field - but they ask in the same
     * shapes, and each used to draw its own: different label markup,
     * different button classes, different sizes, and the actions in a
     * different order. Same idea, two implementations, so they drifted.
     *
     * These are the shapes. A screen that needs a field it does not have adds
     * a call here, not a `<div class="form-group">` of its own.
     */
    lineField(id, label, value, { type = 'text', placeholder = '', list = '', cls = '' } = {}) {
        return `<div class="form-group">
            <label for="${id}">${label}</label>
            <input type="${type}" id="${id}" class="fld ${cls}"
                   value="${this.escapeHtml(value == null ? '' : String(value))}"
                   ${list ? `list="${list}"` : ''}
                   ${placeholder ? `placeholder="${this.escapeHtml(placeholder)}"` : ''}>
        </div>`;
    }

    textField(id, label, value, { rows = 3, placeholder = '', note = '' } = {}) {
        return `<div class="form-group">
            <label for="${id}">${label}</label>
            <textarea id="${id}" class="fld" rows="${rows}"
                ${placeholder ? `placeholder="${this.escapeHtml(placeholder)}"` : ''}>${this.escapeHtml(value || '')}</textarea>
            ${note ? `<p class="cache-usage">${note}</p>` : ''}
        </div>`;
    }

    /* SAVE AND CANCEL, in that order, in every view.
     *
     * There is no third button that turns editing on. The fields are editable
     * from the moment the screen is drawn: a Correct
     * button in front of them is a tap that asks "are you sure you want to be
     * allowed to type", and the answer is always yes. Cancel is what restores
     * the value, which is the thing the extra button was really guarding.
     *
     * `extra` is for what is not part of saving - deleting, reporting - and it
     * goes after a divider so the destructive one is never the neighbour of
     * the one people press without looking. */
    saveBar(onSave, onCancel, extra = '') {
        return `<div class="bulk-bar cardbar">
            <button class="btn btn-primary" data-on-click="${onSave}">${api.t('common.save')}</button>
            <!-- A WORD, not a filled button (hmedia#100): a grey fill beside
                 the accent one is two controls competing for the same glance,
                 and the grey one is the one that throws work away. -->
            <button class="btn btn-quiet" data-on-click="${onCancel}">${api.t('common.cancel')}</button>
            ${extra ? `<span class="bar-sep" aria-hidden="true"></span>${extra}` : ''}
        </div>`;
    }

    /* ---- COMING BACK TO WHERE YOU WERE ------------------------------
     *
     * Reported as: open an item, press Back, and you are at the top of the
     * timeline again - so a feed you had scrolled through for two hundred
     * items was gone, and back from a random item gave you a DIFFERENT random
     * item, which is the same fault in a place where it is even harder to
     * argue with: the one thing "back" cannot mean is "somewhere else".
     *
     * `openMeme` records what you are leaving; `goBack` replays it. Two
     * details are load-bearing:
     *
     *   - The anchor is the ITEM'S ID, not the pixel offset. A remembered
     *     scrollY only works if the timeline comes back with the same number
     *     of pages loaded, and it does not - it starts at page one, so a
     *     remembered 5000px clamps to the bottom of a short page and lands
     *     nowhere near. Scrolling the card you just came back from into view
     *     is also the literal promise: the same place in the timeline. The
     *     offset is kept as the fallback for a card that has gone (deleted,
     *     or filtered out by a search that has since changed).
     *   - Back from random re-opens THAT item, by id, rather than asking for
     *     another one.
     */
    openMeme(memeId) {
        this._return = {
            view: this.currentView,
            y: window.scrollY || 0,
            anchor: memeId,
            // Only meaningful for the random view: which item was on screen.
            randomId: this.currentView === 'random' ? this.currentMemeId : null,
        };
        this.currentMemeId = memeId;
        this.loadView('meme-detail');
    }

    goBack() {
        const r = this._return;
        this._return = null;
        if (r && r.view === 'random' && r.randomId) {
            this._returnRandomId = r.randomId;
            this.loadView('random');
            return;
        }
        if (r && r.view && r.view !== 'meme-detail') {
            this._restore = { anchor: r.anchor, y: r.y };
            this.loadView(r.view);
            return;
        }
        this.loadView('timeline');
    }

    /* Put the scroll back, once the grid it refers to exists.
     *
     * Called by the timeline after each page lands, because the card may be
     * on page four: it keeps asking for more until the anchor is there or
     * there is no more to ask for, and it is bounded by `hasMore` rather than
     * by a page count - the timeline stops on its own.
     */
    async applyRestore() {
        const want = this._restore;
        if (!want) return;
        const card = want.anchor
            ? document.querySelector(`.meme-card[data-id="${want.anchor}"]`)
            : null;
        if (card) {
            this._restore = null;
            /* SCROLL IT IN, THEN AGAIN WHEN THE LAYOUT HAS SETTLED.
               Every card here is as tall as its own picture (nothing crops,
               on purpose), so at the moment of the first scroll the pictures
               above this one have no height yet: the card is carried away
               from where it was put as each one loads. Measured in WebKit -
               scrolled to 7282px, ended at 1461px, the card in the list and
               off the screen. Three passes over about a second, and each one
               is cheap because `scrollIntoView` on a node already in view
               does nothing. */
            const settle = (left) => {
                card.scrollIntoView({ block: 'center' });
                if (left > 0) setTimeout(() => settle(left - 1), 350);
            };
            settle(3);
            // A FLASH OF RECOGNITION, not a selection. Without it the screen
            // simply appears mid-list and it is not obvious that anything was
            // restored, which reads as a scroll position remembered by
            // accident.
            card.classList.add('landed');
            setTimeout(() => card.classList.remove('landed'), 1600);
            return;
        }
        const state = this.timelineState;
        if (state && state.hasMore && !state.loading) {
            await this.loadMoreTimelineMemes();
            return this.applyRestore();
        }
        // Nothing to anchor to - the card was deleted, or the search moved on.
        // The remembered offset is better than the top of the page.
        this._restore = null;
        if (want.y) window.scrollTo(0, want.y);
    }

    /* ---- photo correction review (hmedia#289, the retired photo-correction plan part 3) ----
     *
     * Nothing changes a picture until a person says so here. Each finding is shown
     * before and after, cropped around it, with a split slider: the after side is the
     * server's own `apply`, so what is seen is what accepting writes. "Accept all at
     * or above" never takes a finding marked for review (a face or text in the
     * region): those are looked at one by one, which is the point of the mark.
     */
    async loadCorrectionsView() {
        const main = document.getElementById('main-content');
        let items = [], glare = false;
        try {
            const r = await api.request('/corrections?state=proposed&limit=200');
            items = r.items || [];
            glare = !!r.glare;
        } catch (e) {
            main.innerHTML = `<div class="error">${this.escapeHtml(e.message)}</div>`;
            return;
        }
        const pct = (c) => `${Math.round(c * 100)} %`;
        const card = (i) => `
            <li class="corr-item" data-cid="${i.id}">
                <div class="corr-split" style="--split: 50%">
                    <img class="corr-before" draggable="false" src="${HM_BASE}/api/corrections/${i.id}/preview" alt="${api.t('corr.before')}" loading="lazy">
                    <img class="corr-after" draggable="false" src="${HM_BASE}/api/corrections/${i.id}/preview?side=after" alt="${api.t('corr.after')}" loading="lazy">
                    <input class="corr-slider" type="range" min="0" max="100" value="50" aria-label="${api.t('corr.compare')}">
                </div>
                <div class="corr-meta">
                    <a href="#meme-detail" class="corr-photo" data-on-click="openMeme" data-prevent data-args="${this.dataArgs([i.meme_id])}">
                        <img src="${HM_BASE}/api/memes/${i.meme_id}/thumbnail?o=1" alt="" loading="lazy"></a>
                    <span>${api.t('corr.kind_' + i.kind)} · ${pct(i.confidence)}</span>
                    ${i.review ? `<span class="corr-review">${api.t('corr.review')}</span>` : ''}
                    ${i.correctable ? '' : `<span class="corr-review">${api.t('corr.no_method')}</span>`}
                </div>
                <div class="corr-actions">
                    <button class="btn btn-primary" data-on-click="decideCorrection" data-args="${this.dataArgs([i.id, 'accept'])}" ${i.correctable ? '' : 'disabled'}>${api.t('corr.accept')}</button>
                    <button class="btn" data-on-click="decideCorrection" data-args="${this.dataArgs([i.id, 'reject'])}">${api.t('corr.reject')}</button>
                </div>
            </li>`;
        main.innerHTML = `
            <section class="corrections">
                <h2>${api.t('corr.title')}</h2>
                <p class="muted">${api.t('corr.intro')}</p>
                <div class="corr-bar">
                    <button class="btn" data-on-click="runCorrections">${api.t('corr.find_all')}</button>
                    ${glare ? `<label class="corr-glare"><input type="checkbox" id="corr-glare"> ${api.t('corr.with_glare')}</label>` : ''}
                    <span class="corr-job muted" aria-live="polite"></span>
                </div>
                ${items.length ? `
                <div class="corr-bar">
                    <label for="corr-min">${api.t('corr.accept_above')} <output id="corr-min-out">90 %</output></label>
                    <input id="corr-min" type="range" min="50" max="100" step="5" value="90">
                    <button class="btn btn-primary" data-on-click="acceptCorrectionsAbove">${api.t('corr.accept_all')}</button>
                </div>
                <ul class="corr-list">${items.map(card).join('')}</ul>`
                : `<p class="empty-state">${api.t('corr.none')}</p>`}
            </section>`;
        // The split is where the pointer is; the hidden range carries it for the keyboard.
        main.querySelectorAll('.corr-split').forEach(s => {
            const r = s.querySelector('.corr-slider');
            const set = (v) => { r.value = v; s.style.setProperty('--split', `${r.value}%`); };
            const at = (e) => {
                const b = s.getBoundingClientRect();
                set(Math.round(Math.min(1, Math.max(0, (e.clientX - b.left) / b.width)) * 100));
            };
            s.addEventListener('pointerdown', (e) => { s.setPointerCapture(e.pointerId); at(e); });
            s.addEventListener('pointermove', (e) => { if (s.hasPointerCapture(e.pointerId)) at(e); });
            r.addEventListener('input', () => set(r.value));
        });
        const min = document.getElementById('corr-min');
        if (min) min.addEventListener('input', () => {
            document.getElementById('corr-min-out').textContent = `${min.value} %`;
        });
    }

    async decideCorrection(cid, verb) {
        try {
            await api.request(`/corrections/${cid}/${verb}`, { method: 'POST' });
        } catch (e) { this.flash(e.message, 'error'); return; }
        const li = document.querySelector(`.corr-item[data-cid="${cid}"]`);
        if (li) li.remove();
        if (!document.querySelector('.corr-item')) this.loadCorrectionsView();
    }

    async acceptCorrectionsAbove() {
        const min = Number(document.getElementById('corr-min')?.value || 90) / 100;
        try {
            const r = await api.request('/corrections/accept-above', { method: 'POST', body: { min_confidence: min } });
            this.flash(api.t('corr.accepted').replace('{n}', r.accepted).replace('{count}', r.photos));
        } catch (e) { this.flash(e.message, 'error'); return; }
        this.loadCorrectionsView();
    }

    /* A run over this person's photos, or one photo from its detail page. The job
     * runs on the server's worker; this only watches it and then shows the result. */
    async runCorrections(memeId = null) {
        let job;
        try {
            const body = memeId ? { ids: [memeId] } : { all: true };
            // Glare is opt-in per run (plan part 4): its fill is generated and takes seconds a photo.
            if (!memeId && document.getElementById('corr-glare')?.checked) body.kinds = ['dust', 'glare'];
            job = (await api.request('/corrections/runs', { method: 'POST', body })).job;
        } catch (e) { this.flash(e.message, 'error'); return; }
        if (this.currentView !== 'corrections') this.loadView('corrections');
        while (job && !['done', 'failed', 'stopped', 'cancelled'].includes(job.state)) {
            const out = document.querySelector('.corr-job');
            if (out) out.textContent = api.t('corr.running').replace('{n}', job.processed || 0).replace('{total}', job.total || 0);
            await new Promise(r => setTimeout(r, 2000));
            try { job = (await api.request(`/corrections/runs/${job.id}`)).job; } catch (e) { break; }
        }
        if (this.currentView === 'corrections') this.loadCorrectionsView();
    }

    async revertCorrection(memeId) {
        if (!confirm(api.t('corr.revert_confirm'))) return;
        try {
            await api.request(`/corrections/memes/${memeId}/revert`, { method: 'POST' });
        } catch (e) { this.flash(e.message, 'error'); return; }
        this.loadMemeDetail();
    }

    /* The thumbnail and views are served immutable, so their URL names the picture
     * shown: an accepted correction or a revert is a new URL, never a stale cache. */
    corrQ(m) {
        return m && m.corrected ? `&c=${m.corrected}` : '';
    }

    async loadMemeDetail() {
        const main = document.getElementById('main-content');
        if (!this.currentMemeId) { main.innerHTML = '<div class="error">No meme selected</div>'; return; }
        try {
            const meme = await api.getMeme(this.currentMemeId);
            this.currentMeme = meme;
            main.innerHTML = `
                <div class="meme-detail">
                    <a class="back-link" href="#timeline"
                       data-on-click="goBack" data-prevent>← ${api.t('meme.back')}</a>
                    ${this.cardShell({
                        media: this.cardMedia(meme, { playable: true,
                                                      size: 'display' }),
                        body: this.memeFields(meme),
                        cls: 'card-open',
                    })}
                </div>`;
            this._drawDetailMap(meme);
            this.drawPeopleTags(meme.id);
        } catch (error) {
            main.innerHTML = `<div class="error">Failed: ${error.message}</div>`;
        }
    }

    /* The item's own fields, editable. */
    memeFields(meme) {
        // DELETING LIVES HERE NOW, and only here. It came off the card in
        // 2.6.0: a destructive control on every tile of a scrolling feed is
        // the thing you do least in the easiest place to hit by accident. This
        // screen is a deliberate journey and the button still confirms.
        const extra = [
            meme.can_delete
                ? `<button class="btn btn-danger" data-on-click="deleteMemeConfirm" data-args="${this.dataArgs([meme.id])}">${api.t('meme.delete')}</button>`
                : '',
            `<button class="btn" data-on-click="openReport" data-args="${this.dataArgs([meme.id])}">${api.t('report.button')}</button>`,
            this.has('corrections') && meme.can_delete && (meme.mime_type || '').startsWith('image/')
                ? `<button class="btn" data-on-click="runCorrections" data-args="${this.dataArgs([meme.id])}">${api.t('corr.find_one')}</button>` : '',
            this.has('corrections') && meme.corrected && meme.can_delete
                ? `<button class="btn" data-on-click="revertCorrection" data-args="${this.dataArgs([meme.id])}">${api.t('corr.revert')}</button>` : '',
        ].filter(Boolean).join('');

        const readonly = !meme.can_edit;
        return `
            <!-- The heart, big, at the top of what is known about this meme -
                 the same control as the card's corner and the same state. -->
            <div class="fav-row">
                ${this.favouriteButton(meme, { big: true })}
                <span class="fav-label">${api.t(
                    meme.is_favorite ? 'meme.is_favourite' : 'meme.not_favourite')}</span>
                ${this.shareButton(meme, { big: true })}
                ${this.flagToggles(meme)}
                ${this.labelToggles(meme)}
                ${meme.original_id ? `<a class="btn btn-sm" target="_blank" rel="noopener"
                    href="${HM_BASE}/api/memes/${meme.id}/original">${api.t('meme.original')}</a>` : ''}
            </div>
            ${this.aboutFacts(meme)}
            ${readonly ? `
            ${meme.description ? `<p class="meme-desc">${this.escapeHtml(meme.description)}</p>` : ''}
            ${meme.ocr_text ? `<div class="textwell"><p class="meme-text">${
                this.escapeHtml(meme.ocr_text)}</p>${meme.text_source === 'human'
                    ? `<p><span class="text-source" title="${api.t('meme.text_human_note')}">${
                        api.t('meme.text_human')}</span></p>` : ''}</div>` : ''}` : `
            <!-- WHAT IT IS, on every deployment, and FIRST. It is the one
                 somebody actually fills in: a meme's text is usually already
                 there and nearly right, and a photo has none at all. -->
            ${this.textField('meme-desc', api.t('meme.description'), meme.description, {
                rows: 3,
                placeholder: api.t('meme.description_ph'),
                note: api.t('meme.description_note'),
            })}
            ${this.describeControl(meme)}
            ${this.profileFields(meme)}
            ${this._detailMapSlot(meme)}
            <!-- THE WORDS ON THE PICTURE GO LAST, IN A WELL OF THEIR OWN
                 (operator, hmedia#101).
                 It used to sit between the description and the fields, which
                 put the longest box on the screen - four rows of tesseract's
                 reading, punctuation and all - in the middle of the short
                 ones somebody is actually filling in. It is machine output
                 that is usually already right: worth having, worth
                 correcting, and not worth the middle of the screen. The well
                 is what makes it separate without hiding it. -->
            ${this.runsOcr || meme.ocr_text != null ? `<div class="textwell">${
                this.textField('meme-text', api.t('meme.ocr_text'), meme.ocr_text, {
                    rows: 4,
                    placeholder: api.t('meme.text_placeholder'),
                    note: api.t('meme.text_note'),
                })}${meme.text_source === 'human'
                    ? `<p><span class="text-source" title="${api.t('meme.text_human_note')}">${
                        api.t('meme.text_human')}</span></p>` : ''}</div>` : ''}
            `}
            <!-- SOMETHING TO QUOTE. Without this there is no way for a person
                 to say WHICH meme they mean in an email - "the one with the
                 cat" is not an identifier, and the id is in the URL only while
                 you are looking at it. -->
            <p class="meme-ident">
                <code>#${meme.id}</code>
                <span>${this.escapeHtml(meme.original_filename || '')}</span>
            </p>
            <p class="cache-usage">${api.t('meme.uploaded_by')}:
                ${this.escapeHtml(meme.uploader?.username || 'Unknown')} ·
                ${formatDateTime(meme.uploaded_at, api.locale)}</p>
            ${readonly
                ? `<div class="bulk-bar cardbar">${extra}</div>`
                : this.saveBar('saveMeme', 'cancelEditMeme', extra)}
            <div id="meme-edit-error"></div>
            <div id="report-box"></div>`;
    }

    /* WHAT THE FILE IS, above the id that quotes it (6.42.0). The detail
     * screen named who uploaded it and when, and never when the PICTURE is
     * from - the one date a person means, and the one the timeline is now
     * ordered by. An undated item says so in words rather than showing its
     * upload date under a "Taken" label: that would be a claim the archive
     * cannot back (the file carries no date).
     *
     * `file_created_at` is the camera's local wall clock, naive, and a naive
     * ISO string is read as LOCAL by `new Date`, so the time shown is the time
     * that was on the wall - not shifted into the reader's zone.
     *
     * FIRST, under the heart ("photo details are
     * rudiment and not showing the photo date"): when and what come before
     * the fields a person fills in, as on a phone's photo info sheet. A two-column
     * list in the muted text tokens, so it reads as facts, not as inputs. */
    aboutFacts(meme) {
        const video = !!meme.is_video;
        const kind = video ? 'meme.kind_video' : meme.motion_id ? 'meme.kind_live' : 'meme.kind_photo';
        const rows = [
            ['meme.taken', meme.file_created_at
                ? formatDateTime(meme.file_created_at, api.locale)
                : api.t('meme.date_unknown')],
            ['meme.kind', api.t(kind)],
        ];
        if (meme.width && meme.height) rows.push(['meme.dimensions', `${meme.width}×${meme.height}`]);
        if (meme.file_size) rows.push(['meme.file_size', this.humanSize(meme.file_size)]);
        if (video && meme.duration_s) rows.push(['meme.duration', this.clock(meme.duration_s)]);
        return `<dl class="meme-about" aria-label="${api.t('meme.about')}">
            ${rows.map(([key, value]) => `<dt>${api.t(key)}</dt>
                <dd>${this.escapeHtml(String(value))}</dd>`).join('')}
        </dl>`;
    }

    /* ---- ask the model what this is ----------------------------------
     *
     * Asked for as: every deployment's detail view should have an AI button
     * that describes the meme, the painting, the recipe or the photo.
     * Drawn only where the deployment declares the `ai` module and only for
     * somebody who may edit - a suggestion you cannot accept is a control
     * that does nothing.
     *
     * IT SUGGESTS; IT NEVER WRITES. If the box is empty the words go straight
     * in, because there is nothing to lose and asking would be a tap for
     * nothing. If somebody has already written something, the suggestion
     * appears UNDER the field with a button that replaces it - the 2.4.0 rule
     * ("a machine may write over a machine, nothing writes over a person")
     * applied to the one control that would otherwise break it. Either way
     * nothing is saved until Save.
     */
    describeControl(meme) {
        if (!this.has('ai') || !meme.can_edit) return '';
        return `<div class="describe-row">
            <button class="btn" id="describe-btn" data-on-click="describeMeme">
                ${(this.icon && this.icon('ai', { size: 18 })) || ''}
                <span>${api.t('ai.describe')}</span>
            </button>
            <div id="describe-out" class="describe-out" hidden></div>
        </div>`;
    }

    async describeMeme() {
        const meme = this.currentMeme;
        const btn = document.getElementById('describe-btn');
        const out = document.getElementById('describe-out');
        if (!meme || !btn || !out) return;
        btn.disabled = true;
        out.hidden = false;
        out.innerHTML = `<p class="cache-usage">${api.t('ai.describing')}</p>`;
        try {
            let lang = 'en';
            try { lang = localStorage.getItem(hmKey('locale')) || 'en'; } catch (e) {}
            const r = await api.request(
                `/ai/describe/${meme.id}?lang=${encodeURIComponent(lang)}`,
                { method: 'POST' });
            // NO RESULT IS NO RESULT (2.7.0). The route answers 200 with a
            // reason rather than a 500, and the reason is shown in words: a
            // model that is switched off must not look like one that is
            // broken, and neither must look like an empty answer.
            if (r.source !== 'model' || !r.text) {
                const key = `ai.describe_${r.reason || 'empty'}`;
                const why = api.t(key);
                out.innerHTML = `<p class="cache-usage">${this.escapeHtml(
                    why === key ? api.t('ai.describe_empty') : why)}</p>`;
                return;
            }
            // INTO THE DESCRIPTION BOX, which is what the model is
            // answering: it says what the picture IS, not what is written on
            // it. Before 4.8.0 there was one box and it was the OCR one, so
            // the model's words went where tesseract's belong.
            const field = document.getElementById('meme-desc');
            if (field && !field.value.trim()) {
                field.value = r.text;
                out.innerHTML = `<p class="cache-usage">${api.t('ai.describe_filled')}</p>`;
                return;
            }
            this._description = r.text;
            out.innerHTML = `<p class="describe-text">${this.escapeHtml(r.text)}</p>
                <div class="bulk-bar cardbar">
                    <button class="btn" data-on-click="useDescription">${
                        api.t('ai.describe_use')}</button>
                </div>`;
        } catch (e) {
            out.innerHTML = `<div class="error">${this.escapeHtml(e.message)}</div>`;
        } finally {
            btn.disabled = false;
        }
    }

    useDescription() {
        const field = document.getElementById('meme-desc');
        if (field && this._description) field.value = this._description;
        const out = document.getElementById('describe-out');
        if (out) out.innerHTML = `<p class="cache-usage">${api.t('ai.describe_filled')}</p>`;
    }

    /* CANCEL DOES WHAT BACK DOES.
     *
     * It used to put the fields back to what the server last said and leave
     * you on the screen - which is defensible in the abstract and is not what
     * anybody meant by it: the fields are live from the moment the screen is
     * drawn, so "cancel" is what you press when you have decided not to
     * change this item, and what you want next is the list you came from. Two
     * controls in the same bar that both mean "I am finished here" must not
     * do different things.
     *
     * Nothing is saved on the way out, which is what makes it a cancel: the
     * edits were never sent, so leaving discards them. The one exception is
     * deliberate and is next door - a flag beside the heart saves itself,
     * like the heart.
     */
    cancelEditMeme() { this.goBack(); }

    /* THE PROFILE'S OWN FIELDS, drawn from what the deployment declares.
     *
     * Not from a list in here: one image is deployed several times and the
     * fields belong to the deployment, so the client reads them from
     * /api/version like it reads the modules and the skin. A deployment with
     * no fields - memes - draws nothing at all, which is why this returns an
     * empty string rather than an empty container.
     *
     * They use the SAME primitives as everything else on the card
     * (`lineField`, `textField`), because one element for one idea in every
     * view is the rule that stops two screens drifting apart.
     */
    profileFields(meme) {
        const fields = this.profileFieldList || [];
        if (!fields.length) return '';
        const values = meme.attrs || {};
        return fields.map((f) => {
            // A FLAG IS NOT A FIELD IN THIS LIST. It
            // is drawn beside the heart by `flagToggles` - see there for why.
            // It also used to fall through to `lineField`, so `own_work`
            // rendered as a TEXT BOX: you typed a word into a yes/no.
            if (f.kind === 'flag') return '';
            const id = `attr-${f.key}`;
            const label = api.t(f.label_key);
            const value = values[f.key] == null ? '' : String(values[f.key]);
            const opts = {};
            if (f.placeholder_key) opts.placeholder = api.t(f.placeholder_key);
            if (f.kind === 'place') {
                const shown = (meme.places || {})[f.key];
                return this.placeField(id, label, value, shown ? shown.label : '');
            }
            if (f.kind === 'text') return this.textField(id, label, value, { rows: 4, ...opts });
            if (f.kind === 'number') return this.lineField(id, label, value, { type: 'number', ...opts });
            return this.lineField(id, label, value, opts);
        }).join('');
    }

    /* ---- a flag sits beside the heart ---------------------------------
     *
     * Asked for as: "my own work" should be a toggle or checkbox next to the
     * favourite button. It is the same KIND of fact as a favourite - one bit
     * about this item, true or false, nothing to type - so it belongs in the
     * same row and behaves the same way: pressed state on the control itself
     * (never colour alone), the accessible name saying which way it points,
     * and the change SAVED IMMEDIATELY.
     *
     * Saving immediately is the part worth arguing about, because every other
     * field on this screen waits for Save. Two controls side by side with
     * different commit semantics is worse than either rule applied twice:
     * nobody presses a heart and then looks for a Save button, so the flag
     * matches its neighbour rather than the fields it used to live among.
     *
     * Generic over `kind: 'flag'`, not a special case for `own_work` - a
     * second flag on any profile lands here with nothing to write.
     */
    flagToggles(meme) {
        const flags = (this.profileFieldList || []).filter(f => f.kind === 'flag');
        if (!flags.length) return '';
        const values = meme.attrs || {};
        return flags.map((f) => {
            const on = !!values[f.key];
            const label = api.t(f.label_key);
            return `<button class="meme-flag${on ? ' on' : ''}" id="attr-${f.key}"
                data-flag="${this.escapeHtml(f.key)}" aria-pressed="${on}"
                title="${label}" aria-label="${label}"
                ${meme.can_edit ? `data-on-click="toggleFlag" data-args="${this.dataArgs([f.key])}"` : 'disabled'}>${
                on ? ((this.icon && this.icon('check', { size: 20 })) || '\u2713') : ''
            }<span>${label}</span></button>`;
        }).join('');
    }

    /* THE SHELF (6.44.0): Art and Food, as one-bit toggles beside the heart,
     * in the same look as a flag. Choosing one takes the item off the other:
     * an item is on one shelf at most (app/labels.py). A reader who may not
     * edit sees only the label it has. */
    labelToggles(meme) {
        const labels = this.labels || [];
        if (!labels.length) return '';
        return labels.filter(l => meme.can_edit || meme.label === l).map((l) => {
            const on = meme.label === l;
            const name = this.labelName(l);
            return `<button class="meme-flag meme-label${on ? ' on' : ''}" data-label="${this.escapeAttr(l)}"
                aria-pressed="${on}" title="${this.escapeAttr(name)}" aria-label="${this.escapeAttr(name)}"
                ${meme.can_edit ? `data-on-click="setItemLabel" data-args="${this.dataArgs([meme.id, l])}"` : 'disabled'}>${
                (this.icon && this.icon(l, { size: 20 })) || ''}<span>${this.escapeHtml(name)}</span></button>`;
        }).join('');
    }

    async setItemLabel(memeId, label) {
        const meme = this.currentMeme;
        if (!meme || meme.id !== memeId) return;
        const next = meme.label === label ? '' : label;
        try {
            const saved = await api.request(`/memes/${memeId}`, {
                method: 'PATCH', body: JSON.stringify({ label: next }),
            });
            this.currentMeme = { ...meme, label: saved.label };
            const seen = this._seenMemes && this._seenMemes.get(memeId);
            if (seen) seen.label = saved.label;
            document.querySelectorAll('.meme-label').forEach((b) => {
                const on = b.dataset.label === saved.label;
                b.classList.toggle('on', on);
                b.setAttribute('aria-pressed', String(on));
            });
            // Off the shelf the timeline is showing: it does not belong there.
            if (this.timelineLabel && saved.label !== this.timelineLabel) {
                const card = document.querySelector(`.meme-card[data-meme-id="${memeId}"]`);
                if (card) card.remove();
            }
        } catch (e) {
            this.flash(e.message, 'error');
        }
    }

    async toggleFlag(key) {
        const meme = this.currentMeme;
        const btn = document.getElementById(`attr-${key}`);
        if (!meme || !btn) return;
        const next = btn.getAttribute('aria-pressed') !== 'true';
        try {
            // ONLY THIS KEY. `attrs` is merged on the server - absent means
            // leave alone - so sending one flag cannot disturb a field
            // somebody is halfway through typing in the same form.
            const saved = await api.request(`/memes/${meme.id}`, {
                method: 'PATCH',
                body: JSON.stringify({ attrs: { [key]: next } }),
            });
            this.currentMeme = { ...meme, ...saved };
            btn.setAttribute('aria-pressed', String(next));
            btn.classList.toggle('on', next);
            const label = btn.getAttribute('aria-label');
            btn.innerHTML = (next ? ((this.icon && this.icon('check', { size: 20 })) || '\u2713') : '')
                + `<span>${this.escapeHtml(label)}</span>`;
        } catch (e) {
            this.flash(e.message, 'error');
        }
    }

    /* What the fields currently hold, ready for a PATCH. Every declared key is
     * sent, including the empty ones: absent means "leave it alone" on the
     * server, so a field somebody cleared has to be sent as empty or clearing
     * it would silently do nothing. */
    /* ---- WHERE, as a name rather than as what is stored ---------------
     *
     * A `place` field holds a KEY (`g:2861650`), which is what keeps a stored
     * place real: it always exists in the bundled reference, it agrees with
     * its own pin, and it reads in the language of whoever is looking. The
     * server has resolved it on every serialisation since places existed -
     * `places` beside `attrs` in the response - and **nothing on this side
     * ever read it**. So the field fell through to `lineField` and the screen
     * showed `g:2861650` in a text box: the stored value, which is the one
     * thing a person cannot do anything with.
     *
     * The picker was built too, and was just as unused: /api/places/suggest
     * answers from a file in the image (nothing about where the family goes
     * leaves the machine), and `place.search` / `place.none` have been in the
     * catalogue with no control to draw them.
     *
     * TWO INPUTS, and the hidden one is the field. `attr-<key>` holds the key
     * so `collectProfileFields` needs to know nothing about places; the
     * visible box is a search. Picking a suggestion sets both. Typing
     * something that matches no suggestion changes NOTHING - a place this
     * deployment does not know is not a place, and inventing a key would
     * store a pin nobody can resolve.
     */
    placeField(id, label, key, label_now) {
        const listId = `${id}-list`;
        return `<div class="form-group placefield">
            <label for="${id}-q">${label}</label>
            <input type="hidden" id="${id}" value="${this.escapeHtml(key || '')}">
            <input type="text" id="${id}-q" class="fld" list="${listId}"
                   value="${this.escapeHtml(label_now || '')}"
                   placeholder="${this.escapeHtml(api.t('place.search'))}"
                   data-on-input="suggestPlaces" data-args="${this.dataArgs([id])}"
                   data-on-change="pickPlace" data-args="${this.dataArgs([id])}">
            <datalist id="${listId}"></datalist>
            <p class="cache-usage" id="${id}-note">${
                key ? '' : api.t('place.none')}</p>
        </div>`;
    }

    async suggestPlaces(id) {
        const box = document.getElementById(`${id}-q`);
        const list = document.getElementById(`${id}-list`);
        if (!box || !list) return;
        const q = box.value.trim();
        if (q.length < 2) return;
        try {
            const r = await api.request(`/places/suggest?q=${encodeURIComponent(q)}`);
            // The map is what makes the datalist honest: an <option> carries
            // the LABEL, and the key has to come back from somewhere.
            this._places = this._places || {};
            (r.places || []).forEach((p) => { this._places[p.label] = p.key; });
            list.innerHTML = (r.places || [])
                .map((p) => `<option value="${this.escapeHtml(p.label)}"></option>`).join('');
        } catch (e) { /* a suggestion box that cannot suggest still types */ }
    }

    /* Committing the choice. A label this deployment does not know leaves the
     * stored key ALONE and says so - the alternative is storing a name in a
     * field that holds keys, which the server would refuse anyway, silently,
     * because an unknown key stores nothing. */
    pickPlace(id) {
        const hidden = document.getElementById(id);
        const box = document.getElementById(`${id}-q`);
        const note = document.getElementById(`${id}-note`);
        if (!hidden || !box) return;
        const typed = box.value.trim();
        if (!typed) {
            hidden.value = '';
            if (note) note.textContent = api.t('place.none');
            return;
        }
        const key = (this._places || {})[typed];
        if (key) {
            hidden.value = key;
            if (note) note.textContent = '';
        } else if (note) {
            note.textContent = api.t('place.unknown');
        }
    }

    collectProfileFields() {
        const out = {};
        (this.profileFieldList || []).forEach((f) => {
            const el = document.getElementById(`attr-${f.key}`);
            if (!el) return;
            // A flag's control has no `.value`. Reading one would send the
            // empty string for every flag on every Save, and since empty
            // means CLEARED on the server that is a Save that quietly
            // un-ticks a box nobody touched.
            if (f.kind === 'flag') out[f.key] = el.getAttribute('aria-pressed') === 'true';
            else out[f.key] = el.value;
        });
        return out;
    }

    async saveMeme() {
        const meme = this.currentMeme;
        if (!meme) return;
        const text = (document.getElementById('meme-text') || {}).value || '';
        const desc = (document.getElementById('meme-desc') || {}).value || '';
        try {
            const saved = await api.request(`/memes/${meme.id}`, {
                method: 'PATCH',
                // BOTH BOXES, and the OCR one only where it is DRAWN.
                // Sending `ocr_text: ''` from a deployment that has no such
                // box would clear tesseract's reading on every save - empty
                // means cleared on the server, which is deliberate and is
                // exactly the wrong thing to send by accident.
                body: JSON.stringify({
                    ...(document.getElementById('meme-text') ? { ocr_text: text } : {}),
                    description: desc,
                    attrs: this.collectProfileFields() }),
            });
            // Redraw from what the SERVER says it stored, not from what was
            // typed: it trims and may normalise, and a screen showing the
            // request rather than the result is a screen that disagrees with
            // the next reload.
            this.currentMeme = { ...meme, ...saved };
            this.loadMemeDetail();
            this.flash(api.t('meme.saved'));
        } catch (e) {
            const box = document.getElementById('meme-edit-error');
            if (box) box.innerHTML = `<div class="error">${this.escapeHtml(e.message)}</div>`;
        }
    }

    /* `inPlace` is set from the grid: deleting a card from the timeline must
     * not throw away the scroll position of a feed somebody has been reading
     * for a hundred memes. The detail view has nowhere to stay, so it goes
     * back to the timeline. */
    async confirmPhotoDelete(message) {
        if (!this.isPhotoArchive) return confirm(message) ? false : null;
        const dlg = document.createElement('dialog');
        dlg.className = 'modify album-pick';
        dlg.innerHTML = `<h3>${this.escapeHtml(message)}</h3><form method="dialog">
            <div class="album-pick-list">
              <button value="archive" class="btn btn-danger">${api.t('meme.delete_archive')}</button>
              <button value="device" class="btn btn-danger">${api.t('meme.delete_device')}</button>
            </div>
            <div class="saveBar"><button value="cancel" class="btn" autofocus>${api.t('common.cancel')}</button></div>
          </form>`;
        document.body.appendChild(dlg);
        return new Promise(resolve => {
            dlg.addEventListener('close', () => {
                const choice = dlg.returnValue;
                dlg.remove();
                resolve(choice === 'device' ? true : choice === 'archive' ? false : null);
            }, { once: true });
            dlg.showModal();
        });
    }

    async deleteMemeConfirm(memeId, inPlace = false) {
        const choice = await this.confirmPhotoDelete(api.t('meme.delete_confirm'));
        if (choice === null) return;
        try {
            await api.deleteMeme(memeId, choice);
            if (inPlace) {
                const card = document.querySelector(`.meme-card[data-meme-id="${memeId}"]`);
                if (card) card.remove();
                this.flash(api.t('meme.deleted'));
                return;
            }
            this.currentMemeId = null;
            this.loadView('timeline');
        } catch (e) { this.flash(e.message, 'error'); }
    }

    escapeHtml(text) { const div = document.createElement('div'); div.textContent = text; return div.innerHTML; }

    /* `escapeHtml` alone is not enough for an ATTRIBUTE value: it goes
     * through `textContent`/`innerHTML`, which the HTML serialiser only
     * escapes `&`, `<` and `>` in - correct for text between tags, and not
     * enough where the string will sit inside `"..."`, because a literal
     * `"` there closes the attribute early. This is that, plus the two
     * quote characters (hkmit contract/spec.md §2 rule 1: no inline
     * script, so every inline event-handler attribute this file used to
     * carry is now a `data-on-<type>` attribute naming a method plus a
     * `data-args` attribute carrying JSON - and JSON is built entirely out
     * of double quotes). */
    escapeAttr(text) {
        return this.escapeHtml(text).replace(/"/g, '&quot;').replace(/'/g, '&#39;');
    }

    /* The value for a `data-args` attribute: a JSON array of the LITERAL
     * arguments a delegated handler is called with, escaped for the
     * attribute it will sit in. `_delegatedDispatch` (module scope, below
     * the class) parses it back with `JSON.parse` - the browser already
     * decoded the entities by the time `getAttribute` returns a string, so
     * the read side needs no matching unescape step.
     *
     * An argument that has to come from the ELEMENT rather than being fixed
     * at render time - `this.checked`, `this.value` in the inline handlers
     * this replaces - is a plain object `{__from: 'checked'|'value'|
     * 'checkedBit'|'valueNumber'}` instead of a literal; `_delegatedResolve`
     * swaps it for the live value from the element at dispatch time. This
     * keeps every existing method signature exactly as it was - the
     * argument arrives in the same position with the same value, just read
     * a moment later than an inline handler would have read it. */
    dataArgs(args) {
        return this.escapeAttr(JSON.stringify(args));
    }

    /* A picture that fails to load says so, once, and stops asking - the
     * `error` event is delegated (capture phase, it does not bubble) same
     * as every other handler here, so this takes the element the browser
     * found the failure on, not a `this` of its own. Removing the
     * attribute is what used to be `this.onerror = null`: without it a
     * SECOND failure on the same element (a flaky connection retrying)
     * would call this again for no reason - harmless, since it only sets
     * the same fallback text, but pointless all the same. */
    imgLoadFailed(event, element) {
        element.removeAttribute('data-on-error');
        element.alt = 'Failed to load';
    }

    applyTranslations() {
        document.querySelectorAll('[data-i18n]').forEach(el => {
            const key = el.getAttribute('data-i18n');
            const val = api.t(key);
            if (val && val !== key) el.textContent = val;
        });
    }
}

/* ---- DELEGATED EVENTS ----------------------------------------------------
 *
 * hkmit contract/spec.md §2 rule 1 / blocks/governance.md "Strict CSP":
 * script-src 'self', no 'unsafe-inline' - which blocks an inline EVENT
 * HANDLER ATTRIBUTE exactly as it blocks an inline <script> block, and this
 * file carried 95 of them (onclick/onchange/oninput/onerror) until S4a's
 * mount work () turned the CSP on and found that a real
 * browser under it would not run a single one - `mount-check`'s static
 * crawl never noticed, because it parses the SERVED HTML and none of these
 * attributes exist there; they are written by app.js itself, at render time.
 *
 * ONE listener per event type, attached to `document` ONCE, replaces every
 * one of them. A handler is `data-on-<type>="methodName"` plus an optional
 * `data-args` holding a JSON array of its literal arguments; the element is
 * found at DISPATCH time via `closest()`, never at render time, which is
 * exactly right for an app that replaces whole subtrees with `innerHTML` -
 * nothing here has to be "re-bound" after a re-render, because nothing was
 * ever bound to an element in the first place.
 *
 * `data-stop` replaces `event.stopPropagation()`. Its real job, now, is
 * narrower than the name suggests: `closest()` already means an ANCESTOR's
 * own `data-on-click` is never reached once a nested one has matched (a tap
 * on the card-info button never also "opens" the button's own ancestor),
 * so `data-stop` matters only for a genuinely separate, non-delegated
 * `addEventListener` on an element between the target and `document` - and
 * it can only cancel one registered AFTER this dispatcher in the bubble
 * order, since a listener closer to the target than `document` has already
 * run by the time this one does. There is no such listener today (checked:
 * `grid`'s own click listener is capture-phase, unaffected either way) -
 * this is a inherited-intent marker for the day one is added, not a load
 * -bearing guard right now.
 *
 * `data-prevent` replaces a `return false` (the two "Back" links are real
 * `<a href>`s that must not navigate). `error` does NOT bubble - an <img>
 * that fails to load fires it on itself only - so it is the one type
 * listened for in the CAPTURE phase; every other type here bubbles
 * normally and is listened for on the way up.
 *
 * Wrapped in an IIFE so `_delegatedResolve`/`_delegatedDispatch` do not
 * become two more names on `window`, and - as a side effect that turned out
 * to matter - so their `if`/`switch` bodies sit one indent level deeper
 * than 4 spaces: `tests/test_frontend_source.py`'s duplicate-method check
 * matches ANY `^    name(...) {` line as a class method, with no notion of
 * "inside a class" - a top-level function's OWN 4-space-indented `if`
 * statements read as a method literally named `if`, declared many times.
 */
(function () {
    const DELEGATED_EVENTS = [
        ['click', false], ['change', false], ['input', false],
        ['submit', false], ['keydown', false], ['error', true],
    ];

    /* An argument that cannot be fixed at render time - `this.checked`,
     * `this.value`, `+this.value` in the inline handlers this replaces - is
     * written as this sentinel instead of a literal (app.dataArgs() above);
     * swapped for the live value read off the ELEMENT the event delegated
     * through, at the moment the event actually happens. */
    function _delegatedResolve(raw, element) {
        if (raw && typeof raw === 'object' && !Array.isArray(raw) && typeof raw.__from === 'string') {
            switch (raw.__from) {
                case 'checked': return element.checked;
                case 'checkedBit': return element.checked ? '1' : '0';
                case 'value': return element.value;
                case 'valueNumber': return +element.value;
                default: return raw;
            }
        }
        return raw;
    }

    function _delegatedDispatch(type, event) {
        const el = event.target.closest(`[data-on-${type}]`);
        if (!el) return;
        const method = el.getAttribute(`data-on-${type}`);
        const target = window.app;
        if (!method || !target || typeof target[method] !== 'function') {
            if (method) console.warn('[events] no such handler', method);
            return;
        }
        if (el.hasAttribute('data-stop')) event.stopPropagation();
        if (el.hasAttribute('data-prevent')) event.preventDefault();
        let args = [];
        const raw = el.getAttribute('data-args');
        if (raw) {
            try {
                const parsed = JSON.parse(raw);
                if (Array.isArray(parsed)) args = parsed.map((a) => _delegatedResolve(a, el));
            } catch (e) {
                console.warn('[events] bad data-args', raw, e);
            }
        }
        target[method](...args, event, el);
    }

    DELEGATED_EVENTS.forEach(([type, capture]) => {
        document.addEventListener(type, (e) => _delegatedDispatch(type, e), capture);
    });
})();

document.addEventListener('DOMContentLoaded', () => { window.app = new HMediaApp(); });
