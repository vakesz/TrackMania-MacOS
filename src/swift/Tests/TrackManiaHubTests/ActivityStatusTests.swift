import XCTest
@testable import TrackManiaHub

@MainActor
final class ActivityStatusTests: XCTestCase {
    func testActivityStatusIsASeparatePhraseFromTheActionName() {
        XCTAssertEqual(ActivityCard.statusText(for: nil), "Working…")
        XCTAssertEqual(ActivityCard.statusText(for: nil, stage: "Downloading"), "Downloading")
        XCTAssertEqual(ActivityCard.statusText(for: .succeeded), "Finished")
        XCTAssertEqual(ActivityCard.statusText(for: .failed("Disk full")), "Failed: Disk full")
        XCTAssertEqual(ActivityCard.statusText(for: .cancelled), "Cancelled")
    }
}
