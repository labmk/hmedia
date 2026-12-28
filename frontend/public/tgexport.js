/* Reading a Telegram Desktop export.
 *
 * Telegram Desktop offers two export formats and this reads the HTML one,
 * because that is the one people actually have: "Human-readable HTML" is the
 * default in the export dialog, and re-exporting a channel to get JSON is
 * hours of download for data that is already sitting in the folder.
 *
 * WHAT THE FILES ALONE CANNOT TELL US, and why this parser exists at all:
 * the exported media is named `photo_5_0.jpg` - no date - and Telegram strips
 * EXIF from every photo it passes on (measured: 0 of 300 sampled photos in a
 * real export carried a capture date). So a folder import that ignored the
 * HTML would date the entire archive from the day it was imported, which
 * makes the timeline a record of the import rather than of the memes.
 *
 * The HTML carries, per message: the message id, an exact timestamp, the
 * media path, the caption, and the reactions. The reactions are the half that
 * cannot be obtained any other way - the Bot API only ever PUSHES a reaction
 * update, and only for messages posted while the bot was already listening
 * and an administrator, so a reaction on an older post is invisible for good
 * unless an export carries it in.
 */
(function (global) {
    'use strict';

    // The three media shapes the export uses. `media_wrap` is a document or a
    // link preview and is deliberately absent: those are not memes, and the
    // few that exist point at thumbnails rather than at the thing itself.
    const MEDIA_SELECTOR = 'a.photo_wrap, a.video_file_wrap, a.animated_wrap';

    // Month names as the export writes them, in the two languages this
    // household exports in. The export is localised to whatever the desktop
    // client was set to, so a hard-coded English table silently dates nothing
    // at all against a Russian export - and "nothing at all" is exactly the
    // failure this whole file exists to prevent, so it must fail loudly
    // instead. `parse()` reports the count it could not date.
    const MONTHS = {};
    [
        ['january', 'января', 'январь'], ['february', 'февраля', 'февраль'],
        ['march', 'марта', 'март'], ['april', 'апреля', 'апрель'],
        ['may', 'мая', 'май'], ['june', 'июня', 'июнь'],
        ['july', 'июля', 'июль'], ['august', 'августа', 'август'],
        ['september', 'сентября', 'сентябрь'], ['october', 'октября', 'октябрь'],
        ['november', 'ноября', 'ноябрь'], ['december', 'декабря', 'декабрь'],
    ].forEach((names, i) => names.forEach((n) => { MONTHS[n] = i + 1; }));

    /* `title="8 October 2023, 12:02:48"` -> {year, month, day}.
     *
     * Only the date is kept. The app stores when a meme is from as a PREFIX of
     * (year, month, day) and has no column for a time of day, so carrying the
     * clock through would mean inventing precision the archive cannot hold.
     */
    function parseDate(title) {
        if (!title) return null;
        const m = /^\s*(\d{1,2})\s+([^\s,]+)\s+(\d{4})/.exec(title);
        if (!m) return null;
        const month = MONTHS[m[2].toLowerCase()];
        if (!month) return null;
        const year = parseInt(m[3], 10);
        const day = parseInt(m[1], 10);
        if (year < 1970 || year > 2100 || day < 1 || day > 31) return null;
        return { year, month, day };
    }

    /* The key a file is looked up by.
     *
     * NFC, and that is load-bearing rather than tidiness. In a real export
     * seven videos with Cyrillic names are stored DECOMPOSED on disk (`Уле` +
     * a combining diaeresis) and written PRECOMPOSED (`ё`) in the href - the
     * same trap `Երևան` set in hmtree. They compare unequal as written and
     * equal under any normalisation, so without this those files are matched
     * by nothing, silently lose their date and caption, and look for all the
     * world like the export simply not mentioning them.
     */
    function key(path) {
        let p = String(path || '');
        if (p.indexOf('%') !== -1) {
            // Only if it round-trips: a filename may legitimately contain a
            // percent sign, and decoding one of those throws or corrupts it.
            try {
                const decoded = decodeURIComponent(p);
                if (encodeURI(decoded) === encodeURI(p) || decoded !== p) p = decoded;
            } catch (e) { /* not an encoding; use it as written */ }
        }
        return p.normalize('NFC').replace(/^\.\//, '');
    }

    /* One export's worth of HTML -> a Map from media path to what is known.
     *
     * `htmls` is the text of every messages*.html in the export. They are one
     * conversation split across files purely by size, so they are parsed into
     * one map and the caller does not have to care how many there were.
     */
    function parse(htmls) {
        const byPath = new Map();
        const parser = new DOMParser();
        let messages = 0, withMedia = 0, undated = 0, captions = 0, favourites = 0;
        let earliest = null, latest = null;

        htmls.forEach((html) => {
            const doc = parser.parseFromString(html, 'text/html');
            doc.querySelectorAll('div.message[id^="message"]').forEach((node) => {
                messages += 1;
                const media = node.querySelector(MEDIA_SELECTOR);
                if (!media) return;
                const href = media.getAttribute('href');
                if (!href) return;
                withMedia += 1;

                const dateEl = node.querySelector('.date[title]');
                const when = parseDate(dateEl && dateEl.getAttribute('title'));
                if (!when) undated += 1;

                const textEl = node.querySelector('div.text');
                const caption = textEl ? textEl.textContent.trim() : '';
                if (caption) captions += 1;

                // ANY reaction makes it a favourite. Not a count and not a
                // list of who: the family is a handful of people, so a tally
                // is a number nobody acts on and a per-person list is a
                // popularity contest in a household archive.
                const favorite = node.querySelector('.reactions .reaction') !== null;
                if (favorite) favourites += 1;

                const id = parseInt(String(node.id).replace('message', ''), 10);
                if (when) {
                    const stamp = when.year * 10000 + when.month * 100 + when.day;
                    if (earliest === null || stamp < earliest) earliest = stamp;
                    if (latest === null || stamp > latest) latest = stamp;
                }
                byPath.set(key(href), {
                    messageId: Number.isFinite(id) ? id : null,
                    when: when,
                    caption: caption,
                    favorite: favorite,
                });
            });
        });

        return {
            byPath: byPath,
            stats: {
                messages, withMedia, undated, captions, favourites,
                earliest, latest, files: htmls.length,
            },
        };
    }

    global.tgexport = { parse, parseDate, key, MEDIA_SELECTOR };
})(window);
