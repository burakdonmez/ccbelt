// Pure helpers for the session list: no GNOME imports, so tests run under plain `gjs -m`.
// Kept in step with web/static/app.js, which shows the same snapshot in iTerm2.

export const DAY = 86400;

export function relativeTime(epoch, nowSeconds = Date.now() / 1000) {
    if (!epoch)
        return '';
    const s = Math.max(0, nowSeconds - epoch);
    if (s < 60)
        return 'just now';
    if (s < 3600)
        return `${Math.floor(s / 60)}m ago`;
    if (s < DAY)
        return `${Math.floor(s / 3600)}h ago`;
    if (s < DAY * 30)
        return `${Math.floor(s / DAY)}d ago`;
    if (s < DAY * 365)
        return `${Math.floor(s / (DAY * 30))}mo ago`;
    return `${Math.floor(s / (DAY * 365))}y ago`;
}

// API-equivalent cost estimate, kept short: ~$0.42, ~$31, ~$1.2k.
export function formatCost(usd, partial) {
    if (!usd && !partial)
        return '';
    let text;
    if (usd < 0.01)
        text = '<$0.01';
    else if (usd < 10)
        text = `$${usd.toFixed(2)}`;
    else if (usd < 1000)
        text = `$${Math.round(usd)}`;
    else
        text = `$${(usd / 1000).toFixed(1)}k`;
    return `~${text}${partial ? '+' : ''}`;
}

export function expiry(session, warningDays, nowSeconds = Date.now() / 1000) {
    if (!session.expiresAt)
        return null;
    const remaining = session.expiresAt - nowSeconds;
    const daysLeft = Math.max(0, Math.floor(remaining / DAY));
    const soon = remaining <= warningDays * DAY;
    let label;
    if (daysLeft === 0)
        label = 'expires today';
    else if (daysLeft === 1)
        label = 'expires tomorrow';
    else
        label = `expires in ${daysLeft} days`;
    return {daysLeft, soon, label};
}

// Calendar groups, weeks starting on Monday. Returns [key, label].
export function dateGroup(epoch, now = new Date()) {
    if (!epoch)
        return ['undated', 'Undated'];
    const date = new Date(epoch * 1000);
    const y = now.getFullYear(), mo = now.getMonth(), d = now.getDate();
    const t = date.getTime();
    if (t >= new Date(y, mo, d).getTime())
        return ['today', 'Today'];
    if (t >= new Date(y, mo, d - 1).getTime())
        return ['yesterday', 'Yesterday'];
    if (t >= new Date(y, mo, d - ((now.getDay() + 6) % 7)).getTime())
        return ['week', 'This week'];
    if (t >= new Date(y, mo, 1).getTime())
        return ['month', 'This month'];
    const options = date.getFullYear() === y ? {month: 'long'} : {month: 'long', year: 'numeric'};
    return [`${date.getFullYear()}-${date.getMonth()}`, date.toLocaleString('en-US', options)];
}

export const SORTS = [
    ['lastActive', 'Recent'],
    ['project', 'Project'],
    ['name', 'Name'],
    ['messages', 'Messages'],
    ['cost', 'Cost'],
];

const compareText = (a, b) => (a || '').localeCompare(b || '', undefined, {sensitivity: 'base', numeric: true});

const COMPARATORS = {
    lastActive: (a, b) => (b.lastActive || 0) - (a.lastActive || 0),
    project: (a, b) => compareText(a.project, b.project) || COMPARATORS.lastActive(a, b),
    name: (a, b) => compareText(a.name, b.name) || COMPARATORS.lastActive(a, b),
    messages: (a, b) => b.messages - a.messages || COMPARATORS.lastActive(a, b),
    cost: (a, b) => (b.cost || 0) - (a.cost || 0) || COMPARATORS.lastActive(a, b),
};

export const isLive = s => s.state !== 'closed';

export function isExpiring(session, warningDays, nowSeconds) {
    const e = expiry(session, warningDays, nowSeconds);
    return Boolean(e && e.soon);
}

// filters: {live, fav, expiring, project, matchIds (Set or null)}
export function visibleSessions(snapshot, filters, sort, nowSeconds = Date.now() / 1000) {
    const warningDays = snapshot.warningDays ?? 7;
    const rows = snapshot.sessions.filter(s =>
        (!filters.matchIds || filters.matchIds.has(s.id)) &&
        (!filters.live || isLive(s)) &&
        (!filters.fav || s.favorite) &&
        (!filters.expiring || isExpiring(s, warningDays, nowSeconds)) &&
        (!filters.project || s.projectKey === filters.project));
    return rows.sort(COMPARATORS[sort] || COMPARATORS.lastActive);
}

// Rows split into [label, rows] sections. Date groups only make sense when sorted by time.
export function groupRows(rows, sort, now = new Date()) {
    if (sort !== 'lastActive')
        return rows.length ? [[null, rows]] : [];
    const groups = [];
    let currentKey = null;
    for (const row of rows) {
        const [key, label] = dateGroup(row.lastActive, now);
        if (key !== currentKey) {
            groups.push([label, []]);
            currentKey = key;
        }
        groups[groups.length - 1][1].push(row);
    }
    return groups;
}

export function counts(snapshot, nowSeconds = Date.now() / 1000) {
    const warningDays = snapshot.warningDays ?? 7;
    const sessions = snapshot.sessions;
    return {
        live: sessions.filter(isLive).length,
        open: sessions.filter(s => s.state === 'open').length,
        busy: sessions.filter(s => s.busy).length,
        fav: sessions.filter(s => s.favorite).length,
        expiring: sessions.filter(s => isExpiring(s, warningDays, nowSeconds)).length,
    };
}

// "webshop · 18m ago · ~$25 · fix/retry · 4 msgs"; an expiry warning replaces the time.
export function metaLine(session, warningDays, nowSeconds = Date.now() / 1000) {
    const exp = expiry(session, warningDays, nowSeconds);
    const when = exp && exp.soon ? exp.label : relativeTime(session.lastActive, nowSeconds);
    return [session.project, when, formatCost(session.cost, session.costPartial), session.branch,
        `${session.messages} msgs`].filter(Boolean).join(' · ');
}

export function footerText(snapshot, shown) {
    const total = snapshot.sessions.length;
    const open = snapshot.sessions.filter(s => s.state === 'open').length;
    const cost = formatCost(snapshot.sessions.reduce((sum, s) => sum + (s.cost || 0), 0), false);
    const parts = [shown === total ? `${total} sessions` : `${shown} of ${total} sessions`];
    if (open)
        parts.push(`${open} open`);
    if (cost)
        parts.push(cost);
    return parts.join(' · ');
}

// Known project folders, most recently used first, for the new-session form.
export function recentFolders(snapshot, limit = 8) {
    const latest = new Map();
    for (const s of snapshot.sessions) {
        if (!s.cwd)
            continue;
        const prev = latest.get(s.cwd);
        if (!prev || (s.lastActive || 0) > (prev.lastActive || 0))
            latest.set(s.cwd, s);
    }
    return [...latest.values()]
        .sort((a, b) => (b.lastActive || 0) - (a.lastActive || 0))
        .slice(0, limit)
        .map(s => ({cwd: s.cwd, label: s.project || s.cwd, profileKey: s.profileKey}));
}

// "/home/me/app" -> "~/app". Fedora Atomic records /var/home/me for a /home/me home, so callers pass both.
export function tildify(path, homes) {
    for (const home of homes) {
        if (home && (path === home || path.startsWith(`${home}/`)))
            return `~${path.slice(home.length)}`;
    }
    return path;
}

// Picks the window to raise from what the backend reported: same title first, then the most recent.
// windows: [{title, wmClass, pid, userTime}]
export function pickWindow(windows, hint) {
    if (!hint)
        return null;
    const pids = new Set(hint.pids || []);
    const candidates = windows.filter(w => w.wmClass === hint.wmClass || pids.has(w.pid));
    if (!candidates.length)
        return null;
    const titled = hint.title ? candidates.find(w => w.title === hint.title) : null;
    return titled || [...candidates].sort((a, b) => (b.userTime || 0) - (a.userTime || 0))[0];
}
