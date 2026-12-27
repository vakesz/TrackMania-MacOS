import SwiftUI

struct SetupChecklistCard: View {
    let title: HubTitle
    /// The user's choice for this title; nil follows the default.
    @State private var userExpanded: Bool?
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        let items = title.summary
        let ready = items.filter(\.ready).count
        let collapsible = title.isInstalled
        let expanded = !collapsible || (userExpanded ?? !title.setupStartsCollapsed)
        let summary = Self.summary(ready: ready, total: items.count)
        let complete = !items.isEmpty && ready == items.count
        HubSection("Setup") {
            VStack(alignment: .leading, spacing: HubSpacing.small) {
                if collapsible {
                    Button {
                        withAnimation(reduceMotion ? nil : .easeInOut(duration: 0.2)) { userExpanded = !expanded }
                    } label: {
                        summaryRow(summary, complete: complete, expanded: expanded)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("Setup")
                    .accessibilityValue(expanded ? "\(summary), expanded" : "\(summary), collapsed")
                    .help(expanded ? "Hide the setup steps" : "Show the setup steps")
                } else {
                    summaryRow(summary, complete: complete, expanded: nil)
                }
                if expanded {
                    checklist(items)
                }
            }
        }
    }

    /// "All 7 steps ready" once every step is ready, otherwise "3 of 7 ready".
    nonisolated static func summary(ready: Int, total: Int) -> String {
        total > 0 && ready == total
            ? String(localized: "All \(total) steps ready")
            : String(localized: "\(ready) of \(total) ready")
    }

    /// `expanded` is nil when the steps cannot collapse, which hides the disclosure chevron.
    private func summaryRow(_ summary: String, complete: Bool, expanded: Bool?) -> some View {
        HStack(spacing: HubSpacing.xSmall) {
            if complete {
                Image(systemName: "checkmark.circle.fill").foregroundStyle(.green).accessibilityHidden(true)
            }
            Text(summary).foregroundStyle(complete ? .primary : .secondary)
            Spacer()
            if let expanded {
                Image(systemName: "chevron.right")
                    .rotationEffect(.degrees(expanded ? 90 : 0))
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.secondary)
                    .accessibilityHidden(true)
            }
        }
        .font(.callout)
    }

    @ViewBuilder
    private func checklist(_ items: [InstallationItem]) -> some View {
        VStack(alignment: .leading, spacing: HubSpacing.small) {
            ForEach(items) { item in
                HStack(alignment: .firstTextBaseline, spacing: HubSpacing.small) {
                    Image(systemName: item.symbol)
                        .foregroundStyle(.secondary)
                        .frame(width: 20)
                        .accessibilityHidden(true)
                    VStack(alignment: .leading, spacing: 2) {
                        Text(item.label)
                        if let note = item.note {
                            Text(note).font(.caption).foregroundStyle(.secondary)
                        }
                    }
                    Spacer()
                    Image(systemName: item.ready ? "checkmark.circle.fill" : "circle")
                        .foregroundStyle(item.ready ? AnyShapeStyle(Color.green) : AnyShapeStyle(.tertiary))
                }
                .font(.callout)
                .accessibilityElement(children: .combine)
                .accessibilityValue(item.ready ? "Ready" : "Not ready")
            }
        }
    }
}
