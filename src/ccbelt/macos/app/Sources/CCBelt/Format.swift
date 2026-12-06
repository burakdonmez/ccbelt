import Foundation

// The same wording and rules as the web panel (src/ccbelt/web/static/app.js).
enum Format {
    static let day = 86_400.0

    static func relativeTime(_ epoch: Double?, now: Date = .now) -> String {
        guard let epoch else { return "" }
        let s = max(0, now.timeIntervalSince1970 - epoch)
        if s < 60 { return "just now" }
        if s < 3600 { return "\(Int(s / 60))m ago" }
        if s < day { return "\(Int(s / 3600))h ago" }
        if s < day * 30 { return "\(Int(s / day))d ago" }
        if s < day * 365 { return "\(Int(s / (day * 30)))mo ago" }
        return "\(Int(s / (day * 365)))y ago"
    }

    /// API-equivalent cost, short for a narrow panel: ~$0.42, ~$31, ~$1.2k.
    static func cost(_ usd: Double, partial: Bool) -> String {
        if usd == 0 && !partial { return "" }
        let text: String
        if usd < 0.01 { text = "<$0.01" }
        else if usd < 10 { text = String(format: "$%.2f", usd) }
        else if usd < 1000 { text = "$\(Int(usd.rounded()))" }
        else { text = String(format: "$%.1fk", usd / 1000) }
        return "~\(text)\(partial ? "+" : "")"
    }

    static func tokens(_ n: Int) -> String {
        let d = Double(n)
        if n < 1000 { return String(n) }
        if d < 1e6 { return String(format: d < 1e4 ? "%.1fk" : "%.0fk", d / 1e3) }
        if d < 1e9 { return String(format: d < 1e7 ? "%.1fM" : "%.0fM", d / 1e6) }
        return String(format: "%.1fB", d / 1e9)
    }

    static func date(_ epoch: Double?) -> String {
        guard let epoch else { return "" }
        return Date(timeIntervalSince1970: epoch).formatted(date: .abbreviated, time: .shortened)
    }

    static func duration(_ seconds: Double) -> String {
        if seconds < 60 { return "under a minute" }
        let d = Int(seconds / day)
        let h = Int(seconds.truncatingRemainder(dividingBy: day) / 3600)
        let m = Int(seconds.truncatingRemainder(dividingBy: 3600) / 60)
        if d > 0 { return "\(d)d \(h)h" }
        if h > 0 { return "\(h)h \(m)m" }
        return "\(m)m"
    }

    struct Expiry {
        let soon: Bool
        let label: String
    }

    static func expiry(_ expiresAt: Double?, warningDays: Double, now: Date = .now) -> Expiry? {
        guard let expiresAt else { return nil }
        let remaining = expiresAt - now.timeIntervalSince1970
        let daysLeft = max(0, Int(remaining / day))
        let label = daysLeft == 0 ? "expires today" : daysLeft == 1 ? "expires tomorrow" : "expires in \(daysLeft) days"
        return Expiry(soon: remaining <= warningDays * day, label: label)
    }

    /// Date groups for the list, weeks starting on Monday: (stable key, title).
    static func bucket(_ epoch: Double?, now: Date = .now) -> (String, String) {
        guard let epoch else { return ("undated", "Undated") }
        var calendar = Calendar.current
        calendar.firstWeekday = 2
        let date = Date(timeIntervalSince1970: epoch)
        let today = calendar.startOfDay(for: now)
        if date >= today { return ("today", "Today") }
        if let yesterday = calendar.date(byAdding: .day, value: -1, to: today), date >= yesterday {
            return ("yesterday", "Yesterday")
        }
        if let week = calendar.dateInterval(of: .weekOfYear, for: now)?.start, date >= week {
            return ("week", "This week")
        }
        if let month = calendar.dateInterval(of: .month, for: now)?.start, date >= month {
            return ("month", "This month")
        }
        let sameYear = calendar.component(.year, from: date) == calendar.component(.year, from: now)
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US")
        formatter.dateFormat = sameYear ? "LLLL" : "LLLL yyyy"
        let key = "\(calendar.component(.year, from: date))-\(calendar.component(.month, from: date))"
        return (key, formatter.string(from: date))
    }

    static let stateLabel = [
        "open": "Open in a terminal tab",
        "elsewhere": "Running somewhere else",
        "closed": "Not open",
    ]

    static let summarySource = [
        "recap": "Claude's own recap",
        "reply": "From Claude's last reply",
        "prompts": "From your prompts",
    ]

    static func tildify(_ path: String) -> String {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        if path == home { return "~" }
        if path.hasPrefix(home + "/") { return "~" + path.dropFirst(home.count) }
        return path
    }
}
