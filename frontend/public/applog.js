/* What the app saw, kept in a ring so it can be handed over.
 *
 * WHY THIS EXISTS. A browser's console is unreachable in the one place this
 * app is actually used: an installed PWA has no address bar, no dev tools and
 * no way to copy a stack trace out. So a fault on a phone or a laptop arrives
 * as a sentence in a chat - "it stopped working" - and every round trip after
 * that costs a day. Twice in one week a real failure was diagnosed only after
 * asking the operator to read numbers off a screen, and once the answer was
 * that the code being blamed had never run at all.
 *
 * WHAT IT MAY HOLD, and the rule is the same one the diagnostics export
 * already lives by: a file made to be forwarded must contain nothing the
 * family would mind forwarding. So entries are events the APP writes about
 * itself - a view opened, an import batch finished, an exception's name and
 * message - and never a meme's text, a caption, a search a person typed or an
 * account's details. When in doubt, log the shape and the count, not the
 * content.
 *
 * It is a RING. Three hundred entries, oldest dropped: an unbounded log on a
 * long import is a memory leak with a helpful name, and the last three hundred
 * things that happened are what a diagnosis needs anyway.
 */
(function (global) {
    'use strict';

    const LIMIT = 300;
    const entries = [];
    const startedAt = Date.now();

    function push(kind, message, extra) {
        entries.push({
            // Both clocks on purpose: the wall time lines an entry up against
            // a server log, and the offset says how long after the app opened
            // it happened - which is the one a stuck import is read by.
            at: new Date().toISOString(),
            ms: Date.now() - startedAt,
            kind: String(kind || 'info'),
            message: String(message == null ? '' : message).slice(0, 500),
            ...(extra && typeof extra === 'object' ? { extra } : {}),
        });
        if (entries.length > LIMIT) entries.splice(0, entries.length - LIMIT);
    }

    /* An exception, recorded as the browser described it.
     *
     * The NAME is kept separately from the message because the name is the
     * diagnosis: NotReadableError, NotFoundError and SecurityError are three
     * different problems with three different answers, and a summary that
     * folds them into one sentence is how a release of diagnostics went out
     * telling the reader to look for something it did not produce.
     */
    function fault(where, err, extra) {
        const e = err || {};
        push('error', `${where}: ${e.name || 'Error'}: ${e.message || String(err)}`, extra);
    }

    function install() {
        if (install.done) return;
        install.done = true;

        global.addEventListener('error', (e) => {
            // A failed <img> or <script> arrives here with no message; the
            // target is the whole story, so name it rather than logging an
            // empty error.
            if (e.target && e.target !== global && e.target.tagName) {
                push('error', `failed to load ${e.target.tagName.toLowerCase()}`,
                     { src: String(e.target.src || e.target.href || '').slice(0, 200) });
                return;
            }
            push('error', `${e.message || 'error'} @ ${e.filename || '?'}:${e.lineno || 0}`);
        }, true);

        global.addEventListener('unhandledrejection', (e) => {
            const r = e.reason || {};
            push('error', `unhandled: ${r.name || 'Rejection'}: ${r.message || String(r)}`);
        });

        // console.error and .warn are WRAPPED, not replaced: everything still
        // reaches the real console, because somebody debugging with the tools
        // open must not be worse off than somebody without them.
        ['error', 'warn'].forEach((level) => {
            const real = console[level];
            if (typeof real !== 'function') return;
            console[level] = function (...args) {
                try {
                    push(level, args.map(a =>
                        a instanceof Error ? `${a.name}: ${a.message}`
                        : typeof a === 'object' ? '[object]' : String(a)).join(' '));
                } catch (_) { /* logging must never break the thing it watches */ }
                return real.apply(console, args);
            };
        });

        push('info', 'log started');
    }

    global.applog = { push, fault, install, entries: () => entries.slice(), LIMIT };
})(window);
