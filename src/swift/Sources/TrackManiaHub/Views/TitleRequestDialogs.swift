import SwiftUI

/// The dialogs and the sheet that title actions wait on, presented once for the whole window so
/// any surface (detail page, Game menu, context menu) can start them.
struct TitleRequestDialogs: ViewModifier {
    @ObservedObject var model: HubViewModel

    func body(content: Content) -> some View {
        content
            .sheet(item: sheetRequest) { request in
                if case let .install(action, title) = request {
                    InstallSheet(
                        content: InstallSheetContent(
                            action: action, title: title,
                            noticeDue: InstallNotices.needsAcknowledgement(title, defaults: model.defaults)),
                        onInstall: { model.resolveInstall($0, action: action, title: title) },
                        onCancel: { model.dismissRequest() })
                } else if case let .renameApps(title, names) = request {
                    RenameAppsSheet(names: names) { model.resolveRename($0, title: title) }
                }
            }
            .confirmationDialog(
                "Uninstall \(model.pendingRequest?.title.name ?? "")?",
                isPresented: presented { if case .uninstall = $0 { true } else { false } },
                titleVisibility: .visible,
                presenting: model.pendingRequest
            ) { request in
                if case let .uninstall(action, title) = request {
                    // Keeping saves comes first; removing them is never the only or default choice
                    // unless saves are all that is left.
                    ForEach(UninstallChoice.choices(for: title), id: \.self) { choice in
                        Button(choice.label, role: .destructive) {
                            model.resolveUninstall(choice, action: action, title: title)
                        }
                    }
                }
                Button("Cancel", role: .cancel) { model.dismissRequest() }
            } message: { request in
                Text(HubUIText.uninstall(request.title))
            }
            .confirmationDialog(
                "Close Ubisoft Connect?",
                isPresented: presented { if case .closeConnect = $0 { true } else { false } },
                titleVisibility: .visible,
                presenting: model.pendingRequest
            ) { request in
                if case let .closeConnect(title, next) = request {
                    Button(next == nil ? HubUIText.closeConnect : HubUIText.closeConnectAndContinue) {
                        model.resolveCloseConnect(title: title, next: next)
                    }
                }
                Button("Cancel", role: .cancel) { model.dismissRequest() }
            } message: { request in
                if case let .closeConnect(title, next) = request {
                    Text(HubUIText.closeConnectMessage(title, next: next))
                }
            }
    }

    /// The requests that ask in a sheet; the others ask in a confirmation dialog.
    private var sheetRequest: Binding<TitleRequest?> {
        Binding(
            get: {
                switch model.pendingRequest {
                case .install, .renameApps: model.pendingRequest
                case .uninstall, .closeConnect, nil: nil
                }
            },
            set: { if $0 == nil { model.dismissRequest() } })
    }

    /// Shown while the pending request matches; closing the dialog clears it.
    private func presented(_ matches: @escaping (TitleRequest) -> Bool) -> Binding<Bool> {
        Binding(
            get: { model.pendingRequest.map(matches) ?? false },
            set: { if !$0, model.pendingRequest.map(matches) == true { model.dismissRequest() } })
    }
}

/// A title's commands as menu buttons, one group per divider. The Game menu, the sidebar's
/// context menu and the detail page's More menu all use it.
struct TitleCommandItems: View {
    let title: HubTitle
    let groups: [[TitleCommand]]
    @ObservedObject var model: HubViewModel
    /// The Game menu shows the keyboard shortcuts; other menus would register them twice.
    var showsShortcuts = false
    var onPerform: () -> Void = {}

    var body: some View {
        let groups = groups.filter { !$0.isEmpty }
        ForEach(Array(groups.enumerated()), id: \.offset) { index, group in
            if index > 0 { Divider() }
            ForEach(group) { command in
                item(command)
            }
        }
    }

    @ViewBuilder
    private func item(_ command: TitleCommand) -> some View {
        let button = Button(command.label(for: title), role: command.isDestructive ? .destructive : nil) {
            model.perform(command, for: title)
            onPerform()
        }
        .disabled(!model.isEnabled(command, for: title))
        .help(HubViewModel.help(command, for: title) ?? "")
        switch (showsShortcuts, command) {
        case (true, .play): button.keyboardShortcut(.return, modifiers: .command)
        case (true, .openLogsFolder): button.keyboardShortcut("l", modifiers: [.option, .command])
        default: button
        }
    }
}

/// The destructive buttons of the uninstall dialog, chosen from the backend's preview.
enum UninstallChoice: Hashable {
    case keepSaves, everything, gameOnly, savesOnly

    var label: String {
        switch self {
        case .keepSaves: String(localized: "Remove Game, Keep Saves")
        case .everything: String(localized: "Remove Everything Including Saves")
        case .gameOnly: String(localized: "Remove Game")
        case .savesOnly: String(localized: "Remove Saves")
        }
    }

    var includesSaves: Bool { self == .everything || self == .savesOnly }

    static func choices(for title: HubTitle) -> [UninstallChoice] {
        guard let removal = title.removal else { return [.gameOnly] }
        switch (removal.items.isEmpty, removal.saves != nil) {
        case (false, true): return [.keepSaves, .everything]
        case (true, true): return [.savesOnly]
        case (false, false), (true, false): return [.gameOnly]
        }
    }
}

enum HubUIText {
    static let registerKeyButton = String(localized: "Register Player Key")
    static let registerKeyNote = String(localized: "First time? Register your player key, then press Play. Play can't ask for the key itself.")
    static let cdKeyRequired = String(localized: "CD key required")
    static let connectRunning = String(localized: "Ubisoft Connect is running")
    static let closeConnect = String(localized: "Close Ubisoft Connect")
    static let closeConnectAndContinue = String(localized: "Close and Continue")

    /// `next` is the action that needs Connect closed, nil when the player only closes it.
    static func closeConnectMessage(_ title: HubTitle, next: HubAction?) -> String {
        let quits = String(localized: "If \(title.name) is running, it quits too.")
        guard let next else { return quits }
        let name = next.label.trimmingCharacters(in: CharacterSet(charactersIn: "…"))
        return String(localized: "Connect stays open in the menu bar after you play. \(name) can only start once it is closed.")
            + " " + quits
    }

    static let cdKeyHelpLink = String(localized: "How to get your CD key")

    /// The dialog message: every path the backend reported, then the saves folder.
    static func uninstall(_ title: HubTitle) -> String {
        let removal = title.removal ?? HubRemoval()
        var parts: [String] = []
        if !removal.items.isEmpty {
            let lines = removal.items.map { "• \($0.label): \(display($0.path))" }
            parts.append(String(localized: "This removes:") + "\n" + lines.joined(separator: "\n"))
        }
        if let saves = removal.saves.map(display) {
            parts.append(removal.items.isEmpty
                ? String(localized: "Only your saved data is left, in \(saves). Removing it deletes this game's saves, replays, tracks and settings. This cannot be undone.")
                : String(localized: "Your saves, replays, tracks and settings are in \(saves). \"Remove Everything Including Saves\" deletes that folder too. This cannot be undone."))
        } else {
            parts.append(String(localized: "No saved data was found for this game."))
        }
        parts.append(String(localized: "The Wine runtime and downloads shared with other games are kept."))
        return parts.joined(separator: "\n\n")
    }

    /// Display only: the home folder shown as ~. The backend acts on the full path.
    private static func display(_ path: String) -> String {
        (path as NSString).abbreviatingWithTildeInPath
    }
}
