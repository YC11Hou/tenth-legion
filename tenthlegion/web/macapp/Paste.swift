// SPDX-License-Identifier: MIT
import Cocoa
import WebKit

// Cmd+V text is taken from the pasteboard the moment the key reaches this app, as a native text view does. WKWebView
// first sends the key through the web process and reads the pasteboard only on return, so with a busy page WeType's voice
// commit ("write pasteboard, post Cmd+V, restore the old pasteboard") pasted the restored clipboard: old text or a
// screenshot instead of the spoken words. Images and files keep WebKit's own paste.
extension DragWebView {
    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        let mods = event.modifierFlags.intersection(.deviceIndependentFlagsMask).subtracting([.capsLock, .numericPad, .function])
        guard mods == .command, event.charactersIgnoringModifiers?.lowercased() == "v", window?.firstResponder === self
        else { return super.performKeyEquivalent(with: event) }
        if !pasteText(postedAt: event.timestamp) { webKitPaste(nil) }   // images / files: WebKit's paste, granted now
        return true
    }

    // Edit menu Paste (and any paste: action): same snapshot, read when the action arrives.
    @objc func paste(_ sender: Any?) {
        if !pasteText(postedAt: nil) { webKitPaste(sender) }
    }

    // True when the paste was handled here: text typed into the focused field, or a stale pasteboard dropped.
    func pasteText(postedAt t: TimeInterval?) -> Bool {
        let pb = NSPasteboard.general
        if let t, PasteboardClock.shared.changed(pb.changeCount, after: t) { return true }
        guard let text = DragWebView.plainText(on: pb) else { return false }
        callAsyncJavaScript(DragWebView.insertJS, arguments: ["t": text], in: nil, in: .page, completionHandler: nil)
        return true
    }

    // The pasteboard's text when it holds only text; nil when it carries an image or a file, which WebKit must paste.
    static func plainText(on pb: NSPasteboard) -> String? {
        guard let s = pb.string(forType: .string), !s.isEmpty else { return nil }
        if pb.canReadObject(forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]) { return nil }
        if pb.canReadObject(forClasses: [NSImage.self], options: nil) { return nil }
        return s
    }

    func webKitPaste(_ sender: Any?) {
        typealias Paste = @convention(c) (AnyObject, Selector, Any?) -> Void
        let sel = #selector(NSText.paste(_:))
        guard let imp = class_getMethodImplementation(WKWebView.self, sel) else { return }
        unsafeBitCast(imp, to: Paste.self)(self, sel, sender)
    }

    static let insertJS = """
        const e = document.activeElement;
        const field = e && !e.readOnly && !e.disabled && (e.isContentEditable || e.tagName === 'TEXTAREA'
          || (e.tagName === 'INPUT' && /^(text|search|url|email|tel|password|number)$/.test(e.type)));
        if (!field) return false;
        if (document.execCommand('insertText', false, t)) return true;
        e.setRangeText(t, e.selectionStart, e.selectionEnd, 'end');
        e.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertFromPaste', data: t }));
        return true;
        """
}

// When the pasteboard reached its current change count, watched off the main thread (the count only, never the content).
// A Cmd+V whose pasteboard changed clearly after the key was posted (this app's main thread was held up past WeType's
// restore) would paste content its sender never meant, so it is dropped instead.
final class PasteboardClock {
    static let shared = PasteboardClock()
    private let lock = NSLock()
    private var count = NSPasteboard.general.changeCount
    private var since: TimeInterval = 0
    private let slack: TimeInterval = 0.03

    private init() {
        Thread.detachNewThread { [weak self] in
            while let self {
                let c = NSPasteboard.general.changeCount
                self.lock.lock()
                if c != self.count { self.count = c; self.since = ProcessInfo.processInfo.systemUptime }
                self.lock.unlock()
                Thread.sleep(forTimeInterval: 0.01)
            }
        }
    }

    func changed(_ current: Int, after posted: TimeInterval) -> Bool {
        let now = ProcessInfo.processInfo.systemUptime
        guard posted > 0, now - posted < 5 else { return false }   // no usable post time: trust the pasteboard
        lock.lock(); defer { lock.unlock() }
        let at = current == count ? since : now
        return at > posted + slack
    }
}
