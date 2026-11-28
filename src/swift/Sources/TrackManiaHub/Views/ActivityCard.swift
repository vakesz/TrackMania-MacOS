import SwiftUI

struct ActivityCard: View {
    let run: RunRecord
    @ObservedObject var model: HubViewModel
    @ObservedObject var activity: InstallerActivity
    @State private var showDetails = false

    private var isRunning: Bool { run.outcome == nil }

    var body: some View {
        VStack(alignment: .leading, spacing: HubSpacing.small) {
            HStack(spacing: HubSpacing.small) {
                statusIcon
                VStack(alignment: .leading, spacing: 2) {
                    Text(heading).font(.headline)
                    if let detail { Text(detail).font(.callout).foregroundStyle(.secondary).lineLimit(2) }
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

    private var heading: String {
        switch run.outcome {
        case nil: run.actionLabel
        case .succeeded: String(localized: "\(run.actionLabel) finished")
        case .failed: String(localized: "\(run.actionLabel) failed")
        case .cancelled: String(localized: "\(run.actionLabel) cancelled")
        }
    }

    private var detail: String? {
        switch run.outcome {
        case nil: activity.progress.stage ?? String(localized: "Working…")
        case let .failed(reason): reason
        case .succeeded, .cancelled: nil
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
