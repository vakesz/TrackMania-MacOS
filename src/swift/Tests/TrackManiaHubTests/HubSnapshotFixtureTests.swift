import XCTest
@testable import TrackManiaHub

/// Decodes tests/fixtures/hub/snapshot.json, a real `hub snapshot` that
/// tests/test_hub_backend.py keeps in the backend's shape, so both layers agree.
final class HubSnapshotFixtureTests: XCTestCase {
    private func fixture() throws -> Data {
        var root = URL(fileURLWithPath: #filePath)
        for _ in 0..<5 { root.deleteLastPathComponent() }
        return try Data(contentsOf: root.appendingPathComponent("tests/fixtures/hub/snapshot.json"))
    }

    func testTheBackendSnapshotFixtureDecodes() throws {
        let data = try fixture()
        let snapshot = try HubBackend.decodeSnapshot(data)
        let raw = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
        let entries = try XCTUnwrap(raw["titles"] as? [Any])

        XCTAssertEqual(snapshot.skippedTitles, [])
        XCTAssertEqual(snapshot.titles.count, entries.count)
        XCTAssertNotNil(snapshot.migration)
        XCTAssertNotNil(snapshot.storage)
        XCTAssertNotNil(snapshot.controllers)
        XCTAssertEqual(snapshot.controllers?.devices.count, 1)
        XCTAssertNotNil(snapshot.hubVersion)
        XCTAssertNotNil(snapshot.error)
        for title in snapshot.titles {
            for action in title.actions {
                if case .unknown = action.kind { XCTFail("\(title.id): \(action.id) has an unknown kind") }
            }
        }

        let titles = Dictionary(uniqueKeysWithValues: snapshot.titles.map { ($0.id, $0) })
        let placeholder = try XCTUnwrap(titles["broken"])
        XCTAssertNotNil(placeholder.error)
        XCTAssertEqual(placeholder.status, .unsupported)

        let installed = try XCTUnwrap(titles["tmnf"])
        XCTAssertNotNil(installed.launchOptions)
        XCTAssertNotNil(installed.appNames)
        let install = try XCTUnwrap(installed.actions.first { $0.id == "install" })
        XCTAssertTrue(install.runtimeChoice)
        XCTAssertTrue(installed.needsRuntimeChoice(for: install))

        let sunrise = try XCTUnwrap(titles["tm-sunrise-extreme"])
        XCTAssertNotNil(sunrise.trackPack)
        XCTAssertFalse(sunrise.includes.isEmpty)
    }

    func testTheTrackmania2020EntryDecodesTheConnectContract() throws {
        let snapshot = try HubBackend.decodeSnapshot(try fixture())
        let title = try XCTUnwrap(snapshot.titles.first { $0.kind == .ubisoftConnect })
        XCTAssertEqual(title.installerLabel, "Ubisoft Connect")
        XCTAssertEqual(title.settingsLabel, "Ubisoft Connect")
        XCTAssertEqual(title.openplanet, HubOpenplanet(enabled: true))
        XCTAssertNotNil(title.installNotice?.destination)
        XCTAssertNotNil(title.state.connect)
        XCTAssertNil(title.state.directx)
        XCTAssertNil(title.state.renderer)
        let install = try XCTUnwrap(title.actions.first { $0.id == "install" })
        XCTAssertTrue(install.runtimeChoice)
        XCTAssertTrue(install.openplanetChoice)
        let check = try XCTUnwrap(title.actions.first { $0.id == "check-download" })
        XCTAssertEqual(check.kind, .verify)
        XCTAssertFalse(check.openplanetChoice)
        XCTAssertFalse(title.summary.contains { $0.label == "DirectX" || $0.label == "Renderer" })
        XCTAssertTrue(title.summary.contains { $0.label == "Ubisoft Connect" && $0.symbol == "bag" })
        XCTAssertTrue(title.summary.contains { $0.label == "Ubisoft Connect app" })
    }

    func testOlderTitlesKeepTheirMainControl() throws {
        let snapshot = try HubBackend.decodeSnapshot(try fixture())
        for title in snapshot.titles where title.kind != .ubisoftConnect {
            // The rule before Connect titles existed.
            let before: PrimaryControl?
            if title.state.gameApp?.ready == true, title.state.game?.ready == true {
                before = .play
            } else {
                before = (title.actions.first(where: \.primary) ?? title.actions.first).map(PrimaryControl.action)
            }
            XCTAssertEqual(title.primaryControl, before, title.id)
            XCTAssertEqual(title.settingsLabel, "Settings", title.id)
            XCTAssertNil(title.installNotice, title.id)
            XCTAssertNil(title.openplanet, title.id)
        }
    }
}
