import SwiftUI
import AppKit

@main
struct TrackManiaHubApp: App {
    @NSApplicationDelegateAdaptor(HubAppDelegate.self) private var appDelegate
    @StateObject private var model = HubViewModel()
    @StateObject private var updates = UpdateChecker()
    @State private var showWelcome = false

    init() {
        let defaults = UserDefaults.standard
        if Bundle.main.bundleIdentifier != HubLegacy.bundleIdentifier {
            HubDefaults.adoptLegacySettings(
                into: defaults, from: defaults.persistentDomain(forName: HubLegacy.bundleIdentifier))
        }
    }

    var body: some Scene {
        Window("TrackMania Mac", id: "hub") {
            HubRootView(model: model, updates: updates, showWelcome: $showWelcome)
                .frame(minWidth: 900, minHeight: 600)
                .modifier(QuietWindowTitle())
                .onAppear { appDelegate.model = model }
        }
        .commands {
            HubCommands(model: model) {
                showWelcome = true
                appDelegate.showMainWindow()
            }
        }
        Settings {
            SettingsView(model: model)
        }
    }
}

/// The sidebar and the detail header already name the app and the title, so on macOS 15
/// and later the toolbar drops its title. The window keeps it for Mission Control and the
/// Window menu. macOS 14 has no way to remove it and keeps the standard toolbar.
private struct QuietWindowTitle: ViewModifier {
    func body(content: Content) -> some View {
        if #available(macOS 15, *) {
            content.toolbar(removing: .title)
        } else {
            content
        }
    }
}

struct HubCommands: Commands {
    @ObservedObject var model: HubViewModel
    let showWelcome: () -> Void

    var body: some Commands {
        CommandGroup(after: .toolbar) {
            Button("Refresh") { model.reload() }
                .keyboardShortcut("r")
                .disabled(model.runningAction != nil)
            Button("Open Logs Folder") { model.openLogsFolder() }
                .keyboardShortcut("l", modifiers: [.option, .command])
        }
        CommandGroup(replacing: .help) {
            Button("Welcome Guide", action: showWelcome)
            Link("TrackMania Mac on GitHub", destination: HubLinks.repository)
            Button("Report a Problem…") { model.reportProblem() }
                .disabled(model.runningAction != nil)
        }
    }
}

enum HubLinks {
    static let repository = URL(string: "https://github.com/vakesz/TrackMania-MacOS")!
    /// The blank bug report form.
    static let newIssue = URL(string: "https://github.com/vakesz/TrackMania-MacOS/issues/new?template=bug_report.yml")!
    /// docs/tmuf-cd-key.md, rendered by GitHub.
    static let cdKeyHelp = URL(string: "https://github.com/vakesz/TrackMania-MacOS/blob/main/docs/tmuf-cd-key.md")!
}

enum HubDefaults {
    static let checkForUpdates = "checkForUpdatesAutomatically"
    static let didShowWelcome = "didShowWelcome"
    static let dismissedUpdate = "dismissedUpdateVersion"
    /// The title selected in the sidebar, restored at the next launch.
    static let selectedTitle = "selectedTitleID"
}
