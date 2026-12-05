import SwiftUI

/// The title's identity and its actions: icon, name, one status line, then the buttons.
struct HeroHeaderView<Actions: View>: View {
    let title: HubTitle
    @ViewBuilder let actions: Actions

    init(title: HubTitle, @ViewBuilder actions: () -> Actions) {
        self.title = title
        self.actions = actions()
    }

    var body: some View {
        HStack(alignment: .top, spacing: HubSpacing.medium) {
            GameIconView(title: title, size: 80)
                .shadow(color: .black.opacity(0.15), radius: 4, y: 2)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: HubSpacing.xSmall) {
                Text(title.name)
                    .font(.largeTitle.bold())
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityAddTraits(.isHeader)
                statusRow
                if !title.includes.isEmpty {
                    IncludesRow(items: title.includes)
                }
                actions
                    .padding(.top, HubSpacing.xxSmall)
            }
            Spacer(minLength: 0)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// The dot repeats the support level in colour; the text carries the meaning.
    private var statusRow: some View {
        HStack(spacing: HubSpacing.xSmall) {
            Circle()
                .fill(title.supportColor)
                .frame(width: 8, height: 8)
                .accessibilityHidden(true)
            Text(title.statusLine)
        }
        .font(.callout)
        .foregroundStyle(.secondary)
        .help(supportHelp)
        .accessibilityElement(children: .combine)
    }

    private var supportHelp: String {
        switch title.status {
        case .supported: String(localized: "Installs and plays; changes are checked against this title")
        case .provisional: String(localized: "Installs, but graphics, DRM and online play are not yet qualified under Wine")
        case .unsupported, .unknown: String(localized: "Listed for completeness; not expected to run yet")
        }
    }
}

/// What the install adds to the base game, as quiet badges under the status line.
struct IncludesRow: View {
    let items: [String]

    var body: some View {
        // In a narrow window the badges stack rather than cut their text.
        ViewThatFits(in: .horizontal) {
            HStack(spacing: HubSpacing.xxSmall + 2) { badges }
            VStack(alignment: .leading, spacing: HubSpacing.xxSmall) { badges }
        }
        .help(String(localized: "Installed with the game"))
        .accessibilityElement(children: .combine)
        .accessibilityLabel(String(localized: "Includes \(items.formatted(.list(type: .and)))"))
    }

    private var badges: some View {
        ForEach(items, id: \.self) { item in
            Text(item)
                .font(.caption.weight(.medium))
                .foregroundStyle(.secondary)
                .lineLimit(1)
                .padding(.horizontal, HubSpacing.xSmall)
                .padding(.vertical, 3)
                .background(.quaternary.opacity(0.6), in: Capsule())
        }
    }
}

extension HubTitle {
    /// The header's status line: support level, then availability.
    var statusLine: String { "\(supportLabel) · \(availability)" }
}
