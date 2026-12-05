import SwiftUI

/// The new-release notice at the foot of the sidebar: stacked, so it fits the narrowest column.
struct UpdateBanner: View {
    let info: UpdateInfo
    let dismiss: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: HubSpacing.xSmall) {
            Label {
                Text("TrackMania Mac \(info.version.description) is available")
                    .font(.callout.weight(.medium))
                    .fixedSize(horizontal: false, vertical: true)
            } icon: {
                Image(systemName: "arrow.down.circle.fill")
                    .foregroundStyle(.tint)
                    .accessibilityHidden(true)
            }
            HStack(spacing: HubSpacing.xSmall) {
                Button("Download") { NSWorkspace.shared.open(info.url) }
                    .buttonStyle(.borderedProminent)
                Button("Skip This Version", action: dismiss)
            }
            .controlSize(.small)
        }
        .padding(HubSpacing.small)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.accentColor.opacity(0.12), in: HubSurface.shape)
    }
}
