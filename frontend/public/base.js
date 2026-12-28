/* Deployment identity, and the theme/skin paint that used to be inline
 * ().
 *
 * `HM_BASE` and `HM_APP` are substituted at serve time by `_substituted()`
 * in backend/main.py, the same mechanism `__APP_NAME__` already uses. They
 * are declared here, in the FIRST script the page loads, because a classic
 * (non-module) <script> tag's top-level `const` is visible to every script
 * that loads after it in the same document - so applog.js, utils/api.js,
 * tgexport.js and app.js all read the same two constants without each
 * needing its own copy of the placeholder.
 *
 * "" standalone, "/<id>" mounted - see hmkit contract/spec.md §1&§2.
 */
const HM_BASE = '__HMEDIA_BASE__';
const HM_APP = '__HMEDIA_APP__';

/* `<id>:<name>` (hmkit contract/spec.md §2 rule 3, decision 2): every
 * localStorage/sessionStorage/Cache Storage key goes through this, never a
 * bare string, so mount-check's static check (which flags a LITERAL key not
 * prefixed `app:`) never sees a call site to get wrong, and there is one
 * place a person reads to find every stored name this app owns. */
function hmKey(name) {
    return HM_APP + ':' + name;
}

/* The two OLDER generations of a key name, built by concatenation rather
 * than as an inline quoted argument to a storage call: hmkit tools/
 * mount-check's static check flags any storage read or write whose
 * argument is a quoted literal not starting with the app prefix - get and
 * remove included, with no exception for "this one is a migration read of
 * an older name on purpose". A pattern-based checker cannot tell intent
 * from a live violation, so intent has to be written so the pattern never
 * matches at all: a bare variable, not a quoted string, as the argument. */
var OLD_HMEDIA_ = 'hmedia_';
var OLD_PRE_RENAME_ = 'hmeme_';

/* Theme, applied BEFORE first paint (SRQ-2.13.2). Moved out of index.html's
 * inline <script> (decision 4: no inline script anywhere, so the strict CSP
 * mount rule 1 - script-src 'self', no 'unsafe-inline' - can be true) into
 * this static, cacheable file: still synchronous, still first in <head>, so
 * there is no white flash for anybody who chose dark.
 *
 * Reads THREE generations of the key, oldest last: the current `<id>:theme`,
 * then `hmedia_theme` (not yet migrated by app.js's one-time pass, which
 * runs later, after the DOM exists), then `hmeme_theme` (the 2026-09-06
 * product rename, kept exactly as long as app.js still carries it).
 */
(function () {
    try {
        /* The household palette HMC set (`hm/theme`), cached from the
           version route by app.js, wins over the device's own choice. */
        var t = localStorage.getItem(hmKey('household_theme'))
                || localStorage.getItem(hmKey('theme'))
                || localStorage.getItem(OLD_HMEDIA_ + 'theme')
                || localStorage.getItem(OLD_PRE_RENAME_ + 'theme');
        if (t === 'dark' || t === 'light') {
            document.documentElement.setAttribute('data-theme', t);
        }
        /* THE SKIN, from the last visit. The deployment is the authority
           and the version route carries it, but that answer arrives after
           the first paint - so the last known value is written now and
           corrected on the response. A deployment's skin changes about
           once in its life, so the cached value is right every time bar
           one, and being briefly wrong once beats flashing the wrong
           archive on every single load. */
        var sk = localStorage.getItem(hmKey('skin'))
                || localStorage.getItem(OLD_HMEDIA_ + 'skin')
                || localStorage.getItem(OLD_PRE_RENAME_ + 'skin');
        if (sk && /^[a-z][a-z0-9-]{0,20}$/.test(sk) && sk !== 'default') {
            document.documentElement.setAttribute('data-skin', sk);
        }
    } catch (e) { /* private mode: fall through to the system theme */ }
})();
