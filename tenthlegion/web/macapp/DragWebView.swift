// SPDX-License-Identifier: MIT
import Cocoa
import WebKit

// The page covers the title bar (fullSizeContentView). A press in the header band the page reports (native.js dragZone)
// that misses every control in it moves the window, and a double click there zooms it, as on any title bar.
// Kept in its own file so tests/4-ui/macshell.swift drives this exact class with real mouse events.
final class DragWebView: WKWebView {
    var dragHeight: CGFloat = 52
    var holes: [NSRect] = []

    // The page's {"h": band height, "holes": [[x, y, w, h],...]} in page coordinates (top-left origin).
    func apply(drag d: [String: Any]) {
        dragHeight = CGFloat((d["h"] as? NSNumber)?.doubleValue ?? 52)
        holes = ((d["holes"] as? [[NSNumber]]) ?? []).filter { $0.count == 4 }
            .map { NSRect(x: $0[0].doubleValue, y: $0[1].doubleValue, width: $0[2].doubleValue, height: $0[3].doubleValue) }
    }

    // True when a press at PT (page coordinates) moves the window instead of reaching the page.
    func drags(at pt: NSPoint) -> Bool {
        pt.y >= 0 && pt.y < dragHeight && !holes.contains(where: { $0.contains(pt) })
    }

    override func mouseDown(with event: NSEvent) {
        let p = convert(event.locationInWindow, from: nil)
        let pt = NSPoint(x: p.x, y: isFlipped ? p.y : bounds.height - p.y)
        guard drags(at: pt), let w = window else { return super.mouseDown(with: event) }
        if event.clickCount == 2 {
            UserDefaults.standard.string(forKey: "AppleActionOnDoubleClick") == "Minimize" ? w.miniaturize(nil) : w.zoom(nil)
        } else {
            w.performDrag(with: event)
        }
    }
}
