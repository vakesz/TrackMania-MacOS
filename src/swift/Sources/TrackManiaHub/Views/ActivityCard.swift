import SwiftUI

struct ActivityCard: View {
    let run: RunRecord
    @ObservedObject var model: HubViewModel
    @ObservedObject var activity: InstallerActivity
    @State private var showDetails = false
    @Environment(\.openSettings) private var openSettings
    @AppStorage(HubDefaults.settingsTab) private var settingsTab = SettingsTab.general

    private var isRunning: Bool { run.outcome == nil }

    var body: some View {
        VStack(alignment: .leading, spacing: HubSpacing.small) {
            HStack(spacing: HubSpacing.small) {
                statusIcon
                VStack(alignment: .leading, spacing: 2) {
                    Text(heading).font(.headline)
                    Text(detail).font(.callout).foregroundStyle(.secondary).lineLimit(2)
                }
                Spacer()
                if isRunning {
                    Button(model.cancelling ? "Cancelling…" : "Cancel") { model.cancelRunning() }
                        .disabled(model.cancelling)
                }
                if !activity.log.isEmpty {
                    Button("Copy Log") {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(activity.log.text, forType: .string)
                    }
                }
            }
            if isRunning {
                if let fraction = activity.progress.fraction {
                    ProgressView(value: fraction)
                } else {
                    ProgressView().progressViewStyle(.linear)
                }
            }
            if let hint = run.failureHint {
                Text(hint).font(.callout).foregroundStyle(.secondary)
                Button("Open Storage Settings…") {
                    settingsTab = .storage
                    openSettings()
                }
                .buttonStyle(.link)
            }
            let reportable = model.reportableTitle(for: run)
            if reportable != nil || run.reportPath != nil || run.reportFormURL != nil {
                HStack {
                    if let reportable {
                        Button("Report a Problem…") { model.reportProblem(for: reportable) }
                    }
                    if let path = run.reportPath {
                        Button("Show in Finder") { model.reveal(path: path) }
                    }
                    if let url = run.reportFormURL {
                        Button("Open Report Form") { NSWorkspace.shared.open(url) }
                    }
                }
            }
            if !activity.log.isEmpty {
                DisclosureGroup("Details", isExpanded: $showDetails) {
                    if showDetails { LogConsole(activity: activity) }
                }
            }
        }
        .card()
        .onChange(of: run.outcome) { _, outcome in
            if case .failed = outcome { showDetails = true }
        }
    }

    /// The action's name stays the heading in every state; the status goes in the line below.
    private var heading: String { run.actionLabel }

    private var detail: String { Self.statusText(for: run.outcome, stage: activity.progress.stage) }

    /// Action labels are Title Case names, so the status is a separate phrase, never a suffix.
    static func statusText(for outcome: RunOutcome?, stage: String? = nil) -> String {
        switch outcome {
        case nil: stage ?? String(localized: "Working…")
        case .succeeded: String(localized: "Finished")
        case let .failed(reason): String(localized: "Failed: \(reason)")
        case .cancelled: String(localized: "Cancelled")
        }
    }

    @ViewBuilder private var statusIcon: some View {
        switch run.outcome {
        case nil:
            ProgressView().controlSize(.small).accessibilityLabel("Working")
        case .succeeded:
            Image(systemName: "checkmark.circle.fill").foregroundStyle(.green).accessibilityLabel("Succeeded")
        case .failed:
            Image(systemName: "xmark.octagon.fill").foregroundStyle(.red).accessibilityLabel("Failed")
        case .cancelled:
            Image(systemName: "slash.circle").foregroundStyle(.secondary).accessibilityLabel("Cancelled")
        }
    }
}

/// Only built while the details are expanded, so output batches cost nothing when collapsed.
private struct LogConsole: View {
    @ObservedObject var activity: InstallerActivity

    var body: some View {
        ScrollViewReader { proxy in
            ScrollView {
                VStack(alignment: .leading, spacing: 0) {
                    Text(activity.log.text)
                        .font(.system(.caption, design: .monospaced))
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .textSelection(.enabled)
                    Color.clear.frame(height: 1).id("end")
                }
                .padding(HubSpacing.xSmall)
            }
            .frame(minHeight: 120, maxHeight: 260)
            .background(.background, in: RoundedRectangle(cornerRadius: 8))
            .onAppear { proxy.scrollTo("end", anchor: .bottom) }
            .onChange(of: activity.logRevision) { proxy.scrollTo("end", anchor: .bottom) }
        }
    }
}
