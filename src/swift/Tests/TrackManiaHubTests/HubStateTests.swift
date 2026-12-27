import XCTest
@testable import TrackManiaHub

/// View model states that need a launcher to answer: quitting, reloading and the pending move.
@MainActor
final class HubStateTests: XCTestCase {
    private var folder = URL(fileURLWithPath: "/")

    private func model(_ script: String) throws -> HubViewModel {
        folder = FileManager.default.temporaryDirectory
            .appendingPathComponent("trackmania-hub-state-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        addTeardownBlock { [folder] in try? FileManager.default.removeItem(at: folder) }
        let url = folder.appendingPathComponent("launcher.sh")
        try ("#!/bin/sh\ncd '\(folder.path)' || exit 1\n" + script).write(to: url, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: url.path)
        return HubViewModel(backend: HubBackend(launcherURL: url), defaults: try temporaryDefaults())
    }

    func testQuitDuringMigrationWaitsForTheMove() async throws {
        let model = try model("""
            if test "$2" = migrate; then
              while ! test -e go; do sleep 0.05; done
              echo moved && echo relinked && touch relinked
              exit 0
            fi
            echo '{"schema":3,"titles":[]}'
            """)
        let delegate = HubAppDelegate()
        delegate.model = model
        var questions = 0
        delegate.confirmQuit = { _ in questions += 1; return true }
        let replied = expectation(description: "quit answered")
        delegate.replyToQuit = { replied.fulfill() }
        model.migrate()

        XCTAssertEqual(delegate.applicationShouldTerminate(.shared), .terminateLater)
        // A second Cmd-Q while waiting asks nothing and leaves the first quit pending.
        XCTAssertEqual(delegate.applicationShouldTerminate(.shared), .terminateCancel)
        XCTAssertEqual(questions, 1)

        FileManager.default.createFile(atPath: folder.appendingPathComponent("go").path, contents: nil)
        await fulfillment(of: [replied], timeout: 30)
        XCTAssertFalse(model.migrating)
        XCTAssertNil(model.migrationFailure)
        XCTAssertTrue(FileManager.default.fileExists(atPath: folder.appendingPathComponent("relinked").path))
    }

    func testSuccessfulReloadClearsTheReloadErrorOnly() async throws {
        let model = try model("""
            if test -e broken; then echo 'error: boom' >&2; exit 1; fi
            echo '{"schema":3,"titles":[{"id":"a","name":"A"}]}'
            """)
        func reload() async {
            model.reload(clearMessage: false)
            await model.reloadTask?.value
        }
        await reload()
        let title = try XCTUnwrap(model.snapshot?.titles.first)
        let broken = folder.appendingPathComponent("broken")

        FileManager.default.createFile(atPath: broken.path, contents: nil)
        await reload()
        XCTAssertEqual(model.message(for: title), "error: boom\n")
        try FileManager.default.removeItem(at: broken)
        await reload()
        XCTAssertNil(model.message(for: title))

        model.openApp(at: "/nonexistent/A.app", for: title)
        await reload()
        XCTAssertEqual(model.message(for: title), "This app has not been installed yet.")
    }

    func testSettingsAreBusyWhileFilesWaitToMove() throws {
        let model = try model("exit 0\n")
        XCTAssertFalse(model.isBusy)
        model.apply(HubSnapshot(schema: 3, titles: [], error: nil, migration: HubMigration(state: .blocked)))
        XCTAssertTrue(model.isBusy)
        model.clean(.downloads)
        XCTAssertNil(model.runningAction)
    }
}
