import SwiftUI

/// How the game starts and what it can use: the launch defaults and the connected controllers.
/// Changes happen in Settings › Games; display presets and controller checks join here later.
struct GameSettingsCard: View {
    let options: HubLaunchOptions
    @ObservedObject private var controllers = ControllerMonitor.shared
    @Environment(\.openSettings) private var openSettings
    @AppStorage(HubDefaults.settingsTab) private var settingsTab = SettingsTab.general

    var body: some View {
        HubSection("Game settings") {
            VStack(alignment: .leading, spacing: HubSpacing.small) {
                Grid(alignment: .leadingFirstTextBaseline, horizontalSpacing: HubSpacing.medium,
                     verticalSpacing: HubSpacing.xSmall) {
                    row("Display", Self.display(options))
                    row("Sound", options.audio ? String(localized: "On") : String(localized: "Off"))
                    row("Controllers", Self.controllers(controllers.names))
                }
                Button("Change in Settings…") {
                    settingsTab = .games
                    openSettings()
                }
                .buttonStyle(.link)
            }
            .font(.callout)
        }
    }

    private func row(_ name: LocalizedStringKey, _ value: String) -> some View {
        GridRow {
            Text(name).foregroundStyle(.secondary).gridColumnAlignment(.leading)
            Text(value)
        }
    }

    /// "Full screen", or "Window, 1280 × 720".
    nonisolated static func display(_ options: HubLaunchOptions) -> String {
        guard let size = HubLaunchOptions.parseSize(options.windowSize) else {
            return String(localized: "Full screen")
        }
        // Plain digits: a window size is not a quantity to group by thousands.
        return String(localized: "Window, \(String(size.width)) × \(String(size.height))")
    }

    nonisolated static func controllers(_ names: [String]) -> String {
        names.isEmpty ? String(localized: "None connected") : names.formatted(.list(type: .and))
    }
}
