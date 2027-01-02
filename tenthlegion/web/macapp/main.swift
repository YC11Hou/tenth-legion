// SPDX-License-Identifier: MIT
// TenthLegion.app: a native window around the local AI Legion web page (http://127.0.0.1:<port>).
// On the Mac no passkey is needed: the app asks the local service for a session (tenthlegionctl web-session),
// which only works for someone already logged in to this account, and sets it as a cookie.
import Cocoa
import WebKit

let info = Bundle.main.infoDictionary ?? [:]
let tenthlegionHome = info["TenthLegionHome"] as? String ?? ""
let tenthlegionData = info["TenthLegionData"] as? String ?? tenthlegionHome + "/tenthlegion"     // TENTHLEGION_HOME at build time (core/home.py)
let port = info["TenthLegionPort"] as? String ?? "8787"
let base = URL(string: "http://127.0.0.1:\(port)/")!

func mintSession() -> String? {
    let p = Process()
    p.executableURL = URL(fileURLWithPath: tenthlegionHome + "/tenthlegion/tenthlegionctl")
    p.arguments = ["web-session"]
    let out = Pipe()
    p.standardOutput = out
    p.standardError = FileHandle.nullDevice
    do { try p.run() } catch { return nil }
    p.waitUntilExit()
    let s = String(data: out.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8)?
        .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
    return p.terminationStatus == 0 && !s.isEmpty ? s.components(separatedBy: "\n").last : nil
}

func serviceUp() -> Bool {
    var ok = false
    let sem = DispatchSemaphore(value: 0)
    var req = URLRequest(url: base.appendingPathComponent("api/auth/state"))
    req.timeoutInterval = 2
    URLSession.shared.dataTask(with: req) { _, resp, _ in
        ok = (resp as? HTTPURLResponse)?.statusCode == 200
        sem.signal()
    }.resume()
    _ = sem.wait(timeout: .now() + 3)
    return ok
}

final class AppDelegate: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler {
    var window: NSWindow!
    var web: DragWebView!
    var retry: Timer?
    let downloads = Downloads()
    var baseMenu: BaseMenu?   // BaseMenu.swift: the Base manager in the menu bar
    let trim = StoreTrim(root: StoreTrim.appRoot)   // StoreTrim.swift: the page's storage log kept small

    func makeWeb() -> DragWebView {
        let cfg = WKWebViewConfiguration()
        cfg.websiteDataStore = .default()
        cfg.userContentController.add(self, name: "tenthlegion")
        let mark = "window.tenthlegionShell='mac';document.documentElement.dataset.native='mac';"
        cfg.userContentController.addUserScript(WKUserScript(source: mark, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        let web = DragWebView(frame: .zero, configuration: cfg)
        web.navigationDelegate = self
        web.uiDelegate = self
        web.setValue(false, forKey: "drawsBackground")   // the page paints its own HUD background
        web.autoresizingMask = [.width, .height]
        return web
    }

    func applicationDidFinishLaunching(_ note: Notification) {
        web = makeWeb()
        _ = PasteboardClock.shared   // Paste.swift: start timing pasteboard changes before the first Cmd+V
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1100, height: 820),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
                          backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false   // closing only hides it: page, conversation and draft stay (crash on the Dock click, 2027-01-02)
        window.title = "AI Legion"
        window.titlebarAppearsTransparent = true
        window.titleVisibility = .hidden
        window.toolbar = NSToolbar(identifier: "TenthLegionMain")   // empty: only sets the 52 pt unified title bar the page header lines up with
        window.toolbarStyle = .unified
        window.isOpaque = false
        window.backgroundColor = .clear
        window.minSize = NSSize(width: 380, height: 560)
        let frost = NSVisualEffectView()   // behind-window material; the page paints only a tint over it (css/native.css)
        frost.material = .underWindowBackground
        frost.blendingMode = .behindWindow
        frost.state = .active
        frost.addSubview(web)
        window.contentView = frost
        window.setFrameAutosaveName("TenthLegionMain")
        if !window.setFrameUsingName("TenthLegionMain") { window.center() }
        if quiet { window.orderBack(nil) } else { window.makeKeyAndOrderFront(nil) }
        buildMenu()
        baseMenu = BaseMenu { [weak self] in self?.window.makeKeyAndOrderFront(nil); NSApp.activate(ignoringOtherApps: true) }
        watchSnapshotSignal()
        connect()
        Timer.scheduledTimer(withTimeInterval: 600, repeats: true) { [weak self] _ in Task { @MainActor in await self?.trimStore() } }
    }

    func trimStore() async {
        var at = base
        await trim.run(seen: window.isVisible && window.occlusionState.contains(.visible), active: NSApp.isActive, page: StoreTrim.pageBytes(web),
                       idle: { (try? await self.web.evaluateJavaScript(StoreTrim.idle)) as? Bool == true },
                       drop: {
                           if let u = self.web.url, u.host == base.host { at = u }
                           let fresh = self.makeWeb(), frost = self.window.contentView!
                           fresh.frame = frost.bounds
                           frost.replaceSubview(self.web, with: fresh)
                           self.web = fresh
                       },
                       open: { self.connect(to: at) })
    }

    // `kill -USR1 <pid>`: the page as this window shows it, saved to tenthlegion/state/macapp-snapshot.png. The web view draws
    // it itself, so no Screen Recording permission is needed and Stage Manager or another app in front does not matter.
    // A page name (letters only) in tenthlegion/state/macapp-snapshot.page is opened first, and the file removed.
    var snapSource: DispatchSourceSignal?
    func watchSnapshotSignal() {
        signal(SIGUSR1, SIG_IGN)
        let s = DispatchSource.makeSignalSource(signal: SIGUSR1, queue: .main)
        s.setEventHandler { [weak self] in
            guard let web = self?.web else { return }
            let state = tenthlegionData + "/state/macapp-snapshot"
            let page = (try? String(contentsOfFile: state + ".page", encoding: .utf8))?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            try? FileManager.default.removeItem(atPath: state + ".page")
            // "week" switches the page; "settings.about" opens that settings section (the version readback)
            let parts = page.split(separator: ".", omittingEmptySubsequences: false).map(String.init)
            let ok = !page.isEmpty && parts.count <= 2 && parts.allSatisfy { !$0.isEmpty && $0.allSatisfy { $0.isASCII && $0.isLowercase } }
                && (parts.count == 1 || parts[0] == "settings")
            if ok {
                let js = parts.count == 2 ? "typeof Desk !== 'undefined' && Desk.openMenu('\(parts[1])')" : "go('\(page)')"
                web.evaluateJavaScript(js, completionHandler: nil)
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + (ok ? 1.0 : 0)) {
                web.takeSnapshot(with: nil) { image, _ in
                    guard let tiff = image?.tiffRepresentation, let rep = NSBitmapImageRep(data: tiff),
                          let png = rep.representation(using: .png, properties: [:]) else { return }
                    try? png.write(to: URL(fileURLWithPath: state + ".png"))
                }
            }
        }
        s.resume()
        snapSource = s
    }

    func connect(to page: URL = base) {
        guard serviceUp() else { return waitForService() }
        retry?.invalidate(); retry = nil
        guard let token = mintSession() else { return showDown(detail: L("native.mac.noSession")) }
        let cookie = HTTPCookie(properties: [.name: "jv_session", .value: token, .domain: "127.0.0.1", .path: "/",
                                             .expires: Date().addingTimeInterval(29 * 86400)])!
        web.configuration.websiteDataStore.httpCookieStore.setCookie(cookie) {
            self.web.load(URLRequest(url: page))
        }
    }

    // Service not answering (not started, or restarting): show a waiting screen and poll every 2 s.
    func waitForService() {
        showDown()
        guard retry == nil else { return }
        retry = Timer.scheduledTimer(withTimeInterval: 2, repeats: true) { [weak self] _ in
            DispatchQueue.global().async {
                if serviceUp() { DispatchQueue.main.async { self?.connect() } }
            }
        }
    }

    func showDown(detail: String = L("native.app.connecting")) {
        let html = """
        <html><body style="background:#121110;color:#efe7da;font:15px -apple-system;display:grid;place-items:center;height:100vh;margin:0">
        <div style="text-align:center"><div style="font:600 16px ui-monospace;letter-spacing:.5em;color:#e2654f;margin-bottom:18px">AI LEGION</div>
        <p>\(detail)</p><p style="color:#978b7d;font-size:13px">\(L("native.mac.retryNote"))</p>
        <button onclick="window.webkit.messageHandlers.tenthlegion.postMessage('start');this.textContent='\(L("native.mac.starting"))'"
          style="margin-top:14px;font:inherit;padding:9px 18px;border-radius:10px;border:1px solid rgba(226,101,79,.45);background:rgba(226,101,79,.14);color:#f0907d;cursor:pointer">\(L("native.mac.start"))</button></div></body></html>
        """
        web.loadHTMLString(html, baseURL: nil)
    }

    // The waiting screen's button: start the launchd service (idempotent if it is already loaded).
    func userContentController(_ c: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.name == "tenthlegion" else { return }
        if let d = (message.body as? [String: Any])?["drag"] as? [String: Any] {
            web.apply(drag: d)
            return
        }
        if let code = (message.body as? [String: Any])?["lang"] as? String, Strings.langs.contains(code) {
            let same = code == Strings.lang
            UserDefaults.standard.set(code, forKey: Strings.langKey)
            if !same { buildMenu(); baseMenu?.relabel() }
            return
        }
        guard message.body as? String == "start" else { return }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: tenthlegionHome + "/tenthlegion/tenthlegionctl")
        p.arguments = ["start"]
        try? p.run()
    }

    @objc func reload(_ sender: Any?) {
        if web.url?.host == "127.0.0.1" { web.reload() } else { connect() }
    }

    // A 401 page (session expired) -> mint a fresh session and reload.
    func webView(_ webView: WKWebView, decidePolicyFor response: WKNavigationResponse,
                 decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        if (response.response as? HTTPURLResponse)?.statusCode == 401 {
            decisionHandler(.cancel); connect(); return
        }
        decisionHandler(downloads.policy(for: response) ?? .allow)
    }

    // The file card's save button: Downloads.swift saves it into ~/Downloads and shows it in Finder.
    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) { download.delegate = downloads }
    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) { download.delegate = downloads }

    // Links to other sites open in the default browser, not inside AI Legion.
    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if let p = downloads.policy(for: action) { decisionHandler(p); return }
        if let url = action.request.url, let host = url.host, host != "127.0.0.1", action.navigationType == .linkActivated {
            NSWorkspace.shared.open(url); decisionHandler(.cancel); return
        }
        decisionHandler(.allow)
    }

    // Hold to talk: the system's own microphone prompt is the one question, the page is ours.
    func webView(_ webView: WKWebView, requestMediaCapturePermissionFor origin: WKSecurityOrigin, initiatedByFrame frame: WKFrameInfo,
                 type: WKMediaCaptureType, decisionHandler: @escaping (WKPermissionDecision) -> Void) {
        decisionHandler(.grant)
    }

    func webView(_ webView: WKWebView, createWebViewWith c: WKWebViewConfiguration, for action: WKNavigationAction,
                 windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = action.request.url { NSWorkspace.shared.open(url) }
        return nil
    }

    // <input type="file"> (the chat's attach button): WKWebView shows nothing unless the app presents the panel.
    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.beginSheetModal(for: window) { r in completionHandler(r == .OK ? panel.urls : nil) }
    }

    func buildMenu() {
        let main = NSMenu()
        let app = NSMenuItem(); main.addItem(app)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: L("native.menu.about"), action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: L("native.menu.hide"), action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        appMenu.addItem(withTitle: L("native.menu.quit"), action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        app.submenu = appMenu
        let edit = NSMenuItem(); main.addItem(edit)
        let editMenu = NSMenu(title: L("native.menu.edit"))
        editMenu.addItem(withTitle: L("native.menu.undo"), action: Selector(("undo:")), keyEquivalent: "z")
        editMenu.addItem(withTitle: L("native.menu.redo"), action: Selector(("redo:")), keyEquivalent: "Z")
        editMenu.addItem(.separator())
        editMenu.addItem(withTitle: L("native.menu.cut"), action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: L("native.menu.copy"), action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: L("native.menu.paste"), action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: L("native.menu.selectAll"), action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        edit.submenu = editMenu
        let view = NSMenuItem(); main.addItem(view)
        let viewMenu = NSMenu(title: L("native.menu.view"))
        viewMenu.addItem(withTitle: L("native.menu.reload"), action: #selector(reload(_:)), keyEquivalent: "r")
        viewMenu.addItem(withTitle: L("native.menu.fullScreen"), action: #selector(NSWindow.toggleFullScreen(_:)), keyEquivalent: "f")
        view.submenu = viewMenu
        let win = NSMenuItem(); main.addItem(win)
        let winMenu = NSMenu(title: L("native.menu.window"))
        winMenu.addItem(withTitle: L("native.menu.minimize"), action: #selector(NSWindow.miniaturize(_:)), keyEquivalent: "m")
        winMenu.addItem(withTitle: L("native.menu.close"), action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        win.submenu = winMenu
        NSApp.mainMenu = main
        NSApp.windowsMenu = winMenu
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if !window.isVisible { window.makeKeyAndOrderFront(nil) }   // FLAG also counts the add-device and About windows
        return true
    }
}

let quiet = CommandLine.arguments.contains("--quiet")   // restarted by an update: behind his windows, never in front
let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
if !quiet { app.activate(ignoringOtherApps: true) }
app.run()
