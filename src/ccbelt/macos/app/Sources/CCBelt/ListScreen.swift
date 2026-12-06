import SwiftUI

struct ListScreen: View {
    @Bindable var model: AppModel
    @FocusState private var searchFocused: Bool

    var body: some View {
        VStack(spacing: 0) {
            header
            filterBar
            Divider()
            banners
            list
            Divider()
            Text(model.footer)
                .font(.caption)
                .foregroundStyle(.secondary)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, 10)
                .padding(.vertical, 6)
                .help("Estimated at API list prices; on a Pro/Max plan this reflects usage, not charges.")
        }
        .background(shortcuts)
        .onAppear { searchFocused = true }
    }

    private var header: some View {
        HStack(spacing: 6) {
            HStack(spacing: 5) {
                Image(systemName: "magnifyingglass").foregroundStyle(.secondary)
                TextField("Search prompts, replies, names", text: $model.query)
                    .textFieldStyle(.plain)
                    .focused($searchFocused)
                    .onSubmit { if let id = model.selectedId { model.open(id) } }
                    .onKeyPress(.downArrow) {
                        model.moveSelection(1)
                        return .handled
                    }
                    .onKeyPress(.upArrow) {
                        model.moveSelection(-1)
                        return .handled
                    }
                    .onExitCommand { model.escape() }
                if !model.query.isEmpty {
                    IconButton(symbol: "xmark.circle.fill", help: "Clear the search") { model.query = "" }
                }
            }
            .padding(.horizontal, 7)
            .padding(.vertical, 4)
            .background(RoundedRectangle(cornerRadius: 7).fill(Color.secondary.opacity(0.1)))
            IconButton(symbol: "plus", help: "New session (⌘N)", tint: .primary) { model.route = .newSession }
                .keyboardShortcut("n")
            IconButton(symbol: "gearshape", help: "Settings (⌘,)", tint: .primary) { model.route = .settings }
                .keyboardShortcut(",")
        }
        .padding(.horizontal, 10)
        .padding(.top, 10)
        .padding(.bottom, 6)
    }

    private var filterBar: some View {
        HStack(spacing: 6) {
            // A filter that can only empty the list is worse than none, unless it is already on.
            if model.liveCount > 0 || model.filterLive {
                Chip(title: "Running", count: model.liveCount, isOn: $model.filterLive)
            }
            Chip(title: "Favorites", count: model.favCount, isOn: $model.filterFav)
            if model.expiringCount > 0 || model.filterExpiring {
                Chip(title: "Expiring", count: model.expiringCount, isOn: $model.filterExpiring)
            }
            Spacer(minLength: 4)
            Picker("Project", selection: $model.filterProject) {
                Text("All projects").tag("")
                ForEach(model.snapshot.projects) { project in
                    Text(projectTitle(project)).tag(project.key)
                }
            }
            .labelsHidden()
            .frame(maxWidth: 150)
            Menu {
                Picker("Sort by", selection: $model.sort) {
                    ForEach(SortKey.allCases) { key in
                        Text(key.label).tag(key)
                    }
                }
                .pickerStyle(.inline)
            } label: {
                Image(systemName: "arrow.up.arrow.down")
            }
            .menuStyle(.borderlessButton)
            .menuIndicator(.hidden)
            .fixedSize()
            .help("Sort: \(model.sort.label)")
        }
        .padding(.horizontal, 10)
        .padding(.bottom, 8)
    }

    @ViewBuilder
    private var banners: some View {
        if let flash = model.flash {
            Banner(text: flash.text, isError: flash.isError)
        }
        ForEach(model.snapshot.warnings, id: \.self) { warning in
            Banner(text: warning, isError: true)
        }
    }

    private var list: some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 0, pinnedViews: [.sectionHeaders]) {
                    ForEach(model.sections) { section in
                        SwiftUI.Section {
                            ForEach(section.sessions) { session in
                                SessionRow(model: model, session: session).id(session.id)
                            }
                        } header: {
                            if let title = section.title {
                                Text(title)
                                    .font(.caption.weight(.semibold))
                                    .foregroundStyle(.secondary)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                    .padding(.horizontal, 10)
                                    .padding(.vertical, 4)
                                    .background(.bar)
                            }
                        }
                    }
                }
            }
            .overlay {
                if model.visibleSessions.isEmpty {
                    Text(model.anyFilter ? "No sessions match." : "No Claude Code sessions found.")
                        .foregroundStyle(.secondary)
                }
            }
            .onChange(of: model.selectedId) { _, id in
                if let id { proxy.scrollTo(id) }
            }
        }
    }

    /// Keyboard shortcuts for the selected row, active wherever focus is.
    private var shortcuts: some View {
        Group {
            Button("Details") { if let id = model.selectedId { model.showDetail(id) } }
                .keyboardShortcut("i")
            Button("Favorite") { if let id = model.selectedId { model.toggleFavorite(id) } }
                .keyboardShortcut("d")
            Button("Rename") { if let id = model.selectedId { model.editingId = id } }
                .keyboardShortcut("r")
            Button("Search") { searchFocused = true }
                .keyboardShortcut("f")
        }
        .opacity(0)
        .frame(width: 0, height: 0)
        .accessibilityHidden(true)
    }

    private func projectTitle(_ project: Project) -> String {
        let cost = Format.cost(project.cost, partial: false)
        return "\(project.label) (\(project.count))" + (cost.isEmpty ? "" : " · \(cost)")
    }
}

struct SessionRow: View {
    let model: AppModel
    let session: Session
    @State private var hovering = false
    @State private var draft = ""
    @FocusState private var nameFocused: Bool

    private var editing: Bool { model.editingId == session.id }
    private var selected: Bool { model.selectedId == session.id }

    var body: some View {
        HStack(alignment: .top, spacing: 8) {
            StateDot(state: session.state, busy: session.busy).padding(.top, 4)
            VStack(alignment: .leading, spacing: 2) {
                if editing {
                    editor
                } else {
                    HStack(spacing: 6) {
                        Text(session.name.isEmpty ? "(untitled)" : session.name)
                            .lineLimit(1)
                            .truncationMode(.tail)
                        ProfileBadge(label: session.profile, index: model.profileIndex(session.profileKey))
                    }
                }
                if session.renamed || editing {
                    Text("Claude: \(session.claudeName.isEmpty ? "(untitled)" : session.claudeName)")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                        .help("The name Claude Code itself uses (in /resume, for example)")
                }
                metaLine
            }
            Spacer(minLength: 4)
            actions
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 6)
        .background(selected ? Color.accentColor.opacity(0.14) : hovering ? Color.secondary.opacity(0.08) : .clear)
        .contentShape(Rectangle())
        .onTapGesture {
            guard !editing else { return }
            model.selectedId = session.id
            model.open(session.id)
        }
        .onHover { hovering = $0 }
        .opacity(model.openingId == session.id ? 0.6 : 1)
        .help(tooltip)
        .contextMenu { menu }
        .onChange(of: model.editingId) { _, id in
            if id == session.id { draft = session.renamed ? session.name : session.claudeName }
        }
    }

    private var metaLine: some View {
        let expiry = Format.expiry(session.expiresAt, warningDays: model.snapshot.warningDays)
        var parts: [Text] = []
        if !session.project.isEmpty { parts.append(Text(session.project)) }
        // When a transcript is about to be deleted that matters more than when it was last used.
        if let expiry, expiry.soon {
            parts.append(Text(expiry.label).foregroundColor(.orange))
        } else {
            parts.append(Text(Format.relativeTime(session.lastActive)))
        }
        let cost = Format.cost(session.cost, partial: session.costPartial)
        if !cost.isEmpty { parts.append(Text(cost)) }
        if let branch = session.branch, !branch.isEmpty { parts.append(Text(branch)) }
        parts.append(Text("\(session.messages) msgs"))
        let line = parts.dropFirst().reduce(parts[0]) { $0 + Text(" · ") + $1 }
        return line.font(.caption).foregroundStyle(.secondary).lineLimit(1)
    }

    @ViewBuilder
    private var actions: some View {
        HStack(spacing: 0) {
            if hovering || selected {
                IconButton(symbol: "pencil", help: "Rename in ccbelt (⌘R)") { model.editingId = session.id }
                IconButton(symbol: "info.circle", help: "Details (⌘I)") { model.showDetail(session.id) }
            }
            if hovering || selected || session.favorite {
                IconButton(
                    symbol: session.favorite ? "star.fill" : "star",
                    help: session.favorite ? "Remove from favorites (⌘D)" : "Add to favorites (⌘D)",
                    tint: session.favorite ? .yellow : .secondary
                ) { model.toggleFavorite(session.id) }
            }
        }
    }

    /// Enter or clicking away saves, Esc cancels, an empty name restores Claude's name.
    private var editor: some View {
        TextField(session.claudeName, text: $draft)
            .textFieldStyle(.roundedBorder)
            .focused($nameFocused)
            .onAppear {
                draft = session.renamed ? session.name : session.claudeName
                nameFocused = true
            }
            .onSubmit { finish(save: true) }
            .onExitCommand { finish(save: false) }
            .onChange(of: nameFocused) { _, focused in
                if !focused { finish(save: true) }
            }
            .help("Enter saves · Esc cancels · empty restores Claude's name")
    }

    private func finish(save: Bool) {
        guard editing else { return }
        model.editingId = nil
        if save {
            model.rename(session.id, to: draft, current: session.renamed ? session.name : session.claudeName,
                         renamed: session.renamed)
        }
    }

    @ViewBuilder
    private var menu: some View {
        Button(session.isOpen ? "Focus tab" : "Resume in a new tab") { model.open(session.id) }
            .disabled(session.state == "elsewhere")
        Button("Details") { model.showDetail(session.id) }
        Button("Rename…") { model.editingId = session.id }
        Button(session.favorite ? "Remove from favorites" : "Add to favorites") { model.toggleFavorite(session.id) }
        Divider()
        Button("Copy resume command") { model.copyResumeCommand(session.id) }
            .disabled(session.cwd == nil)
    }

    private var tooltip: String {
        var lines = [session.name]
        if let cwd = session.cwd { lines.append(Format.tildify(cwd)) }
        lines.append("profile: \(session.profile)")
        lines.append(session.isOpen ? "Click to focus its tab" : "Click to resume in a new tab")
        return lines.joined(separator: "\n")
    }
}
