import AppKit

@MainActor
final class HubAppDelegate: NSObject, NSApplicationDelegate {
    static let quitTimeout: Duration = .seconds(5)

    /// Set by the app once the window appears.
    weak var model: HubViewModel?
    private var terminationPending = false
    /// Shows the quit question; true when the player chose to quit. Replaced in tests.
    var confirmQuit: @MainActor (QuitPrompt) -> Bool = HubAppDelegate.ask
    /// Answers a deferred quit. Replaced in tests.
    var replyToQuit: @MainActor () -> Void = { NSApp.reply(toApplicationShouldTerminate: true) }

    /// The question asked before quitting while the hub is busy; nil when quitting is safe.
    struct QuitPrompt: Equatable {
        var title: String
        var message: String
        var confirm: String
        var cancel: String
        /// True when quitting stops the running action; false when the app waits for the move to end.
        var cancelsWork: Bool
    }

    static func quitPrompt(migrating: Bool, runningLabel: String?) -> QuitPrompt? {
        if migrating {
            return QuitPrompt(
                title: String(localized: "Files are still being moved"),
                message: String(localized: "TrackMania Mac closes by itself as soon as the move is finished."),
                confirm: String(localized: "Quit When Done"), cancel: String(localized: "Keep Running"), cancelsWork: false)
        }
        guard let runningLabel else { return nil }
        return QuitPrompt(
            title: String(localized: "Cancel “\(runningLabel)”?"),
            message: String(localized: "Quitting stops it now. You can run it again later."),
            confirm: String(localized: "Quit & Cancel"), cancel: String(localized: "Keep Running"), cancelsWork: true)
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        // A quit is already waiting: it alone gets the reply, and no second question is asked.
        if terminationPending { return .terminateCancel }
        guard let model, let prompt = Self.quitPrompt(migrating: model.migrating, runningLabel: model.runningActionLabel)
        else { return .terminateNow }
        guard confirmQuit(prompt) else { return .terminateCancel }
        if prompt.cancelsWork { model.cancelRunning() }
        // The work may have ended while the question was on screen.
        guard model.migrating || model.runningAction != nil else { return .terminateNow }
        terminationPending = true
        model.onIdle = { [weak self] in self?.replyToTermination() }
        if prompt.cancelsWork {
            Task { [weak self] in
                try? await Task.sleep(for: Self.quitTimeout)
                self?.replyToTermination()
            }
        } else {
            // No timeout: the hub reads the move's output, so quitting early would stop it.
            sender.hide(nil)
        }
        return .terminateLater
    }

    private static func ask(_ prompt: QuitPrompt) -> Bool {
        let alert = NSAlert()
        alert.messageText = prompt.title
        alert.informativeText = prompt.message
        // The safe choice is the default button, so Return keeps the work going.
        alert.addButton(withTitle: prompt.cancel)
        alert.addButton(withTitle: prompt.confirm)
        return alert.runModal() == .alertSecondButtonReturn
    }

    /// Replies exactly once, whether the work ended or the timeout fired.
    private func replyToTermination() {
        guard terminationPending else { return }
        terminationPending = false
        model?.onIdle = nil
        replyToQuit()
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        guard !flag else { return true }
        return !showMainWindow()
    }

    /// Installed titles that are ready, to play straight from the Dock.
    func applicationDockMenu(_ sender: NSApplication) -> NSMenu? {
        guard let model, !model.migrating, model.snapshot?.migration?.waiting != true,
              let titles = model.snapshot?.titles.sidebarSections.installed
            .filter({ $0.primaryControl == .play }), !titles.isEmpty else { return nil }
        let menu = NSMenu()
        menu.autoenablesItems = false
        menu.addItem(.sectionHeader(title: String(localized: "Play")))
        for title in titles {
            let item = NSMenuItem(title: title.name, action: #selector(playFromDock(_:)), keyEquivalent: "")
            item.target = self
            item.representedObject = title.id
            item.isEnabled = model.isEnabled(.play, for: title)
            menu.addItem(item)
        }
        return menu
    }

    /// Looks the title up again: the snapshot may have changed since the menu was built.
    @objc private func playFromDock(_ item: NSMenuItem) {
        guard let model, let id = item.representedObject as? String,
              let title = model.snapshot?.titles.first(where: { $0.id == id }) else { return }
        model.perform(.play, for: title)
    }

    /// Brings the hub window forward. Returns false when no window exists to show.
    @discardableResult
    func showMainWindow() -> Bool {
        let window = NSApp.windows.first { $0.identifier?.rawValue.contains("hub") == true }
            ?? NSApp.windows.first { $0.canBecomeMain }
        guard let window else { return false }
        window.makeKeyAndOrderFront(nil)
        NSApp.activate()
        return true
    }
}
