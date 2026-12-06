import AppKit
import SwiftUI

struct PanelView: View {
    @Bindable var model: AppModel

    var body: some View {
        content.frame(width: 420, height: 580)
    }

    @ViewBuilder
    private var content: some View {
        switch model.phase {
        case .starting:
            VStack(spacing: 10) {
                ProgressView()
                Text("Starting ccbelt…").foregroundStyle(.secondary)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        case .down(let message):
            DownView(model: model, message: message)
        case .ready:
            if let settings = model.settings, !settings.chosen {
                TerminalChooser(model: model, settings: settings)
            } else {
                switch model.route {
                case .list: ListScreen(model: model)
                case .detail(let id): DetailScreen(model: model, id: id)
                case .newSession: NewSessionScreen(model: model)
                case .settings: SettingsScreen(model: model)
                }
            }
        }
    }
}

struct DownView: View {
    let model: AppModel
    let message: String

    var body: some View {
        VStack(spacing: 12) {
            Image(systemName: "exclamationmark.triangle").font(.largeTitle).foregroundStyle(.secondary)
            Text(message).multilineTextAlignment(.center).textSelection(.enabled)
            HStack {
                Button("Try again") { model.retry() }
                Button("Quit ccbelt") { model.quit() }
            }
        }
        .padding(24)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

/// Asked once, the first time the panel opens (skipped when Terminal is the only terminal).
struct TerminalChooser: View {
    let model: AppModel
    let settings: TerminalSettings

    var body: some View {
        VStack(spacing: 16) {
            Spacer()
            Text("Which terminal do you use?").font(.title3.weight(.semibold))
            Text("ccbelt opens sessions there. Sessions already running in either one are found either way. You can change this later in Settings.")
                .font(.callout)
                .foregroundStyle(.secondary)
                .multilineTextAlignment(.center)
            HStack(spacing: 16) {
                ForEach(settings.available) { option in
                    Button {
                        model.chooseTerminal(option.key)
                    } label: {
                        VStack(spacing: 6) {
                            Image(nsImage: TerminalApps.icon(option.key))
                                .resizable()
                                .frame(width: 64, height: 64)
                            Text(option.label)
                        }
                        .padding(10)
                        .frame(width: 130)
                    }
                    .buttonStyle(.bordered)
                }
            }
            if settings.available.contains(where: { $0.key == "terminal" }) {
                Text("With Terminal, macOS asks once for the Accessibility permission, so sessions open in tabs rather than new windows.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .multilineTextAlignment(.center)
            }
            Spacer()
        }
        .padding(24)
    }
}

enum TerminalApps {
    static func bundleID(_ key: String) -> String {
        key == "iterm2" ? "com.googlecode.iterm2" : "com.apple.Terminal"
    }

    static func icon(_ key: String) -> NSImage {
        if let url = NSWorkspace.shared.urlForApplication(withBundleIdentifier: bundleID(key)) {
            return NSWorkspace.shared.icon(forFile: url.path)
        }
        return NSImage(systemSymbolName: "terminal", accessibilityDescription: nil) ?? NSImage()
    }
}

struct NewSessionScreen: View {
    @Bindable var model: AppModel
    @State private var folder = ""
    @State private var path = ""
    @State private var profile = ""
    @State private var profileTouched = false
    @State private var busy = false
    @FocusState private var pathFocused: Bool

    private static let other = "__other__"

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            ScreenHeader(title: "New session", back: { model.route = .list })
            Divider()
            if let flash = model.flash {
                Banner(text: flash.text, isError: flash.isError)
            }
            VStack(alignment: .leading, spacing: 8) {
                Text("Folder").font(.callout.weight(.medium))
                Picker("Folder", selection: $folder) {
                    ForEach(model.recentFolders, id: \.key) { item in
                        Text(item.label).tag(item.key)
                    }
                    if !model.recentFolders.isEmpty { Divider() }
                    Text("Other folder…").tag(Self.other)
                }
                .labelsHidden()
                if folder == Self.other {
                    TextField("~/projects/app", text: $path)
                        .textFieldStyle(.roundedBorder)
                        .focused($pathFocused)
                        .onAppear { pathFocused = true }
                        .onSubmit(start)
                } else if !folder.isEmpty {
                    Text(Format.tildify(folder)).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                }

                Text("Profile").font(.callout.weight(.medium)).padding(.top, 8)
                Picker("Profile", selection: profileBinding) {
                    ForEach(model.snapshot.profiles) { p in
                        Text(p.label).tag(p.key)
                    }
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                Text("Starts `claude` in a new tab of your terminal.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .padding(.top, 8)
            }
            .padding(12)
            Spacer()
            HStack {
                Spacer()
                Button("Start", action: start)
                    .keyboardShortcut(.defaultAction)
                    .disabled(busy)
            }
            .padding(12)
        }
        .onAppear {
            folder = model.filterProject.isEmpty ? (model.recentFolders.first?.key ?? Self.other) : model.filterProject
            profile = model.profileForFolder(folder) ?? ""
        }
        .onChange(of: folder) { _, newFolder in
            // Follow the folder until the user picks a profile themselves.
            if !profileTouched, newFolder != Self.other, let p = model.profileForFolder(newFolder) { profile = p }
        }
    }

    private var profileBinding: Binding<String> {
        Binding(get: { profile }, set: { profile = $0; profileTouched = true })
    }

    private func start() {
        let cwd = folder == Self.other ? path.trimmingCharacters(in: .whitespaces) : folder
        guard !cwd.isEmpty else {
            model.show("Choose a folder.", isError: true)
            return
        }
        busy = true
        Task {
            if await model.newSession(folder: cwd, profile: profile) { model.route = .list }
            busy = false
        }
    }
}

struct SettingsScreen: View {
    @Bindable var model: AppModel
    @State private var launchAtLogin = Permissions.launchesAtLogin
    @State private var accessibility = Permissions.accessibilityGranted

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            ScreenHeader(title: "Settings", back: { model.route = .list })
            Divider()
            if let flash = model.flash {
                Banner(text: flash.text, isError: flash.isError)
            }
            VStack(alignment: .leading, spacing: 12) {
                if let settings = model.settings {
                    terminal(settings)
                }
                Divider()
                Toggle("Open ccbelt at login", isOn: $launchAtLogin)
                    .onChange(of: launchAtLogin) { _, on in
                        do {
                            try Permissions.setLaunchAtLogin(on)
                        } catch {
                            model.show(error)
                        }
                        launchAtLogin = Permissions.launchesAtLogin
                    }
                VStack(alignment: .leading, spacing: 4) {
                    Button("Automation settings…") { Permissions.openAutomationSettings() }
                    Text("If ccbelt can't switch tabs or open new ones, allow it to control your terminal there.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            .padding(12)
            Spacer()
            HStack {
                Text("ccbelt \(Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "")")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Spacer()
                Button("Quit ccbelt") { model.quit() }
                    .keyboardShortcut("q")
            }
            .padding(12)
        }
        .onAppear {
            accessibility = Permissions.accessibilityGranted
            Task { await model.loadSettings() }
        }
    }

    @ViewBuilder
    private func terminal(_ settings: TerminalSettings) -> some View {
        Text("Open sessions in").font(.callout.weight(.medium))
        Picker("Terminal", selection: Binding(get: { settings.terminal }, set: { model.chooseTerminal($0) })) {
            ForEach(settings.available) { option in
                Text(option.label).tag(option.key)
            }
        }
        .pickerStyle(.radioGroup)
        .labelsHidden()
        Text("Sessions already running in either terminal are focused wherever they are.")
            .font(.caption)
            .foregroundStyle(.secondary)
        if settings.terminal == "terminal" {
            if accessibility && !settings.needsAccessibility {
                Label("Accessibility allowed: new sessions open as tabs.", systemImage: "checkmark.circle")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            } else {
                VStack(alignment: .leading, spacing: 6) {
                    Text("Terminal has no command for a new tab, so ccbelt presses ⌘T for it. That needs the Accessibility permission; without it, sessions open in new windows.")
                        .font(.caption)
                    HStack {
                        Button("Ask for permission") {
                            Permissions.requestAccessibility()
                        }
                        Button("Open Accessibility settings") { Permissions.openAccessibilitySettings() }
                    }
                }
                .padding(8)
                .background(RoundedRectangle(cornerRadius: 6).fill(Color.orange.opacity(0.12)))
            }
        }
    }
}
