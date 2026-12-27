import XCTest
@testable import TrackManiaHub

extension XCTestCase {
    func decode(_ json: String) throws -> HubSnapshot {
        try JSONDecoder().decode(HubSnapshot.self, from: Data(json.utf8))
    }

    /// One title, decoded from its JSON object the way the hub reads a snapshot.
    func title(_ json: String) throws -> HubTitle {
        let data = Data(#"{"schema":3,"titles":[\#(json)]}"#.utf8)
        return try XCTUnwrap(HubBackend.decodeSnapshot(data).titles.first)
    }

    /// A view model whose launcher does not exist, with its own defaults.
    @MainActor
    func hubModel() throws -> HubViewModel {
        HubViewModel(backend: HubBackend(launcherURL: URL(fileURLWithPath: "/nonexistent")),
                     defaults: try temporaryDefaults())
    }

    /// Empty defaults for one test, stored in a temporary folder that is deleted afterwards. A plain suite name
    /// would leave an empty file in `~/Library/Preferences`, even after `removePersistentDomain`.
    @MainActor
    func temporaryDefaults() throws -> UserDefaults {
        let folder = FileManager.default.temporaryDirectory
            .appendingPathComponent("TrackManiaHubTests-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let suite = folder.appendingPathComponent("defaults").path
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        addTeardownBlock {
            UserDefaults.standard.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: folder)
        }
        return defaults
    }
}
