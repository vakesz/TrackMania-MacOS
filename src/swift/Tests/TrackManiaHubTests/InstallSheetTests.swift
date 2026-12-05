import XCTest
@testable import TrackManiaHub

@MainActor
final class InstallSheetTests: XCTestCase {
    private let notice = HubInstallNotice(text: "Sign in at your own risk.", url: "https://example.com/about")
    private let both = HubAction(id: "install", label: "Install or Repair", primary: true, kind: .install,
                                 runtimeChoice: true, openplanetChoice: true)
    private let openplanetOnly = HubAction(id: "install", label: "Install or Repair", primary: true,
                                           kind: .install, openplanetChoice: true)
    private let plain = HubAction(id: "install", label: "Install", primary: true, kind: .install)

    private func model() throws -> HubViewModel {
        let name = "InstallSheetTests-\(UUID().uuidString)"
        let defaults = try XCTUnwrap(UserDefaults(suiteName: name))
        addTeardownBlock { defaults.removePersistentDomain(forName: name) }
        return HubViewModel(backend: HubBackend(launcherURL: URL(fileURLWithPath: "/nonexistent")),
                            defaults: defaults)
    }

    private func title(_ action: HubAction, notice: HubInstallNotice? = nil,
                       openplanet: HubOpenplanet? = HubOpenplanet(enabled: true)) -> HubTitle {
        HubTitle(id: "t", name: "Trackmania (2020)", installNotice: notice, openplanet: openplanet, actions: [action])
    }

    func testTheBackendPassesTheFlags() {
        let args = HubBackend.runArguments(titleID: "t", actionID: "install", runtime: .build, openplanet: false)
        XCTAssertEqual(args, ["hub", "run", "t", "install", "--runtime", "build", "--openplanet", "off"])
        XCTAssertEqual(HubBackend.runArguments(titleID: "t", actionID: "install", openplanet: true).suffix(2),
                       ["--openplanet", "on"])
        XCTAssertFalse(HubBackend.runArguments(titleID: "t", actionID: "install").contains("--openplanet"))
        XCTAssertEqual(HubViewModel.echoedFlags(runtime: .download, includeSaves: false, appName: nil,
                                                resetAppName: false, trackPack: nil, openplanet: true),
                       " --runtime download --openplanet on")
    }

    func testSheetAppearsForAnyChoiceOrDueNotice() throws {
        let model = try model()
        XCTAssertTrue(model.needsInstallSheet(both, for: title(both)))
        XCTAssertTrue(model.needsInstallSheet(openplanetOnly, for: title(openplanetOnly)))
        XCTAssertTrue(model.needsInstallSheet(plain, for: title(plain, notice: notice)))
        XCTAssertFalse(model.needsInstallSheet(plain, for: title(plain)))
    }

    func testSheetContentAndPreset() {
        let content = InstallSheetContent(action: both, title: title(both, notice: notice), noticeDue: true)
        XCTAssertEqual(content.heading, "Install or Repair Trackmania (2020)")
        XCTAssertEqual(content.notice, notice)
        XCTAssertTrue(content.asksRuntime)
        XCTAssertTrue(content.asksOpenplanet)
        XCTAssertTrue(content.initial.openplanet)
        let off = InstallSheetContent(action: openplanetOnly, title: title(openplanetOnly, openplanet: HubOpenplanet(enabled: false)),
                                      noticeDue: false)
        XCTAssertFalse(off.initial.openplanet)
        XCTAssertNil(off.notice)
        XCTAssertFalse(off.asksRuntime)
        let unset = InstallSheetContent(action: openplanetOnly, title: title(openplanetOnly, openplanet: nil), noticeDue: false)
        XCTAssertTrue(unset.initial.openplanet)
    }

    func testCancelStartsNothingAndRemembersNothing() throws {
        let model = try model()
        let title = title(both, notice: notice)
        model.request(both, for: title)
        XCTAssertEqual(model.pendingRequest, .install(both, title))
        model.dismissRequest()
        XCTAssertNil(model.pendingRequest)
        XCTAssertNil(model.lastRun)
        XCTAssertTrue(InstallNotices.needsAcknowledgement(title, defaults: model.defaults))
    }

    func testInstallRunsAndAcknowledgesTheNoticeOncePerText() throws {
        let model = try model()
        let title = title(plain, notice: notice)
        model.request(plain, for: title)
        model.resolveInstall(InstallChoices(runtime: nil, openplanet: true), action: plain, title: title)
        XCTAssertEqual(model.lastRun?.actionID, "install")
        XCTAssertFalse(InstallNotices.needsAcknowledgement(title, defaults: model.defaults))
        XCTAssertFalse(model.needsInstallSheet(plain, for: title))
        let changed = HubTitle(id: "t", name: "T", installNotice: HubInstallNotice(text: "New text"), actions: [plain])
        XCTAssertTrue(InstallNotices.needsAcknowledgement(changed, defaults: model.defaults))
        let other = HubTitle(id: "u", name: "U", installNotice: notice, actions: [plain])
        XCTAssertTrue(InstallNotices.needsAcknowledgement(other, defaults: model.defaults))
    }

    func testNoticeKeyIsTitleAndShaOfText() {
        let key = InstallNotices.key(titleID: "t", text: "abc")
        XCTAssertEqual(key, "t:ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")
    }

    func testNoticeUrlMustBeHttps() {
        XCTAssertNotNil(notice.destination)
        XCTAssertNil(HubInstallNotice(text: "x", url: "http://example.com").destination)
        XCTAssertNil(HubInstallNotice(text: "x", url: nil).destination)
    }

    func testLenientDecoding() throws {
        let json = #"{"id":"x","installNotice":{"text":"t","url":null},"openplanet":{"enabled":false},"state":{"openplanet":{"ready":true}}}"#
        let title = try JSONDecoder().decode(HubTitle.self, from: Data(json.utf8))
        XCTAssertEqual(title.settingsLabel, "Settings")
        XCTAssertEqual(title.openplanet?.enabled, false)
        XCTAssertNotNil(title.installNotice)
        XCTAssertTrue(title.summary.contains { $0.label == "Openplanet" && $0.symbol == "puzzlepiece" })
        let bare = try JSONDecoder().decode(HubTitle.self, from: Data(#"{"id":"y"}"#.utf8))
        XCTAssertNil(bare.installNotice)
        XCTAssertNil(bare.openplanet)
        XCTAssertEqual(bare.summary.count, 7)
    }
}
