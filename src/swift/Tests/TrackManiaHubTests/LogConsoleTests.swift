import SwiftUI
import XCTest
@testable import TrackManiaHub

final class LogEditTests: XCTestCase {
    private func apply(_ edit: LogEdit, to old: String) -> String {
        String(decoding: Array(old.utf16)[edit.trimmed..<(edit.trimmed + edit.kept)], as: UTF16.self) + edit.inserted
    }

    private func check(_ old: String, _ new: String, trimmed: Int, kept: Int, inserted: String,
                       line: UInt = #line) {
        let edit = LogEdit(from: old, to: new)
        XCTAssertEqual([edit.trimmed, edit.kept], [trimmed, kept], line: line)
        XCTAssertEqual(Array(edit.inserted.utf16), Array(inserted.utf16), line: line)
        XCTAssertEqual(Array(apply(edit, to: old).utf16), Array(new.utf16), line: line)
    }

    func testAppendTrimAndBoth() {
        check("a\nb\n", "a\nb\nc\n", trimmed: 0, kept: 4, inserted: "c\n")
        check("a\nb\nc\n", "b\nc\n", trimmed: 2, kept: 4, inserted: "")
        check("a\nb\nc", "b\ncd\ne", trimmed: 2, kept: 3, inserted: "d\ne")
        check("same\nsame\nend\n", "same\nend\nmore\n", trimmed: 5, kept: 9, inserted: "more\n")
    }

    func testReplacedEmptyAndUnchangedText() {
        check("old\n", "new\n", trimmed: 4, kept: 0, inserted: "new\n")
        check("", "", trimmed: 0, kept: 0, inserted: "")
        check("", "a\n", trimmed: 0, kept: 0, inserted: "a\n")
        check("a\nb", "", trimmed: 2, kept: 0, inserted: "")
        check("a\nb", "a\nb", trimmed: 0, kept: 3, inserted: "")
    }

    func testProgressLineIsRewrittenFromTheFirstDifference() {
        check("a\n## 12.5%", "a\n## 13.0%", trimmed: 0, kept: 6, inserted: "3.0%")
        check("a\nlong line", "a\nb", trimmed: 0, kept: 2, inserted: "b")
    }

    func testEmojiAndCombiningCharacters() {
        // The two faces share the first half of their surrogate pair.
        check("a\n😀", "a\n😁", trimmed: 0, kept: 2, inserted: "😁")
        check("a\ne", "a\ne\u{301}", trimmed: 0, kept: 3, inserted: "\u{301}")
        check("👩\nb\n", "b\n👩‍👧", trimmed: 3, kept: 2, inserted: "👩‍👧")
        // Equal to Swift's String, but not the same text.
        check("a\n\u{E9}", "a\ne\u{301}", trimmed: 0, kept: 2, inserted: "e\u{301}")
    }

    func testCarriageReturnsInTheText() {
        check("a\r\nb\r\n", "a\r\nb\r\nc\r\n", trimmed: 0, kept: 6, inserted: "c\r\n")
        check("a\r\nb\r\n", "b\r\n", trimmed: 3, kept: 3, inserted: "")
        check("a\r", "a\r\nb", trimmed: 0, kept: 2, inserted: "\nb")
    }

    func testEveryStepOfALogRebuildsItsText() {
        var log = InstallerLog()
        var shown = ""
        let filler = String(repeating: "same line\n", count: 1_500)
        for chunk in ["start\r\n", "1%\r", "2%\r", "😀", "\u{301}\n", filler, filler, filler, filler, "3%\r4%", "\r\n", filler] {
            log.append(chunk)
            XCTAssertEqual(Array(apply(LogEdit(from: shown, to: log.text), to: shown).utf16), Array(log.text.utf16))
            shown = log.text
        }
    }
}

@MainActor
final class LogConsoleTests: XCTestCase {
    private func lines(_ range: Range<Int>) -> String { range.map { "line \($0)\n" }.joined() }

    private func console(_ text: String) -> LogScrollView {
        let view = LogScrollView()
        view.show(text)
        view.setFrameSize(NSSize(width: 400, height: 200))
        return view
    }

    private func firstVisibleLine(_ view: LogScrollView) throws -> String {
        let layout = try XCTUnwrap(view.textView.layoutManager)
        let container = try XCTUnwrap(view.textView.textContainer)
        let top = view.documentVisibleRect.minY - view.textView.textContainerOrigin.y + 1
        let index = layout.characterIndexForGlyph(at: layout.glyphIndex(for: NSPoint(x: 0, y: top), in: container))
        let text = view.textView.string as NSString
        return text.substring(with: text.lineRange(for: NSRange(location: index, length: 0)))
    }

    private func scrollUp(_ view: LogScrollView, to offset: CGFloat) {
        view.contentView.scroll(to: NSPoint(x: 0, y: offset))
        view.reflectScrolledClipView(view.contentView)
    }

    func testStartsAtTheEndAndFollowsNewLines() {
        let view = console(lines(0..<100))
        XCTAssertTrue(view.isAtEnd)
        XCTAssertGreaterThan(view.documentVisibleRect.minY, 0)
        view.show(lines(0..<200))
        XCTAssertTrue(view.isAtEnd)
        view.show(lines(50..<250))
        XCTAssertTrue(view.isAtEnd)
        XCTAssertEqual(view.textView.string, lines(50..<250))
        view.setFrameSize(NSSize(width: 60, height: 120))
        XCTAssertTrue(view.isAtEnd)
    }

    func testScrolledUpKeepsTheSameLinesInView() throws {
        let view = console(lines(0..<200))
        scrollUp(view, to: 1_000)
        let line = try firstVisibleLine(view)
        view.show(lines(0..<220))
        XCTAssertEqual(view.documentVisibleRect.minY, 1_000)
        view.show(lines(30..<240))
        XCTAssertEqual(try firstVisibleLine(view), line)
        XCTAssertFalse(view.isAtEnd)
        // The lines in view were trimmed: the oldest one left comes first.
        view.show(lines(150..<400))
        XCTAssertEqual(view.documentVisibleRect.minY, 0)
        // So does one batch that replaces the whole log.
        scrollUp(view, to: 1_000)
        view.show(lines(1_000..<1_200))
        XCTAssertEqual(view.documentVisibleRect.minY, 0)
    }

    func testTextThatSwiftCallsEqualIsStillShown() {
        let view = console("a\n\u{E9}")
        view.show("a\ne\u{301}")
        XCTAssertEqual(Array(view.textView.string.utf16), Array("a\ne\u{301}".utf16))
    }

    func testSelectionAcrossLinesSurvivesAppendAndTrimAndCopies() {
        let view = console(lines(0..<100))
        let selected = "line 40\nline 41\nli"
        view.textView.setSelectedRange((view.textView.string as NSString).range(of: selected))
        view.show(lines(0..<120))
        view.show(lines(20..<130) + "50%")
        view.show(lines(20..<130) + "51%")
        let range = view.textView.selectedRange()
        XCTAssertEqual((view.textView.string as NSString).substring(with: range), selected)
        let pasteboard = NSPasteboard.withUniqueName()
        defer { pasteboard.releaseGlobally() }
        XCTAssertTrue(view.textView.writeSelection(to: pasteboard, types: view.textView.writablePasteboardTypes))
        XCTAssertEqual(pasteboard.string(forType: .string), selected)
        view.show(lines(41..<140))
        XCTAssertEqual((view.textView.string as NSString).substring(with: view.textView.selectedRange()), "line 41\nli")
        view.show(lines(90..<200))
        XCTAssertEqual(view.textView.selectedRange().length, 0)
    }

    func testSelectionUpToTheEndDoesNotGrow() {
        let view = console("a\nb\n")
        view.textView.setSelectedRange(NSRange(location: 2, length: 2))
        view.show("a\nb\nc\n")
        XCTAssertEqual(view.textView.selectedRange(), NSRange(location: 2, length: 2))
    }

    func testReadOnlyTextForVoiceOver() {
        let view = console("a\n")
        XCTAssertFalse(view.textView.isEditable)
        XCTAssertTrue(view.textView.isSelectable)
        XCTAssertEqual(view.textView.accessibilityRole(), .staticText)
        XCTAssertEqual(view.textView.accessibilityValue(), "a\n")
    }

    func testTabSkipsTheScrollBar() {
        XCTAssertEqual(console(lines(0..<100)).verticalScroller?.refusesFirstResponder, true)
    }

    func testMeasuringLeavesTheViewAlone() {
        let view = console("short\n")
        let frame = view.textView.frame
        XCTAssertGreaterThan(view.contentHeight(forWidth: 20), view.contentHeight(forWidth: 400))
        XCTAssertEqual(view.textView.frame, frame)
    }

    func testConsoleGrowsWithTheLogUpToItsMaximum() throws {
        let activity = InstallerActivity()
        activity.append("one\n")
        let host = NSHostingView(rootView: ScrollView { LogConsole(activity: activity) }.frame(width: 500, height: 600))
        let window = NSWindow(contentRect: NSRect(x: -20_000, y: -20_000, width: 500, height: 600),
                              styleMask: .borderless, backing: .buffered, defer: true)
        window.contentView = host
        func console() throws -> LogScrollView {
            RunLoop.main.run(until: Date().addingTimeInterval(0.05))
            host.layoutSubtreeIfNeeded()
            return try XCTUnwrap(Self.find(in: host))
        }
        XCTAssertEqual(try console().frame.height, 120)
        activity.append(lines(0..<12))
        let grown = try console().frame.height
        XCTAssertGreaterThan(grown, 120)
        XCTAssertLessThan(grown, 260)
        activity.append(lines(12..<100))
        let view = try console()
        XCTAssertEqual(view.frame.height, 260)
        XCTAssertEqual(view.textView.frame.width, view.contentSize.width)
        XCTAssertEqual(view.textView.string, activity.log.text)
        XCTAssertTrue(view.isAtEnd)
    }

    private static func find(in view: NSView) -> LogScrollView? {
        if let found = view as? LogScrollView { return found }
        return view.subviews.lazy.compactMap(find).first
    }
}
