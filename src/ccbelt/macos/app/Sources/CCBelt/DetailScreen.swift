import SwiftUI

struct DetailScreen: View {
    @Bindable var model: AppModel
    let id: String
    @State private var editing = false
    @State private var draft = ""
    @State private var expanded: Set<Int> = []
    @FocusState private var nameFocused: Bool

    var body: some View {
        VStack(spacing: 0) {
            ScreenHeader(title: "Session", backDisabled: editing, back: { model.route = .list }) {
                if let detail = current {
                    IconButton(
                        symbol: detail.favorite ? "star.fill" : "star",
                        help: detail.favorite ? "Remove from favorites" : "Add to favorites",
                        tint: detail.favorite ? .yellow : .secondary
                    ) { model.toggleFavorite(detail.id) }
                }
            }
            Divider()
            if let flash = model.flash {
                Banner(text: flash.text, isError: flash.isError)
            }
            if let detail = current {
                ScrollView {
                    content(detail)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(12)
                }
            } else if let error = model.detailError {
                Text(error).foregroundStyle(.secondary).frame(maxHeight: .infinity)
            } else {
                ProgressView().frame(maxHeight: .infinity)
            }
        }
    }

    private var current: Detail? {
        model.detail?.id == id ? model.detail : nil
    }

    @ViewBuilder
    private func content(_ d: Detail) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            title(d)
            HStack(spacing: 6) {
                StateDot(state: d.state, busy: d.busy)
                Text(Format.stateLabel[d.state, default: ""] + (d.busy ? ", working" : ""))
            }
            .font(.callout)
            .foregroundStyle(.secondary)
            HStack {
                Button(d.state == "open" ? "Focus tab" : d.state == "elsewhere" ? "Running elsewhere" : "Resume in new tab") {
                    model.open(d.id)
                }
                .buttonStyle(.borderedProminent)
                .disabled(d.state == "elsewhere" || model.openingId != nil)
                Button("Copy resume command") { model.copyResumeCommand(d.id) }
                    .disabled(d.resumeCommand == nil)
            }

            if let summary = d.summary, !summary.isEmpty {
                SectionTitle(text: "Summary")
                Text(summary).textSelection(.enabled)
                if let source = Format.summarySource[d.summarySource] {
                    Text(source).font(.caption).foregroundStyle(.secondary)
                }
            }

            SectionTitle(text: "Details")
            Grid(alignment: .leadingFirstTextBaseline, horizontalSpacing: 10, verticalSpacing: 4) {
                ForEach(facts(d)) { fact in
                    GridRow {
                        Text(fact.label).foregroundStyle(.secondary)
                        Text(fact.value).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
            .font(.callout)

            if !d.usage.models.isEmpty {
                usage(d.usage)
            }

            if !d.prompts.isEmpty {
                SectionTitle(text: "Prompts (\(d.prompts.count))")
                ForEach(Array(d.prompts.enumerated()), id: \.offset) { index, prompt in
                    VStack(alignment: .leading, spacing: 2) {
                        if let at = prompt.at {
                            Text(Format.date(at)).font(.caption2).foregroundStyle(.secondary)
                        }
                        Text(prompt.text.replacingOccurrences(of: "\n\\s*\n+", with: "\n", options: .regularExpression))
                            .font(.callout)
                            .lineLimit(expanded.contains(index) ? nil : 3)
                            .textSelection(.enabled)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(8)
                    .background(RoundedRectangle(cornerRadius: 6).fill(Color.secondary.opacity(0.08)))
                    .contentShape(Rectangle())
                    .onTapGesture {
                        if expanded.contains(index) { expanded.remove(index) } else { expanded.insert(index) }
                    }
                    .help("Click to expand")
                }
            }
        }
    }

    @ViewBuilder
    private func title(_ d: Detail) -> some View {
        HStack(alignment: .top) {
            VStack(alignment: .leading, spacing: 2) {
                if editing {
                    TextField(d.claudeName, text: $draft)
                        .textFieldStyle(.roundedBorder)
                        .focused($nameFocused)
                        .onAppear { nameFocused = true }
                        .onSubmit { finishRename(d, save: true) }
                        .onExitCommand { finishRename(d, save: false) }
                        .onChange(of: nameFocused) { _, focused in
                            if !focused { finishRename(d, save: true) }
                        }
                } else {
                    Text(d.name.isEmpty ? "(untitled)" : d.name)
                        .font(.title3.weight(.semibold))
                        .textSelection(.enabled)
                }
                if d.renamed || editing {
                    Text("Claude: \(d.claudeName.isEmpty ? "(untitled)" : d.claudeName)")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            Spacer()
            if !editing {
                IconButton(symbol: "pencil", help: "Rename in ccbelt") {
                    draft = d.renamed ? d.name : d.claudeName
                    editing = true
                }
            }
        }
    }

    private func finishRename(_ d: Detail, save: Bool) {
        guard editing else { return }
        editing = false
        if save {
            model.rename(d.id, to: draft, current: d.renamed ? d.name : d.claudeName, renamed: d.renamed)
        }
    }

    private struct Fact: Identifiable {
        let label: String
        let value: String
        var id: String { label }
    }

    private func facts(_ d: Detail) -> [Fact] {
        var rows: [(String, String?)] = [
            ("Project", d.project),
            ("Folder", d.cwd.map(Format.tildify)),
            ("Branch", d.branch),
            ("Profile", "\(d.profile) (\(Format.tildify(d.configDir)))"),
            ("Started", Format.date(d.startedAt)),
            ("Last active", Format.date(d.lastActive)),
        ]
        if let started = d.startedAt, let last = d.lastActive {
            rows.append(("Span", Format.duration(last - started)))
        }
        rows.append(("Prompts", String(d.promptCount)))
        rows.append(("Replies", String(d.replies)))
        rows.append(("Claude Code", d.versions.joined(separator: ", ")))
        if let expiry = Format.expiry(d.expiresAt, warningDays: model.snapshot.warningDays) {
            rows.append(("Transcript", expiry.label))
        }
        return rows.compactMap { row in
            guard let value = row.1, !value.isEmpty else { return nil }
            return Fact(label: row.0, value: value)
        }
    }

    @ViewBuilder
    private func usage(_ usage: Usage) -> some View {
        SectionTitle(text: "Usage")
        let fromSubagents = usage.subagentCost >= 0.01
            ? " (incl. \(Format.cost(usage.subagentCost, partial: false)) from subagents)" : ""
        Text("\(Format.cost(usage.cost, partial: usage.partial)) estimated\(fromSubagents)")
            .font(.callout.weight(.medium))
        ForEach(usage.models) { m in
            VStack(alignment: .leading, spacing: 1) {
                HStack {
                    Text(m.label)
                    Spacer()
                    Text(m.priced ? Format.cost(m.cost, partial: false) : "no price").foregroundStyle(.secondary)
                }
                .font(.callout)
                Text([
                    "in \(Format.tokens(m.input))",
                    "cache write \(Format.tokens(m.cacheWrite))",
                    "cache read \(Format.tokens(m.cacheRead))",
                    "out \(Format.tokens(m.output))",
                ].joined(separator: " · "))
                .font(.caption)
                .foregroundStyle(.secondary)
            }
        }
        Text("API list prices as of \(usage.pricesAsOf). On a Pro/Max plan this reflects usage, not charges.")
            .font(.caption)
            .foregroundStyle(.secondary)
    }
}
