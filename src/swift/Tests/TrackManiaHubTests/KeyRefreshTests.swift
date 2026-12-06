import XCTest
@testable import TrackManiaHub

@MainActor
final class KeyRefreshTests: XCTestCase {
    private func model() throws -> HubViewModel {
        let name = "KeyRefreshTests-\(UUID().uuidString)"
        let defaults = try XCTUnwrap(UserDefaults(suiteName: name))
        addTeardownBlock { defaults.removePersistentDomain(forName: name) }
        let model = HubViewModel(backend: HubBackend(launcherURL: URL(fileURLWithPath: "/nonexistent")),
                                 defaults: defaults)
        model.keyPollInterval = .milliseconds(10)
        model.keyPollTimeout = .seconds(5)
        return model
    }

    private func snapshot(keyReady: Bool?, titleID: String = "tmu") -> HubSnapshot {
        var state = HubInstallationState()
        state.game = HubProbe(ready: true)
        state.gameApp = HubProbe(ready: true)
        if let keyReady { state.cdKey = HubProbe(ready: keyReady) }
        let title = HubTitle(id: titleID, name: "U", launcher: HubLauncher(label: "Open Launcher"),
                             requiresSerial: true, state: state)
        return HubSnapshot(schema: 3, titles: [title], error: nil)
    }

    private func finished(_ model: HubViewModel) async {
        await model.keyWatchTask?.value
    }

    func testActivationDecision() {
        let now = ContinuousClock.now
        let debounce = Duration.seconds(2)
        func allowed(busy: Bool = false, reloading: Bool = false, last: ContinuousClock.Instant?) -> Bool {
            HubViewModel.shouldRefreshOnActivation(busy: busy, reloading: reloading, lastReload: last,
                                                   now: now, debounce: debounce)
        }
        XCTAssertTrue(allowed(last: nil))
        XCTAssertTrue(allowed(last: now - .seconds(3)))
        XCTAssertFalse(allowed(last: now - .seconds(1)))
        XCTAssertFalse(allowed(busy: true, last: nil))
        XCTAssertFalse(allowed(reloading: true, last: nil))
    }

    func testKeyPending() {
        XCTAssertTrue(HubViewModel.keyPending(in: snapshot(keyReady: false), titleID: "tmu"))
        XCTAssertFalse(HubViewModel.keyPending(in: snapshot(keyReady: true), titleID: "tmu"))
        XCTAssertFalse(HubViewModel.keyPending(in: snapshot(keyReady: false), titleID: "gone"))
        XCTAssertFalse(HubViewModel.keyPending(in: nil, titleID: "tmu"))
    }

    func testWatcherStopsOnceKeyIsReady() async throws {
        let model = try model()
        model.apply(snapshot(keyReady: false))
        var calls = 0
        model.keyWatchReload = { [unowned model] in
            calls += 1
            model.apply(self.snapshot(keyReady: calls >= 3))
            return true
        }
        model.watchForCDKey(titleID: "tmu")
        await finished(model)
        XCTAssertEqual(calls, 3)
        XCTAssertEqual(model.snapshot?.titles.first?.needsCDKey, false)
    }

    func testWatcherStopsWhenTitleDisappears() async throws {
        let model = try model()
        model.apply(snapshot(keyReady: false))
        var calls = 0
        model.keyWatchReload = { [unowned model] in
            calls += 1
            model.apply(self.snapshot(keyReady: false, titleID: "other"))
            return true
        }
        model.watchForCDKey(titleID: "tmu")
        await finished(model)
        XCTAssertEqual(calls, 1)
    }

    func testWatcherStopsAfterFailedReload() async throws {
        let model = try model()
        model.apply(snapshot(keyReady: false))
        var calls = 0
        model.keyWatchReload = { calls += 1; return false }
        model.watchForCDKey(titleID: "tmu")
        await finished(model)
        XCTAssertEqual(calls, 1)
    }

    func testWatcherStopsAtTimeout() async throws {
        let model = try model()
        // A deadline already passed stops the watch before any reload, however
        // slow the runner; testWatcherStopsOnceKeyIsReady covers polling before it.
        model.keyPollTimeout = .zero
        model.apply(snapshot(keyReady: false))
        var calls = 0
        model.keyWatchReload = { calls += 1; return true }
        model.watchForCDKey(titleID: "tmu")
        await finished(model)
        XCTAssertEqual(calls, 0)
        XCTAssertEqual(model.snapshot?.titles.first?.needsCDKey, true)
    }

    func testStopCancelsWatcher() async throws {
        let model = try model()
        model.keyPollInterval = .seconds(30)
        model.apply(snapshot(keyReady: false))
        var calls = 0
        model.keyWatchReload = { calls += 1; return true }
        model.watchForCDKey(titleID: "tmu")
        let task = try XCTUnwrap(model.keyWatchTask)
        model.stopWatchingCDKey()
        await task.value
        XCTAssertEqual(calls, 0)
        XCTAssertNil(model.keyWatchTask)
    }

    func testNewWatchReplacesPrevious() async throws {
        let model = try model()
        model.keyPollInterval = .seconds(30)
        model.apply(snapshot(keyReady: false))
        model.watchForCDKey(titleID: "tmu")
        let first = try XCTUnwrap(model.keyWatchTask)
        model.watchForCDKey(titleID: "tmu")
        await first.value
        XCTAssertTrue(first.isCancelled)
        model.stopWatchingCDKey()
    }
}
