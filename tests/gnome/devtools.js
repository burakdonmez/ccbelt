// Test harness for a headless GNOME Shell (tests/gnome/headless.sh copies it next to the extension).
// Opens the ccbelt menu, optionally types a search, and saves screenshots to $CCBELT_DEVTOOLS.

import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Shell from 'gi://Shell';

const wait = ms => new Promise(resolve => GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => {
    resolve();
    return GLib.SOURCE_REMOVE;
}));

function shot(path) {
    return new Promise((resolve, reject) => {
        const stream = Gio.File.new_for_path(path).replace(null, false, Gio.FileCreateFlags.NONE, null);
        new Shell.Screenshot().screenshot(false, stream, (shooter, result) => {
            try {
                shooter.screenshot_finish(result);
                stream.close(null);
                resolve();
            } catch (e) {
                reject(e);
            }
        });
    });
}

export async function run(indicator) {
    const dir = GLib.getenv('CCBELT_DEVTOOLS');
    const log = msg => console.log(`ccbelt-devtools: ${msg}`);
    for (let i = 0; i < 40 && !indicator._snapshot; i++)
        await wait(250);
    log(`snapshot ${indicator._snapshot ? `${indicator._snapshot.sessions.length} sessions` : 'missing'}; ` +
        `error ${indicator._serviceError ?? 'none'}; count "${indicator._count.text}"`);
    indicator.menu.open();
    await wait(1200);
    await shot(`${dir}/menu.png`);
    log(`rows ${indicator._rowButtons.size}; footer "${indicator._footer.text}"`);

    const query = GLib.getenv('CCBELT_DEVTOOLS_SEARCH');
    if (query) {
        indicator._search.set_text(query);
        await wait(1200);
        await shot(`${dir}/search.png`);
        log(`search "${query}": rows ${indicator._rowButtons.size}`);
        indicator._search.set_text('');
        await wait(600);
    }
    indicator._setFormVisible(true);
    await wait(600);
    await shot(`${dir}/new.png`);
    log('done');
}
