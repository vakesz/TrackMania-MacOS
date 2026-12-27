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
                .frame(minWidth: 760, minHeight: 520)
                .modifier(QuietWindowTitle())
                .onAppear { appDelegate.model = model }
        }
        .commands {
            SidebarCommands()
            HubCommands(model: model) {
                showWelcome = true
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
    @Environment(\.openWindow) private var openWindow
    @Environment(\.openSettings) private var openSettings
    @AppStorage(HubDefaults.settingsTab) private var settingsTab = SettingsTab.general

    var body: some Commands {
        CommandGroup(replacing: .appInfo) {
            Button("About TrackMania Mac") {
                settingsTab = .about
                openSettings()
            }
        }
        CommandGroup(after: .toolbar) {
            Button("Refresh") { model.reload() }
                .keyboardShortcut("r")
                .disabled(model.runningAction != nil || model.migrating)
        }
        CommandMenu("Game") {
            if let title = model.selectedTitle {
                TitleCommandItems(title: title, groups: model.menu(for: title).menuGroups, model: model,
                                  showsShortcuts: true) {
                    // A dialog needs the window; the menu works with it closed.
                    if model.pendingRequest != nil { openWindow(id: "hub") }
                }
            } else {
                Button("Play") {}
                    .keyboardShortcut(.return, modifiers: .command)
                    .disabled(true)
                Divider()
                Button("Open Logs Folder") { model.openLogsFolder() }
                    .keyboardShortcut("l", modifiers: [.option, .command])
                    .disabled(!model.canOpenLogs)
            }
        }
        CommandGroup(replacing: .help) {
            Button("Welcome Guide") {
                openWindow(id: "hub")
                showWelcome()
            }
            Link("TrackMania Mac on GitHub", destination: HubLinks.repository)
            Menu("Support TrackMania Mac") {
                Link("GitHub Sponsors", destination: HubLinks.githubSponsors)
                Link("Ko-fi", destination: HubLinks.kofi)
            }
            Button("Report a Problem…") { model.reportProblem() }
                .disabled(model.runningAction != nil)
        }
    }
}

enum HubLinks {
    static let website = URL(string: "https://tmmac.vakesz.com/")!
    static let repository = URL(string: "https://github.com/vakesz/TrackMania-MacOS")!
    static let licenses = URL(string: "https://github.com/vakesz/TrackMania-MacOS/blob/main/licenses/README.md")!
    static let githubSponsors = URL(string: "https://github.com/sponsors/vakesz")!
    static let kofi = URL(string: "https://ko-fi.com/vakesz")!
    /// The blank bug report form.
    static let newIssue = URL(string: "https://github.com/vakesz/TrackMania-MacOS/issues/new?template=bug_report.yml")!
}

enum HubDefaults {
    static let checkForUpdates = "checkForUpdatesAutomatically"
    static let didShowWelcome = "didShowWelcome"
    static let dismissedUpdate = "dismissedUpdateVersion"
    /// The title selected in the sidebar, restored at the next launch.
    static let selectedTitle = "selectedTitleID"
    /// The tab the Settings window shows.
    static let settingsTab = "settingsTab"
    /// Install notices the player has read, as "<title id>:<sha256 of the text>".
    static let acknowledgedInstallNotices = "acknowledgedInstallNotices"
}
