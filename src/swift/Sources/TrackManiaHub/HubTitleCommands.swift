import AppKit

/// Something any surface (detail page, Game menu, sidebar context menu, Dock menu) can do to a
/// title. Hub actions come from the snapshot; the others are the hub's own.
enum TitleCommand: Equatable, Identifiable {
    case play, openSettings, registerKey, showInFinder, renameApps, openLogsFolder
    case action(HubAction)

    var id: String {
        switch self {
        case .play: "play"
        case .openSettings: "open-settings"
        case .registerKey: "register-key"
        case .showInFinder: "show-in-finder"
        case .renameApps: "rename-apps"
        case .openLogsFolder: "open-logs-folder"
        case let .action(action): "action-\(action.id)"
        }
    }

    /// The menu item text. The detail page's Settings button keeps its shorter label.
    var label: String {
        switch self {
        case .play: String(localized: "Play")
        case .openSettings: String(localized: "Open Settings App")
        case .registerKey: HubUIText.registerKeyButton
        case .showInFinder: String(localized: "Show in Finder")
        case .renameApps: String(localized: "Rename Apps…")
        case .openLogsFolder: String(localized: "Open Logs Folder")
        case let .action(action): action.label
        }
    }

    /// The menu item text for a title; the Settings app item is named after the title's own app.
    func label(for title: HubTitle) -> String {
        self == .openSettings ? title.openSettingsMenuLabel : label
    }

    var isDestructive: Bool {
        if case let .action(action) = self { return action.kind == .destructive }
        return false
    }
}

/// A title's commands in the order every menu lists them.
struct TitleMenu: Equatable {
    /// Play or the primary action, then Register Player Key or Open Settings App.
    var main: [TitleCommand] = []
    /// True when the install location exists on disk.
    var showsInFinder = false
    var setup: [TitleCommand] = []
    /// Maintenance actions, then Rename Apps… when the title reports app names.
    var maintenance: [TitleCommand] = []
    var destructive: [TitleCommand] = []

    private var finder: [TitleCommand] { showsInFinder ? [.showInFinder] : [] }

    /// The detail page's More menu: what the buttons beside it do not show.
    var moreGroups: [[TitleCommand]] {
        [setup, maintenance + finder + [.openLogsFolder], destructive]
    }

    /// The Game menu. Play is always listed, so the menu keeps its shape; it is off when the
    /// title cannot play.
    var menuGroups: [[TitleCommand]] {
        let first = main.first == .play ? main : [.play] + main
        return [first, finder, setup, maintenance + [.openLogsFolder], destructive]
    }

    /// A sidebar row's context menu: Play or the primary action, without the Settings app.
    var contextGroups: [[TitleCommand]] {
        [Array(main.prefix(1)), finder, setup, maintenance + [.openLogsFolder], destructive]
    }
}

/// A request that waits for the player's answer. It carries its title, so a dialog started
/// from a row that is not selected acts on that row.
enum TitleRequest: Identifiable, Equatable {
    case install(HubAction, HubTitle)
    case uninstall(HubAction, HubTitle)
    case renameApps(HubTitle, HubAppNames)

    var id: String {
        switch self {
        case let .install(action, title): "install-\(action.id)-\(title.id)"
        case let .uninstall(action, title): "uninstall-\(action.id)-\(title.id)"
        case let .renameApps(_, names): "rename-\(names.name)-\(title.id)"
        }
    }

    var title: HubTitle {
        switch self {
        case let .install(_, title), let .uninstall(_, title), let .renameApps(title, _): title
        }
    }
}

extension HubTitle {
    /// The detail page's button label for the Settings app. Titles with their own app name it.
    var settingsButtonLabel: String {
        settingsLabel == "Settings" ? String(localized: "Settings") : String(localized: "Open \(settingsLabel)")
    }

    var openSettingsMenuLabel: String {
        settingsLabel == "Settings" ? String(localized: "Open Settings App") : String(localized: "Open \(settingsLabel)")
    }

    /// The button beside Play: Register Player Key while the key is missing, else the Settings app.
    var settingsCommand: TitleCommand? {
        if registerKeyTarget != nil { return .registerKey }
        return state.settingsApp?.ready == true ? .openSettings : nil
    }

    /// `locationExists` stands in for the disk check, so tests need no files.
    func menu(locationExists: Bool) -> TitleMenu {
        var menu = TitleMenu()
        switch primaryControl {
        case .play: menu.main.append(.play)
        case let .action(action): menu.main.append(.action(action))
        case nil: break
        }
        if let settingsCommand { menu.main.append(settingsCommand) }
        menu.showsInFinder = installLocationPath != nil && locationExists
        let groups = moreActionGroups
        menu.setup = groups.setup.map(TitleCommand.action)
        menu.maintenance = groups.maintenance.map(TitleCommand.action) + (appNames != nil ? [.renameApps] : [])
        menu.destructive = groups.destructive.map(TitleCommand.action)
        return menu
    }
}

// MARK: Dispatch

extension HubViewModel {
    /// The title the detail page shows and the menus act on: the selected one, else the default
    /// selection; nil before a snapshot and while the move of an earlier release's files is on screen.
    var selectedTitle: HubTitle? {
        guard let snapshot, !migrating, snapshot.migration?.waiting != true else { return nil }
        return snapshot.titles.first { $0.id == selectedTitleID } ?? snapshot.titles.defaultSelection
    }

    func menu(for title: HubTitle) -> TitleMenu {
        title.menu(locationExists: title.installLocationPath.map { FileManager.default.fileExists(atPath: $0) } ?? false)
    }

    /// Whether a command can run now. Every surface uses this, so they agree.
    static func isEnabled(_ command: TitleCommand, for title: HubTitle, busy: Bool,
                          pendingOpens: Set<String>, logsAvailable: Bool = true) -> Bool {
        switch command {
        case .play:
            return !busy && title.playEnabled && !pendingOpens.contains(title.apps.game)
        case .openSettings, .registerKey:
            return !busy && !pendingOpens.contains(title.apps.settings)
        case .renameApps:
            return !busy && title.appNames != nil && title.renameAppsLock == nil
        case .showInFinder:
            return true
        case .openLogsFolder:
            return logsAvailable
        case let .action(action):
            if busy { return false }
            if case let .action(primary)? = title.primaryControl, primary.id == action.id, title.error != nil {
                return false
            }
            // Uninstall waits until the game has stopped; the backend refuses it too.
            return action.kind != .destructive || !title.sessionActive
        }
    }

    func isEnabled(_ command: TitleCommand, for title: HubTitle) -> Bool {
        Self.isEnabled(command, for: title, busy: runningAction != nil || migrating || snapshot?.migration?.waiting == true,
                       pendingOpens: pendingOpens, logsAvailable: canOpenLogs)
    }

    /// Why a command is off, for a tooltip; nil when there is nothing to say.
    static func help(_ command: TitleCommand, for title: HubTitle) -> String? {
        switch command {
        case .play: title.needsCDKey ? HubUIText.cdKeyRequired : nil
        case .renameApps: title.renameAppsLock
        default: nil
        }
    }

    /// The single entry point for every surface. Does nothing when the command is off.
    func perform(_ command: TitleCommand, for title: HubTitle) {
        guard isEnabled(command, for: title) else { return }
        switch command {
        case .play:
            openApp(at: title.apps.game, for: title)
        case .openSettings, .registerKey:
            openApp(at: title.apps.settings, for: title)
        case .showInFinder:
            if let path = title.installLocationPath { reveal(path: path) }
        case .openLogsFolder:
            openLogsFolder()
        case .renameApps:
            if let names = title.appNames, pendingRequest == nil { pendingRequest = .renameApps(title, names) }
        case let .action(action):
            request(action, for: title)
        }
    }

    /// Starts a hub action: an import opens the file picker, uninstall asks what to remove, an
    /// install without a runtime asks how to get it, and anything else runs at once.
    func request(_ action: HubAction, for title: HubTitle) {
        guard runningAction == nil, pendingRequest == nil else { return }
        if action.kind == .import {
            chooseImportSource(for: title, action: action)
        } else if action.kind == .destructive {
            pendingRequest = .uninstall(action, title)
        } else if needsInstallSheet(action, for: title) {
            pendingRequest = .install(action, title)
        } else {
            run(action, for: title)
        }
    }

    /// The install sheet asks what the backend flagged (runtime, Openplanet) and shows the title's
    /// sign-in notice once per text.
    func needsInstallSheet(_ action: HubAction, for title: HubTitle) -> Bool {
        title.needsRuntimeChoice(for: action) || action.openplanetChoice
            || InstallNotices.needsAcknowledgement(title, defaults: defaults)
    }

    /// Runs the install with the sheet's answers and remembers the notice as read.
    func resolveInstall(_ choices: InstallChoices, action: HubAction, title: HubTitle) {
        pendingRequest = nil
        InstallNotices.acknowledge(title, defaults: defaults)
        run(action, for: title, runtime: action.runtimeChoice ? choices.runtime : nil,
            openplanet: action.openplanetChoice ? choices.openplanet : nil)
    }

    func resolveUninstall(_ choice: UninstallChoice, action: HubAction, title: HubTitle) {
        pendingRequest = nil
        run(action, for: title, includeSaves: choice.includesSaves, label: choice.label)
    }

    /// `name` nil restores the default name.
    func resolveRename(_ name: String?, title: HubTitle) {
        pendingRequest = nil
        renameApps(title: title, to: name)
    }

    func dismissRequest() {
        pendingRequest = nil
    }
}
