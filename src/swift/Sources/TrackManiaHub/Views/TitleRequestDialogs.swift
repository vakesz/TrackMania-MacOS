import SwiftUI

/// The dialogs and the sheet that title actions wait on, presented once for the whole window so
/// any surface (detail page, Game menu, context menu) can start them.
struct TitleRequestDialogs: ViewModifier {
    @ObservedObject var model: HubViewModel

    func body(content: Content) -> some View {
        content
            .sheet(item: renameRequest) { request in
                if case let .renameApps(title, names) = request {
                    RenameAppsSheet(names: names) { model.resolveRename($0, title: title) }
                }
            }
            .confirmationDialog(
                "Install the Wine runtime",
                isPresented: presented { if case .chooseRuntime = $0 { true } else { false } },
                titleVisibility: .visible,
                presenting: model.pendingRequest
            ) { request in
                if case let .chooseRuntime(action, title) = request {
                    Button("Download Prebuilt (Recommended)") {
                        model.resolveRuntime(.download, action: action, title: title)
                    }
                    Button("Build from Source…") {
                        model.resolveRuntime(.build, action: action, title: title)
                    }
                }
                Button("Cancel", role: .cancel) { model.dismissRequest() }
            } message: { _ in
                Text("Downloading fetches the verified runtime for this release and takes a few minutes. "
                    + "Building from source clones this hub's exact source and the pinned upstream projects, "
                    + "then compiles them; it needs Xcode, Rosetta 2 and Homebrew, can take hours, "
                    + "and removes its build files when it succeeds.")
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
    }

    private var renameRequest: Binding<TitleRequest?> {
        Binding(
            get: { if case .renameApps = model.pendingRequest { model.pendingRequest } else { nil } },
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
        let button = Button(command.label, role: command.isDestructive ? .destructive : nil) {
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
    static let cdKeyHelpLink = String(localized: "How to get your CD key")

    /// The dialog message: every path the backend reported, then the saves folder.
    static func uninstall(_ title: HubTitle) -> String {
        guard let removal = title.removal else {
            let removed = title.locations?.prefix ?? String(localized: "this game's Wine prefix")
            let kept = title.locations?.userdata.map { String(localized: "your saved data at \($0)") }
                ?? String(localized: "your saved data")
            return String(localized: "This removes \(removed). It keeps \(kept) and the runtime.")
        }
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
