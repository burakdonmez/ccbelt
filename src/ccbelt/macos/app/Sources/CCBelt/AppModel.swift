import AppKit
import Foundation
import Observation

enum SortKey: String, CaseIterable, Identifiable {
    case lastActive, project, name, messages, cost
    var id: String { rawValue }
    var label: String {
        switch self {
        case .lastActive: "Last active"
        case .project: "Project"
        case .name: "Name"
        case .messages: "Messages"
        case .cost: "Cost"
        }
    }
}

enum Route: Equatable {
    case list
    case detail(String)
    case newSession
    case settings
}

struct Flash: Equatable {
    let text: String
    let isError: Bool
}

struct ListSection: Identifiable {
    let id: String
    let title: String?
    let sessions: [Session]
}

@MainActor
@Observable
final class AppModel {
    enum Phase: Equatable {
        case starting
        case ready
        case down(String)
    }

    private static let sortDefaultsKey = "sort"

    var phase: Phase = .starting
    var snapshot = Snapshot()
    var settings: TerminalSettings?
    var route: Route = .list

    var query = "" {
        didSet { if query != oldValue { scheduleSearch() } }
    }
    var matchIds: Set<String>?
    var filterLive = false
    var filterFav = false
    var filterExpiring = false
    var filterProject = ""
    var sort: SortKey = SortKey(rawValue: UserDefaults.standard.string(forKey: AppModel.sortDefaultsKey) ?? "")
        ?? .lastActive {
        didSet { UserDefaults.standard.set(sort.rawValue, forKey: Self.sortDefaultsKey) }
    }

    var selectedId: String?
    var editingId: String?
    var openingId: String?
    var flash: Flash?
    var detail: Detail?
    var detailError: String?

    @ObservationIgnored private var api: API?
    @ObservationIgnored private let backend = Backend()
    @ObservationIgnored private var eventsTask: Task<Void, Never>?
    @ObservationIgnored private var searchTask: Task<Void, Never>?
    @ObservationIgnored private var flashTask: Task<Void, Never>?

    // Lifecycle

    func start() {
        backend.onEvent = { [weak self] event in self?.backendEvent(event) }
        backend.start()
    }

    func retry() {
        phase = .starting
        backend.start()
    }

    func quit() {
        backend.stop()
        NSApp.terminate(nil)
    }

    private func backendEvent(_ event: Backend.Event) {
        switch event {
        case .ready(let api):
            self.api = api
            phase = .ready
            listen(api)
            Task { await loadSettings() }
        case .down(let message):
            api = nil
            eventsTask?.cancel()
            phase = .down(message)
        }
    }

    /// Follow the backend's snapshots; reconnect while it is the current backend.
    private func listen(_ api: API) {
        eventsTask?.cancel()
        eventsTask = Task { [weak self] in
            while !Task.isCancelled {
                do {
                    try await api.events { snapshot in self?.received(snapshot) }
                } catch {}
                try? await Task.sleep(for: .seconds(1))
            }
        }
    }

    private func received(_ snapshot: Snapshot) {
        guard snapshot != self.snapshot else { return }
        self.snapshot = snapshot
        if !filterProject.isEmpty && !snapshot.projects.contains(where: { $0.key == filterProject }) {
            filterProject = ""
        }
        if case .detail(let id) = route, editingId == nil {
            Task { await loadDetail(id) }
        }
    }

    // What the list shows

    var openCount: Int { snapshot.sessions.filter(\.isOpen).count }
    var liveCount: Int { snapshot.sessions.filter(\.isLive).count }
    var favCount: Int { snapshot.sessions.filter(\.favorite).count }
    var expiringCount: Int { snapshot.sessions.filter(isExpiring).count }
    var anyFilter: Bool {
        matchIds != nil || filterLive || filterFav || filterExpiring || !filterProject.isEmpty
    }

    func isExpiring(_ session: Session) -> Bool {
        Format.expiry(session.expiresAt, warningDays: snapshot.warningDays)?.soon ?? false
    }

    var visibleSessions: [Session] {
        let rows = snapshot.sessions.filter { s in
            (matchIds?.contains(s.id) ?? true)
                && (!filterLive || s.isLive)
                && (!filterFav || s.favorite)
                && (!filterExpiring || isExpiring(s))
                && (filterProject.isEmpty || s.projectKey == filterProject)
        }
        return rows.sorted(by: comparator)
    }

    var sections: [ListSection] {
        let rows = visibleSessions
        guard sort == .lastActive else { return [ListSection(id: "all", title: nil, sessions: rows)] }
        var sections: [ListSection] = []
        var current: (key: String, title: String, rows: [Session])?
        for row in rows {
            let (key, title) = Format.bucket(row.lastActive)
            if current?.key != key {
                if let done = current { sections.append(ListSection(id: done.key, title: done.title, sessions: done.rows)) }
                current = (key, title, [])
            }
            current?.rows.append(row)
        }
        if let done = current { sections.append(ListSection(id: done.key, title: done.title, sessions: done.rows)) }
        return sections
    }

    var footer: String {
        let rows = visibleSessions
        let total = snapshot.sessions.count
        let shown = rows.count == total ? "\(total) sessions" : "\(rows.count) of \(total) sessions"
        let cost = Format.cost(rows.reduce(0) { $0 + $1.cost }, partial: rows.contains(where: \.costPartial))
        return [shown, openCount > 0 ? "\(openCount) open" : "", cost].filter { !$0.isEmpty }.joined(separator: " · ")
    }

    private func comparator(_ a: Session, _ b: Session) -> Bool {
        func byActive() -> Bool { (a.lastActive ?? 0) > (b.lastActive ?? 0) }
        func text(_ x: String, _ y: String) -> Bool {
            let order = x.localizedStandardCompare(y)
            return order == .orderedSame ? byActive() : order == .orderedAscending
        }
        switch sort {
        case .lastActive: return byActive()
        case .project: return text(a.project, b.project)
        case .name: return text(a.name, b.name)
        case .messages: return a.messages == b.messages ? byActive() : a.messages > b.messages
        case .cost: return a.cost == b.cost ? byActive() : a.cost > b.cost
        }
    }

    /// Each profile keeps a color by its position (default profile first).
    func profileIndex(_ key: String) -> Int {
        max(0, snapshot.profiles.firstIndex(where: { $0.key == key }) ?? 0)
    }

    func clearFilters() {
        filterLive = false
        filterFav = false
        filterExpiring = false
        filterProject = ""
        query = ""
        matchIds = nil
    }

    // Search

    private func scheduleSearch() {
        searchTask?.cancel()
        let text = query.trimmingCharacters(in: .whitespaces)
        guard !text.isEmpty else {
            matchIds = nil
            return
        }
        searchTask = Task {
            try? await Task.sleep(for: .milliseconds(150))
            guard !Task.isCancelled, let api else { return }
            do {
                let result: SearchResult = try await api.get("api/search", query: [URLQueryItem(name: "q", value: text)])
                if !Task.isCancelled { matchIds = Set(result.ids) }
            } catch {
                show(error)
            }
        }
    }

    // Keyboard selection: clamps rather than wraps, so a long list never loses your place.

    func moveSelection(_ delta: Int) {
        let rows = visibleSessions
        guard !rows.isEmpty else { return }
        guard let index = rows.firstIndex(where: { $0.id == selectedId }) else {
            selectedId = delta > 0 ? rows.first?.id : rows.last?.id
            return
        }
        selectedId = rows[min(rows.count - 1, max(0, index + delta))].id
    }

    /// One thing per press: the search text, then the selection, then the filters.
    func escape() {
        if !query.isEmpty { query = "" }
        else if selectedId != nil { selectedId = nil }
        else { clearFilters() }
    }

    // Actions

    func open(_ id: String) {
        guard let api, openingId == nil else { return }
        openingId = id
        Task {
            defer { openingId = nil }
            do {
                try await api.post("api/open", ["session_id": .string(id)])
            } catch {
                show(error)
            }
        }
    }

    func toggleFavorite(_ id: String) {
        guard let api else { return }
        let current = snapshot.sessions.first(where: { $0.id == id })?.favorite ?? detail?.favorite ?? false
        Task {
            do {
                try await api.post("api/favorite", ["session_id": .string(id), "value": .bool(!current)])
                if case .detail(id) = route { await loadDetail(id) }
            } catch {
                show(error)
            }
        }
    }

    func copyResumeCommand(_ id: String) {
        guard let api else { return }
        Task {
            do {
                let result: Copied = try await api.post("api/copy", ["session_id": .string(id)])
                if !result.copied {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(result.command, forType: .string)
                }
                show("Resume command copied.")
            } catch {
                show(error)
            }
        }
    }

    /// An empty name restores Claude's own name.
    func rename(_ id: String, to name: String, current: String, renamed: Bool) {
        let name = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let api, name != current, !(name.isEmpty && !renamed) else { return }
        Task {
            do {
                try await api.post("api/rename", ["session_id": .string(id), "name": .string(name)])
                show(name.isEmpty ? "Name restored." : "Renamed in ccbelt only; Claude Code keeps its own name.")
                if case .detail(id) = route { await loadDetail(id) }
            } catch {
                show(error)
            }
        }
    }

    func newSession(folder: String, profile: String) async -> Bool {
        guard let api else { return false }
        do {
            let result: Started = try await api.post("api/new", ["cwd": .string(folder), "profile": .string(profile)])
            let label = snapshot.profiles.first(where: { $0.key == profile })?.label ?? ""
            let name = URL(fileURLWithPath: result.cwd).lastPathComponent
            show("Started a new \(label) session in \(name).")
            return true
        } catch {
            show(error)
            return false
        }
    }

    // Detail

    func showDetail(_ id: String) {
        selectedId = id
        detail = nil
        detailError = nil
        route = .detail(id)
        Task { await loadDetail(id) }
    }

    func loadDetail(_ id: String) async {
        guard let api else { return }
        do {
            let detail: Detail = try await api.get("api/session/\(id)")
            if case .detail(id) = route { self.detail = detail }
        } catch {
            if case .detail(id) = route { detailError = error.localizedDescription }
        }
    }

    // Terminal choice

    func loadSettings() async {
        guard let api else { return }
        do {
            settings = try await api.get("api/settings")
        } catch {
            show(error)
        }
    }

    func chooseTerminal(_ key: String) {
        guard let api else { return }
        Task {
            do {
                settings = try await api.post("api/settings", ["terminal": .string(key)])
                if key == "terminal" { Permissions.requestAccessibility() }
            } catch {
                show(error)
            }
        }
    }

    // Messages

    func show(_ error: Error) {
        show(error.localizedDescription, isError: true)
    }

    func show(_ text: String, isError: Bool = false) {
        flash = Flash(text: text, isError: isError)
        flashTask?.cancel()
        flashTask = Task {
            try? await Task.sleep(for: .seconds(isError ? 6 : 4))
            if !Task.isCancelled { flash = nil }
        }
    }

    /// The folders sessions ran in, most recent first, for the new-session form.
    var recentFolders: [(key: String, label: String)] {
        var latest: [String: Double] = [:]
        for s in snapshot.sessions {
            guard let key = s.projectKey else { continue }
            latest[key] = max(latest[key] ?? 0, s.lastActive ?? 0)
        }
        let labels = Dictionary(snapshot.projects.map { ($0.key, $0.label) }, uniquingKeysWith: { a, _ in a })
        return latest.sorted { $0.value > $1.value }.map { (key: $0.key, label: labels[$0.key] ?? $0.key) }
    }

    /// The profile last used in a folder, else the default profile.
    func profileForFolder(_ folder: String) -> String? {
        let best = snapshot.sessions
            .filter { $0.projectKey == folder }
            .max { ($0.lastActive ?? 0) < ($1.lastActive ?? 0) }
        return best?.profileKey ?? (snapshot.profiles.first(where: \.isDefault) ?? snapshot.profiles.first)?.key
    }
}
