import Foundation

/// The line `ccbelt serve --menubar` prints once its server listens.
private let urlPrefix = "CCBELT_URL "

/// Runs `ccbelt serve --menubar` (the Python backend) as a child process and restarts it when it exits.
///
/// The backend stops when its stdin closes, so it never outlives the app, even after a crash. Being
/// our child also makes macOS attribute its Automation and Accessibility use to this app.
@MainActor
final class Backend {
    enum Event {
        case ready(API)
        case down(String)
    }

    /// Written by `ccbelt install`: the Python interpreter of the ccbelt installation.
    static let pythonFile = "backend-python"

    var onEvent: (Event) -> Void = { _ in }

    private var process: Process?
    private var input: Pipe?
    private var quitting = false
    private var failures = 0

    func start() {
        guard process == nil else { return }
        guard let python = Self.python() else {
            onEvent(.down("ccbelt isn't set up. Run `ccbelt install` in a terminal."))
            return
        }
        let process = Process()
        process.executableURL = URL(fileURLWithPath: python)
        process.arguments = ["-m", "ccbelt", "serve", "--menubar"]
        process.currentDirectoryURL = FileManager.default.homeDirectoryForCurrentUser
        let input = Pipe()
        let output = Pipe()
        process.standardInput = input
        process.standardOutput = output
        process.standardError = FileHandle.nullDevice  // it logs to ccbelt.log
        process.terminationHandler = { [weak self] finished in
            let status = finished.terminationStatus
            Task { @MainActor in self?.exited(status: status) }
        }
        do {
            try process.run()
        } catch {
            onEvent(.down("Couldn't start ccbelt: \(error.localizedDescription). Run `ccbelt install` again."))
            return
        }
        self.process = process
        self.input = input

        let reader = output.fileHandleForReading
        Task.detached { [weak self] in
            do {
                for try await line in reader.bytes.lines where line.hasPrefix(urlPrefix) {
                    let url = String(line.dropFirst(urlPrefix.count))
                    await self?.announced(url)
                }
            } catch {}
        }
    }

    /// Stop for good (the app is quitting).
    func stop() {
        quitting = true
        process?.terminate()
    }

    /// Stop and start again, for example after `ccbelt install` upgraded the backend.
    func restart() {
        process?.terminate()  // exited() starts it again
    }

    private func announced(_ url: String) {
        guard let api = API(panelURL: url) else {
            onEvent(.down("ccbelt sent an address it can't use: \(url)"))
            return
        }
        failures = 0
        onEvent(.ready(api))
    }

    private func exited(status: Int32) {
        process = nil
        input = nil
        guard !quitting else { return }
        failures += 1
        let delay = min(30.0, pow(2.0, Double(failures - 1)))
        onEvent(.down(failures > 3 ? "ccbelt keeps stopping (exit \(status)). See ccbelt.log or run `ccbelt doctor`." : "Restarting ccbelt…"))
        Task { @MainActor in
            try? await Task.sleep(for: .seconds(delay))
            if !self.quitting && self.process == nil { self.start() }
        }
    }

    /// CCBELT_PYTHON for development, else the path `ccbelt install` put in the bundle.
    private static func python() -> String? {
        if let override = ProcessInfo.processInfo.environment["CCBELT_PYTHON"], !override.isEmpty {
            return override
        }
        guard let url = Bundle.main.url(forResource: pythonFile, withExtension: nil),
              let text = try? String(contentsOf: url, encoding: .utf8)
        else { return nil }
        let path = text.trimmingCharacters(in: .whitespacesAndNewlines)
        return FileManager.default.isExecutableFile(atPath: path) ? path : nil
    }
}
