// ccbelt for GNOME: a top-bar menu over the ccbelt service. The service does the work (index,
// live state, WezTerm tabs); this file draws the list and brings WezTerm's window to the front,
// which only the Shell is allowed to do on Wayland.

import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import GObject from 'gi://GObject';
import St from 'gi://St';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';

import {Api} from './api.js';
import {
    SORTS, counts, footerText, groupRows, metaLine, pickWindow, recentFolders, tildify, visibleSessions,
} from './lib.js';

const POLL_OPEN_MS = 2000;
const POLL_CLOSED_MS = 10000;
const SEARCH_DELAY_MS = 250;
const RAISE_ATTEMPTS = 25;
const RAISE_INTERVAL_MS = 200;
const VERTICAL = Clutter.Orientation.VERTICAL;
const HOME = GLib.get_home_dir();
const HOMES = [HOME, HOME.startsWith('/home/') ? `/var${HOME}` : null];

function label(text, styleClass, props = {}) {
    return new St.Label({text: text ?? '', style_class: styleClass, y_align: Clutter.ActorAlign.CENTER, ...props});
}

// A full-width, left-aligned button, for list entries such as projects and folders.
function listButton(text, onClick) {
    const b = new St.Button({
        style_class: 'ccbelt-project', can_focus: true, x_expand: true,
        child: new St.Label({text, x_align: Clutter.ActorAlign.START, x_expand: true}),
    });
    b.connect('clicked', onClick);
    return b;
}

function button(text, styleClass, onClick, props = {}) {
    const b = new St.Button({label: text, style_class: styleClass, can_focus: true, ...props});
    b.connect('clicked', onClick);
    return b;
}

const SessionsIndicator = GObject.registerClass(
class SessionsIndicator extends PanelMenu.Button {
    _init(extension) {
        super._init(0.5, 'Claude Sessions');
        this._api = new Api();
        this._snapshot = null;
        this._snapshotText = '';
        this._filters = {live: false, fav: false, expiring: false, project: '', matchIds: null};
        this._sort = 'lastActive';
        this._query = '';
        this._timers = new Set();
        this._pollId = 0;
        this._searchId = 0;
        this._searchSeq = 0;
        this._busy = false;
        this._rowButtons = new Map();

        const box = new St.BoxLayout({style_class: 'panel-status-menu-box'});
        this._icon = new St.Icon({
            gicon: Gio.icon_new_for_string(`${extension.path}/icons/ccbelt-symbolic.svg`),
            style_class: 'system-status-icon',
        });
        this._count = label('', 'ccbelt-count');
        box.add_child(this._icon);
        box.add_child(this._count);
        this.add_child(box);

        this.menu.actor.add_style_class_name('ccbelt-menu');
        this._buildMenu();
        this.menu.connect('open-state-changed', (_menu, open) => {
            if (open)
                this._onMenuOpened();
            else
                this._setFormVisible(false);
            this._poll(open ? 0 : POLL_CLOSED_MS);
        });
        this._poll(0);
    }

    // Layout

    _buildMenu() {
        const item = new PopupMenu.PopupBaseMenuItem({reactive: false, can_focus: false});
        item.add_style_class_name('ccbelt-item');
        const root = new St.BoxLayout({orientation: VERTICAL, style_class: 'ccbelt-root', x_expand: true});
        item.add_child(root);
        this.menu.addMenuItem(item);

        const header = new St.BoxLayout({style_class: 'ccbelt-header'});
        this._search = new St.Entry({
            hint_text: 'Search sessions', style_class: 'ccbelt-search', can_focus: true, x_expand: true,
        });
        this._search.clutter_text.connect('text-changed', () => this._onSearchChanged());
        this._search.clutter_text.connect('key-press-event', (_actor, event) => this._onSearchKey(event));
        header.add_child(this._search);
        const newButton = new St.Button({
            style_class: 'ccbelt-new-button', can_focus: true, accessible_name: 'New session',
            child: new St.Icon({icon_name: 'list-add-symbolic', icon_size: 16}),
        });
        newButton.connect('clicked', () => this._setFormVisible(!this._form.visible));
        header.add_child(newButton);
        root.add_child(header);

        this._form = this._buildForm();
        root.add_child(this._form);

        const filters = new St.BoxLayout({style_class: 'ccbelt-filters'});
        this._chips = {
            live: this._chip('● Running', 'live'),
            fav: this._chip('★ Favorites', 'fav'),
            expiring: this._chip('⌛ Expiring', 'expiring'),
        };
        for (const chip of Object.values(this._chips))
            filters.add_child(chip);
        filters.add_child(new St.Widget({x_expand: true}));
        this._projectButton = button('All projects ▾', 'ccbelt-select', () => this._toggleProjects());
        this._sortButton = button('Recent ▾', 'ccbelt-select', () => this._cycleSort());
        filters.add_child(this._projectButton);
        filters.add_child(this._sortButton);
        root.add_child(filters);

        this._projectList = new St.BoxLayout({orientation: VERTICAL, style_class: 'ccbelt-project-list', visible: false});
        root.add_child(this._projectList);

        this._message = label('', 'ccbelt-message', {visible: false});
        this._message.clutter_text.line_wrap = true;
        root.add_child(this._message);

        this._list = new St.BoxLayout({orientation: VERTICAL, style_class: 'ccbelt-list'});
        this._scroll = new St.ScrollView({
            style_class: 'ccbelt-scroll', hscrollbar_policy: St.PolicyType.NEVER, child: this._list,
        });
        root.add_child(this._scroll);

        this._footer = label('', 'ccbelt-footer');
        root.add_child(this._footer);
    }

    _chip(text, key) {
        const chip = new St.Button({label: text, style_class: 'ccbelt-chip', toggle_mode: true, can_focus: true});
        chip.connect('clicked', () => {
            this._filters[key] = chip.checked;
            this._render();
        });
        chip._baseLabel = text;
        return chip;
    }

    _buildForm() {
        const form = new St.BoxLayout({orientation: VERTICAL, style_class: 'ccbelt-form', visible: false});
        form.add_child(label('New session', 'ccbelt-form-title'));
        this._folder = new St.Entry({hint_text: 'Folder, e.g. ~/projects/app', style_class: 'ccbelt-search',
            can_focus: true, x_expand: true});
        this._folder.clutter_text.connect('activate', () => this._startNew());
        form.add_child(this._folder);
        this._folderChips = new St.BoxLayout({style_class: 'ccbelt-folder-chips', orientation: VERTICAL});
        form.add_child(this._folderChips);
        this._profileRow = new St.BoxLayout({style_class: 'ccbelt-profiles'});
        form.add_child(this._profileRow);
        const actions = new St.BoxLayout({style_class: 'ccbelt-form-actions'});
        actions.add_child(new St.Widget({x_expand: true}));
        actions.add_child(button('Cancel', 'ccbelt-select', () => this._setFormVisible(false)));
        actions.add_child(button('Start', 'ccbelt-primary', () => this._startNew()));
        form.add_child(actions);
        this._profile = null;
        return form;
    }

    // Data

    _poll(delayMs) {
        if (this._pollId)
            GLib.source_remove(this._pollId);
        this._pollId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, delayMs, () => {
            this._pollId = 0;
            this._refresh().finally(() => {
                if (!this._pollId && this._api)
                    this._poll(this.menu.isOpen ? POLL_OPEN_MS : POLL_CLOSED_MS);
            });
            return GLib.SOURCE_REMOVE;
        });
    }

    async _refresh() {
        try {
            const snapshot = await this._api.get('/api/sessions');
            this._serviceError = null;
            const text = JSON.stringify(snapshot);
            if (text === this._snapshotText)
                return;
            this._snapshotText = text;
            this._snapshot = snapshot;
        } catch (e) {
            if (!this._api)
                return;
            this._serviceError = e.message;
        }
        this._updateIndicator();
        if (this.menu.isOpen)
            this._render();
    }

    _updateIndicator() {
        if (!this._snapshot || this._serviceError) {
            this._count.text = '';
            this.remove_style_class_name('ccbelt-busy');
            this._icon.opacity = this._serviceError ? 128 : 255;
            return;
        }
        this._icon.opacity = 255;
        const c = counts(this._snapshot);
        this._count.text = c.open ? String(c.open) : '';
        if (c.busy)
            this.add_style_class_name('ccbelt-busy');
        else
            this.remove_style_class_name('ccbelt-busy');
    }

    // Rendering

    _render() {
        if (this._serviceError && !this._snapshot) {
            this._showMessage(this._serviceError, 'error');
            this._list.destroy_all_children();
            this._footer.text = '';
            return;
        }
        if (!this._snapshot)
            return;
        const snapshot = this._snapshot;
        const c = counts(snapshot);
        this._updateChip('live', c.live, c.live > 0);
        this._updateChip('fav', c.fav, true);
        this._updateChip('expiring', c.expiring, c.expiring > 0);
        this._updateProjectButton();
        this._sortButton.label = `${SORTS.find(([k]) => k === this._sort)[1]} ▾`;

        const focusedId = this._focusedRowId();
        this._rowButtons = new Map();
        const rows = visibleSessions(snapshot, this._filters, this._sort);
        const warningDays = snapshot.warningDays ?? 7;
        const profileIndex = new Map(snapshot.profiles.map((p, i) => [p.key, i]));
        this._list.destroy_all_children();
        for (const [heading, group] of groupRows(rows, this._sort)) {
            if (heading)
                this._list.add_child(label(heading.toUpperCase(), 'ccbelt-group'));
            for (const session of group)
                this._list.add_child(this._row(session, warningDays, profileIndex, snapshot.profiles.length > 1));
        }
        if (!rows.length)
            this._list.add_child(label(this._emptyText(), 'ccbelt-empty'));
        this._footer.text = footerText(snapshot, rows.length);
        if (this._serviceError)
            this._showMessage(this._serviceError, 'error');
        else if (snapshot.warnings?.length)
            this._showMessage(snapshot.warnings.join(' '), 'warning');
        else if (this._messageKind !== 'action')
            this._showMessage(null);
        if (focusedId)
            this._rowButtons.get(focusedId)?.grab_key_focus();
    }

    _row(session, warningDays, profileIndex, showBadge) {
        const row = new St.BoxLayout({style_class: 'ccbelt-row'});
        const main = new St.Button({style_class: 'ccbelt-row-main', can_focus: true, x_expand: true});
        const content = new St.BoxLayout({orientation: VERTICAL, x_expand: true});

        const line1 = new St.BoxLayout({style_class: 'ccbelt-line1'});
        const dot = new St.Widget({
            style_class: `ccbelt-dot ${session.state}${session.busy ? ' busy' : ''}`,
            y_align: Clutter.ActorAlign.CENTER,
        });
        if (session.busy) {
            dot.ease({
                opacity: 90, duration: 700, mode: Clutter.AnimationMode.EASE_IN_OUT_QUAD,
                autoReverse: true, repeatCount: -1,
            });
        }
        line1.add_child(dot);
        const name = label(session.name || '(untitled)', 'ccbelt-name', {x_expand: true});
        name.clutter_text.ellipsize = 3; // Pango.EllipsizeMode.END
        line1.add_child(name);
        if (showBadge) {
            const i = profileIndex.get(session.profileKey) ?? 0;
            line1.add_child(label(session.profile, `ccbelt-badge p${i % 4}`));
        }
        content.add_child(line1);
        if (session.renamed)
            content.add_child(label(`Claude: ${session.claudeName || '(untitled)'}`, 'ccbelt-claude-name'));
        const meta = label(metaLine(session, warningDays), 'ccbelt-meta');
        meta.clutter_text.ellipsize = 3;
        content.add_child(meta);
        main.set_child(content);
        main.connect('clicked', () => this._open(session.id));
        this._rowButtons.set(session.id, main);
        row.add_child(main);

        const star = button(session.favorite ? '★' : '☆', `ccbelt-icon-button${session.favorite ? ' on' : ''}`,
            () => this._toggleFavorite(session), {accessible_name: session.favorite ? 'Unstar' : 'Star'});
        const copy = button('⧉', 'ccbelt-icon-button', () => this._copy(session.id),
            {accessible_name: 'Copy resume command'});
        row.add_child(star);
        row.add_child(copy);
        return row;
    }

    _focusedRowId() {
        const focus = global.stage.get_key_focus();
        for (const [id, b] of this._rowButtons) {
            if (b === focus)
                return id;
        }
        return null;
    }

    _updateChip(key, count, useful) {
        const chip = this._chips[key];
        // A filter that can only empty the list is worse than none, unless it is already on.
        chip.visible = useful || this._filters[key];
        chip.label = count ? `${chip._baseLabel} ${count}` : chip._baseLabel;
    }

    _updateProjectButton() {
        const projects = this._snapshot.projects;
        if (this._filters.project && !projects.some(p => p.key === this._filters.project))
            this._filters.project = '';
        const current = projects.find(p => p.key === this._filters.project);
        this._projectButton.label = `${current ? current.label : 'All projects'} ▾`;
        if (this._projectList.visible)
            this._fillProjects();
    }

    _toggleProjects() {
        this._projectList.visible = !this._projectList.visible;
        if (this._projectList.visible)
            this._fillProjects();
    }

    _fillProjects() {
        this._projectList.destroy_all_children();
        const pick = key => {
            this._filters.project = key;
            this._projectList.visible = false;
            this._render();
        };
        this._projectList.add_child(listButton('All projects', () => pick('')));
        for (const p of this._snapshot.projects) {
            const cost = p.cost >= 0.01 ? ` · ~$${p.cost < 10 ? p.cost.toFixed(2) : Math.round(p.cost)}` : '';
            this._projectList.add_child(listButton(`${p.label} (${p.count})${cost}`, () => pick(p.key)));
        }
    }

    _cycleSort() {
        const i = SORTS.findIndex(([k]) => k === this._sort);
        this._sort = SORTS[(i + 1) % SORTS.length][0];
        this._render();
    }

    _emptyText() {
        if (this._query)
            return 'No sessions match your search.';
        if (Object.entries(this._filters).some(([k, v]) => k !== 'matchIds' && v))
            return 'No sessions match these filters.';
        return 'No Claude Code sessions yet.';
    }

    _showMessage(text, kind = 'info') {
        this._message.visible = Boolean(text);
        this._message.text = text || '';
        this._messageKind = text ? kind : null;
        this._message.style_class = `ccbelt-message ${kind}`;
    }

    // Actions

    _onMenuOpened() {
        this._render();
        const id = GLib.idle_add(GLib.PRIORITY_DEFAULT, () => {
            this._timers.delete(id);
            this._search.grab_key_focus();
            return GLib.SOURCE_REMOVE;
        });
        this._timers.add(id);
    }

    _onSearchKey(event) {
        const key = event.get_key_symbol();
        if (key === Clutter.KEY_Down) {
            const first = this._rowButtons.values().next().value;
            first?.grab_key_focus();
            return Clutter.EVENT_STOP;
        }
        if (key === Clutter.KEY_Return || key === Clutter.KEY_KP_Enter) {
            const first = this._rowButtons.keys().next().value;
            if (first)
                this._open(first);
            return Clutter.EVENT_STOP;
        }
        return Clutter.EVENT_PROPAGATE;
    }

    _onSearchChanged() {
        this._query = this._search.get_text().trim();
        if (this._searchId)
            GLib.source_remove(this._searchId);
        this._searchId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, SEARCH_DELAY_MS, () => {
            this._searchId = 0;
            this._runSearch();
            return GLib.SOURCE_REMOVE;
        });
    }

    async _runSearch() {
        const query = this._query;
        const seq = ++this._searchSeq;
        if (!query) {
            this._filters.matchIds = null;
            this._render();
            return;
        }
        try {
            const result = await this._api.get(`/api/search?q=${GLib.Uri.escape_string(query, null, false)}`);
            if (seq !== this._searchSeq)
                return;
            this._filters.matchIds = new Set(result.ids);
            this._render();
        } catch (e) {
            this._showMessage(e.message, 'error');
        }
    }

    async _open(sessionId) {
        if (this._busy)
            return;
        this._busy = true;
        this._showMessage('Opening…', 'action');
        try {
            const result = await this._api.post('/api/open', {session_id: sessionId});
            this._showMessage(null);
            this.menu.close();
            this._raise(result.window);
            this._poll(500);
        } catch (e) {
            this._showMessage(e.message, 'action');
        } finally {
            this._busy = false;
        }
    }

    async _toggleFavorite(session) {
        try {
            await this._api.post('/api/favorite', {session_id: session.id, value: !session.favorite});
            await this._refresh();
        } catch (e) {
            this._showMessage(e.message, 'action');
        }
    }

    async _copy(sessionId) {
        try {
            const result = await this._api.post('/api/copy', {session_id: sessionId});
            if (!result.copied)
                St.Clipboard.get_default().set_text(St.ClipboardType.CLIPBOARD, result.command);
            this._showMessage('Resume command copied.', 'action');
        } catch (e) {
            this._showMessage(e.message, 'action');
        }
    }

    _setFormVisible(visible) {
        this._form.visible = visible;
        if (!visible)
            return;
        const folders = this._snapshot ? recentFolders(this._snapshot, 5) : [];
        this._folderChips.destroy_all_children();
        for (const f of folders) {
            this._folderChips.add_child(listButton(`${f.label}  ·  ${tildify(f.cwd, HOMES)}`, () => {
                this._folder.set_text(tildify(f.cwd, HOMES));
                if (f.profileKey)
                    this._selectProfile(f.profileKey);
            }));
        }
        if (!this._folder.get_text() && folders.length) {
            this._folder.set_text(tildify(folders[0].cwd, HOMES));
            this._profile = folders[0].profileKey;
        }
        this._fillProfiles();
        this._folder.grab_key_focus();
    }

    _fillProfiles() {
        const profiles = this._snapshot?.profiles ?? [];
        if (!profiles.some(p => p.key === this._profile))
            this._profile = profiles.find(p => p.default)?.key ?? profiles[0]?.key ?? null;
        this._profileRow.destroy_all_children();
        this._profileRow.visible = profiles.length > 1;
        for (const p of profiles) {
            const b = new St.Button({label: p.label, style_class: 'ccbelt-chip', toggle_mode: true, can_focus: true});
            b.checked = p.key === this._profile;
            b.connect('clicked', () => this._selectProfile(p.key));
            this._profileRow.add_child(b);
        }
    }

    _selectProfile(key) {
        this._profile = key;
        this._fillProfiles();
    }

    async _startNew() {
        const cwd = this._folder.get_text().trim();
        if (!cwd || this._busy)
            return;
        this._busy = true;
        this._showMessage('Starting…', 'action');
        try {
            const result = await this._api.post('/api/new', {cwd, profile: this._profile});
            this._showMessage(null);
            this._folder.set_text('');
            this.menu.close();
            this._raise(result.window);
            this._poll(500);
        } catch (e) {
            this._showMessage(e.message, 'action');
        } finally {
            this._busy = false;
        }
    }

    // GNOME on Wayland ignores focus requests from other apps, so WezTerm can switch its own tab but
    // not come to the front; the Shell can. A WezTerm that is just starting may need a moment.
    _raise(hint) {
        if (!hint)
            return;
        let attempts = 0;
        const tryRaise = () => {
            const windows = global.get_window_actors()
                .map(actor => actor.get_meta_window())
                .filter(Boolean)
                .map(win => ({
                    win, title: win.get_title(), wmClass: win.get_wm_class(), pid: win.get_pid(),
                    userTime: win.get_user_time(),
                }));
            const picked = pickWindow(windows, hint);
            if (picked)
                Main.activateWindow(picked.win);
            return Boolean(picked) || ++attempts >= RAISE_ATTEMPTS;
        };
        if (tryRaise())
            return;
        const id = GLib.timeout_add(GLib.PRIORITY_DEFAULT, RAISE_INTERVAL_MS, () => {
            if (!tryRaise())
                return GLib.SOURCE_CONTINUE;
            this._timers.delete(id);
            return GLib.SOURCE_REMOVE;
        });
        this._timers.add(id);
    }

    destroy() {
        for (const id of [this._pollId, this._searchId, ...this._timers]) {
            if (id)
                GLib.source_remove(id);
        }
        this._timers.clear();
        this._pollId = this._searchId = 0;
        this._api?.destroy();
        this._api = null;
        super.destroy();
    }
});

export default class CcbeltExtension extends Extension {
    enable() {
        this._indicator = new SessionsIndicator(this);
        Main.panel.addToStatusArea(this.uuid, this._indicator);
        // Test harness only (tests/gnome/devtools.js is never installed): drives the menu in a headless Shell.
        if (GLib.getenv('CCBELT_DEVTOOLS'))
            import('./devtools.js').then(m => m.run(this._indicator)).catch(e => logError(e, 'ccbelt devtools'));
    }

    disable() {
        this._indicator?.destroy();
        this._indicator = null;
    }
}
