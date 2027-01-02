// SPDX-License-Identifier: MIT
// Native side of wincap.py: capture one app's window and read its accessibility text without bringing it to the front.
// Usage (one JSON object on stdout each):
// wincap list <app> windows of the app + whether screen capture is allowed
// wincap shot <app> <out.png> [winid] ScreenCaptureKit single-window capture (works with the lid closed)
// wincap text <app> every titled / described / valued element of its windows (AX)
// wincap menu <app> <menu> <item> press one menu-bar item (e.g. View > Devices); never activates the app
// wincap select <app> <prefix> press the list row whose text starts with <prefix> (static text only)
// wincap typed <app|pid> how many characters stand in its page's text boxes, never which ones; page = it could be read
// wincap quit <app> terminate the app
// Compiled once by wincap.py into tenthlegion/state/bin/wincap (a swift script takes ~25 s to start).
import AppKit
import ApplicationServices
import ScreenCaptureKit

func emit(_ obj: [String: Any], code: Int32 = 0) -> Never {
    let data = try! JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys])
    print(String(data: data, encoding: .utf8)!)
    exit(code)
}

func norm(_ s: String) -> String { s.lowercased().filter { !$0.isWhitespace } }

// The app's windows are walked deeper here than elsewhere: a web page nests deeper than a native window.
// Without the permission nothing is asked of the app: one such question puts the system's permission dialog on his screen.
func typed(_ pid: pid_t) -> Never {
    guard AXIsProcessTrusted() else { emit(["error": "no accessibility permission", "ax_trusted": false], code: 5) }
    let root = AXUIElementCreateApplication(pid)
    var chars = 0, boxes = 0, page = false, sent = false
    // the main window too, when kAXWindows is empty: it leaves out one that stands on another Space
    var tops = attr(root, kAXWindowsAttribute) as? [AXUIElement] ?? []
    if let main = attr(root, kAXMainWindowAttribute), !tops.contains(where: { CFEqual($0, main) }) { tops.append(main as! AXUIElement) }
    for w in tops {
        _ = walk(w, -40) { e, role in
            if role == "AXWebArea" { page = true }
            if role == "AXTextArea" || role == "AXTextField" {
                boxes += 1
                if (attr(e, "AXDOMClassList") as? [String])?.contains("all-sent") == true { sent = true }
                chars += ((attr(e, kAXValueAttribute) as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines).count
            }
            return false
        }
    }
    emit(["page": page, "chars": chars, "boxes": boxes, "all_sent": sent, "ax_trusted": AXIsProcessTrusted()])
}

let args = CommandLine.arguments
guard args.count >= 3 else { emit(["error": "usage: wincap list|shot|text|menu|select|quit <app> ..."], code: 2) }
let cmd = args[1], appName = args[2]
if cmd == "typed", let pid = pid_t(appName) { typed(pid) }
let app = NSWorkspace.shared.runningApplications.first {
    $0.bundleIdentifier == appName ||
    norm($0.localizedName ?? "") == norm(appName) || norm($0.bundleURL?.deletingPathExtension().lastPathComponent ?? "") == norm(appName)
}
guard let app = app else { emit(["error": "not running", "app": appName], code: 3) }
let owner = app.localizedName ?? appName

func windows() -> [[String: Any]] {
    let info = CGWindowListCopyWindowInfo([.optionAll], kCGNullWindowID) as? [[String: Any]] ?? []
    return info.filter { ($0[kCGWindowOwnerPID as String] as? Int32) == app.processIdentifier && ($0[kCGWindowLayer as String] as? Int) == 0 }
        .map { w in
            let b = w[kCGWindowBounds as String] as? [String: Any] ?? [:]
            return ["id": w[kCGWindowNumber as String] ?? 0, "title": w[kCGWindowName as String] ?? "",
                    "onscreen": (w[kCGWindowIsOnscreen as String] as? Bool) ?? false,
                    "w": b["Width"] ?? 0, "h": b["Height"] ?? 0]
        }
}

func attr(_ e: AXUIElement, _ a: String) -> AnyObject? {
    var v: AnyObject?
    return AXUIElementCopyAttributeValue(e, a as CFString, &v) == .success ? v : nil
}

func label(_ e: AXUIElement) -> String {
    [kAXTitleAttribute, kAXDescriptionAttribute, kAXValueAttribute].compactMap { a -> String? in
        if let s = attr(e, a) as? String, !s.isEmpty { return s }
        return nil
    }.joined(separator: " | ")
}

func walk(_ e: AXUIElement, _ depth: Int = 0, _ visit: (AXUIElement, String) -> Bool) -> AXUIElement? {
    if depth > 20 { return nil }
    let role = attr(e, kAXRoleAttribute) as? String ?? ""
    if visit(e, role) { return e }
    for c in attr(e, kAXChildrenAttribute) as? [AXUIElement] ?? [] {
        if let hit = walk(c, depth + 1, visit) { return hit }
    }
    return nil
}

if cmd == "typed" { typed(app.processIdentifier) }
let root = AXUIElementCreateApplication(app.processIdentifier)
let axWindows = attr(root, kAXWindowsAttribute) as? [AXUIElement] ?? []

func capture(_ out: String, _ wanted: CGWindowID?) {
    guard CGPreflightScreenCaptureAccess() else { emit(["error": "no screen-recording permission", "app": owner], code: 5) }
    let sem = DispatchSemaphore(value: 0)
    var result: [String: Any] = ["error": "no window", "app": owner]
    Task {
        do {
            let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)
            let mine = content.windows.filter { $0.owningApplication?.processID == app.processIdentifier && $0.windowLayer == 0 }
            let pick = wanted.flatMap { id in mine.first { $0.windowID == id } }
                ?? mine.filter { $0.isOnScreen }.max { $0.frame.width * $0.frame.height < $1.frame.width * $1.frame.height }
            guard let w = pick else { sem.signal(); return }
            let cfg = SCStreamConfiguration()
            let scale = NSScreen.screens.map(\.backingScaleFactor).max() ?? 2      // Retina: full pixel size
            cfg.width = Int(w.frame.width * scale); cfg.height = Int(w.frame.height * scale)
            cfg.showsCursor = false
            let img = try await SCScreenshotManager.captureImage(contentFilter: SCContentFilter(desktopIndependentWindow: w), configuration: cfg)
            let rep = NSBitmapImageRep(cgImage: img)
            try rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: out))
            result = ["path": out, "w": img.width, "h": img.height, "window": w.windowID, "method": "ScreenCaptureKit",
                      "spread": spread(rep), "app": owner]
        } catch {
            result = ["error": "ScreenCaptureKit: \(error.localizedDescription)", "app": owner]
        }
        sem.signal()
    }
    sem.wait()
    emit(result, code: result["error"] == nil ? 0 : 4)
}

// Brightness range over a coarse grid: ~0 means a black or single-colour frame, not a real window picture.
func spread(_ rep: NSBitmapImageRep) -> Double {
    var lo = 1.0, hi = 0.0
    let sx = max(rep.pixelsWide / 40, 1), sy = max(rep.pixelsHigh / 40, 1)
    for y in stride(from: 0, to: rep.pixelsHigh, by: sy) {
        for x in stride(from: 0, to: rep.pixelsWide, by: sx) {
            guard let c = rep.colorAt(x: x, y: y)?.usingColorSpace(.deviceRGB) else { continue }
            let v = Double(c.redComponent + c.greenComponent + c.blueComponent) / 3
            lo = min(lo, v); hi = max(hi, v)
        }
    }
    return ((hi - lo) * 1000).rounded() / 1000
}

switch cmd {
case "list":
    var n: UInt32 = 0
    CGGetActiveDisplayList(0, nil, &n)
    emit(["app": owner, "pid": app.processIdentifier, "windows": windows(), "screen_access": CGPreflightScreenCaptureAccess(),
          "ax_trusted": AXIsProcessTrusted(), "displays": n])
case "shot":
    guard args.count >= 4 else { emit(["error": "shot needs <out.png>"], code: 2) }
    capture(args[3], args.count >= 5 ? CGWindowID(args[4]) : nil)
case "text":
    var items: [[String: String]] = []
    for w in axWindows {
        _ = walk(w) { e, role in
            let t = label(e)
            if !t.isEmpty, ["AXStaticText", "AXHeading", "AXButton", "AXRadioButton", "AXCell", "AXTextField", "AXLink"].contains(role) {
                items.append(["role": role, "text": t])
            }
            return false
        }
    }
    emit(["app": owner, "items": items, "ax_trusted": AXIsProcessTrusted()])
case "menu":
    guard args.count >= 5, let bar = attr(root, kAXMenuBarAttribute) else { emit(["error": "menu needs <menu> <item>"], code: 2) }
    let top = (attr(bar as! AXUIElement, kAXChildrenAttribute) as? [AXUIElement] ?? []).first { norm(attr($0, kAXTitleAttribute) as? String ?? "") == norm(args[3]) }
    guard let menu = top else { emit(["error": "no menu \(args[3])", "app": owner], code: 4) }
    let item = walk(menu) { e, role in role == "AXMenuItem" && norm(attr(e, kAXTitleAttribute) as? String ?? "") == norm(args[4]) }
    guard let hit = item else { emit(["error": "no menu item \(args[4])", "app": owner], code: 4) }
    let rc = AXUIElementPerformAction(hit, kAXPressAction as CFString)
    emit(["app": owner, "pressed": "\(args[3]) > \(args[4])", "ax": rc.rawValue], code: rc == .success ? 0 : 4)
case "select":
    guard args.count >= 4 else { emit(["error": "select needs <prefix>"], code: 2) }
    let want = norm(args[3])
    var row: AXUIElement?
    for w in axWindows where row == nil {
        row = walk(w) { e, role in role == "AXStaticText" && norm(label(e)).hasPrefix(want) }
    }
    guard let hit = row else { emit(["error": "no row starting with \(args[3])", "app": owner], code: 4) }
    let rc = AXUIElementPerformAction(hit, kAXPressAction as CFString)
    emit(["app": owner, "selected": label(hit), "ax": rc.rawValue], code: rc == .success ? 0 : 4)
case "quit":
    emit(["app": owner, "quit": app.terminate()])
default:
    emit(["error": "unknown command \(cmd)"], code: 2)
}
