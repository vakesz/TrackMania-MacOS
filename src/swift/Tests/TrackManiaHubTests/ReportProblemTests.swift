import XCTest
@testable import TrackManiaHub

@MainActor
final class ReportProblemTests: XCTestCase {
    private let base = "https://github.com/vakesz/TrackMania-MacOS/issues/new"
    private let diagnostics = HubAction(id: "diagnostics", label: "Diagnostics", kind: .maintenance)

    private func formLine(_ url: String) -> String { "Report form: \(url)\n" }

    func testAcceptsValidFormURL() {
        let url = "\(base)?template=bug_report.yml&version=0.6.1"
        XCTAssertEqual(HubViewModel.reportFormURL(in: "x\n" + formLine(url))?.absoluteString, url)
    }

    func testTakesLastFormLine() {
        let first = "\(base)?template=bug_report.yml&version=1"
        let last = "\(base)?template=bug_report.yml&version=2"
        XCTAssertEqual(HubViewModel.reportFormURL(in: formLine(first) + formLine(last))?.absoluteString, last)
    }

    func testRejectsUnexpectedURLs() {
        let rejected = [
            "http://github.com/vakesz/TrackMania-MacOS/issues/new?template=a",
            "https://example.com/vakesz/TrackMania-MacOS/issues/new?template=a",
            "https://github.com/other/repo/issues/new?template=a",
            "https://github.com/vakesz/TrackMania-MacOS/issues/new/extra?template=a",
            base,
            "not a url at all"
        ]
        for url in rejected {
            XCTAssertNil(HubViewModel.reportFormURL(in: formLine(url)), url)
        }
        XCTAssertNil(HubViewModel.reportFormURL(in: "nothing"))
    }

    func testReportPathWithBothLinesInEitherOrder() {
        let form = formLine("\(base)?template=bug_report.yml")
        let zip = "Diagnostics report: /tmp/d.zip\n"
        XCTAssertEqual(HubViewModel.reportPath(in: form + zip), "/tmp/d.zip")
        XCTAssertEqual(HubViewModel.reportPath(in: zip + form), "/tmp/d.zip")
        XCTAssertNotNil(HubViewModel.reportFormURL(in: zip + form))
    }

    func testReportableTitle() {
        let withAction = HubTitle(id: "a", name: "A", actions: [diagnostics])
        let without = HubTitle(id: "b", name: "B")
        let snapshot = HubSnapshot(schema: 3, titles: [withAction, without], error: nil)
        func record(_ id: String, _ outcome: RunOutcome?) -> RunRecord {
            RunRecord(titleID: id, actionID: "install", actionLabel: "Install", outcome: outcome)
        }
        let failed = RunOutcome.failed("boom")
        XCTAssertEqual(HubViewModel.reportableTitle(for: record("a", failed), in: snapshot, busy: false)?.id, "a")
        XCTAssertNil(HubViewModel.reportableTitle(for: record("b", failed), in: snapshot, busy: false))
        XCTAssertNil(HubViewModel.reportableTitle(for: record("a", failed), in: snapshot, busy: true))
        XCTAssertNil(HubViewModel.reportableTitle(for: record("a", nil), in: snapshot, busy: false))
        XCTAssertNil(HubViewModel.reportableTitle(for: record("a", .succeeded), in: snapshot, busy: false))
        XCTAssertNil(HubViewModel.reportableTitle(for: record("a", .cancelled), in: snapshot, busy: false))
        XCTAssertNil(HubViewModel.reportableTitle(for: record("zz", failed), in: snapshot, busy: false))
        XCTAssertNil(HubViewModel.reportableTitle(for: record("a", failed), in: nil, busy: false))
    }

    func testFailureHintMatchesRemovedRuntimeFiles() {
        // Issue #77: the detailed line, then the shell's generic line.
        let transcript = """
            error: SHA256SUMS inventory differs: missing=['lib/wine/i386-windows/aclui.dll'], \
            unexpected=[]
            error: The runtime is incomplete or has the wrong version.
            """
        let hint = HubViewModel.failureHint(in: transcript)
        XCTAssertNotNil(hint)
        XCTAssertTrue(hint?.contains("antivirus") == true)
        XCTAssertNotNil(HubViewModel.failureHint(in: "error: Runtime file SHA-256 mismatch: bin/wine\n"))
        XCTAssertNotNil(HubViewModel.failureHint(in: "error: Missing required runtime file: bin/wine\n"))
        XCTAssertNotNil(HubViewModel.failureHint(in: "error: Runtime binary is not executable: bin/wine\n"))
    }

    func testFailureHintIgnoresUnrelatedFailures() {
        XCTAssertNil(HubViewModel.failureHint(in: "error: no disk space\n"))
        XCTAssertNil(HubViewModel.failureHint(
            in: "error: The runtime is incomplete or has the wrong version.\n"))
        XCTAssertNil(HubViewModel.failureHint(in: ""))
    }

    func testFailureHintSearchesBytes() {
        let signature = "Missing required runtime file"
        // A combining mark or prepended sign joins the neighbouring grapheme; the signature is still there.
        for output in [signature, signature + "\u{301}", "\u{600}" + signature, "e\u{301}🏎️\(signature)🏁"] {
            XCTAssertNotNil(HubViewModel.failureHint(in: output), output.debugDescription)
        }
        let invalid = [0xFF, 0xC3] + Array(signature.utf8) + [0x80]
        // swiftlint:disable:next optional_data_string_conversion
        XCTAssertNotNil(HubViewModel.failureHint(in: String(decoding: invalid, as: UTF8.self)))
        let long = String(repeating: "Extracting a file, please wait\n", count: 20_000)
        XCTAssertNil(HubViewModel.failureHint(in: long + String(signature.dropLast())))
        XCTAssertNotNil(HubViewModel.failureHint(in: long + signature))
    }

    func testInstallLogNameMirrorsTheBackend() {
        XCTAssertEqual(HubViewModel.installLogName(titleID: "tmnf"), "install.log")
        XCTAssertEqual(HubViewModel.installLogName(titleID: "tmu"), "tmu-install.log")
    }

    func testNewIssuePointsAtTemplate() {
        let parts = URLComponents(url: HubLinks.newIssue, resolvingAgainstBaseURL: false)
        XCTAssertEqual(parts?.path, HubLinks.repository.path + "/issues/new")
        XCTAssertEqual(parts?.queryItems?.first { $0.name == "template" }?.value, "bug_report.yml")
    }
}
