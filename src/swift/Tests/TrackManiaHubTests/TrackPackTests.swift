import XCTest
@testable import TrackManiaHub

@MainActor
final class TrackPackTests: XCTestCase {
    private func title(_ json: String) throws -> HubTitle {
        let data = Data(#"{"schema":3,"titles":[\#(json)]}"#.utf8)
        return try XCTUnwrap(HubBackend.decodeSnapshot(data).titles.first)
    }

    private let pack = HubTrackPack(label: "about 9,000 community tracks", size: 70_062_938)

    func testDecodesTrackPackOrNil() throws {
        let packed = try title(#"{"id":"x","trackPack":{"label":"about 9,000 community tracks","size":70062938}}"#)
        XCTAssertEqual(packed.trackPack, pack)
        XCTAssertNil(try title(#"{"id":"x","trackPack":null}"#).trackPack)
        XCTAssertNil(try title(#"{"id":"x"}"#).trackPack)
        XCTAssertNil(try title(#"{"id":"x","trackPack":{"label":"tracks"}}"#).trackPack)
        XCTAssertNil(try title(#"{"id":"x","trackPack":{"label":"tracks","size":"big"}}"#).trackPack)
    }

    func testDecodesIncludesOrEmpty() throws {
        XCTAssertEqual(try title(#"{"id":"x","includes":["CoreMod 1.0.12"]}"#).includes, ["CoreMod 1.0.12"])
        XCTAssertEqual(try title(#"{"id":"x"}"#).includes, [])
        XCTAssertEqual(try title(#"{"id":"x","includes":null}"#).includes, [])
        XCTAssertEqual(try title(#"{"id":"x","includes":"CoreMod"}"#).includes, [])
    }

    func testGameSettingsSummary() {
        XCTAssertEqual(GameSettingsCard.display(HubLaunchOptions()), "Full screen")
        XCTAssertEqual(GameSettingsCard.display(HubLaunchOptions(windowSize: "1280x720")), "Window, 1280 × 720")
        XCTAssertEqual(GameSettingsCard.controllers([]), "None connected")
        XCTAssertEqual(GameSettingsCard.controllers(["Xbox Wireless Controller"]), "Xbox Wireless Controller")
    }

    func testCheckboxNamesTheTracksAndTheDownloadSize() {
        let size = ByteCountFormatter.string(fromByteCount: 70_062_938, countStyle: .file)
        XCTAssertEqual(pack.checkboxTitle, "Also install about 9,000 community tracks (\(size) download)")
    }

    func testRunArgumentsAppendTrackPackOnlyWhenChosen() {
        let source = URL(fileURLWithPath: "/Users/example/Sunrise.iso")
        XCTAssertEqual(
            HubBackend.runArguments(titleID: "tm-sunrise-extreme", actionID: "import", source: source, trackPack: true),
            ["hub", "run", "tm-sunrise-extreme", "import", "--source", source.path, "--track-pack", "on"])
        XCTAssertEqual(
            HubBackend.runArguments(titleID: "tm-sunrise-extreme", actionID: "import", source: source, trackPack: false),
            ["hub", "run", "tm-sunrise-extreme", "import", "--source", source.path, "--track-pack", "off"])
        XCTAssertEqual(HubBackend.runArguments(titleID: "tm-original", actionID: "import", source: source),
                       ["hub", "run", "tm-original", "import", "--source", source.path])
    }

    private func decodeTitle(_ fields: String) throws -> HubTitle {
        let json = "{\"id\":\"t\",\"name\":\"T\"\(fields)}"
        return try JSONDecoder().decode(HubTitle.self, from: Data(json.utf8))
    }

    func testKeyHelpAndInstallerNoteDecodeTolerantly() throws {
        let full = try decodeTitle(",\"cdKeyHelp\":\"https://example.test/key.md\",\"installerNote\":\"Pick the disc.\"")
        XCTAssertEqual(full.cdKeyHelp?.absoluteString, "https://example.test/key.md")
        XCTAssertEqual(full.installerNote, "Pick the disc.")
        let absent = try decodeTitle("")
        XCTAssertNil(absent.cdKeyHelp)
        XCTAssertNil(absent.installerNote)
        let nulls = try decodeTitle(",\"cdKeyHelp\":null,\"installerNote\":null")
        XCTAssertNil(nulls.cdKeyHelp)
        XCTAssertNil(nulls.installerNote)
        let odd = try decodeTitle(",\"cdKeyHelp\":\"http://example.test/key\",\"installerNote\":\"  \"")
        XCTAssertNil(odd.cdKeyHelp)
        XCTAssertNil(odd.installerNote)
        let wrong = try decodeTitle(",\"cdKeyHelp\":5,\"installerNote\":7")
        XCTAssertNil(wrong.cdKeyHelp)
        XCTAssertNil(wrong.installerNote)
    }

    func testImportShowsTheInstallerNoteFirstAndCancelStops() {
        let model = HubViewModel(backend: nil)
        var shown: [String] = []
        var answer = false
        model.confirmInstallerNote = { _, note in
            shown.append(note)
            return answer
        }
        XCTAssertTrue(model.shouldContinueImport(for: HubTitle(id: "a", name: "A")))
        XCTAssertEqual(shown, [])
        let noted = HubTitle(id: "b", name: "B", installerNote: "Pick the disc.")
        XCTAssertFalse(model.shouldContinueImport(for: noted))
        answer = true
        XCTAssertTrue(model.shouldContinueImport(for: noted))
        XCTAssertEqual(shown, ["Pick the disc.", "Pick the disc."])
    }

    func testImportAsksOnlyForATitleWithTrackPack() {
        let model = HubViewModel(backend: nil)
        var asked: [String] = []
        var answer: Bool?
        model.confirmTrackPack = { title, _ in
            asked.append(title.id)
            return answer
        }
        XCTAssertEqual(model.importChoice(for: HubTitle(id: "tm-original", name: "O")), .run(trackPack: nil))
        XCTAssertEqual(asked, [])
        let packed = HubTitle(id: "tm-sunrise-extreme", name: "X", trackPack: pack)
        answer = true
        XCTAssertEqual(model.importChoice(for: packed), .run(trackPack: true))
        answer = false
        XCTAssertEqual(model.importChoice(for: packed), .run(trackPack: false))
        answer = nil
        XCTAssertEqual(model.importChoice(for: packed), .cancel)
        XCTAssertEqual(asked, ["tm-sunrise-extreme", "tm-sunrise-extreme", "tm-sunrise-extreme"])
    }
}
