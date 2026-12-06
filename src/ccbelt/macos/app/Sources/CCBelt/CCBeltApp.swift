import AppKit
import ApplicationServices
import ServiceManagement
import SwiftUI

@main
struct CCBeltApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var delegate

    init() {
        // `ccbelt uninstall` runs this: only the app itself can remove its login item.
        if CommandLine.arguments.contains("--unregister-login") {
            try? SMAppService.mainApp.unregister()
            exit(0)
        }
    }

    var body: some Scene {
        MenuBarExtra {
            PanelView(model: delegate.model)
        } label: {
            MenuBarLabel(model: delegate.model)
        }
        .menuBarExtraStyle(.window)
    }
}

/// Starts the backend at launch, not when the panel is first opened.
@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate {
    let model = AppModel()

    func applicationDidFinishLaunching(_ notification: Notification) {
        Permissions.enableLaunchAtLoginOnce()
        model.start()
    }
}

struct MenuBarLabel: View {
    let model: AppModel

    var body: some View {
        let count = model.openCount
        if count > 0 {
            Text("\(Image(systemName: "terminal")) \(count)")
        } else {
            Image(systemName: "terminal")
        }
    }
}

enum Permissions {
    /// Terminal.app tabs are opened with Cmd-T, which needs this. macOS shows its own prompt once.
    static func requestAccessibility() {
        let options = ["AXTrustedCheckOptionPrompt": true] as CFDictionary
        _ = AXIsProcessTrustedWithOptions(options)
    }

    static var accessibilityGranted: Bool { AXIsProcessTrusted() }

    static func openAccessibilitySettings() {
        open("x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility")
    }

    static func openAutomationSettings() {
        open("x-apple.systempreferences:com.apple.preference.security?Privacy_Automation")
    }

    private static func open(_ url: String) {
        if let url = URL(string: url) { NSWorkspace.shared.open(url) }
    }

    /// On by default, once: after that the user's choice in Settings stands.
    static func enableLaunchAtLoginOnce() {
        let key = "launchAtLoginConfigured"
        guard !UserDefaults.standard.bool(forKey: key) else { return }
        UserDefaults.standard.set(true, forKey: key)
        try? setLaunchAtLogin(true)
    }

    static var launchesAtLogin: Bool { SMAppService.mainApp.status == .enabled }

    static func setLaunchAtLogin(_ on: Bool) throws {
        if on { try SMAppService.mainApp.register() } else { try SMAppService.mainApp.unregister() }
    }
}
