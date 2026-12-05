import SwiftUI

/// How the game starts and what it can use: the launch defaults and the connected controllers.
/// Changes happen in Settings › Games.
struct GameSettingsCard: View {
    let options: HubLaunchOptions
    /// The controllers Wine can pass to the game, as the backend lists them; nil when it did not.
    let gameControllers: HubControllers?
    @ObservedObject private var controllers = ControllerMonitor.shared
    @Environment(\.openSettings) private var openSettings
    @AppStorage(HubDefaults.settingsTab) private var settingsTab = SettingsTab.general

    var body: some View {
        HubSection("Game settings") {
            VStack(alignment: .leading, spacing: HubSpacing.small) {
                Grid(alignment: .leadingFirstTextBaseline, horizontalSpacing: HubSpacing.medium,
                     verticalSpacing: HubSpacing.xSmall) {
                    row("Display", Self.display(options))
                    row("Frame rate", Self.frameRate(options))
                    row("Sound", options.audio ? String(localized: "On") : String(localized: "Off"))
                    row("Controllers", Self.controllers(controllers.names, game: gameControllers))
                }
                if let note = Self.controllersNote(controllers.names, game: gameControllers) {
                    Text(note).foregroundStyle(.secondary)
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

    /// "Full screen", "Full screen, this display (Retina)", or "Window, 1280 × 720".
    nonisolated static func display(_ options: HubLaunchOptions) -> String {
        guard let size = HubLaunchOptions.parseSize(options.windowSize) else {
            switch options.effectiveResolution {
            case "native": return String(localized: "Full screen, this display")
            case "retina": return String(localized: "Full screen, this display (Retina)")
            default: return String(localized: "Full screen")
            }
        }
        // Plain digits: a window size is not a quantity to group by thousands.
        return String(localized: "Window, \(String(size.width)) × \(String(size.height))")
    }

    nonisolated static func frameRate(_ options: HubLaunchOptions) -> String {
        switch options.effectiveFrameRate {
        case "display": String(localized: "Match display")
        case "60": String(localized: "60 fps")
        case "unlimited": String(localized: "Unlimited")
        default: String(localized: "Game's setting")
        }
    }

    /// The controllers the game can use when the backend listed them, else the ones macOS sees.
    nonisolated static func controllers(_ names: [String], game: HubControllers? = nil) -> String {
        if let game, game.error == nil {
            if game.devices.isEmpty {
                return names.isEmpty ? String(localized: "None connected") : String(localized: "None the game can use")
            }
            return game.devices.map(\.name).formatted(.list(type: .and))
        }
        return names.isEmpty ? String(localized: "None connected") : names.formatted(.list(type: .and))
    }

    /// A note when macOS sees more controllers than Wine can pass to the game.
    nonisolated static func controllersNote(_ names: [String], game: HubControllers?) -> String? {
        guard let game, game.error == nil, names.count > game.devices.count else { return nil }
        return String(localized: "macOS sees a controller that Wine cannot pass to the game.")
    }
}
