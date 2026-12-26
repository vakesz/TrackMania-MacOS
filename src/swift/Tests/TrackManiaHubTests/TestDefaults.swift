import XCTest

extension XCTestCase {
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
