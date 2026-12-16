// SPDX-License-Identifier: MIT
// Offscreen WebKit snapshot of the Tenth Legion page for visual review (no window is shown).
// swift dev/tools/web_snapshot.swift URL TOKEN WIDTH HEIGHT OUT.png [WAIT_SECONDS] [dark|light]
import Cocoa
import WebKit

let a = CommandLine.arguments
guard a.count >= 6, let url = URL(string: a[1]) else { print("usage: URL TOKEN W H OUT [WAIT] [dark|light]"); exit(2) }
let (token, w, h, out) = (a[2], CGFloat(Double(a[3])!), CGFloat(Double(a[4])!), a[5])
let wait = a.count > 6 ? Double(a[6])! : 4
let app = NSApplication.shared
app.setActivationPolicy(.prohibited)
if a.count > 7 { app.appearance = NSAppearance(named: a[7] == "light" ? .aqua : .darkAqua) }

let cfg = WKWebViewConfiguration()
cfg.websiteDataStore = .nonPersistent()
let web = WKWebView(frame: NSRect(x: 0, y: 0, width: w, height: h), configuration: cfg)
let win = NSWindow(contentRect: web.frame, styleMask: [.borderless], backing: .buffered, defer: false)
win.contentView = web
win.setFrameOrigin(NSPoint(x: -10000, y: -10000))
win.orderBack(nil)

let cookie = HTTPCookie(properties: [.name: "jv_session", .value: token, .domain: url.host!, .path: "/"])!
cfg.websiteDataStore.httpCookieStore.setCookie(cookie) { web.load(URLRequest(url: url)) }
// Offscreen windows do not run CSS animations, so fade-ins would stay at opacity 0: switch them off first.
DispatchQueue.main.asyncAfter(deadline: .now() + wait - 0.5) {
    web.evaluateJavaScript("var s=document.createElement('style');s.textContent='*{animation:none!important;transition:none!important}';document.head.appendChild(s)", completionHandler: nil)
}
DispatchQueue.main.asyncAfter(deadline: .now() + wait) {
    web.evaluateJavaScript("JSON.stringify({rows: (document.querySelector('#rows')||{}).innerHTML?.length, toast: document.querySelector('#toast')?.textContent, hidden: document.querySelector('#toast')?.hidden})") { r, e in print("probe:", r ?? e ?? "") }
    let sc = WKSnapshotConfiguration()
    sc.rect = NSRect(x: 0, y: 0, width: w, height: h)
    web.takeSnapshot(with: sc) { img, err in
        guard let img = img, let tiff = img.tiffRepresentation, let rep = NSBitmapImageRep(data: tiff),
              let png = rep.representation(using: .png, properties: [:]) else { print("snapshot failed: \(String(describing: err))"); exit(1) }
        try! png.write(to: URL(fileURLWithPath: out))
        print("saved \(out)")
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) { exit(0) }
    }
}
app.run()
