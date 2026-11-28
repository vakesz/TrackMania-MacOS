import XCTest
@testable import TrackManiaHub

@MainActor
final class SidebarSectionsTests: XCTestCase {
    func testSidebarNotYetSupportedSection() {
        let planned = HubTitle(id: "p", name: "P", status: .unsupported)
        let unknown = HubTitle(id: "u", name: "U", status: .unknown("future"))
        let provisional = HubTitle(id: "v", name: "V", status: .provisional)
        let supported = HubTitle(id: "s", name: "S", status: .supported)
        let installedUnsupported = HubTitle(id: "i", name: "I", status: .unsupported,
                                            state: HubInstallationState(game: true))
        let sections = [planned, provisional, unknown, supported, installedUnsupported].sidebarSections
        XCTAssertEqual(sections.installed.map(\.id), ["i"])
        XCTAssertEqual(sections.available.map(\.id), ["v", "s"])
        XCTAssertEqual(sections.unsupported.map(\.id), ["p", "u"])
    }

    func testSupportChipRuleAndAccessibilityLabel() {
        let planned = HubTitle(id: "p", name: "P", status: .unsupported)
        let provisional = HubTitle(id: "v", name: "V", status: .provisional)
        let supported = HubTitle(id: "s", name: "S", status: .supported)
        XCTAssertTrue(TitleListRow.showsChip(for: planned, allowed: true))
        XCTAssertFalse(TitleListRow.showsChip(for: planned, allowed: false))
        XCTAssertTrue(TitleListRow.showsChip(for: provisional, allowed: true))
        XCTAssertFalse(TitleListRow.showsChip(for: supported, allowed: true))
        let row = TitleListRow(title: planned, showsSupportChip: false)
        XCTAssertTrue(row.accessibilityLabel.contains(planned.supportLabel))
    }
}
