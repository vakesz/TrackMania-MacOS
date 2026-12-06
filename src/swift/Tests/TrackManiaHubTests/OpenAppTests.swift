import XCTest
@testable import TrackManiaHub

/// An opener that waits until the test lets it finish, as LaunchServices does for a script app.
@MainActor
private final class OpenGate {
    private(set) var calls: [URL] = []
    private var continuation: CheckedContinuation<Void, Error>?
    private var waiters: [CheckedContinuation<Void, Never>] = []

    func open(_ url: URL) async throws {
        calls.append(url)
        waiters.forEach { $0.resume() }
        waiters = []
        try await withCheckedThrowingContinuation { continuation = $0 }
    }

    /// Returns once the opener has been called.
    func called() async {
        if !calls.isEmpty { return }
        await withCheckedContinuation { waiters.append($0) }
    }

    func finish(throwing error: Error? = nil) {
        if let error { continuation?.resume(throwing: error) } else { continuation?.resume() }
        continuation = nil
    }
}

private struct OpenFailure: LocalizedError {
    var errorDescription: String? { "The application cannot be opened." }
}

@MainActor
final class OpenAppTests: XCTestCase {
    private func model() throws -> HubViewModel {
        let name = "OpenAppTests-\(UUID().uuidString)"
        let defaults = try XCTUnwrap(UserDefaults(suiteName: name))
        addTeardownBlock { defaults.removePersistentDomain(forName: name) }
        let model = HubViewModel(backend: HubBackend(launcherURL: URL(fileURLWithPath: "/nonexistent")),
                                 defaults: defaults)
        model.keyPollInterval = .seconds(60)
        model.keyPollTimeout = .seconds(120)
        return model
    }

    /// An existing folder standing in for an installed app bundle.
    private func appPath() throws -> String {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("OpenAppTests-\(UUID().uuidString).app")
        try FileManager.default.createDirectory(at: url, withIntermediateDirectories: false)
        addTeardownBlock { try? FileManager.default.removeItem(at: url) }
        return url.path
    }

    private func title(keyReady: Bool?) -> HubTitle {
        var state = HubInstallationState()
        state.game = HubProbe(ready: true)
        state.settingsApp = HubProbe(ready: true)
        if let keyReady { state.cdKey = HubProbe(ready: keyReady) }
        return HubTitle(id: "tmu", name: "U", requiresSerial: true, state: state)
    }

    private func settle(_ model: HubViewModel, path: String) async {
        let deadline = ContinuousClock.now + .seconds(30)
        while model.pendingOpens.contains(path), ContinuousClock.now < deadline {
            try? await Task.sleep(for: .milliseconds(5))
        }
    }

    func testOpenReturnsWhileLaunchServicesWaitsAndWatchesAtOnce() async throws {
        let model = try model()
        let gate = OpenGate()
        model.appOpener = gate.open
        let path = try appPath()
        model.openApp(at: path, for: title(keyReady: false))
        XCTAssertTrue(model.pendingOpens.contains(path))
        XCTAssertNotNil(model.keyWatchTask, "the key watch starts when the open is requested")
        await gate.called()
        XCTAssertEqual(gate.calls.map(\.path), [path])
        gate.finish()
        await settle(model, path: path)
        XCTAssertFalse(model.pendingOpens.contains(path))
        XCTAssertNotNil(model.keyWatchTask)
        XCTAssertNil(model.message)
        model.stopWatchingCDKey()
    }

    func testNoWatchForATitleWithItsKey() async throws {
        let model = try model()
        let gate = OpenGate()
        model.appOpener = gate.open
        let path = try appPath()
        model.openApp(at: path, for: title(keyReady: true))
        XCTAssertNil(model.keyWatchTask)
        await gate.called()
        gate.finish()
        await settle(model, path: path)
        XCTAssertNil(model.keyWatchTask)
    }

    func testFailureStopsTheWatchAndSaysWhy() async throws {
        let model = try model()
        let gate = OpenGate()
        model.appOpener = gate.open
        let path = try appPath()
        model.openApp(at: path, for: title(keyReady: false))
        XCTAssertNotNil(model.keyWatchTask)
        await gate.called()
        gate.finish(throwing: OpenFailure())
        await settle(model, path: path)
        XCTAssertNil(model.keyWatchTask)
        XCTAssertFalse(model.pendingOpens.contains(path))
        let message = try XCTUnwrap(model.message)
        XCTAssertTrue(message.contains("could not open"), message)
        XCTAssertTrue(message.contains("The application cannot be opened."), message)
    }

    func testSecondOpenOfAPendingAppIsIgnored() async throws {
        let model = try model()
        let gate = OpenGate()
        model.appOpener = gate.open
        let path = try appPath()
        model.openApp(at: path, for: title(keyReady: true))
        await gate.called()
        model.openApp(at: path, for: title(keyReady: true))
        for _ in 0..<50 { await Task.yield() }
        XCTAssertEqual(gate.calls.count, 1)
        gate.finish()
        await settle(model, path: path)
        XCTAssertFalse(model.pendingOpens.contains(path))
    }

    func testMissingAppNeverReachesTheOpener() throws {
        let model = try model()
        var opened = false
        model.appOpener = { _ in opened = true }
        model.openApp(at: "/nonexistent/Missing.app", for: title(keyReady: false))
        XCTAssertFalse(opened)
        XCTAssertNil(model.keyWatchTask)
        XCTAssertEqual(model.message, "This app has not been installed yet.")
    }
}
