import Foundation

// The JSON the Python backend serves (src/ccbelt/service.py and web/server.py).

struct Snapshot: Decodable, Equatable {
    var sessions: [Session] = []
    var projects: [Project] = []
    var profiles: [Profile] = []
    var warnings: [String] = []
    var warningDays: Double = 7
}

struct Session: Decodable, Identifiable, Equatable {
    let id: String
    let name: String
    let renamed: Bool
    let claudeName: String
    let favorite: Bool
    let project: String
    let projectKey: String?
    let cwd: String?
    let branch: String?
    let lastActive: Double?
    let messages: Int
    let promptCount: Int
    let cost: Double
    let costPartial: Bool
    let state: String
    let busy: Bool
    let expiresAt: Double?
    let profile: String
    let profileKey: String

    var isOpen: Bool { state == "open" }
    var isLive: Bool { state != "closed" }
}

struct Project: Decodable, Equatable, Identifiable {
    let key: String
    let label: String
    let count: Int
    let cost: Double
    var id: String { key }
}

struct Profile: Decodable, Equatable, Identifiable {
    let key: String
    let label: String
    let isDefault: Bool
    let count: Int
    var id: String { key }

    enum CodingKeys: String, CodingKey {
        case key, label, count
        case isDefault = "default"
    }
}

struct Detail: Decodable {
    let id: String
    let name: String
    let renamed: Bool
    let claudeName: String
    let favorite: Bool
    let project: String
    let cwd: String?
    let branch: String?
    let lastActive: Double?
    let promptCount: Int
    let state: String
    let busy: Bool
    let expiresAt: Double?
    let profile: String
    let profileKey: String
    let summary: String?
    let summarySource: String
    let prompts: [Prompt]
    let replies: Int
    let startedAt: Double?
    let versions: [String]
    let usage: Usage
    let configDir: String
    let resumeCommand: String?
}

struct Prompt: Decodable, Hashable {
    let at: Double?
    let text: String
}

struct Usage: Decodable {
    let cost: Double
    let partial: Bool
    let subagentCost: Double
    let models: [ModelUsage]
    let pricesAsOf: String
}

struct ModelUsage: Decodable, Identifiable {
    let model: String
    let label: String
    let cost: Double
    let priced: Bool
    let input: Int
    let cacheWrite: Int
    let cacheRead: Int
    let output: Int
    var id: String { model }
}

struct TerminalSettings: Decodable, Equatable {
    struct Option: Decodable, Equatable, Identifiable {
        let key: String
        let label: String
        var id: String { key }
    }

    let terminal: String
    let chosen: Bool
    let available: [Option]
    let needsAccessibility: Bool
}

struct SearchResult: Decodable {
    let ids: [String]
}

struct Empty: Decodable {}

struct Copied: Decodable {
    let command: String
    let copied: Bool
}

struct Started: Decodable {
    let cwd: String
}

enum JSONValue: Encodable {
    case string(String)
    case bool(Bool)

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        switch self {
        case .string(let value): try container.encode(value)
        case .bool(let value): try container.encode(value)
        }
    }
}

struct APIError: LocalizedError {
    let message: String
    var errorDescription: String? { message }
}

/// Talks to the backend on 127.0.0.1. Every request carries the per-launch token.
struct API: Sendable {
    static let tokenHeader = "X-Ccbelt-Token"

    let base: URL
    let token: String

    /// From the line the backend prints: http://127.0.0.1:<port>/?t=<token>
    init?(panelURL: String) {
        guard let parts = URLComponents(string: panelURL),
              let token = parts.queryItems?.first(where: { $0.name == "t" })?.value, !token.isEmpty,
              let host = parts.host, let port = parts.port,
              let base = URL(string: "http://\(host):\(port)/")
        else { return nil }
        self.base = base
        self.token = token
    }

    func get<T: Decodable>(_ path: String, query: [URLQueryItem] = []) async throws -> T {
        var components = URLComponents(url: base.appending(path: path), resolvingAgainstBaseURL: false)!
        if !query.isEmpty { components.queryItems = query }
        return try await send(URLRequest(url: components.url!))
    }

    func post<T: Decodable>(_ path: String, _ body: [String: JSONValue]) async throws -> T {
        var request = URLRequest(url: base.appending(path: path))
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONEncoder().encode(body)
        return try await send(request)
    }

    func post(_ path: String, _ body: [String: JSONValue]) async throws {
        let _: Empty = try await post(path, body)
    }

    /// Server-sent snapshots, for as long as the connection lasts.
    func events(_ onSnapshot: @escaping @MainActor @Sendable (Snapshot) -> Void) async throws {
        var request = URLRequest(url: base.appending(path: "api/events"))
        request.setValue(token, forHTTPHeaderField: Self.tokenHeader)
        // The server sends a heartbeat every 15 s.
        request.timeoutInterval = 60
        let (bytes, response) = try await URLSession.shared.bytes(for: request)
        guard (response as? HTTPURLResponse)?.statusCode == 200 else {
            throw APIError(message: "ccbelt refused the connection.")
        }
        let decoder = JSONDecoder()
        for try await line in bytes.lines where line.hasPrefix("data: ") {
            let snapshot = try decoder.decode(Snapshot.self, from: Data(line.dropFirst(6).utf8))
            await onSnapshot(snapshot)
        }
    }

    private func send<T: Decodable>(_ request: URLRequest) async throws -> T {
        var request = request
        request.setValue(token, forHTTPHeaderField: Self.tokenHeader)
        request.timeoutInterval = 90  // opening a tab can wait on a permission prompt
        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await URLSession.shared.data(for: request)
        } catch {
            throw APIError(message: "ccbelt is not responding. It restarts by itself; try again in a moment.")
        }
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        if !(200..<300).contains(status) {
            struct Failure: Decodable { let message: String? }
            let message = (try? JSONDecoder().decode(Failure.self, from: data))?.message
            throw APIError(message: message ?? "Something went wrong (HTTP \(status)).")
        }
        return try JSONDecoder().decode(T.self, from: data)
    }
}
