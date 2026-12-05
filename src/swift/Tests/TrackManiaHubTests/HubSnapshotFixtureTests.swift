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
}
