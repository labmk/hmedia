/* Moving a selection inside an album (hmedia#262): a pure function over the
 * album's ids, so the order the web PUTs is the order a test checks.
 *
 * `start` and `end` move the selection as one block, in its album order.
 * `earlier` and `later` move each selected photo one place past its nearest
 * unselected neighbour, the way a list's "move up" works: a selected run
 * already at the edge stays, and the selection keeps its own order. */
export function move(order, selected, how) {
    const picked = order.filter(id => selected.has(id));
    const rest = order.filter(id => !selected.has(id));
    if (how === 'start') return [...picked, ...rest];
    if (how === 'end') return [...rest, ...picked];
    const out = order.slice();
    if (how === 'earlier') {
        for (let i = 1; i < out.length; i++) {
            if (selected.has(out[i]) && !selected.has(out[i - 1])) {
                [out[i - 1], out[i]] = [out[i], out[i - 1]];
            }
        }
    } else if (how === 'later') {
        for (let i = out.length - 2; i >= 0; i--) {
            if (selected.has(out[i]) && !selected.has(out[i + 1])) {
                [out[i], out[i + 1]] = [out[i + 1], out[i]];
            }
        }
    }
    return out;
}
