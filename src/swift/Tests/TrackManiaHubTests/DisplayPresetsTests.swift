import XCTest
@testable import TrackManiaHub

/// The resolution and frame rate presets and the controller list (issue #33): decoding,
/// the set-defaults arguments, the Settings rules and the title page summary.
@MainActor
final class DisplayPresetsTests: XCTestCase {
    private func decode(_ json: String) throws -> HubSnapshot {
        try JSONDecoder().decode(HubSnapshot.self, from: Data(json.utf8))
    }

    func testDecodesThePresetsAndTheirDefaults() throws {
        let snapshot = try decode("""
        {"schema":3,"titles":[
        {"id":"a","name":"A","launchOptions":{"windowSize":"fullscreen","audio":"on","x87":"on","renderer":"d9vk",
        "resolution":"retina","frameRate":"60","editable":true,"reason":null,"resolutionSupported":true,
        "presetsReady":true}},
        {"id":"b","name":"B","launchOptions":{"windowSize":"fullscreen","audio":"on","x87":"on"}},
        {"id":"c","name":"C","launchOptions":{"windowSize":"fullscreen","audio":"on","x87":"on","frameRate":"120"}}]}
        """)
        let first = try XCTUnwrap(snapshot.titles[0].launchOptions)
        XCTAssertEqual(first.resolution, "retina")
        XCTAssertEqual(first.frameRate, "60")
        XCTAssertTrue(first.resolutionSupported)
        XCTAssertTrue(first.presetsReady)
        let older = try XCTUnwrap(snapshot.titles[1].launchOptions)
        XCTAssertEqual(older.resolution, "game")
        XCTAssertEqual(older.frameRate, "game")
        XCTAssertFalse(older.resolutionSupported)
        XCTAssertFalse(older.presetsReady)
        XCTAssertNil(snapshot.titles[2].launchOptions)
        XCTAssertEqual(snapshot.titles.count, 3)
    }

    func testDecodesControllersWithoutBreakingTheSnapshot() throws {
        let listed = try decode("""
        {"schema":3,"titles":[],"controllers":{"devices":[{"name":"Xbox Wireless Controller","vendorId":1118,
        "productId":2835,"transport":"Bluetooth"},{"vendorId":1},"pad"],"error":null}}
        """)
        XCTAssertEqual(listed.controllers,
                       HubControllers(devices: [HubController(name: "Xbox Wireless Controller", transport: "Bluetooth")]))
        let failed = try decode(#"{"schema":3,"titles":[],"controllers":{"devices":[],"error":"no ioreg"}}"#)
        XCTAssertEqual(failed.controllers?.error, "no ioreg")
        XCTAssertNil(try decode(#"{"schema":3,"titles":[]}"#).controllers)
        XCTAssertNil(try decode(#"{"schema":3,"titles":[],"controllers":"oops"}"#).controllers)
    }

    func testSetDefaultsArguments() {
        XCTAssertEqual(HubBackend.runArguments(titleID: "tmnf", actionID: "set-defaults", resolution: "native",
                                               frameRate: "display"),
                       ["hub", "run", "tmnf", "set-defaults", "--resolution", "native", "--frame-rate", "display"])
        XCTAssertEqual(HubBackend.runArguments(titleID: "tmnf", actionID: "set-defaults", audio: false,
                                               frameRate: "unlimited"),
                       ["hub", "run", "tmnf", "set-defaults", "--audio", "off", "--frame-rate", "unlimited"])
    }

    func testDraftSendsOnlyChangedPresets() {
        let options = HubLaunchOptions(resolution: "native", frameRate: "game")
        var draft = GameDefaultsDraft(options)
        XCTAssertTrue(draft.changes(from: options).isEmpty)
        draft.frameRate = "60"
        XCTAssertEqual(draft.changes(from: options), GameDefaultsChanges(frameRate: "60"))
        draft.resolution = "retina"
        XCTAssertEqual(draft.changes(from: options), GameDefaultsChanges(resolution: "retina", frameRate: "60"))
        XCTAssertTrue(SettingsGate.canApply(draft, options: options, sessionActive: false, busy: false))
    }

    func testPresetLocks() {
        XCTAssertNil(SettingsGate.presetsLock(HubLaunchOptions()))
        XCTAssertNil(SettingsGate.frameRateLock(HubLaunchOptions()))
        let old = HubLaunchOptions(presetsReady: false)
        XCTAssertEqual(SettingsGate.presetsLock(old), "Update the game's apps to use these settings.")
        XCTAssertEqual(SettingsGate.frameRateLock(old), SettingsGate.presetsLock(old))
        XCTAssertEqual(SettingsGate.frameRateLock(HubLaunchOptions(renderer: "wined3d-gl")),
                       "The frame rate applies only with the D9VK renderer.")
    }

    func testSummaryShowsWhatTheNextStartUses() {
        XCTAssertEqual(GameSettingsCard.display(HubLaunchOptions(resolution: "native")), "Full screen, this display")
        XCTAssertEqual(GameSettingsCard.display(HubLaunchOptions(resolution: "retina")),
                       "Full screen, this display (Retina)")
        XCTAssertEqual(GameSettingsCard.display(HubLaunchOptions(resolution: "retina", presetsReady: false)),
                       "Full screen")
        XCTAssertEqual(GameSettingsCard.display(HubLaunchOptions(resolution: "retina", resolutionSupported: false)),
                       "Full screen")
        XCTAssertEqual(GameSettingsCard.display(HubLaunchOptions(windowSize: "800x600", resolution: "native")),
                       "Window, 800 × 600")
        XCTAssertEqual(GameSettingsCard.frameRate(HubLaunchOptions()), "Game's setting")
        XCTAssertEqual(GameSettingsCard.frameRate(HubLaunchOptions(frameRate: "display")), "Match display")
        XCTAssertEqual(GameSettingsCard.frameRate(HubLaunchOptions(frameRate: "60")), "60 fps")
        XCTAssertEqual(GameSettingsCard.frameRate(HubLaunchOptions(frameRate: "unlimited")), "Unlimited")
        XCTAssertEqual(GameSettingsCard.frameRate(HubLaunchOptions(renderer: "wined3d-gl", frameRate: "60")),
                       "Game's setting")
    }

    func testControllersRowPrefersWhatTheGameCanUse() {
        let pad = HubController(name: "Xbox Wireless Controller", transport: "Bluetooth")
        let game = HubControllers(devices: [pad])
        XCTAssertEqual(GameSettingsCard.controllers(["Xbox Wireless Controller"], game: game),
                       "Xbox Wireless Controller")
        XCTAssertNil(GameSettingsCard.controllersNote(["Xbox Wireless Controller"], game: game))
        let none = HubControllers(devices: [])
        XCTAssertEqual(GameSettingsCard.controllers(["MFi Pad"], game: none), "None the game can use")
        XCTAssertEqual(GameSettingsCard.controllersNote(["MFi Pad"], game: none),
                       "macOS sees a controller that Wine cannot pass to the game.")
        XCTAssertEqual(GameSettingsCard.controllers([], game: none), "None connected")
        let failed = HubControllers(devices: [], error: "no ioreg")
        XCTAssertEqual(GameSettingsCard.controllers(["MFi Pad"], game: failed), "MFi Pad")
        XCTAssertNil(GameSettingsCard.controllersNote(["MFi Pad"], game: failed))
        XCTAssertNil(GameSettingsCard.controllersNote(["MFi Pad"], game: nil))
    }
}
