import AppKit
import SwiftUI

/// Only built while the details are expanded, so output batches cost nothing when collapsed.
struct LogConsole: View {
    static let maxHeight: CGFloat = 260
    @ObservedObject var activity: InstallerActivity

    var body: some View {
        LogTextView(text: activity.log.text)
            .frame(minHeight: 120, maxHeight: Self.maxHeight)
            .background(.background, in: RoundedRectangle(cornerRadius: 8))
    }
}

/// How the shown log becomes the new one: drop `trimmed` UTF-16 units from the front, keep the
/// next `kept`, and replace whatever follows with `inserted`.
struct LogEdit: Equatable {
    var trimmed: Int
    var kept: Int
    var inserted: String

    init(from old: String, to new: String) {
        let old = Array(old.utf16), new = Array(new.utf16)
        // Finished lines never change, they only leave at the front. The last line may be rewritten.
        let finished = old.lastIndex(of: 0x0A).map { $0 + 1 } ?? 0
        kept = Self.overlap(old[..<finished], new)
        trimmed = finished - kept
        while trimmed + kept < old.count, kept < new.count, old[trimmed + kept] == new[kept] { kept += 1 }
        // Two emoji can share their first half; never cut between the halves.
        if kept > 0, UTF16.isLeadSurrogate(new[kept - 1]) { kept -= 1 }
        inserted = String(decoding: new[kept...], as: UTF16.self)
    }

    /// Length of the longest end of `old` that `new` starts with (Knuth-Morris-Pratt), so a log
    /// of many equal lines costs no more than any other.
    private static func overlap(_ old: ArraySlice<UInt16>, _ new: [UInt16]) -> Int {
        if new.starts(with: old) { return old.count }
        guard !new.isEmpty else { return 0 }
        var fallback = [Int](repeating: 0, count: new.count)
        var matched = 0
        for index in 1..<new.count {
            while matched > 0, new[index] != new[matched] { matched = fallback[matched - 1] }
            if new[index] == new[matched] { matched += 1 }
            fallback[index] = matched
        }
        matched = 0
        for unit in old {
            while matched > 0, matched == new.count || unit != new[matched] { matched = fallback[matched - 1] }
            if unit == new[matched] { matched += 1 }
        }
        return matched
    }
}

/// SwiftUI's `Text` lays out the whole log for every output batch. A text view lays out only the
/// lines that changed.
private struct LogTextView: NSViewRepresentable {
    let text: String

    func makeNSView(context: Context) -> LogScrollView { LogScrollView() }

    func updateNSView(_ view: LogScrollView, context: Context) { view.show(text) }

    func sizeThatFits(_ proposal: ProposedViewSize, nsView: LogScrollView, context: Context) -> CGSize? {
        guard let width = proposal.width, width > 0, width.isFinite else { return nil }
        return CGSize(width: width, height: proposal.height ?? nsView.contentHeight(forWidth: width))
    }
}

final class LogScrollView: NSScrollView {
    // TextKit 1: it knows the exact height of every line, which keeping the scroll position needs.
    let textView = NSTextView(usingTextLayoutManager: false)
    private var shown = ""
    private static let font = NSFont.monospacedSystemFont(
        ofSize: NSFont.preferredFont(forTextStyle: .caption1).pointSize, weight: .regular)
    /// SwiftUI's line spacing for this font, one point more than AppKit's.
    private static let lineHeight = NSLayoutManager().defaultLineHeight(for: font) + 1
    private static let attributes: [NSAttributedString.Key: Any] = {
        let paragraph = NSMutableParagraphStyle()
        paragraph.minimumLineHeight = lineHeight
        paragraph.maximumLineHeight = lineHeight
        return [.font: font, .foregroundColor: NSColor.labelColor, .paragraphStyle: paragraph]
    }()

    init() {
        super.init(frame: .zero)
        drawsBackground = false
        hasVerticalScroller = true
        autohidesScrollers = true
        // An always-visible scroll bar would otherwise be the next stop when Tab leaves the text.
        verticalScroller?.refusesFirstResponder = true
        textView.isEditable = false
        textView.isSelectable = true
        textView.isRichText = false
        textView.drawsBackground = false
        textView.textContainerInset = NSSize(width: HubSpacing.xSmall, height: HubSpacing.xSmall)
        textView.textContainer?.lineFragmentPadding = 0
        textView.textContainer?.widthTracksTextView = true
        textView.isVerticallyResizable = true
        textView.isHorizontallyResizable = false
        textView.maxSize = NSSize(width: CGFloat.greatestFiniteMagnitude, height: .greatestFiniteMagnitude)
        textView.autoresizingMask = .width
        textView.typingAttributes = Self.attributes
        textView.setAccessibilityRole(.staticText)
        documentView = textView
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }

    /// True when the newest line is in view, and before the view has a size.
    var isAtEnd: Bool {
        contentSize.height <= 0 || documentVisibleRect.maxY >= endOfText - 1
    }

    /// The end leaves the padding below the last line out of view.
    private var endOfText: CGFloat { textView.frame.height - HubSpacing.xSmall }

    func show(_ text: String) {
        // String's own == calls different spellings of a character equal.
        guard !text.utf8.elementsEqual(shown.utf8), let storage = textView.textStorage else { return }
        let edit = LogEdit(from: shown, to: text)
        shown = text
        let follow = isAtEnd
        let origin = documentVisibleRect.origin
        let selection = textView.selectedRanges.map(\.rangeValue)
        let removedHeight = height(ofFirst: edit.trimmed)

        // Two separate edits: grouped into one, they would lay out everything between them again.
        let keptEnd = edit.trimmed + edit.kept
        storage.replaceCharacters(in: NSRange(location: keptEnd, length: storage.length - keptEnd),
                                  with: NSAttributedString(string: edit.inserted, attributes: Self.attributes))
        if edit.trimmed > 0 {
            storage.deleteCharacters(in: NSRange(location: 0, length: edit.trimmed))
        }

        let kept = NSRange(location: edit.trimmed, length: edit.kept)
        let surviving = selection.compactMap { NSIntersectionRange($0, kept) }.filter { $0.length > 0 }
            .map { NSValue(range: NSRange(location: $0.location - edit.trimmed, length: $0.length)) }
        textView.selectedRanges = surviving.isEmpty ? [NSValue(range: NSRange(location: 0, length: 0))] : surviving
        if follow {
            scrollToEnd()
        } else {
            layOut()
            scroll(toY: origin.y - removedHeight)
        }
    }

    /// The height the log wants. SwiftUI also asks about widths it never uses, so this measures on
    /// the side and leaves the view alone. A log with enough lines to fill the console is not
    /// measured: wrapping could only make it taller.
    func contentHeight(forWidth width: CGFloat) -> CGFloat {
        let inset = 2 * HubSpacing.xSmall
        let lines = shown.utf8.reduce(1) { $1 == 0x0A ? $0 + 1 : $0 }
        let unwrapped = CGFloat(lines) * Self.lineHeight + inset
        guard unwrapped < LogConsole.maxHeight else { return unwrapped }
        // The space gives an empty last line its height.
        let text = NSAttributedString(string: shown + " ", attributes: Self.attributes)
        let size = NSSize(width: max(1, width - inset), height: .greatestFiniteMagnitude)
        return text.boundingRect(with: size, options: .usesLineFragmentOrigin).height.rounded(.up) + inset
    }

    /// A new width wraps the lines anew and a new height shows more of them: stay at the end.
    override func setFrameSize(_ newSize: NSSize) {
        let follow = isAtEnd
        super.setFrameSize(newSize)
        // Autoresizing cannot recover the width from the empty frame the view starts with.
        textView.setFrameSize(NSSize(width: contentSize.width, height: textView.frame.height))
        if follow { scrollToEnd() }
    }

    private func height(ofFirst count: Int) -> CGFloat {
        guard count > 0, let layout = textView.layoutManager else { return 0 }
        guard count < textView.string.utf16.count else { return textView.frame.height }
        return layout.lineFragmentRect(forGlyphAt: layout.glyphIndexForCharacter(at: count), effectiveRange: nil).minY
    }

    private func layOut() {
        guard let container = textView.textContainer else { return }
        textView.layoutManager?.ensureLayout(for: container)
        textView.sizeToFit()
    }

    private func scrollToEnd() {
        guard contentSize.width > 0, contentSize.height > 0 else { return }
        layOut()
        scroll(toY: endOfText - contentSize.height)
    }

    private func scroll(toY offset: CGFloat) {
        let limit = max(0, textView.frame.height - contentSize.height)
        contentView.scroll(to: NSPoint(x: 0, y: min(max(0, offset), limit)))
        reflectScrolledClipView(contentView)
    }
}
