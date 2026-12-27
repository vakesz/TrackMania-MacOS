import AppKit
import XCTest
@testable import TrackManiaHub

private final class OutputProbe: @unchecked Sendable {
    private let lock = NSLock()
    private var firstOutputDelay: TimeInterval?

    func record(_ text: String, since start: Date) {
        guard text.contains("first output") else { return }
        lock.lock()
        firstOutputDelay = Date().timeIntervalSince(start)
        lock.unlock()
    }

    var delay: TimeInterval? {
        lock.lock()
        defer { lock.unlock() }
        return firstOutputDelay
    }
}

final class HubModelsTests: XCTestCase {
    func testDecodesVersionedSnapshot() throws {
        let data = Data("""
        {"schema":3,"titles":[{"id":"tmnf","name":"TrackMania Nations Forever","shortName":"TMNF","status":"supported","notes":"Ready","engine":"tmf-classic","kind":"online","icon":"/tmp/tmnf.icns","error":null,"requiresSerial":false,"state":{"runtime":{"ready":true,"note":"Wine present"},"prefix":{"ready":true},"directx":{"ready":true},"renderer":{"ready":true},"game":{"ready":true},"gameApp":{"ready":true}},"apps":{"game":"/Applications/Game.app"},"launcher":{"label":"Open Launcher"},"actions":[{"id":"update","label":"Check for Updates","primary":false,"kind":"verify"}]}]}
        """.utf8)
        let snapshot = try JSONDecoder().decode(HubSnapshot.self, from: data)
        XCTAssertEqual(snapshot.schema, 3)
        XCTAssertEqual(snapshot.titles.single?.summary.count, 6)
        XCTAssertEqual(snapshot.titles.single?.launcher, HubLauncher(label: "Open Launcher"))
        XCTAssertEqual(snapshot.titles.single?.summary.allSatisfy(\.ready), true)
        XCTAssertEqual(snapshot.titles.single?.kind, .online)
        XCTAssertEqual(snapshot.titles.single?.actions.single?.kind, .verify)
        XCTAssertEqual(snapshot.titles.single?.actions.single?.id, "update")
        XCTAssertTrue(snapshot.titles.single?.state.gameApp?.ready == true)
        XCTAssertNil(snapshot.error)
    }

    func testLauncherDecodesALabelAndDropsAnythingElse() throws {
        func launcher(_ json: String) throws -> HubLauncher? {
            try JSONDecoder().decode(HubTitle.self, from: Data(#"{"id":"x","launcher":\#(json)}"#.utf8)).launcher
        }
        XCTAssertEqual(try launcher(#"{"label":"Open Ubisoft Connect"}"#), HubLauncher(label: "Open Ubisoft Connect"))
        XCTAssertNil(try launcher("null"))
        XCTAssertNil(try launcher(#"{"label":"  "}"#))
        XCTAssertNil(try launcher(#"{"label":5}"#))
        XCTAssertNil(try launcher(#""Open""#))
    }

    func testCompactNameShortensTrackManiaPrefixOnly() {
        XCTAssertEqual(HubTitle(id: "tmnf", name: "TrackMania Nations Forever").compactName, "TM Nations Forever")
        XCTAssertEqual(HubTitle(id: "x", name: "TrackMania").compactName, "TrackMania")
        XCTAssertEqual(HubTitle(id: "y", name: "ShootMania Storm").compactName, "ShootMania Storm")
    }

    func testRunArgumentsKeepSourceAsOneArgument() {
        let source = URL(fileURLWithPath: "/Users/example/My Game/setup.exe")
        XCTAssertEqual(HubBackend.runArguments(titleID: "tmu", actionID: "import", source: source),
                       ["hub", "run", "tmu", "import", "--source", source.path])
    }

    func testRunArgumentsAppendRuntimeOnlyWhenChosen() {
        XCTAssertEqual(HubBackend.runArguments(titleID: "tmnf", actionID: "install", runtime: .download),
                       ["hub", "run", "tmnf", "install", "--runtime", "download"])
        XCTAssertEqual(HubBackend.runArguments(titleID: "tmnf", actionID: "install-platform", runtime: .build),
                       ["hub", "run", "tmnf", "install-platform", "--runtime", "build"])
        XCTAssertEqual(HubBackend.runArguments(titleID: "tmnf", actionID: "install"),
                       ["hub", "run", "tmnf", "install"])
    }

    func testRunArgumentsAppendIncludeSavesOnlyWhenChosen() {
        XCTAssertEqual(HubBackend.runArguments(titleID: "tmu", actionID: "uninstall", includeSaves: true),
                       ["hub", "run", "tmu", "uninstall", "--include-saves"])
        XCTAssertEqual(HubBackend.runArguments(titleID: "tmu", actionID: "uninstall"),
                       ["hub", "run", "tmu", "uninstall"])
    }

    func testRemovalPreviewDecodesAndToleratesBadItems() throws {
        let snapshot = try HubBackend.decodeSnapshot(Data("""
            {"schema":3,"titles":[
              {"id":"a","name":"A","status":"supported","notes":"",
               "removal":{"items":[{"kind":"prefix","label":"Wine prefix and game files","path":"/p"},
                                   {"kind":"logs"}],
                          "saves":"/u"}},
              {"id":"b","name":"B","status":"supported","notes":"","removal":null},
              {"id":"c","name":"C","status":"supported","notes":""}]}
            """.utf8))
        let titles = Dictionary(uniqueKeysWithValues: snapshot.titles.map { ($0.id, $0) })
        XCTAssertEqual(titles["a"]?.removal,
                       HubRemoval(items: [HubRemovalItem(label: "Wine prefix and game files", path: "/p")],
                                  saves: "/u"))
        XCTAssertNil(titles["b"]?.removal)
        XCTAssertNil(titles["c"]?.removal)
    }

    func testRuntimeChoiceFollowsTheBackendFlag() throws {
        let json = """
        [{"id":"install","label":"Install","kind":"install","runtimeChoice":true},
         {"id":"update","label":"Update","kind":"verify","runtimeChoice":true},
         {"id":"install-platform","label":"Install","kind":"install","runtimeChoice":false},
         {"id":"install","label":"Install","kind":"install"}]
        """
        let actions = try JSONDecoder().decode([HubAction].self, from: Data(json.utf8))
        XCTAssertEqual(actions.map(\.runtimeChoice), [true, true, false, false])
    }
}

@MainActor
final class HubTolerantDecodingTests: XCTestCase {
    func testMalformedTitleIsSkippedAndReported() throws {
        let snapshot = try decode("""
        {"schema":3,"titles":[{"name":"No id"},{"id":"ok","name":"Fine"},{"id":"bad","actions":"nope","state":7}]}
        """)
        XCTAssertEqual(snapshot.titles.map(\.id), ["ok", "bad"])
        XCTAssertEqual(snapshot.skippedTitles.count, 1)
        XCTAssertEqual(snapshot.titles.last?.actions, [])
        XCTAssertEqual(snapshot.titles.last?.state, .empty)
    }

    func testMissingFieldsGetDefaults() throws {
        let title = try XCTUnwrap(decode(#"{"schema":3,"titles":[{"id":"x"}]}"#).titles.first)
        XCTAssertEqual(title.name, "x")
        XCTAssertEqual(title.notes, "")
        XCTAssertEqual(title.status, .unknown)
        XCTAssertNil(title.kind)
        XCTAssertNil(title.sourceSize)
        XCTAssertNil(title.locations)
        XCTAssertFalse(title.sessionActive)
        XCTAssertNil(title.installLocationPath)
        let snapshot = try decode(#"{"schema":3,"titles":[]}"#)
        XCTAssertNil(snapshot.hubVersion)
    }

    func testUnknownValuesReadAsUnknownAndExtraKeysAreIgnored() throws {
        let title = try XCTUnwrap(decode("""
        {"schema":3,"future":1,"titles":[{"id":"x","status":"beta","kind":"cloud","newField":[1],
         "actions":[{"id":"a","label":"A","primary":true,"kind":"teleport","extra":1},{"id":"b","kind":"online-trial"}]}]}
        """).titles.first)
        XCTAssertEqual(title.status, .unknown)
        XCTAssertEqual(title.kind, .unknown)
        XCTAssertEqual(title.actions.map(\.kind), [.unknown, .unknown])
    }

    func testInstallerNoteButtonNamesWhatThePickerTakes() {
        XCTAssertEqual(HubViewModel.installerNoteButton(for: .archive), "Choose Archive…")
        XCTAssertEqual(HubViewModel.installerNoteButton(for: .diskImage), "Choose Installer…")
        XCTAssertEqual(HubViewModel.installerNoteButton(for: nil), "Choose Installer…")
    }

    func testKnownEnumValues() {
        XCTAssertEqual(InstallerKind(rawValue: "steam-copy"), .steamCopy)
        XCTAssertEqual(InstallerKind(rawValue: "disk-image"), .diskImage)
        XCTAssertEqual(InstallerKind(rawValue: "archive"), .archive)
        XCTAssertEqual(InstallerKind(rawValue: "online-retail"), .onlineRetail)
        XCTAssertEqual(TitleStatus(rawValue: "provisional"), .provisional)
        XCTAssertEqual(TitleStatus(rawValue: "unsupported"), .unsupported)
    }

    func testMigrationDecodesAndToleratesOldAndUnknownValues() throws {
        let pending = try decode(#"""
        {"schema":3,"migration":{"state":"pending","reason":null,
         "from":["/Users/me/Games/TMNF"],"to":"/Users/me/Library/TrackManiaMacOS"},"titles":[]}
        """#)
        XCTAssertEqual(pending.migration, HubMigration(state: .pending, to: "/Users/me/Library/TrackManiaMacOS"))
        XCTAssertEqual(pending.migration?.waiting, true)
        XCTAssertEqual(pending.migration?.partial, false)
        let resumed = try decode(#"{"schema":3,"migration":{"state":"blocked","partial":true},"titles":[]}"#)
        XCTAssertEqual(resumed.migration?.partial, true)
        XCTAssertTrue(MigrationView.footer(for: try XCTUnwrap(resumed.migration)).hasPrefix("Part of the move"))
        XCTAssertTrue(MigrationView.footer(for: try XCTUnwrap(pending.migration)).hasPrefix("Nothing was moved"))
        let blocked = try decode(#"{"schema":3,"migration":{"state":"blocked","reason":"Quit it"},"titles":[]}"#)
        XCTAssertEqual(blocked.migration?.state, .blocked)
        XCTAssertEqual(blocked.migration?.reason, "Quit it")
        let none = try decode(#"{"schema":3,"migration":{"state":"none","from":[],"to":"/x"},"titles":[]}"#)
        XCTAssertEqual(none.migration?.waiting, false)
        let future = try decode(#"{"schema":3,"migration":{"state":"later"},"titles":[]}"#)
        XCTAssertEqual(future.migration?.state, .unknown)
        XCTAssertNil(try decode(#"{"schema":3,"titles":[]}"#).migration)
    }

    func testSchemaMismatchIsReported() {
        XCTAssertThrowsError(try HubBackend.decodeSnapshot(Data(#"{"schema":2,"titles":[]}"#.utf8))) { error in
            guard case HubBackendError.schemaMismatch(2) = error else { return XCTFail("\(error)") }
        }
    }

    func testFallbackHueIsDeterministicAndVaried() {
        XCTAssertEqual(FallbackIcon.hue(for: "tmnf"), 278.0 / 360)
        XCTAssertNotEqual(FallbackIcon.hue(for: "tmnf"), FallbackIcon.hue(for: "tmu"))
        XCTAssertTrue((0..<1).contains(FallbackIcon.hue(for: "anything")))
        XCTAssertEqual(FallbackIcon.label(for: HubTitle(id: "tmx", name: "N")), "TMX")
    }

    private func tempDirectory() throws -> URL {
        let directory = FileManager.default.temporaryDirectory
            .appendingPathComponent("trackmania-hub-icons-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        addTeardownBlock { try? FileManager.default.removeItem(at: directory) }
        return directory
    }

    func testIconCacheReusesImageAndReloadsOnChange() throws {
        let file = try tempDirectory().appendingPathComponent("icon.png")
        let image = NSImage(size: NSSize(width: 8, height: 8), flipped: false) { rect in
            NSColor.red.setFill(); rect.fill(); return true
        }
        let rep = try XCTUnwrap(NSBitmapImageRep(data: try XCTUnwrap(image.tiffRepresentation)))
        try XCTUnwrap(rep.representation(using: .png, properties: [:])).write(to: file)

        let cache = IconCache()
        let first = try XCTUnwrap(cache.image(atPath: file.path))
        XCTAssertTrue(first === cache.image(atPath: file.path))

        try FileManager.default.setAttributes([.modificationDate: Date().addingTimeInterval(60)], ofItemAtPath: file.path)
        XCTAssertFalse(try XCTUnwrap(cache.image(atPath: file.path)) === first)
        XCTAssertNil(cache.image(atPath: file.path + ".missing"))
    }
}

final class HubProcessTests: XCTestCase {
    private func script(_ body: String) throws -> URL {
        let directory = FileManager.default.temporaryDirectory
            .appendingPathComponent("trackmania-hub-proc-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        addTeardownBlock { try? FileManager.default.removeItem(at: directory) }
        let url = directory.appendingPathComponent("run.sh")
        try ("#!/bin/sh\n" + body).write(to: url, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: url.path)
        return url
    }

    private static func killLeftover(pidFile: URL) {
        if let text = try? String(contentsOf: pidFile, encoding: .utf8), let pid = Int32(text.trimmingCharacters(in: .whitespacesAndNewlines)) {
            kill(pid, SIGKILL)
        }
    }

    func testReturnsWhenGrandchildKeepsPipeOpen() throws {
        let pidFile = FileManager.default.temporaryDirectory.appendingPathComponent("hub-gc-\(UUID().uuidString).pid")
        addTeardownBlock { HubProcessTests.killLeftover(pidFile: pidFile); try? FileManager.default.removeItem(at: pidFile) }
        let launcher = try script("echo started\nsleep 30 &\necho $! > '\(pidFile.path)'\nexit 0\n")
        let start = Date()
        let result = try HubBackend.execute(launcher: launcher, arguments: [])
        XCTAssertEqual(result.status, 0)
        XCTAssertTrue(result.output.contains("started"))
        XCTAssertLessThan(Date().timeIntervalSince(start), 25)
    }

    func testCancelTerminatesProcessGroup() throws {
        let launcher = try script("echo begin\nsleep 60\n")
        let handle = HubCommandHandle()
        DispatchQueue.global().asyncAfter(deadline: .now() + 0.5) { handle.cancel() }
        let start = Date()
        let result = try HubBackend.execute(launcher: launcher, arguments: [], handle: handle)
        XCTAssertTrue(result.cancelled)
        XCTAssertNotEqual(result.status, 0)
        XCTAssertLessThan(Date().timeIntervalSince(start), 25)
    }

    func testCancelBeforeStartStillStopsCommand() throws {
        let launcher = try script("sleep 60\n")
        let handle = HubCommandHandle()
        handle.cancel()
        let start = Date()
        let result = try HubBackend.execute(launcher: launcher, arguments: [], handle: handle)
        XCTAssertTrue(result.cancelled)
        XCTAssertLessThan(Date().timeIntervalSince(start), 25)
    }

    func testBackendDrainsLargeCommandOutputBeforeWaiting() throws {
        let launcher = try script("""
        i=0
        while test "$i" -lt 4096; do
          printf '0123456789abcdef0123456789abcdef\\n'
          i=$((i + 1))
        done
        """)
        let result = try HubBackend.execute(launcher: launcher, arguments: [])
        XCTAssertEqual(result.status, 0)
        XCTAssertGreaterThan(result.output.utf8.count, 100_000)
    }

    func testBackendStreamsOutputBeforeCommandFinishes() throws {
        let launcher = try script("""
        printf 'first output\\n'
        sleep 2
        printf 'last output\\n'
        """)
        let probe = OutputProbe()
        let start = Date()
        let result = try HubBackend.execute(launcher: launcher, arguments: []) { text in
            probe.record(text, since: start)
        }
        XCTAssertEqual(result.status, 0)
        XCTAssertTrue(result.output.contains("first output"))
        XCTAssertNotNil(probe.delay)
        XCTAssertLessThan(probe.delay ?? .infinity, 1.5)
    }

    func testInheritsEnvironmentAndWorkingDirectory() throws {
        setenv("HUB_TEST_VAR", "present", 1)
        addTeardownBlock { unsetenv("HUB_TEST_VAR") }
        let launcher = try script("echo \"$HUB_TEST_VAR\"; pwd; echo err >&2\n")
        let result = try HubBackend.execute(launcher: launcher, arguments: [])
        XCTAssertTrue(result.output.contains("present"))
        XCTAssertTrue(result.output.contains("err"))
        XCTAssertTrue(result.output.contains(launcher.deletingLastPathComponent().resolvingSymlinksInPath().path))
    }

    func testSeparateStderrKeepsStdoutClean() throws {
        let launcher = try script("echo '{}'; echo warning >&2; exit 3\n")
        let result = try HubBackend.execute(launcher: launcher, arguments: [], separateStderr: true)
        XCTAssertEqual(result.status, 3)
        XCTAssertEqual(result.output, "{}\n")
        XCTAssertEqual(result.stderr, "warning\n")
        let message = HubBackendError.commandFailed(result).errorDescription ?? ""
        XCTAssertTrue(message.contains("warning"))
    }

    func testMergedModeStillInterleavesStderr() throws {
        let result = try HubBackend.execute(launcher: try script("echo err >&2\n"), arguments: [])
        XCTAssertTrue(result.output.contains("err"))
        XCTAssertEqual(result.stderr, "")
    }

    func testReportsExitStatus() throws {
        let result = try HubBackend.execute(launcher: try script("exit 7\n"), arguments: [])
        XCTAssertEqual(result.status, 7)
        XCTAssertFalse(result.cancelled)
    }
}

private extension Collection {
    var single: Element? { count == 1 ? first : nil }
}
