import AppKit

@MainActor
final class HubAppDelegate: NSObject, NSApplicationDelegate {
    static let quitTimeout: Duration = .seconds(5)

    /// Set by the app once the window appears.
    weak var model: HubViewModel?
    private var terminationPending = false

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard let model, let label = model.runningActionLabel else { return .terminateNow }
        let alert = NSAlert()
        alert.messageText = String(localized: "Cancel “\(label)”?")
        alert.informativeText = String(localized: "Quitting stops it now. You can run it again later.")
        alert.addButton(withTitle: String(localized: "Quit & Cancel"))
        alert.addButton(withTitle: String(localized: "Keep Running"))
        guard alert.runModal() == .alertFirstButtonReturn else { return .terminateCancel }
        model.cancelRunning()
        guard model.runningAction != nil else { return .terminateNow }
        terminationPending = true
        model.onIdle = { [weak self] in self?.replyToTermination() }
        Task { [weak self] in
            try? await Task.sleep(for: Self.quitTimeout)
            self?.replyToTermination()
        }
        return .terminateLater
    }

    /// Replies exactly once, whether the process ended or the timeout fired.
    private func replyToTermination() {
        guard terminationPending else { return }
        terminationPending = false
        model?.onIdle = nil
        NSApp.reply(toApplicationShouldTerminate: true)
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        guard !flag else { return true }
        return !showMainWindow()
    }

    /// Installed titles that are ready, to play straight from the Dock.
    func applicationDockMenu(_ sender: NSApplication) -> NSMenu? {
        guard let model, let titles = model.snapshot?.titles.sidebarSections.installed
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
