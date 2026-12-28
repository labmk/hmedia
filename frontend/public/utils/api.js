// HM_BASE comes from base.js, loaded before this file (a classic <script>'s
// top-level `const` is visible to every script that loads after it in the
// same document) - "" standalone, "/<id>" mounted (hkmit contract/
// spec.md §2 rule 2).
const API_BASE = HM_BASE + '/api';

class HMediaAPI {
    /* THE TOKEN LIVES IN MEMORY, AND NOWHERE ELSE (hmedia#46).
     *
     * It used to be kept in `localStorage` beside the `HttpOnly` session
     * cookie - so the app held two credentials for one session, and exactly
     * one of them was readable by any script that got into the page. That was
     * survivable while a session lasted thirty minutes; since 2.7.0 it lasts
     * **thirty days**, and the window a stolen copy is good for went with it.
     *
     * Nothing is lost by dropping it. The cookie is the durable half and
     * always was: `fetch` and `XMLHttpRequest` both send it on a same-origin
     * request by default, and it is the ONLY credential an `<img>` can send -
     * which is why it exists at all, and why every picture in the app already
     * depends on it. `_token_from_request` on the server takes the bearer
     * header first and the cookie second, so the header is an optimisation,
     * not a requirement.
     *
     * The in-memory copy is kept because it costs nothing and keeps the
     * explicit header on the requests made in the same page load.
     */
    constructor() {
        this.token = null;
        // Anything an earlier version left behind. Removed rather than
        // ignored: a stale credential sitting in storage is the thing this
        // change is about, and it does not expire on its own. Both
        // generations of the name, since app.js's one-time migration
        // (`migrateStorageKeys`/`migrateStorageNamespace`) may not have run
        // yet - this constructor executes before it does (script order).
        try {
            localStorage.removeItem(OLD_HMEDIA_ + 'token');
            localStorage.removeItem(hmKey('token'));
        } catch (e) { /* private mode */ }
        // Three generations, newest first: `<id>:locale` (current), then
        // `hmedia_locale` (2026-09-06 product rename), then `hmeme_locale`
        // (pre-rename) - same fallback chain as base.js's theme/skin read,
        // for the same reason (this runs before app.js's migration). Built
        // by concatenation, not as a literal argument - see base.js's
        // `OLD_HMEDIA_`/`OLD_PRE_RENAME_` comment for why.
        this.locale = localStorage.getItem(hmKey('locale'))
                    || localStorage.getItem(OLD_HMEDIA_ + 'locale')
                    || localStorage.getItem(OLD_PRE_RENAME_ + 'locale')
                    || 'en';
        this.translations = {};
    }

    /* There is no token to clear: the credential is HMC's `hm_access` cookie,
     * which this page cannot read or end (HttpOnly). Signing out is a POST to
     * /_hmc/logout (app.js handleLogout), not a call to this API. */
    clearToken() {
        this.token = null;
    }

    setLocale(locale) {
        this.locale = locale;
        localStorage.setItem(hmKey('locale'), locale);
    }


    /* Turn any error body this API can produce into ONE SENTENCE.
     *
     * `detail` is a string for an HTTPException and, for a 422, a LIST of
     * objects - and `new Error([{...}])` stringifies to "[object Object]".
     * That is what an admin saw for every rejected passphrase: the rule they
     * had broken (12 characters, three words) existed, was checked, was sent,
     * and was rendered as nothing they could act on.
     *
     * Static, and used by BOTH request paths: the XHR upload path had the
     * identical `parsed.detail` line, so a 422 there was equally unreadable.
     */
    static errorMessage(body, status) {
        const fallback = `HTTP ${status}`;
        let parsed;
        try { parsed = JSON.parse(body); }
        catch (e) { return (body || '').trim() || fallback; }

        const d = parsed && parsed.detail;
        if (typeof d === 'string' && d) return d;
        if (Array.isArray(d)) {
            // Never read `input` or `ctx` - on a registration form `input` is
            // the plaintext password, and a message is not a place for it.
            const parts = d.map(e => {
                const loc = Array.isArray(e && e.loc)
                    ? e.loc.filter(p => typeof p === 'string' && p !== 'body') : [];
                const field = loc.length ? loc[loc.length - 1] : '';
                const msg = String((e && e.msg) || 'Invalid value')
                    .replace(/^Value error, /, '');
                return field ? `${field}: ${msg}` : msg;
            }).filter(Boolean);
            if (parts.length) return parts.join('; ');
        }
        if (d && typeof d === 'object' && typeof d.msg === 'string') return d.msg;
        // Some middlewares answer with their own key. slowapi used to reply
        // `{"error": "Rate limit exceeded: 5 per 1 minute"}`, so a
        // rate-limited request rendered as a bare "HTTP 429" - the same
        // non-answer as `[object Object]`. The server now returns `detail`
        // like everything else; this stays as a net for anything that does not.
        if (parsed && typeof parsed.error === 'string' && parsed.error) return parsed.error;
        if (parsed && typeof parsed.message === 'string' && parsed.message) return parsed.message;
        return fallback;
    }

    /* A multipart POST, sharing `request`'s auth and error handling.
     *
     * It exists because `request` sets `Content-Type: application/json`, and a
     * FormData body with that header is a request the server cannot parse -
     * the browser must set the header itself, boundary and all. Deleting the
     * header on a copy of `request` was the alternative and would have been a
     * second copy of the 401 handling, which is the half that matters. */
    async requestForm(endpoint, form) {
        const headers = {};
        if (this.token) headers['Authorization'] = `Bearer ${this.token}`;
        const response = await fetch(`${API_BASE}${endpoint}`, {
            method: 'POST', headers, body: form,
        });
        if (response.status === 401) {
            this.clearToken();
            if (window.app) window.app.handleSessionExpired();
            throw new Error(this.t('error.unauthorized'));
        }
        if (!response.ok) {
            throw new Error(HMediaAPI.errorMessage(await response.text(), response.status));
        }
        return await response.json();
    }

    async request(endpoint, options = {}) {
        const url = `${API_BASE}${endpoint}`;
        // A FORM BODY SETS ITS OWN TYPE. Forcing `application/json` onto a
        // FormData strips the multipart boundary, and the server answers 422
        // for a file it never saw - which is what the backup restore sent
        // until 5.9.0, from Administration and from the first-run flow alike.
        const isForm = (typeof FormData !== 'undefined') && options.body instanceof FormData;
        const headers = {
            ...(isForm ? {} : { 'Content-Type': 'application/json' }),
            ...options.headers
        };

        if (this.token) {
            headers['Authorization'] = `Bearer ${this.token}`;
        }

        // A PLAIN OBJECT IS SENT AS JSON. `fetch` turns one into the string
        // "[object Object]", and both bulk-edit surfaces passed `{ body }`
        // raw: every Modify answered 422 and changed nothing (6.17.1).
        // Strings, forms and blobs go through untouched.
        let body = options.body;
        if (body && Object.getPrototypeOf(body) === Object.prototype) {
            body = JSON.stringify(body);
        }

        const response = await fetch(url, { ...options, headers, body });

        if (response.status === 401) {
            // The access token lasts 30 minutes. Without this an expired token
            // showed up as "Could not validate credentials" inside whichever
            // view you were on, with no route back to the login screen.
            this.clearToken();
            if (window.app) window.app.handleSessionExpired();
            throw new Error(this.t('error.unauthorized'));
        }

        if (!response.ok) {
            const errorBody = await response.text();
            const err = new Error(HMediaAPI.errorMessage(errorBody, response.status));
            // Carried so a caller can tell "signed in to HMC, no grant here"
            // (403) apart from every other refusal without re-parsing the
            // message text (hmkit blocks/governance.md "A client-rendered
            // app must ask the server before showing its login").
            err.status = response.status;
            // `regrant`: the grant may be newer than the access token, so
            // the server asks for one fresh HMC sign-in (hmkit#540).
            try { err.regrant = !!JSON.parse(errorBody).regrant; } catch (e) { err.regrant = false; }
            throw err;
        }

        // A 204 has no body to parse (an album's add or remove, hmedia#262).
        if (response.status === 204) return null;
        // `etag: true` hands back the revision beside the body, for a write
        // that sends it as If-Match (an album's rename and reorder).
        if (options.etag) return { data: await response.json(), etag: response.headers.get('ETag') };
        return await response.json();
    }

    async requestWithProgress(endpoint, file, onProgress, fields = {}) {
        return new Promise((resolve, reject) => {
            const xhr = new XMLHttpRequest();
            const formData = new FormData();
            formData.append('file', file);
            // A field the caller names is a field that goes on the request.
            // They used to be accepted here and then never appended, so
            // everything typed into the upload form beside the file was
            // silently discarded.
            Object.entries(fields).forEach(([key, value]) => {
                if (value !== undefined && value !== null && String(value).trim() !== '') {
                    formData.append(key, value);
                }
            });

            xhr.upload.addEventListener('progress', (e) => {
                if (e.lengthComputable && onProgress) {
                    onProgress(Math.round((e.loaded / e.total) * 100));
                }
            });

            xhr.addEventListener('load', () => {
                if (xhr.status >= 200 && xhr.status < 300) {
                    resolve(JSON.parse(xhr.responseText));
                } else {
                    reject(new Error(
                        HMediaAPI.errorMessage(xhr.responseText, xhr.status)));
                }
            });

            xhr.addEventListener('error', () => reject(new Error('Network error')));
            xhr.open('POST', `${API_BASE}${endpoint}`);
            if (this.token) {
                xhr.setRequestHeader('Authorization', `Bearer ${this.token}`);
            }
            xhr.send(formData);
        });
    }

    // Auth: HMC signs people in (hmedia#281); this app only asks who it is.
    async getMe() { return this.request('/auth/me'); }

    // Memes
    /* Returns `{ memes, next_cursor }`, not a bare array.
     *
     * The timeline pages by cursor rather than by offset (hmedia#17): pass the
     * `next_cursor` from the previous page back as `cursor`, and stop when it
     * comes back null. `skip` still works and is still what the search path
     * uses, since FTS orders by rank and a cursor over bm25 needs the rank in
     * it or page 2 silently repeats page 1. */
    async getMemes(params = {}) {
        const clean = Object.fromEntries(
            Object.entries(params).filter(([, v]) => v !== undefined && v !== null));
        const qs = new URLSearchParams(clean).toString();
        return this.request(`/memes/?${qs}`);
    }

    async getMeme(id) { return this.request(`/memes/${id}`); }
    async getRandomMeme({ favourite = false, lang = null } = {}) {
        const qs = new URLSearchParams();
        if (favourite) qs.set('favorite', 'true');
        if (lang) qs.set('lang', lang);
        const q = qs.toString();
        return this.request('/memes/random' + (q ? '?' + q : ''));
    }
    async deleteMeme(id, device = false) { return this.request(`/memes/${id}?device=${device}`, { method: 'DELETE' }); }

    async uploadMeme(file, onProgress) {
        return this.requestWithProgress('/memes/', file, onProgress);
    }

    /* Upload several files, THREE AT A TIME.
     *
     * This was a plain `for` loop with an `await` in it, so a hundred photos
     * were a hundred round trips end to end - and on a phone the limiting
     * factor is latency, not bandwidth, so the link sat idle between each one.
     * Three workers pulling from a shared cursor keeps it busy without
     * flooding a slow uplink; the same number hmtrip settled on.
     *
     * The concurrency is deliberately NOT higher: each upload runs OCR on the
     * server, which is real CPU, and twenty at once turns a fast phone into a
     * denial of service against the household's own box.
     *
     * Results come back in the caller's order regardless of completion order -
     * the UI has one row per file and they must not shuffle.
     */
    /* `when` is either one object for the whole batch, or a FUNCTION of the
     * file - `(file, index) => fields`. The function form is what a Telegram
     * export import needs: every meme carries its own post date, its own
     * caption and its own reaction, so a single object for the batch cannot
     * express it. The batch form is kept because that is what the ordinary
     * upload form sends, and it is the tested path. */
    async uploadMemeBatch(files, onFileProgress, concurrency = 3, when = {}) {
        const results = new Array(files.length);
        let cursor = 0;

        const worker = async () => {
            while (true) {
                const i = cursor++;
                if (i >= files.length) return;
                try {
                    const fields = (typeof when === 'function')
                        ? (when(files[i], i) || {})
                        : when;
                    const result = await this.requestWithProgress(
                        '/memes/', files[i],
                        (pct) => { if (onFileProgress) onFileProgress(i, pct, 'uploading'); },
                        fields
                    );
                    // A duplicate is a SUCCESS, not a failure: the picture is
                    // in the archive, which is what the person asked for.
                    const duplicate = result && result.duplicate === true;
                    results[i] = { ...result, status: duplicate ? 'duplicate' : 'ok', index: i };
                    if (onFileProgress) onFileProgress(i, 100, duplicate ? 'duplicate' : 'done');
                } catch (error) {
                    // The REASON is carried, not discarded. It used to be
                    // dropped in favour of a bare "Failed", so a person whose
                    // upload was rejected for an unsupported format had no way
                    // to find that out - and no way to tell anyone else.
                    results[i] = {
                        filename: files[i].name,
                        error: error.message || 'Upload failed',
                        status: 'error', index: i,
                    };
                    if (onFileProgress) onFileProgress(i, 0, 'error', error.message);
                }
            }
        };

        await Promise.all(
            Array.from({ length: Math.min(concurrency, files.length) }, worker)
        );
        return results;
    }

    // Search
    async searchMemes(query, params = {}) {
        // Null and undefined are DROPPED, like getMemes does. URLSearchParams
        // stringifies them, so an unset filter goes out as `favorite=null` and
        // FastAPI answers 422 for a parameter the caller meant to omit - which
        // reads as "search is broken" the moment any optional filter exists.
        const clean = Object.fromEntries(
            Object.entries(params).filter(([, v]) => v !== undefined && v !== null));
        const qs = new URLSearchParams({ q: query, ...clean }).toString();
        return this.request(`/search/?${qs}`);
    }


    // AI
    async getAiMemeFromDb(prompt) { return this.request(`/ai/meme-from-db?prompt=${encodeURIComponent(prompt)}`); }
    async getAiMemeFromInternet(prompt) { return this.request(`/ai/meme-from-internet?prompt=${encodeURIComponent(prompt)}`); }
    async getAiStatus() { return this.request('/ai/status'); }

    // Plugins
    async getPlugins() { return this.request('/plugins/'); }

    // Health & Stats
    async getHealth() { return this.request('/health'); }
    async getStats() { return this.request('/settings/stats'); }

    // Settings
    async getSettings() { return this.request('/settings/'); }
    async getPreferences() { return this.request('/settings/preferences'); }
    async updatePreferences(data) {
        return this.request('/settings/preferences', { method: 'PUT', body: JSON.stringify(data) });
    }

    /* The export is a FILE, so it does not go through request() - that parses
     * JSON, and a zip is not JSON. It also cannot be a plain <a href>: the
     * route needs the bearer token, and a link sends only cookies. Fetch it,
     * then hand the blob to a synthetic anchor. */
    async downloadOwnData() {
        const headers = {};
        if (this.token) headers['Authorization'] = `Bearer ${this.token}`;
        const resp = await fetch(`${API_BASE}/auth/me/export`, { headers });
        if (!resp.ok) {
            throw new Error(HMediaAPI.errorMessage(await resp.text(), resp.status));
        }
        const disposition = resp.headers.get('content-disposition') || '';
        const match = /filename="?([^";]+)"?/.exec(disposition);
        return { blob: await resp.blob(), filename: match ? match[1] : 'hmedia-export.zip' };
    }

    // i18n
    async getTranslations() { return this.request('/i18n/'); }
    async getTranslation(locale) { return this.request(`/i18n/${locale}`); }

    async loadTranslations(locale) {
        try {
            this.translations = await this.getTranslation(locale);
        } catch (e) {
            this.translations = {};
        }
    }

    t(key) {
        return this.translations[key] || key;
    }
}

const api = new HMediaAPI();
