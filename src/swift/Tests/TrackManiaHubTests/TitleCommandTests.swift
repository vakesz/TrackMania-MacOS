import XCTest
@testable import TrackManiaHub

@MainActor
final class TitleCommandTests: XCTestCase {
    private let install = HubAction(id: "install", label: "Install", primary: true, kind: .install)
    private let verify = HubAction(id: "verify", label: "Verify", kind: .verify)
    private let uninstall = HubAction(id: "uninstall", label: "Uninstall…", kind: .destructive)
    private let names = HubAppNames(name: "TMU", defaultName: "TrackMania United Forever")
    private let apps = HubApps(game: "/Apps/Game.app", settings: "/Apps/Settings.app")

    private func model() throws -> HubViewModel {
        let name = "TitleCommandTests-\(UUID().uuidString)"
        let defaults = try XCTUnwrap(UserDefaults(suiteName: name))
        addTeardownBlock { defaults.removePersistentDomain(forName: name) }
        return HubViewModel(backend: HubBackend(launcherURL: URL(fileURLWithPath: "/nonexistent")),
                            defaults: defaults)
    }

    private func playable(sessionActive: Bool = false, error: String? = nil) -> HubTitle {
        HubTitle(id: "t", name: "T", error: error, locations: HubLocations(gameDir: "/g"),
                 sessionActive: sessionActive,
                 state: HubInstallationState(game: true, gameApp: true, settingsApp: true), apps: apps,
                 actions: [install, verify, uninstall], appNames: names)
    }

    func testPlayableMenuGroups() {
        let menu = playable().menu(locationExists: true)
        XCTAssertEqual(menu.main, [.play, .openSettings])
        XCTAssertEqual(menu.setup, [.action(install)])
        XCTAssertEqual(menu.maintenance, [.action(verify), .renameApps])
        XCTAssertEqual(menu.destructive, [.action(uninstall)])
        XCTAssertEqual(menu.moreGroups, [[.action(install)],
                                         [.action(verify), .renameApps, .showInFinder, .openLogsFolder],
                                         [.action(uninstall)]])
        XCTAssertEqual(menu.menuGroups.first, [.play, .openSettings])
        XCTAssertEqual(menu.menuGroups[1], [.showInFinder])
        XCTAssertEqual(menu.contextGroups.first, [.play])
        XCTAssertEqual(menu.menuGroups.last, [.action(uninstall)])
    }

    func testFreshTitleListsPlayOffAndThePrimaryAction() {
        let title = HubTitle(id: "t", name: "T", actions: [install, verify])
        let menu = title.menu(locationExists: false)
        XCTAssertEqual(menu.main, [.action(install)])
        XCTAssertFalse(menu.showsInFinder)
        XCTAssertEqual(menu.menuGroups.first, [.play, .action(install)])
        XCTAssertEqual(menu.contextGroups.first, [.action(install)])
        XCTAssertFalse(HubViewModel.isEnabled(.play, for: title, busy: false, pendingOpens: []))
        XCTAssertTrue(HubViewModel.isEnabled(.action(install), for: title, busy: false, pendingOpens: []))
    }

    func testShowInFinderNeedsALocationOnDisk() {
        XCTAssertFalse(playable().menu(locationExists: false).showsInFinder)
        XCTAssertFalse(HubTitle(id: "t", name: "T").menu(locationExists: true).showsInFinder)
        XCTAssertFalse(HubTitle(id: "t", name: "T").menu(locationExists: true).maintenance.contains(.renameApps))
    }

    func testSettingsCommand() {
        XCTAssertNil(HubTitle(id: "t", name: "T").settingsCommand)
        XCTAssertEqual(playable().settingsCommand, .openSettings)
        var state = HubInstallationState(game: true, gameApp: true, settingsApp: true)
        state.cdKey = HubProbe(ready: false)
        let keyless = HubTitle(id: "t", name: "T", requiresSerial: true, state: state)
        XCTAssertEqual(keyless.settingsCommand, .registerKey)
        XCTAssertEqual(TitleCommand.registerKey.label, HubUIText.registerKeyButton)
        XCTAssertEqual(TitleCommand.openSettings.label, "Open Settings App")
        XCTAssertFalse(HubViewModel.isEnabled(.play, for: keyless, busy: false, pendingOpens: []))
        XCTAssertEqual(HubViewModel.help(.play, for: keyless), HubUIText.cdKeyRequired)
    }

    func testLogsCommandNeedsAReportedFolder() {
        let title = playable()
        XCTAssertFalse(HubViewModel.isEnabled(.openLogsFolder, for: title, busy: false, pendingOpens: [], logsAvailable: false))
        XCTAssertTrue(HubViewModel.isEnabled(.openLogsFolder, for: title, busy: false, pendingOpens: [], logsAvailable: true))
    }

    func testPlayIsOffWhileBusy() {
        XCTAssertFalse(HubViewModel.isEnabled(.play, for: playable(), busy: true, pendingOpens: []))
    }

    func testQuitPrompt() {
        XCTAssertNil(HubAppDelegate.quitPrompt(migrating: false, runningLabel: nil))
        let move = HubAppDelegate.quitPrompt(migrating: true, runningLabel: nil)
        XCTAssertEqual(move?.cancelsWork, false)
        XCTAssertEqual(move?.cancel, "Keep Running")
        let running = HubAppDelegate.quitPrompt(migrating: false, runningLabel: "Install")
        XCTAssertEqual(running?.cancelsWork, true)
    }

    func testSettingsStatusBelongsToItsPane() {
        let status = SettingsStatus(pane: .games, outcome: .done("Saved"))
        XCTAssertEqual(status.pane, .games)
        XCTAssertNotEqual(status, SettingsStatus(pane: .storage, outcome: .done("Saved")))
    }

    func testEnabledRules() {
        let title = playable()
        let enabled = { (command: TitleCommand, busy: Bool, opens: Set<String>) in
            HubViewModel.isEnabled(command, for: title, busy: busy, pendingOpens: opens)
        }
        XCTAssertTrue(enabled(.play, false, []))
        XCTAssertFalse(enabled(.play, true, []))
        XCTAssertFalse(enabled(.play, false, [apps.game]))
        XCTAssertTrue(enabled(.openSettings, false, [apps.game]))
        XCTAssertFalse(enabled(.openSettings, false, [apps.settings]))
        XCTAssertFalse(enabled(.action(verify), true, []))
        XCTAssertTrue(enabled(.renameApps, false, []))
        XCTAssertFalse(enabled(.renameApps, true, []))
        // Finder and logs never wait on a run.
        XCTAssertTrue(enabled(.showInFinder, true, []))
        XCTAssertTrue(enabled(.openLogsFolder, true, []))
    }

    func testRunningGameBlocksUninstallAndRenameOnly() {
        let title = playable(sessionActive: true)
        XCTAssertFalse(HubViewModel.isEnabled(.action(uninstall), for: title, busy: false, pendingOpens: []))
        XCTAssertFalse(HubViewModel.isEnabled(.renameApps, for: title, busy: false, pendingOpens: []))
        XCTAssertTrue(HubViewModel.isEnabled(.action(verify), for: title, busy: false, pendingOpens: []))
        XCTAssertNotNil(HubViewModel.help(.renameApps, for: title))
    }

    func testAnErrorTurnsOffOnlyThePrimaryAction() {
        let title = HubTitle(id: "t", name: "T", error: "Broken", actions: [install, verify])
        XCTAssertFalse(HubViewModel.isEnabled(.action(install), for: title, busy: false, pendingOpens: []))
        XCTAssertTrue(HubViewModel.isEnabled(.action(verify), for: title, busy: false, pendingOpens: []))
    }

    func testUninstallAsksFirst() throws {
        let model = try model()
        let title = playable()
        model.perform(.action(uninstall), for: title)
        XCTAssertEqual(model.pendingRequest, .uninstall(uninstall, title))
        XCTAssertNil(model.lastRun)
        model.resolveUninstall(.everything, action: uninstall, title: title)
        XCTAssertNil(model.pendingRequest)
        XCTAssertEqual(model.lastRun?.actionID, "uninstall")
        XCTAssertEqual(model.lastRun?.actionLabel, UninstallChoice.everything.label)
    }

    func testInstallWithoutRuntimeAsksHowToGetIt() throws {
        let model = try model()
        // The backend flags the install actions that need a runtime first.
        let install = HubAction(id: "install", label: "Install", primary: true, kind: .install, runtimeChoice: true)
        let title = HubTitle(id: "t", name: "T", actions: [install])
        model.request(install, for: title)
        XCTAssertEqual(model.pendingRequest, .install(install, title))
        // A second request waits until the first one is answered.
        model.request(verify, for: title)
        XCTAssertNil(model.lastRun)
        model.dismissRequest()
        XCTAssertNil(model.pendingRequest)
        XCTAssertNil(model.lastRun)
    }

    func testOtherActionsRunAtOnce() throws {
        let model = try model()
        let title = playable()
        model.perform(.action(verify), for: title)
        XCTAssertNil(model.pendingRequest)
        XCTAssertEqual(model.lastRun?.actionID, "verify")
        XCTAssertEqual(model.lastRun?.titleID, "t")
    }

    func testRenameAppsOpensTheSheetForThatTitle() throws {
        let model = try model()
        let title = playable()
        model.perform(.renameApps, for: title)
        XCTAssertEqual(model.pendingRequest, .renameApps(title, names))
        XCTAssertEqual(model.pendingRequest?.title.id, "t")
        model.resolveRename("Mine", title: title)
        XCTAssertNil(model.pendingRequest)
        XCTAssertEqual(model.lastRun?.actionID, "rename-apps")
    }

    func testSelectedTitleIsNilWhileFilesMove() throws {
        let model = try model()
        XCTAssertNil(model.selectedTitle)
        model.apply(HubSnapshot(schema: 1, titles: [playable()], error: nil))
        XCTAssertEqual(model.selectedTitle?.id, "t")
        model.apply(HubSnapshot(schema: 1, titles: [playable()], error: nil,
                                migration: HubMigration(state: .blocked)))
        XCTAssertNil(model.selectedTitle)
    }

    func testSelectedTitleFallsBackLikeTheDetailPage() throws {
        let model = try model()
        model.apply(HubSnapshot(schema: 1, titles: [playable()], error: nil))
        model.selectedTitleID = "gone"
        XCTAssertEqual(model.selectedTitle?.id, "t")
        model.selectedTitleID = nil
        XCTAssertEqual(model.selectedTitle?.id, "t")
    }
}

/// Nothing about a title that is not a Connect title may change which control leads.
@MainActor
final class PrimaryControlTests: XCTestCase {
    private let install = HubAction(id: "install", label: "Install", primary: true, kind: .install)
    private let uninstall = HubAction(id: "uninstall", label: "Uninstall…", kind: .destructive)
    private let apps = HubAction(id: "apps", label: "Create Apps", primary: true, kind: .apps)
    private let reinstall = HubAction(id: "install", label: "Reinstall", kind: .install)
    private let appPaths = HubApps(game: "/Apps/Game.app", settings: "/Apps/Settings.app")

    func testFullyInstalledNationsForeverPlays() {
        let title = HubTitle(id: "tmnf", name: "N", state: HubInstallationState(game: true, gameApp: true, settingsApp: true),
                             apps: appPaths, actions: [reinstall, uninstall])
        XCTAssertEqual(title.primaryControl, .play)
        XCTAssertEqual(title.menu(locationExists: true).main, [.play, .openSettings])
    }

    func testPartlyInstalledNationsForeverLeadsWithItsPrimaryAction() {
        let title = HubTitle(id: "tmnf", name: "N", state: HubInstallationState(), actions: [install, uninstall])
        XCTAssertEqual(title.primaryControl, .action(install))
        let partly = HubTitle(id: "tmnf", name: "N", state: HubInstallationState(game: true),
                              actions: [install, uninstall])
        XCTAssertEqual(partly.primaryControl, .action(install))
    }

    func testImportedTitleNeedingAppsLeadsWithTheAppsAction() {
        let title = HubTitle(id: "tmu", name: "U", state: HubInstallationState(game: true),
                             actions: [reinstall, apps, uninstall])
        XCTAssertEqual(title.primaryControl, .action(apps))
        XCTAssertEqual(title.menu(locationExists: true).main, [.action(apps)])
    }

    func testOnlyATitleWithoutAPrimaryActionHandsOverToSettings() {
        let ready = HubInstallationState(settingsApp: true)
        let title = HubTitle(id: "c", name: "C", state: ready, apps: appPaths, actions: [reinstall, uninstall])
        XCTAssertNil(title.primaryControl)
        XCTAssertEqual(title.menu(locationExists: false).main, [.openSettings])
    }

    func testSettingsLabelNamesTheButtonAndMenuItem() {
        let plain = HubTitle(id: "t", name: "T")
        XCTAssertEqual(plain.settingsButtonLabel, "Settings")
        XCTAssertEqual(TitleCommand.openSettings.label(for: plain), "Open Settings App")
        let connect = HubTitle(id: "c", name: "C", settingsLabel: "Ubisoft Connect")
        XCTAssertEqual(connect.settingsButtonLabel, "Open Ubisoft Connect")
        XCTAssertEqual(TitleCommand.openSettings.label(for: connect), "Open Ubisoft Connect")
    }
}
