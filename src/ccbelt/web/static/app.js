"use strict";

(() => {
  const token = new URLSearchParams(location.search).get("t") || "";
  const $ = (id) => document.getElementById(id);

  const els = {
    listView: $("list-view"),
    detailView: $("detail-view"),
    bar: document.querySelector(".bar"),
    search: $("search"),
    live: $("filter-live"),
    fav: $("filter-fav"),
    expiring: $("filter-expiring"),
    project: $("filter-project"),
    sort: $("sort"),
    newBtn: $("new-btn"),
    newForm: $("new-form"),
    newFolder: $("new-folder"),
    newPath: $("new-path"),
    newProfile: $("new-profile"),
    newCancel: $("new-cancel"),
    banner: $("banner"),
    list: $("list"),
    empty: $("empty"),
    footer: $("footer"),
    detailBack: $("detail-back"),
    detailStar: $("detail-star"),
    detailBody: $("detail-body"),
  };

  const DAY = 86400;
  const SORT_KEY = "ccbelt.sort";
  const STATE_LABEL = { open: "Open in iTerm2", elsewhere: "Running outside iTerm2", closed: "Not open" };
  const SOURCE_LABEL = {
    recap: "Claude's own recap",
    reply: "From Claude's last reply",
    prompts: "From your prompts",
    none: "",
  };

  const state = {
    snapshot: { sessions: [], projects: [], warnings: [], warningDays: 7 },
    query: "",
    matchIds: null,
    filters: { live: false, fav: false, expiring: false, project: "" },
    selectedId: null,
    detailId: null,
    detail: null,
    editing: false,
    editingId: null,
    listStale: false,
    detailStale: false,
    listScroll: 0,
    flash: null,
  };

  // API

  async function api(method, path, body) {
    const options = { method, headers: { "X-Ccbelt-Token": token } };
    if (body !== undefined) {
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(body);
    }
    let res;
    try {
      res = await fetch(path, options);
    } catch (_) {
      throw new Error("ccbelt is not responding. Is the iTerm2 script still running?");
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok || data.ok === false) throw new Error(data.message || "Something went wrong.");
    return data;
  }

  // Formatting

  function relativeTime(epoch) {
    if (!epoch) return "";
    const s = Math.max(0, Date.now() / 1000 - epoch);
    if (s < 60) return "just now";
    if (s < 3600) return `${Math.floor(s / 60)}m ago`;
    if (s < DAY) return `${Math.floor(s / 3600)}h ago`;
    if (s < DAY * 30) return `${Math.floor(s / DAY)}d ago`;
    if (s < DAY * 365) return `${Math.floor(s / (DAY * 30))}mo ago`;
    return `${Math.floor(s / (DAY * 365))}y ago`;
  }

  // API-equivalent cost estimate, kept short for a narrow panel: ~$0.42, ~$31, ~$1.2k.
  function formatCost(usd, partial) {
    if (!usd && !partial) return "";
    let text;
    if (usd < 0.01) text = "<$0.01";
    else if (usd < 10) text = `$${usd.toFixed(2)}`;
    else if (usd < 1000) text = `$${Math.round(usd)}`;
    else text = `$${(usd / 1000).toFixed(1)}k`;
    return `~${text}${partial ? "+" : ""}`;
  }

  function formatTokens(n) {
    if (n < 1000) return String(n);
    if (n < 1e6) return `${(n / 1e3).toFixed(n < 1e4 ? 1 : 0)}k`;
    if (n < 1e9) return `${(n / 1e6).toFixed(n < 1e7 ? 1 : 0)}M`;
    return `${(n / 1e9).toFixed(1)}B`;
  }

  function formatDate(epoch) {
    if (!epoch) return "";
    return new Date(epoch * 1000).toLocaleString(undefined, {
      day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit",
    });
  }

  function formatDuration(seconds) {
    if (!seconds || seconds < 60) return "under a minute";
    const d = Math.floor(seconds / DAY);
    const h = Math.floor((seconds % DAY) / 3600);
    const m = Math.floor((seconds % 3600) / 60);
    if (d) return `${d}d ${h}h`;
    if (h) return `${h}h ${m}m`;
    return `${m}m`;
  }

  function expiry(session) {
    if (!session.expiresAt) return null;
    const remaining = session.expiresAt - Date.now() / 1000;
    const daysLeft = Math.max(0, Math.floor(remaining / DAY));
    const soon = remaining <= state.snapshot.warningDays * DAY;
    const label = daysLeft === 0 ? "expires today" : daysLeft === 1 ? "expires tomorrow" : `expires in ${daysLeft} days`;
    return { daysLeft, soon, label };
  }

  // Groups by calendar date, weeks starting on Monday.
  function bucket(epoch) {
    if (!epoch) return ["undated", "Undated"];
    const now = new Date();
    const date = new Date(epoch * 1000);
    const y = now.getFullYear(), mo = now.getMonth(), d = now.getDate();
    const t = date.getTime();
    if (t >= new Date(y, mo, d).getTime()) return ["today", "Today"];
    if (t >= new Date(y, mo, d - 1).getTime()) return ["yesterday", "Yesterday"];
    if (t >= new Date(y, mo, d - ((now.getDay() + 6) % 7)).getTime()) return ["week", "This week"];
    if (t >= new Date(y, mo, 1).getTime()) return ["month", "This month"];
    const options = date.getFullYear() === y ? { month: "long" } : { month: "long", year: "numeric" };
    return [`${date.getFullYear()}-${date.getMonth()}`, date.toLocaleString("en-US", options)];
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  // Filtering and sorting

  const collator = new Intl.Collator(undefined, { sensitivity: "base", numeric: true });
  const comparators = {
    lastActive: (a, b) => (b.lastActive || 0) - (a.lastActive || 0),
    project: (a, b) => collator.compare(a.project || "", b.project || "") || comparators.lastActive(a, b),
    name: (a, b) => collator.compare(a.name || "", b.name || "") || comparators.lastActive(a, b),
    messages: (a, b) => b.messages - a.messages || comparators.lastActive(a, b),
    cost: (a, b) => (b.cost || 0) - (a.cost || 0) || comparators.lastActive(a, b),
  };

  const isLive = (s) => s.state !== "closed";
  const isExpiring = (s) => { const e = expiry(s); return Boolean(e && e.soon); };

  function visibleSessions() {
    const f = state.filters;
    const rows = state.snapshot.sessions.filter((s) =>
      (!state.matchIds || state.matchIds.has(s.id)) &&
      (!f.live || isLive(s)) &&
      (!f.fav || s.favorite) &&
      (!f.expiring || isExpiring(s)) &&
      (!f.project || s.projectKey === f.project));
    return rows.sort(comparators[els.sort.value] || comparators.lastActive);
  }

  // Rendering: list

  function renderFilters() {
    const sessions = state.snapshot.sessions;
    const liveCount = sessions.filter(isLive).length;
    const favCount = sessions.filter((s) => s.favorite).length;
    const expiringCount = sessions.filter(isExpiring).length;
    const chips = [
      [els.live, state.filters.live, liveCount, liveCount > 0],
      [els.fav, state.filters.fav, favCount, true],
      [els.expiring, state.filters.expiring, expiringCount, expiringCount > 0],
    ];
    for (const [chip, on, count, useful] of chips) {
      // A filter that can only empty the list is worse than none, unless it is already on.
      chip.hidden = !useful && !on;
      chip.setAttribute("aria-pressed", String(on));
      chip.querySelector(".chip-count").textContent = count ? String(count) : "";
    }

    const current = state.filters.project;
    const options = [new Option("All projects", "")];
    for (const p of state.snapshot.projects) {
      const cost = formatCost(p.cost, false);
      options.push(new Option(`${p.label} (${p.count})${cost ? ` · ${cost}` : ""}`, p.key));
    }
    if (current && !state.snapshot.projects.some((p) => p.key === current)) state.filters.project = "";
    els.project.replaceChildren(...options);
    els.project.value = state.filters.project;

  }

  function rowElement(s) {
    const li = el("li", "row");
    li.dataset.id = s.id;
    if (s.id === state.selectedId) li.classList.add("selected");

    const main = el("button", "row-main");
    main.type = "button";
    main.tabIndex = -1;

    const line1 = el("div", "line1");
    const dot = el("span", `dot ${s.state}${s.busy ? " busy" : ""}`);
    dot.title = STATE_LABEL[s.state] + (s.busy ? ", working" : "");
    line1.append(dot, el("span", "name", s.name || "(untitled)"), profileBadge(s.profileKey, s.profile));

    const line2 = el("div", "line2");
    const exp = expiry(s);
    // When a transcript is about to be deleted that matters more than when it was last used.
    const when = exp && exp.soon ? el("span", "expires", exp.label) : relativeTime(s.lastActive);
    const meta = [s.project, when, formatCost(s.cost, s.costPartial), s.branch, `${s.messages} msgs`]
      .filter(Boolean);
    meta.forEach((part, i) => line2.append(i ? " · " : "", part));

    const facts = [s.name, s.project, STATE_LABEL[s.state], s.busy ? "working" : null,
      `${s.promptCount} prompts`, s.favorite ? "favorite" : null, s.renamed ? "renamed" : null];
    main.setAttribute("aria-label", facts.filter(Boolean).join(", "));
    main.title = [s.name, s.cwd, `profile: ${s.profile}`,
      s.state === "open" ? "Click to focus its tab" : "Click to resume in a new tab"].filter(Boolean).join("\n");
    main.append(line1);
    if (s.renamed) main.append(claudeNameLine(s.claudeName));
    main.append(line2);

    const actions = el("div", "row-actions");
    const edit = el("button", "edit", "✎");
    edit.type = "button";
    edit.setAttribute("aria-label", "Rename");
    edit.title = "Rename in ccbelt";
    const star = el("button", `star${s.favorite ? " on" : ""}`, s.favorite ? "★" : "☆");
    star.type = "button";
    star.setAttribute("aria-label", "Favorite");
    star.setAttribute("aria-pressed", String(s.favorite));
    star.title = s.favorite ? "Remove from favorites" : "Add to favorites";
    const more = el("button", "more", "⋯");
    more.type = "button";
    more.setAttribute("aria-label", "Details");
    more.title = "Details";
    actions.append(edit, star, more);

    li.append(main, actions);
    return li;
  }

  // Each profile gets a stable color by its position (default profile first).
  function profileBadge(key, label) {
    const index = Math.max(0, state.snapshot.profiles.findIndex((p) => p.key === key));
    const badge = el("span", `profile-badge p${index % 4}`, label || "");
    badge.title = `Claude profile: ${label}`;
    return badge;
  }

  // New session: a folder (known project or typed path) and a profile.

  const OTHER_FOLDER = "__other__";
  let newProfileTouched = false;

  function recentFolders() {
    const latest = new Map();
    for (const s of state.snapshot.sessions) {
      if (!s.projectKey) continue;
      latest.set(s.projectKey, Math.max(latest.get(s.projectKey) || 0, s.lastActive || 0));
    }
    const labels = new Map(state.snapshot.projects.map((p) => [p.key, p.label]));
    return [...latest.entries()].sort((a, b) => b[1] - a[1]).map(([key]) => ({ key, label: labels.get(key) || key }));
  }

  // The profile last used in a folder, else the default profile.
  function profileForFolder(folder) {
    let best = null;
    for (const s of state.snapshot.sessions) {
      if (s.projectKey === folder && (!best || (s.lastActive || 0) > (best.lastActive || 0))) best = s;
    }
    const fallback = state.snapshot.profiles.find((p) => p.default) || state.snapshot.profiles[0];
    return best ? best.profileKey : fallback && fallback.key;
  }

  function selectProfile(key) {
    for (const button of els.newProfile.querySelectorAll("button")) {
      const on = button.dataset.key === key;
      button.classList.toggle("on", on);
      button.setAttribute("aria-checked", String(on));
    }
    els.newProfile.dataset.selected = key || "";
  }

  function syncNewFolder() {
    const other = els.newFolder.value === OTHER_FOLDER;
    els.newPath.hidden = !other;
    if (other) els.newPath.focus();
    else if (!newProfileTouched) selectProfile(profileForFolder(els.newFolder.value));
  }

  function openNewForm() {
    const folders = recentFolders();
    const options = folders.map((f) => {
      const option = new Option(f.label, f.key);
      option.title = f.key;
      return option;
    });
    options.push(new Option("Other folder…", OTHER_FOLDER));
    els.newFolder.replaceChildren(...options);
    const preferred = state.filters.project || (folders[0] && folders[0].key) || OTHER_FOLDER;
    els.newFolder.value = preferred;

    els.newProfile.replaceChildren(...state.snapshot.profiles.map((p, i) => {
      const button = el("button", `seg p${i % 4}`, p.label);
      button.type = "button";
      button.dataset.key = p.key;
      button.setAttribute("role", "radio");
      button.title = p.key;
      return button;
    }));
    newProfileTouched = false;
    selectProfile(profileForFolder(els.newFolder.value));
    els.newPath.value = "";
    els.newForm.hidden = false;
    els.newBtn.setAttribute("aria-expanded", "true");
    syncNewFolder();
    if (els.newFolder.value !== OTHER_FOLDER) els.newFolder.focus();
    document.documentElement.style.setProperty("--bar-height", `${els.bar.offsetHeight}px`);
  }

  function closeNewForm() {
    els.newForm.hidden = true;
    els.newBtn.setAttribute("aria-expanded", "false");
    document.documentElement.style.setProperty("--bar-height", `${els.bar.offsetHeight}px`);
  }

  async function submitNewForm(event) {
    event.preventDefault();
    const other = els.newFolder.value === OTHER_FOLDER;
    const cwd = other ? els.newPath.value.trim() : els.newFolder.value;
    const profile = els.newProfile.dataset.selected;
    if (!cwd) {
      flash("Choose a folder.");
      return;
    }
    try {
      await api("POST", "/api/new", { cwd, profile });
      const label = (state.snapshot.profiles.find((p) => p.key === profile) || {}).label || "";
      closeNewForm();
      flash(`Started a new ${label} session in ${cwd.split("/").filter(Boolean).pop() || cwd}.`, "info");
    } catch (err) {
      flash(err.message);
    }
  }

  function claudeNameLine(name) {
    const line = el("div", "claude-name", `Claude: ${name || "(untitled)"}`);
    line.title = "The name Claude Code itself uses (in /resume, for example)";
    return line;
  }

  // An input for ccbelt's own name, with Claude Code's name shown small underneath.
  // Enter or clicking away saves, Esc cancels, an empty name restores Claude's name.
  function nameEditor(session, onDone) {
    const wrap = el("div", "name-editor");
    const input = el("input", "name-input");
    input.type = "text";
    input.maxLength = 200;
    input.value = session.renamed ? session.name : session.claudeName || "";
    input.placeholder = session.claudeName || "Name";
    input.setAttribute("aria-label", "Name in ccbelt (empty restores Claude's name)");
    input.title = "Enter saves · Esc cancels · empty restores Claude's name";
    wrap.append(input, claudeNameLine(session.claudeName));

    let done = false;
    const finish = async (save) => {
      if (done) return;
      done = true;
      const name = input.value.trim();
      const current = session.renamed ? session.name : session.claudeName;
      const unchanged = name === current || (!name && !session.renamed);
      if (save && !unchanged) {
        try {
          await api("POST", "/api/rename", { session_id: session.id, name });
          flash(name ? "Renamed in ccbelt only; Claude Code keeps its own name." : "Name restored.", "info");
        } catch (err) {
          flash(err.message);
        }
      }
      await onDone();
    };
    input.addEventListener("keydown", (event) => {
      event.stopPropagation();
      if (event.key === "Enter") { event.preventDefault(); finish(true); }
      if (event.key === "Escape") { event.preventDefault(); finish(false); }
    });
    input.addEventListener("blur", () => finish(true));
    input.addEventListener("click", (event) => event.stopPropagation());
    return { element: wrap, focus: () => { input.focus(); input.select(); } };
  }

  function startRowRename(id) {
    if (state.editingId) return;
    const session = state.snapshot.sessions.find((s) => s.id === id);
    const li = els.list.querySelector(`.row[data-id="${CSS.escape(id)}"]`);
    if (!session || !li) return;
    state.editingId = id;
    state.selectedId = id;
    li.classList.add("editing");
    const editor = nameEditor(session, async () => {
      state.editingId = null;
      state.listStale = false;
      renderList();
    });
    const box = el("div", "row-edit");
    box.append(el("span", `dot ${session.state}${session.busy ? " busy" : ""}`), editor.element);
    li.querySelector(".row-main").replaceWith(box);
    editor.focus();
  }

  function renderList() {
    // Never rebuild the list under an open name field; the edit renders once it ends.
    if (state.editingId) {
      state.listStale = true;
      return;
    }
    renderFilters();
    const rows = visibleSessions();
    if (state.selectedId && !rows.some((s) => s.id === state.selectedId)) state.selectedId = null;

    const fragment = document.createDocumentFragment();
    const grouped = els.sort.value === "lastActive";
    let lastGroup = null;
    for (const s of rows) {
      if (grouped) {
        const [key, title] = bucket(s.lastActive);
        if (key !== lastGroup) {
          fragment.append(el("li", "group", title));
          lastGroup = key;
        }
      }
      fragment.append(rowElement(s));
    }
    els.list.replaceChildren(fragment);

    const anyFilter = state.matchIds || Object.values(state.filters).some(Boolean);
    els.empty.hidden = rows.length > 0;
    els.empty.textContent = anyFilter ? "No sessions match." : "No Claude Code sessions found.";

    const total = state.snapshot.sessions.length;
    const open = state.snapshot.sessions.filter((s) => s.state === "open").length;
    const shown = rows.length === total ? `${total} sessions` : `${rows.length} of ${total} sessions`;
    const shownCost = rows.reduce((sum, s) => sum + (s.cost || 0), 0);
    const cost = formatCost(shownCost, rows.some((s) => s.costPartial));
    els.footer.textContent = [shown, open ? `${open} open` : "", cost].filter(Boolean).join(" · ");
    els.footer.title = "Estimated at API list prices; on a Pro/Max plan this reflects usage, not charges.";
    renderBanner();
    document.documentElement.style.setProperty("--bar-height", `${els.bar.offsetHeight}px`);
  }

  function renderBanner() {
    const messages = [...(state.snapshot.warnings || [])];
    let info = false;
    if (state.flash) {
      messages.unshift(state.flash.text);
      info = state.flash.kind === "info" && messages.length === 1;
    }
    els.banner.hidden = messages.length === 0;
    els.banner.classList.toggle("info", info);
    els.banner.textContent = messages.join(" ");
  }

  let flashTimer = null;
  function flash(text, kind = "error") {
    state.flash = { text, kind };
    clearTimeout(flashTimer);
    flashTimer = setTimeout(() => { state.flash = null; renderBanner(); }, kind === "info" ? 4000 : 6000);
    renderBanner();
    if (!els.detailView.hidden) renderDetailFlash();
  }

  // Actions

  async function openSession(id) {
    const li = els.list.querySelector(`.row[data-id="${CSS.escape(id)}"]`);
    if (li) li.classList.add("busy-click");
    try {
      await api("POST", "/api/open", { session_id: id });
    } catch (err) {
      flash(err.message);
    } finally {
      if (li) li.classList.remove("busy-click");
    }
  }

  async function toggleFavorite(id) {
    const session = state.snapshot.sessions.find((s) => s.id === id);
    if (!session) return;
    try {
      await api("POST", "/api/favorite", { session_id: id, value: !session.favorite });
    } catch (err) {
      flash(err.message);
    }
  }

  async function copyCommand(id) {
    try {
      const result = await api("POST", "/api/copy", { session_id: id });
      if (!result.copied) await navigator.clipboard.writeText(result.command);
      flash("Resume command copied.", "info");
    } catch (err) {
      flash(err.message);
    }
  }

  // Search

  let searchTimer = null;
  let searchSeq = 0;
  function scheduleSearch() {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(runSearch, 150);
  }

  async function runSearch() {
    const query = els.search.value.trim();
    state.query = query;
    if (!query) {
      state.matchIds = null;
      renderList();
      return;
    }
    const seq = ++searchSeq;
    try {
      const data = await api("GET", `/api/search?q=${encodeURIComponent(query)}`);
      if (seq !== searchSeq) return;
      state.matchIds = new Set(data.ids);
      renderList();
    } catch (err) {
      flash(err.message);
    }
  }

  // Selection and keyboard

  function moveSelection(delta) {
    const rows = visibleSessions();
    if (!rows.length) return;
    let index = rows.findIndex((s) => s.id === state.selectedId);
    // Clamp rather than wrap: in a long list, wrapping loses your place.
    index = index === -1 ? (delta > 0 ? 0 : rows.length - 1) : Math.min(rows.length - 1, Math.max(0, index + delta));
    state.selectedId = rows[index].id;
    for (const li of els.list.querySelectorAll(".row")) li.classList.toggle("selected", li.dataset.id === state.selectedId);
    const selected = els.list.querySelector(".row.selected");
    if (selected) selected.scrollIntoView({ block: "nearest" });
  }

  function clearFilters() {
    state.filters = { live: false, fav: false, expiring: false, project: "" };
    els.search.value = "";
    state.query = "";
    state.matchIds = null;
    renderList();
  }

  function onListKey(event) {
    const target = event.target;
    const inSearch = target === els.search;
    if (target.tagName === "SELECT") return;
    if (event.key === "n" && !inSearch && target.tagName !== "INPUT" && !event.metaKey && !event.ctrlKey) {
      event.preventDefault();
      openNewForm();
    } else if (event.key === "/" && !inSearch && target.tagName !== "INPUT") {
      event.preventDefault();
      els.search.focus();
      els.search.select();
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      moveSelection(event.key === "ArrowDown" ? 1 : -1);
    } else if (event.key === "Enter" && state.selectedId && (inSearch || target === document.body || target.classList.contains("row-main"))) {
      event.preventDefault();
      openSession(state.selectedId);
    } else if (event.key === "ArrowRight" && state.selectedId && !inSearch) {
      event.preventDefault();
      showDetail(state.selectedId);
    } else if (event.key === "Escape") {
      // One thing per press: the search text, then the selection, then the filters.
      if (inSearch && els.search.value) {
        els.search.value = "";
        runSearch();
      } else if (state.selectedId) {
        state.selectedId = null;
        renderList();
      } else {
        clearFilters();
      }
    }
  }

  // Detail view

  async function showDetail(id) {
    state.listScroll = window.scrollY;
    state.detailId = id;
    state.selectedId = id;
    state.detail = null;
    state.editing = false;
    els.listView.hidden = true;
    els.detailView.hidden = false;
    els.detailBody.replaceChildren(el("p", "note", "Loading…"));
    window.scrollTo(0, 0);
    await loadDetail();
    els.detailBack.focus();
  }

  function hideDetail() {
    state.detailId = null;
    state.detail = null;
    state.editing = false;
    els.detailView.hidden = true;
    els.listView.hidden = false;
    renderList();
    window.scrollTo(0, state.listScroll);
  }

  async function loadDetail() {
    const id = state.detailId;
    if (!id) return;
    try {
      const detail = await api("GET", `/api/session/${encodeURIComponent(id)}`);
      if (state.detailId !== id) return;
      state.detail = detail;
      state.detailStale = false;
      if (!state.editing) renderDetail();
    } catch (err) {
      els.detailBody.replaceChildren(el("p", "note", err.message));
    }
  }

  function renderDetailFlash() {
    const existing = els.detailBody.querySelector(".detail-flash");
    if (existing) existing.remove();
    if (state.flash) {
      const node = el("p", `banner detail-flash${state.flash.kind === "info" ? " info" : ""}`, state.flash.text);
      els.detailBody.prepend(node);
    }
  }

  function fact(dl, label, value) {
    if (value === null || value === undefined || value === "") return;
    dl.append(el("dt", null, label), el("dd", null, String(value)));
  }

  function renderDetail() {
    const d = state.detail;
    if (!d) return;
    els.detailStar.textContent = d.favorite ? "★" : "☆";
    els.detailStar.classList.toggle("on", d.favorite);
    els.detailStar.setAttribute("aria-pressed", String(d.favorite));

    const body = document.createDocumentFragment();

    const titleRow = el("div", "title-row");
    const titleBlock = el("div", "title-block");
    titleBlock.append(el("h2", "title", d.name || "(untitled)"));
    if (d.renamed) titleBlock.append(claudeNameLine(d.claudeName));
    titleRow.append(titleBlock);
    const pencil = el("button", "icon-btn", "✎");
    pencil.type = "button";
    pencil.title = "Rename in ccbelt";
    pencil.setAttribute("aria-label", "Rename");
    pencil.addEventListener("click", startRename);
    titleRow.append(pencil);
    body.append(titleRow);

    const stateLine = el("div", "state-line");
    stateLine.append(el("span", `dot ${d.state}${d.busy ? " busy" : ""}`),
      el("span", null, STATE_LABEL[d.state] + (d.busy ? ", working" : "")));
    body.append(stateLine);

    const actions = el("div", "actions");
    const primary = el("button", "btn primary",
      d.state === "open" ? "Focus tab" : d.state === "elsewhere" ? "Running elsewhere" : "Resume in new tab");
    primary.type = "button";
    primary.disabled = d.state === "elsewhere";
    primary.addEventListener("click", () => openSession(d.id));
    const copy = el("button", "btn", "Copy resume command");
    copy.type = "button";
    copy.disabled = !d.resumeCommand;
    copy.addEventListener("click", () => copyCommand(d.id));
    actions.append(primary, copy);
    body.append(actions);

    if (d.summary) {
      body.append(el("h3", "section", "Summary"), el("p", "summary", d.summary),
        el("p", "source", SOURCE_LABEL[d.summarySource] || ""));
    }

    body.append(el("h3", "section", "Details"));
    const dl = el("dl", "facts");
    fact(dl, "Project", d.project);
    fact(dl, "Folder", d.cwd);
    fact(dl, "Branch", d.branch);
    fact(dl, "Profile", `${d.profile} (${d.configDir})`);
    fact(dl, "Started", formatDate(d.startedAt));
    fact(dl, "Last active", formatDate(d.lastActive));
    if (d.startedAt && d.lastActive) fact(dl, "Span", formatDuration(d.lastActive - d.startedAt));
    fact(dl, "Prompts", d.promptCount);
    fact(dl, "Replies", d.replies);
    fact(dl, "Claude Code", (d.versions || []).join(", "));
    const exp = expiry(d);
    if (exp) fact(dl, "Transcript", exp.label);
    body.append(dl);

    const usage = d.usage;
    if (usage && usage.models.length) {
      body.append(el("h3", "section", "Usage"));
      const fromSubagents = usage.subagentCost >= 0.01
        ? ` (incl. ${formatCost(usage.subagentCost, false)} from subagents)` : "";
      body.append(el("p", "cost-total", `${formatCost(usage.cost, usage.partial)} estimated${fromSubagents}`));
      const list = el("ul", "usage-models");
      for (const m of usage.models) {
        const li = el("li");
        const head = el("div", "usage-head");
        head.append(el("span", null, m.label), el("span", null, m.priced ? formatCost(m.cost, false) : "no price"));
        const tokens = [`in ${formatTokens(m.input)}`, `cache write ${formatTokens(m.cacheWrite)}`,
          `cache read ${formatTokens(m.cacheRead)}`, `out ${formatTokens(m.output)}`];
        li.append(head, el("div", "usage-tokens", tokens.join(" · ")));
        list.append(li);
      }
      body.append(list);
      body.append(el("p", "source",
        `API list prices as of ${usage.pricesAsOf}. On a Pro/Max plan this reflects usage, not charges.`));
    }

    if (d.prompts && d.prompts.length) {
      body.append(el("h3", "section", `Prompts (${d.prompts.length})`));
      const list = el("ol", "prompts");
      for (const p of d.prompts) {
        const li = el("li");
        if (p.at) li.append(el("span", "prompt-time", formatDate(p.at)));
        li.append(el("span", "prompt-text", p.text.replace(/\n\s*\n+/g, "\n")));
        li.title = "Click to expand";
        li.addEventListener("click", () => li.classList.toggle("expanded"));
        list.append(li);
      }
      body.append(list);
    }

    els.detailBody.replaceChildren(body);
    renderDetailFlash();
  }

  function startRename() {
    const d = state.detail;
    if (!d || state.editing) return;
    state.editing = true;
    const editor = nameEditor(d, async () => {
      state.editing = false;
      // A refresh held back during the edit runs now.
      await loadDetail();
      renderDetail();
    });
    els.detailBody.querySelector(".title-block").replaceWith(editor.element);
    editor.focus();
  }

  function onDetailKey(event) {
    if (state.editing) return;
    const tag = event.target.tagName;
    if (event.key === "Escape" || (event.key === "ArrowLeft" && tag !== "INPUT")) {
      event.preventDefault();
      hideDetail();
    } else if (event.key === "Enter" && tag !== "BUTTON" && state.detail && state.detail.state !== "elsewhere") {
      event.preventDefault();
      openSession(state.detail.id);
    }
  }

  // Wiring

  try {
    const saved = localStorage.getItem(SORT_KEY);
    if (saved && [...els.sort.options].some((o) => o.value === saved)) els.sort.value = saved;
  } catch (_) { /* storage may be unavailable; the default sort is fine */ }

  els.sort.addEventListener("change", () => {
    try { localStorage.setItem(SORT_KEY, els.sort.value); } catch (_) { /* ignore */ }
    renderList();
  });
  els.search.addEventListener("input", scheduleSearch);
  for (const [chip, key] of [[els.live, "live"], [els.fav, "fav"], [els.expiring, "expiring"]]) {
    chip.addEventListener("click", () => { state.filters[key] = !state.filters[key]; renderList(); });
  }
  els.project.addEventListener("change", () => { state.filters.project = els.project.value; renderList(); });
  els.newBtn.addEventListener("click", () => (els.newForm.hidden ? openNewForm() : closeNewForm()));
  els.newCancel.addEventListener("click", closeNewForm);
  els.newFolder.addEventListener("change", syncNewFolder);
  els.newForm.addEventListener("submit", submitNewForm);
  els.newProfile.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-key]");
    if (!button) return;
    newProfileTouched = true;
    selectProfile(button.dataset.key);
  });
  els.newForm.addEventListener("keydown", (event) => {
    // The form handles its own keys; list shortcuts must not fire while it's in use.
    event.stopPropagation();
    if (event.key === "Escape") {
      event.preventDefault();
      closeNewForm();
      els.newBtn.focus();
    }
  });

  els.list.addEventListener("click", (event) => {
    const li = event.target.closest(".row");
    if (!li) return;
    const id = li.dataset.id;
    state.selectedId = id;
    if (event.target.closest(".edit")) startRowRename(id);
    else if (event.target.closest(".star")) toggleFavorite(id);
    else if (event.target.closest(".more")) showDetail(id);
    else if (event.target.closest(".row-main") && !li.classList.contains("busy-click") && !state.editingId) {
      openSession(id);
    }
  });

  els.detailBack.addEventListener("click", hideDetail);
  els.detailStar.addEventListener("click", () => state.detail && toggleFavorite(state.detail.id));

  document.addEventListener("keydown", (event) => {
    if (els.detailView.hidden) onListKey(event);
    else onDetailKey(event);
  });
  window.addEventListener("resize", () => {
    document.documentElement.style.setProperty("--bar-height", `${els.bar.offsetHeight}px`);
  });

  function onSnapshot(snapshot) {
    const previous = state.detailId && state.snapshot.sessions.find((s) => s.id === state.detailId);
    state.snapshot = snapshot;
    renderList();
    if (state.query) runSearch();
    if (state.detailId) {
      const current = snapshot.sessions.find((s) => s.id === state.detailId);
      if (JSON.stringify(previous) !== JSON.stringify(current)) {
        // Never rebuild the detail view under an open rename field; refetch once the edit ends.
        if (state.editing) state.detailStale = true;
        else loadDetail();
      }
    }
  }

  function connect() {
    const source = new EventSource(`/api/events?t=${encodeURIComponent(token)}`);
    source.addEventListener("snapshot", (event) => onSnapshot(JSON.parse(event.data)));
    source.onerror = () => flash("Lost connection to ccbelt; retrying…");
  }

  setInterval(() => { if (els.detailView.hidden) renderList(); }, 60 * 1000);
  connect();
})();
