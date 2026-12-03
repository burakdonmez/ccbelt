// Tests for the GNOME extension's pure helpers. Run: gjs -m tests/gnome/test_lib.js
import System from 'system';

import {
    counts, dateGroup, expiry, footerText, formatCost, groupRows, metaLine, pickWindow, recentFolders,
    relativeTime, tildify, visibleSessions,
} from '../../src/ccbelt/gnome/extension/lib.js';

let failures = 0;
function test(name, fn) {
    try {
        fn();
        print(`ok   ${name}`);
    } catch (e) {
        failures++;
        print(`FAIL ${name}\n     ${e.message}`);
    }
}
function eq(actual, expected) {
    const a = JSON.stringify(actual), b = JSON.stringify(expected);
    if (a !== b)
        throw new Error(`expected ${b}, got ${a}`);
}

const NOW = new Date(2026, 11, 3, 15, 0); // Thursday 3 Dec 2026, 15:00 local
const NOW_S = NOW.getTime() / 1000;
const ago = hours => NOW_S - hours * 3600;

function session(id, extra = {}) {
    return {
        id, name: id, project: 'app', projectKey: '/p/app', cwd: '/p/app', branch: 'main', lastActive: ago(1),
        messages: 4, cost: 1.5, costPartial: false, state: 'closed', busy: false, favorite: false,
        expiresAt: null, profile: 'Work', profileKey: '/h/.claude', ...extra,
    };
}

test('relative time', () => {
    eq(relativeTime(NOW_S - 30, NOW_S), 'just now');
    eq(relativeTime(NOW_S - 18 * 60, NOW_S), '18m ago');
    eq(relativeTime(NOW_S - 5 * 3600, NOW_S), '5h ago');
    eq(relativeTime(NOW_S - 3 * 86400, NOW_S), '3d ago');
    eq(relativeTime(null, NOW_S), '');
});

test('cost formatting matches the HTML panel', () => {
    eq(formatCost(0, false), '');
    eq(formatCost(0.004, false), '~<$0.01');
    eq(formatCost(7.2, false), '~$7.20');
    eq(formatCost(31.4, true), '~$31+');
    eq(formatCost(1234, false), '~$1.2k');
});

test('expiry label and warning window', () => {
    const s = session('a', {expiresAt: NOW_S + 3 * 86400 + 60});
    eq(expiry(s, 7, NOW_S), {daysLeft: 3, soon: true, label: 'expires in 3 days'});
    eq(expiry(session('b', {expiresAt: NOW_S + 20 * 86400}), 7, NOW_S).soon, false);
    eq(expiry(session('c'), 7, NOW_S), null);
});

test('date groups start the week on Monday', () => {
    eq(dateGroup(ago(2), NOW)[1], 'Today');
    eq(dateGroup(ago(20), NOW)[1], 'Yesterday');
    eq(dateGroup(ago(60), NOW)[1], 'This week'); // Monday
    eq(dateGroup(ago(24 * 5), NOW)[1], 'November');
});

test('filters combine and sorting defaults to recent', () => {
    const snapshot = {
        warningDays: 7,
        sessions: [
            session('old', {lastActive: ago(30)}),
            session('open', {state: 'open', lastActive: ago(5)}),
            session('fav', {favorite: true, lastActive: ago(1), projectKey: '/p/other'}),
        ],
    };
    const none = {live: false, fav: false, expiring: false, project: '', matchIds: null};
    eq(visibleSessions(snapshot, none, 'lastActive', NOW_S).map(s => s.id), ['fav', 'open', 'old']);
    eq(visibleSessions(snapshot, {...none, live: true}, 'lastActive', NOW_S).map(s => s.id), ['open']);
    eq(visibleSessions(snapshot, {...none, project: '/p/other'}, 'lastActive', NOW_S).map(s => s.id), ['fav']);
    eq(visibleSessions(snapshot, {...none, matchIds: new Set(['old', 'open'])}, 'name', NOW_S).map(s => s.id),
        ['old', 'open']);
});

test('groups only when sorted by time', () => {
    const rows = [session('a', {lastActive: ago(1)}), session('b', {lastActive: ago(20)})];
    eq(groupRows(rows, 'lastActive', NOW).map(([label, r]) => [label, r.length]), [['Today', 1], ['Yesterday', 1]]);
    eq(groupRows(rows, 'cost', NOW).map(([label, r]) => [label, r.length]), [[null, 2]]);
    eq(groupRows([], 'cost', NOW), []);
});

test('meta line puts an expiry warning in place of the time', () => {
    eq(metaLine(session('a'), 7, NOW_S), 'app · 1h ago · ~$1.50 · main · 4 msgs');
    eq(metaLine(session('a', {expiresAt: NOW_S + 3600, branch: null}), 7, NOW_S), 'app · expires today · ~$1.50 · 4 msgs');
});

test('counts and footer', () => {
    const snapshot = {sessions: [session('a', {state: 'open', busy: true}), session('b', {favorite: true})]};
    eq(counts(snapshot, NOW_S), {live: 1, open: 1, busy: 1, fav: 1, expiring: 0});
    eq(footerText(snapshot, 2), '2 sessions · 1 open · ~$3.00');
    eq(footerText(snapshot, 1), '1 of 2 sessions · 1 open · ~$3.00');
});

test('recent folders are unique and newest first', () => {
    const snapshot = {sessions: [
        session('a', {cwd: '/p/x', project: 'x', lastActive: ago(9)}),
        session('b', {cwd: '/p/y', project: 'y', lastActive: ago(1)}),
        session('c', {cwd: '/p/x', project: 'x', lastActive: ago(2)}),
    ]};
    eq(recentFolders(snapshot).map(f => f.cwd), ['/p/y', '/p/x']);
});

test('window pick prefers the reported title, then the most recent', () => {
    const windows = [
        {title: 'other', wmClass: 'org.wezfurlong.wezterm', pid: 5, userTime: 9},
        {title: 'claude', wmClass: 'org.wezfurlong.wezterm', pid: 5, userTime: 1},
        {title: 'claude', wmClass: 'firefox', pid: 7, userTime: 99},
    ];
    const hint = {wmClass: 'org.wezfurlong.wezterm', pids: [5], title: 'claude'};
    eq(pickWindow(windows, hint).userTime, 1);
    eq(pickWindow(windows, {...hint, title: 'gone'}).userTime, 9);
    eq(pickWindow(windows, null), null);
    eq(pickWindow([windows[2]], hint), null);
});

test('tildify only replaces a leading home', () => {
    const homes = ['/home/me', '/var/home/me'];
    eq(tildify('/var/home/me/app', homes), '~/app');
    eq(tildify('/home/me', homes), '~');
    eq(tildify('/home/meadow/x', homes), '/home/meadow/x');
    eq(tildify('/srv/home/me/x', homes), '/srv/home/me/x');
});

if (failures) {
    print(`${failures} failed`);
    System.exit(1);
}
print('all passed');
