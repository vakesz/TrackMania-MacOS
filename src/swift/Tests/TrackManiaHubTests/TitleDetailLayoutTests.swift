import XCTest
@testable import TrackManiaHub

final class TitleDetailLayoutTests: XCTestCase {
    func testUnsupportedTitlesLeadWithTheirNotes() {
        XCTAssertFalse(HubTitle(id: "x", name: "X", status: .supported).showsNotesFirst)
        XCTAssertFalse(HubTitle(id: "x", name: "X", status: .provisional).showsNotesFirst)
        XCTAssertTrue(HubTitle(id: "x", name: "X", status: .unsupported).showsNotesFirst)
        XCTAssertTrue(HubTitle(id: "x", name: "X", status: .unknown("beta")).showsNotesFirst)
    }

    func testSetupStartsCollapsedOnlyWhenInstalledAndComplete() {
        XCTAssertFalse(HubTitle(id: "x", name: "X").setupStartsCollapsed)
        // Installed, but other steps are missing: the checklist stays open.
        var state = HubInstallationState(game: true, gameApp: true, settingsApp: true)
        XCTAssertFalse(HubTitle(id: "x", name: "X", state: state).setupStartsCollapsed)
        state.runtime = HubProbe(ready: true)
        state.prefix = HubProbe(ready: true)
        state.directx = HubProbe(ready: true)
        state.renderer = HubProbe(ready: true)
        XCTAssertTrue(HubTitle(id: "x", name: "X", state: state).setupStartsCollapsed)
        state.cdKey = HubProbe(ready: false, note: "CD key required")
        XCTAssertFalse(HubTitle(id: "x", name: "X", state: state).setupStartsCollapsed)
    }

    func testSetupSummaryNamesEveryStepOnlyWhenAllAreReady() {
        XCTAssertEqual(SetupChecklistCard.summary(ready: 7, total: 7), "All 7 steps ready")
        XCTAssertEqual(SetupChecklistCard.summary(ready: 3, total: 7), "3 of 7 ready")
        XCTAssertEqual(SetupChecklistCard.summary(ready: 0, total: 0), "0 of 0 ready")
    }

    func testHeaderStatusLineJoinsSupportAndAvailability() {
        XCTAssertEqual(HubTitle(id: "x", name: "X").statusLine, "Supported · Not installed")
        let state = HubInstallationState(game: true, gameApp: true, settingsApp: true)
        XCTAssertEqual(HubTitle(id: "x", name: "X", status: .provisional, state: state).statusLine,
                       "Provisional · Ready to play")
        XCTAssertEqual(HubTitle(id: "x", name: "X", status: .unsupported, error: "Broken").statusLine,
                       "Unsupported · Needs attention")
    }
}
