import SwiftUI

/// Open: filled green. Running somewhere else: yellow ring. Closed: grey ring. Pulses while Claude works.
struct StateDot: View {
    let state: String
    let busy: Bool

    var body: some View {
        Image(systemName: state == "open" ? "circle.fill" : "circle")
            .font(.system(size: 8, weight: .bold))
            .foregroundStyle(color)
            .symbolEffect(.pulse, isActive: busy)
            .help(Format.stateLabel[state, default: ""] + (busy ? ", working" : ""))
    }

    private var color: Color {
        switch state {
        case "open": .green
        case "elsewhere": .yellow
        default: .secondary
        }
    }
}

enum ProfileColor {
    static let all: [Color] = [
        Color(red: 0.18, green: 0.44, blue: 0.84),
        Color(red: 0.54, green: 0.31, blue: 0.82),
        Color(red: 0.12, green: 0.62, blue: 0.42),
        Color(red: 0.77, green: 0.42, blue: 0.07),
    ]

    static func at(_ index: Int) -> Color { all[index % all.count] }
}

struct ProfileBadge: View {
    let label: String
    let index: Int

    var body: some View {
        Text(label)
            .font(.caption2.weight(.medium))
            .lineLimit(1)
            .padding(.horizontal, 5)
            .padding(.vertical, 1)
            .foregroundStyle(ProfileColor.at(index))
            .background(ProfileColor.at(index).opacity(0.15), in: Capsule())
            .help("Claude profile: \(label)")
    }
}

struct Chip: View {
    let title: String
    let count: Int
    @Binding var isOn: Bool

    var body: some View {
        Button {
            isOn.toggle()
        } label: {
            HStack(spacing: 3) {
                Text(title)
                if count > 0 {
                    Text("\(count)").foregroundStyle(.secondary)
                }
            }
            .font(.caption)
            .padding(.horizontal, 8)
            .padding(.vertical, 3)
            .background(Capsule().fill(isOn ? Color.accentColor.opacity(0.18) : Color.secondary.opacity(0.1)))
            .overlay(Capsule().strokeBorder(isOn ? Color.accentColor : .clear))
            .contentShape(Capsule())
        }
        .buttonStyle(.plain)
    }
}

struct IconButton: View {
    let symbol: String
    let help: String
    var tint: Color = .secondary
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Image(systemName: symbol)
                .font(.system(size: 12))
                .foregroundStyle(tint)
                .frame(width: 22, height: 22)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(help)
    }
}

struct Banner: View {
    let text: String
    let isError: Bool

    var body: some View {
        Text(text)
            .font(.callout)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 10)
            .padding(.vertical, 6)
            .background(isError ? Color.orange.opacity(0.18) : Color.accentColor.opacity(0.14))
    }
}

/// Back button and title shared by the secondary screens. Esc goes back.
struct ScreenHeader<Trailing: View>: View {
    let title: String
    var backDisabled = false
    let back: () -> Void
    @ViewBuilder var trailing: Trailing

    var body: some View {
        HStack(spacing: 8) {
            Button(action: back) {
                Label("Back", systemImage: "chevron.left")
            }
            .buttonStyle(.borderless)
            .keyboardShortcut(.cancelAction)
            .disabled(backDisabled)
            Text(title).font(.headline).lineLimit(1)
            Spacer()
            trailing
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
    }
}

extension ScreenHeader where Trailing == EmptyView {
    init(title: String, backDisabled: Bool = false, back: @escaping () -> Void) {
        self.init(title: title, backDisabled: backDisabled, back: back) { EmptyView() }
    }
}

struct SectionTitle: View {
    let text: String

    var body: some View {
        Text(text.uppercased())
            .font(.caption.weight(.semibold))
            .foregroundStyle(.secondary)
            .padding(.top, 6)
    }
}
