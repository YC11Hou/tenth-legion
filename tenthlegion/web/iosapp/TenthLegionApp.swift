// SPDX-License-Identifier: MIT
// AI Legion for iPhone: an edge-to-edge WKWebView on the existing page plus a real UITabBar, so nothing is left blank at
// the bottom and the bar is the system's own Liquid Glass when built with the iOS 26 SDK. No page logic lives here.
// Two ways to reach the Mac: link mode (paired: tenthlegion://app/ through the relay, LinkShell.swift) and Funnel mode
// (the baked-in origin and session cookie), which stays as the fallback.
import UIKit
import UserNotifications
import WebKit

private let settings = Bundle.main.infoDictionary ?? [:]
#if DEBUG
// Debug builds only: `-TenthLegionSimOrigin <url> -TenthLegionSimSession <token>` opens a test server (dev/tools/sim_shots.py).
private let simOrigin = UserDefaults.standard.string(forKey: "TenthLegionSimOrigin").flatMap { URL(string: $0) }
private let simSession = UserDefaults.standard.string(forKey: "TenthLegionSimSession")
// `-TenthLegionKbTrace <tag>`: keyboard numbers (native frames + the page's viewport) appended to Documents/kbtrace.log (tests/33-native).
private let kbTraceTag = UserDefaults.standard.string(forKey: "TenthLegionKbTrace")
// `-TenthLegionKbNoBar 1`: once the keyboard is up, its frame is announced again without the form bar, the fault test11 stages.
private let kbNoBar = UserDefaults.standard.bool(forKey: "TenthLegionKbNoBar")
// `-TenthLegionAskNotifications 1`: the system's permission prompt without a paired Mac (tests/33-native/homename.py).
private let askNow = UserDefaults.standard.bool(forKey: "TenthLegionAskNotifications")
#else
private let simOrigin: URL? = nil
private let simSession: String? = nil
private let kbTraceTag: String? = nil
private let kbNoBar = false
private let askNow = false
#endif
private let kbTraceStart = Date()

private func kbTrace(_ line: @autoclosure () -> String) {
    guard let tag = kbTraceTag, let dir = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first else { return }
    let file = dir.appendingPathComponent("kbtrace.log")
    let text = String(format: "%@ +%.3f %@\n", tag, Date().timeIntervalSince(kbTraceStart), line())
    if let h = try? FileHandle(forWritingTo: file) { h.seekToEndOfFile(); h.write(Data(text.utf8)); h.closeFile() }
    else { try? Data(text.utf8).write(to: file) }
}
private let origin: URL? = simOrigin ?? (settings["TenthLegionOrigin"] as? String).flatMap { $0.hasPrefix("http") ? URL(string: $0) : nil }
private let linkHome = URL(string: "tenthlegion://app/")!
private let skipPairKey = "tenthlegion.link.skipPair"
private let sessionToken = simSession ?? settings["TenthLegionSession"] as? String ?? ""
private let tabs: [(page: String, title: String, symbol: String)] = [
    ("today", "native.tab.today", "clock"), ("week", "native.tab.week", "calendar"),
    ("heartbeat", "native.tab.heartbeat", "bolt"), ("initiative", "native.tab.initiative", "sparkles"), ("memory", "native.tab.memory", "bookmark"),
    ("chat", "native.tab.chat", "bubble.left"),
]
// The page's own --bg (tokens.css #1e1d1d / #f9f8f7), so status bar, load and overscroll show one colour (12/18 dark status bar).
let tenthlegionPaper = UIColor { $0.userInterfaceStyle == .dark ? UIColor(red: 0.118, green: 0.114, blue: 0.114, alpha: 1)
                                                           : UIColor(red: 0.976, green: 0.973, blue: 0.969, alpha: 1) }
let tenthlegionAccent = UIColor { $0.userInterfaceStyle == .dark ? UIColor(red: 0.878, green: 0.541, blue: 0.427, alpha: 1)
                                                              : UIColor(red: 0.757, green: 0.373, blue: 0.235, alpha: 1) }
let tenthlegionSoft = UIColor { UIColor.label.resolvedColor(with: $0).withAlphaComponent(0.72) }     // body text, above 4.5:1

@main
final class AppDelegate: UIResponder, UIApplicationDelegate, UNUserNotificationCenterDelegate {
    func application(_ application: UIApplication,
                     didFinishLaunchingWithOptions options: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        CrashReporter.shared.start()            // last run's crash / abnormal exit → the Base (crashlog.py), handlers on
        UNUserNotificationCenter.current().delegate = self
        KeepAlive.register()                    // before launch ends (BGTaskScheduler)
        FileShelf.wake()                        // a file left half way in the last run goes on as soon as the link is up
        if simOrigin != nil { return true }     // test server: no notification prompt over the screenshots
        if askNow || !Front.on || LinkHub.shared.isPaired { Self.askNotifications() }     // App Store build: asked once paired, not over the welcome
        return true
    }

    static func askNotifications() {
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound, .badge]) { granted, _ in
            guard granted else { return }
            #if DEBUG
            if askNow { Notice.rehearse() }
            #endif
            DispatchQueue.main.async { UIApplication.shared.registerForRemoteNotifications() }
        }
    }

    func applicationWillTerminate(_ application: UIApplication) { ExitLog.shared.note("term") }

    // A tapped reply notification opens its conversation (`c` in the push, tenthlegion/link/apns.py); cold start keeps it
    // until the page is up. In front the page already shows the message, so no banner (the Base skips it anyway).
    func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                withCompletionHandler done: @escaping () -> Void) {
        if let conv = response.notification.request.content.userInfo["c"] as? String {
            ShellController.openConversation(conv)
        }
        done()
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                withCompletionHandler done: @escaping (UNNotificationPresentationOptions) -> Void) {
        // A message handed to a backgrounded app (KeepAlive.swift) still shows while the app is only half in front.
        let local = notification.request.content.userInfo["local"] != nil
        done(local && UIApplication.shared.applicationState != .active ? [.banner, .list, .sound, .badge] : [])
    }

    func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken token: Data) {
        LinkHub.shared.pushToken = hexString(token)
    }

    func application(_ application: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: Error) {
        NSLog("tenthlegion: push registration failed: \(error.localizedDescription)")
    }

    func application(_ application: UIApplication, configurationForConnecting session: UISceneSession,
                     options: UIScene.ConnectionOptions) -> UISceneConfiguration {
        let config = UISceneConfiguration(name: nil, sessionRole: session.role)
        config.delegateClass = SceneDelegate.self
        return config
    }
}

final class SceneDelegate: UIResponder, UIWindowSceneDelegate {
    var window: UIWindow?

    func scene(_ scene: UIScene, willConnectTo session: UISceneSession, options: UIScene.ConnectionOptions) {
        guard let scene = scene as? UIWindowScene else { return }
        #if DEBUG
        // Debug builds only: `-TenthLegionSnapshot <png>` renders the pairing screen offscreen and quits (build checks).
        let args = ProcessInfo.processInfo.arguments
        if let i = args.firstIndex(of: "-TenthLegionSnapshot"), i + 1 < args.count {
            let page = PairingController()
            page.cameraEnabled = false
            page.view.frame = CGRect(x: 0, y: 0, width: 393, height: 852)
            page.view.layoutIfNeeded()
            let image = UIGraphicsImageRenderer(bounds: page.view.bounds).image { page.view.layer.render(in: $0.cgContext) }
            try? image.pngData()?.write(to: URL(fileURLWithPath: args[i + 1]))
            exit(0)
        }
        #endif
        let window = UIWindow(windowScene: scene)
        let shell = ShellController()
        shell.pendingPairLink = options.urlContexts.first?.url.absoluteString
        window.rootViewController = shell
        window.makeKeyAndVisible()
        self.window = window
    }

    // The system Camera app scanned the Mac's QR: tenthlegion-pair://… opens the pairing screen with it.
    func scene(_ scene: UIScene, openURLContexts contexts: Set<UIOpenURLContext>) {
        guard let url = contexts.first?.url, url.scheme == "tenthlegion-pair" else { return }
        (window?.rootViewController as? ShellController)?.showPairing(link: url.absoluteString)
    }

    func sceneDidBecomeActive(_ scene: UIScene) {
        ExitLog.shared.note("fg")
        LinkHub.shared.setForeground(true)
        KeepAlive.shared.leave()
        LocalNotice.clear()
        LocationSense.shared.foreground(true)       // location only while the app is in front (DeviceSense.swift)
        (window?.rootViewController as? ShellController)?.cameForward()
    }

    func sceneWillResignActive(_ scene: UIScene) {
        LinkHub.shared.setForeground(false)
        LocationSense.shared.foreground(false)
    }

    func sceneDidEnterBackground(_ scene: UIScene) {
        ExitLog.shared.note("bg")
        KeepAlive.shared.enter(web: LocationSense.shared.web)
    }
}

final class ShellController: UIViewController, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler, UITabBarDelegate {
    private enum Mode { case none, link, funnel }

    private let bar = UITabBar()
    private let banner = LinkBanner()
    private var updateView: UpdateView?     // App Store build: the Mac is too old for the bundled page
    private let schemes = LinkSchemeHandler()
    private var web: WKWebView!
    private var chrome: UIView?     // GlassChrome, iOS 26+
    private var keyboardUp = false
    private var keyboardCovered: CGFloat = 0    // height of the web view the last keyboard notification said is covered
    private var keyboardSeq = 0
    private var tabsWanted = true      // the page's phone form navigates by its own drawer and turns the bar off
    private var lastHeight: CGFloat = -1
    private var mode = Mode.none
    private var showingOffline = false
    private var newPageWaiting = false   // a newer page is cached; loaded on the next return to the app
    private var fallbackTimer: DispatchWorkItem?
    var pendingPairLink: String?
    static var pendingConv: String?     // conversation a tapped notification asked for, opened once the page can
    private static weak var live: ShellController?

    static func openConversation(_ id: String) {
        guard !id.isEmpty, id.allSatisfy({ $0.isLetter || $0.isNumber || $0 == "_" || $0 == "-" }) else { return }
        pendingConv = id
        live?.applyPendingConv()
    }

    func applyPendingConv() {
        guard let id = Self.pendingConv, web != nil else { return }
        web.evaluateJavaScript("typeof Convs !== 'undefined' && Convs.open('\(id)') !== false") { ok, _ in
            if (ok as? Bool) == true, Self.pendingConv == id { Self.pendingConv = nil }
        }
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = tenthlegionPaper
        let config = WKWebViewConfiguration()
        config.websiteDataStore = simOrigin == nil ? .default() : .nonPersistent()     // test server: no cookie from a past run
        config.allowsInlineMediaPlayback = true
        config.userContentController.add(self, name: "tenthlegion")
        config.setURLSchemeHandler(schemes, forURLScheme: "tenthlegion")
        // tenthlegionShellCaps: what this build answers (openFile: a tenthlegion:// file in a new window opens; files: FileReader.swift; tabs: hide the bar for the page's drawer; settings: the link sheet; haptic;
        // location: DeviceSense.swift hands system fixes to the page's Device module; glassdock: GlassChrome.swift draws the controls).
        var caps = ["openFile", "files", "tabs", "settings", "haptic", "location"]
        if #available(iOS 26.0, *) { caps.append("glassdock") }
        let mark = "window.tenthlegionShell='ios';window.tenthlegionShellCaps=['\(caps.joined(separator: "','"))'];document.documentElement.dataset.native='ios';"
        config.userContentController.addUserScript(WKUserScript(source: mark, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        config.userContentController.addUserScript(WKUserScript(source: Self.solidMark, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        if kbTraceTag != nil {
            config.userContentController.addUserScript(WKUserScript(source: "window.tenthlegionKbTrace=1;", injectionTime: .atDocumentStart, forMainFrameOnly: true))
            kbTrace("launch")
        }
        web = WKWebView(frame: view.bounds, configuration: config)
        web.autoresizingMask = [.flexibleWidth, .flexibleHeight]
        web.navigationDelegate = self
        web.uiDelegate = self
        web.isOpaque = false
        web.backgroundColor = tenthlegionPaper
        web.scrollView.backgroundColor = tenthlegionPaper
        web.scrollView.contentInsetAdjustmentBehavior = .never
        // The system's edge blur: none at the bottom, the top one lit by GlassChrome lightTop while its header is up.
        if #available(iOS 26.0, *) { for edge in [web.scrollView.topEdgeEffect, web.scrollView.bottomEdgeEffect] { edge.isHidden = true } }
        LocationSense.shared.web = web
        LocationSense.shared.promptAllowed = simOrigin == nil || ProcessInfo.processInfo.arguments.contains("-TenthLegionSimLocationPrompt")
        if #available(iOS 16.4, *) { web.isInspectable = !Front.on }
        view.addSubview(web)
        if #available(iOS 26.0, *) {
            let controls = GlassChrome(over: web)
            view.addSubview(controls)
            chrome = controls
        }

        bar.items = tabs.enumerated().map { UITabBarItem(title: L($1.title), image: UIImage(systemName: $1.symbol), tag: $0) }
        bar.selectedItem = bar.items?.first
        // Hidden until the page asks for it ({app: true}, desktop form only): the phone form has its own drawer, and a
        // bar shown from the first frame flashed the old tabs over a blank page.
        bar.isHidden = true
        bar.tintColor = tenthlegionAccent
        bar.delegate = self
        bar.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(bar)
        NSLayoutConstraint.activate([
            bar.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            bar.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            bar.bottomAnchor.constraint(equalTo: view.bottomAnchor),
        ])
        banner.translatesAutoresizingMaskIntoConstraints = false
        banner.onTap = { [weak self] in self?.showSettings() }
        view.addSubview(banner)
        NSLayoutConstraint.activate([
            banner.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            banner.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            banner.topAnchor.constraint(equalTo: view.topAnchor),
        ])
        bar.addGestureRecognizer(UILongPressGestureRecognizer(target: self, action: #selector(barHeld)))
        let center = NotificationCenter.default
        center.addObserver(self, selector: #selector(keyboardShown), name: UIResponder.keyboardWillShowNotification, object: nil)
        center.addObserver(self, selector: #selector(keyboardHidden), name: UIResponder.keyboardWillHideNotification, object: nil)
        center.addObserver(self, selector: #selector(keyboardFrame), name: UIResponder.keyboardWillChangeFrameNotification, object: nil)
        center.addObserver(self, selector: #selector(keyboardFrame), name: UIResponder.keyboardDidChangeFrameNotification, object: nil)
        if kbTraceTag != nil {
            center.addObserver(forName: UIResponder.keyboardDidShowNotification, object: nil, queue: .main) { [weak self] in self?.traceKeyboard($0) }
        }
        if kbNoBar { center.addObserver(self, selector: #selector(announceWithoutBar), name: UIResponder.keyboardDidShowNotification, object: nil) }
        center.addObserver(self, selector: #selector(linkChanged), name: .linkState, object: nil)
        center.addObserver(self, selector: #selector(linkGone), name: .linkBye, object: nil)
        center.addObserver(self, selector: #selector(pageMoved), name: PageCache.indexChanged, object: nil)
        center.addObserver(self, selector: #selector(gateChanged), name: PublicGate.changed, object: nil)
        center.addObserver(self, selector: #selector(transparencyChanged), name: UIAccessibility.reduceTransparencyStatusDidChangeNotification, object: nil)
        center.addObserver(self, selector: #selector(cameBack), name: UIApplication.willEnterForegroundNotification, object: nil)
    }

    /// WebKit has no media query for "reduce transparency" on iOS: the page is told (css/phone.css, `data-solid`).
    private static var solidMark: String {
        "document.documentElement.toggleAttribute('data-solid', \(UIAccessibility.isReduceTransparencyEnabled));"
    }

    @objc private func transparencyChanged() { web.evaluateJavaScript(Self.solidMark) }

    private var started = false

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        guard !started else { return }
        started = true
        Coldstart.shared.mark("appear")
        if simOrigin != nil {
            connect()
        } else if let link = pendingPairLink {
            pendingPairLink = nil
            showPairing(link: link)
        } else if LinkHub.shared.isPaired {
            startLink()
        } else if origin != nil && UserDefaults.standard.bool(forKey: skipPairKey) {
            connect()
        } else {
            showPairing(link: nil)
        }
    }

    // MARK: link mode

    private func startLink() {
        mode = .link
        LinkHub.shared.start()
        banner.show(.none)
        // The page loads at once from its last copy on the phone (PageCache) while its API calls wait for the relay
        //; with no copy yet it loads once the relay says online (linkChanged).
        showingOffline = true
        Coldstart.shared.mark("link")
        if LinkHub.shared.state == .online || (Front.on ? PublicGate.shared.hasHead : PageCache.hasIndex) {
            showingOffline = false
            Coldstart.shared.mark("load")
            web.load(URLRequest(url: linkHome))
        }
        armFallback()
    }

    // The relay did not come up after one full round over every ingress (each gets its own few seconds; a stopped
    // ingress first in the list no longer sends the phone to the Funnel,): use the Funnel origin.
    private func armFallback() {
        fallbackTimer?.cancel()
        let timer = DispatchWorkItem { [weak self] in
            guard let self, self.mode == .link else { return }
            switch LinkHub.shared.state {
            case .relayDown, .connecting, .idle:
                if origin != nil { self.useFallback() } else { self.banner.show(.relayDown) }
            default: break
            }
        }
        fallbackTimer = timer
        let wait = max(8, LinkHub.shared.client?.roundSeconds ?? 8)
        DispatchQueue.main.asyncAfter(deadline: .now() + wait, execute: timer)
    }

    private func useFallback() {
        guard origin != nil else { return }
        mode = .funnel
        banner.show(.none)              // another way in is ours to pick, never a banner for him
        connect()
    }

    @objc private func linkChanged() {
        let state = LinkHub.shared.state
        // On the fallback the relay keeps retrying in the background: the moment it is up, go back and drop the banner.
        if mode == .funnel, state == .online, LinkHub.shared.isPaired, presentedViewController == nil { return startLink() }
        guard mode == .link else { return }
        if state == .online { PublicGate.shared.check() }
        switch state {
        case .online:
            fallbackTimer?.cancel()         // a blip that healed never swaps the open page for the fallback later
            banner.show(.none)
            Coldstart.shared.mark("online")
            if showingOffline { showingOffline = false; Coldstart.shared.mark("load"); web.load(URLRequest(url: linkHome)) }
        case .hostOffline(let since):
            banner.show(.hostOffline(since))
            if showingOffline { showOffline() }
        case .noNetwork:
            banner.show(.noNetwork)
        case .relayDown:
            armFallback()
        default:
            break
        }
    }

    /// The Mac's page changed and all its files are now on the phone: a page opened moments ago switches at once
    /// (local, no wait); otherwise the switch waits for the next return to the app, never under his hands.
    @objc private func pageMoved() {
        guard mode == .link else { return }
        if Coldstart.shared.since("load") < 4 { web.reload() } else { newPageWaiting = true }
    }

    @objc private func cameBack() {
        guard newPageWaiting, mode == .link else { return }
        newPageWaiting = false
        web.reload()
    }

    @objc private func linkGone() {
        mode = .none
        gateChanged()
        banner.show(.none)
        web.loadHTMLString("", baseURL: nil)
        showPairing(link: nil)
    }

    /// Back in the foreground: a phone on the fallback tries the relay again.
    func cameForward() {
        guard started, LinkHub.shared.isPaired else { return }
        PublicGate.shared.check()
        if mode == .funnel, LinkHub.shared.state == .online { startLink() }
        else if mode == .funnel { LinkHub.shared.start(); LinkHub.shared.client?.reconnectNow() }
    }

    // MARK: App Store build (Front.on)

    private func showOnboarding(link: String?) {
        if presentedViewController != nil { dismiss(animated: false) }
        let step = OnboardingController.start()
        let page = OnboardingController(step)
        page.onScan = { [weak self, weak page] link in if let page { self?.pair(link, from: page) } }
        page.onDemo = { [weak self, weak page] in if let page { self?.pair(Demo.link, from: page, demo: true) } }
        if let link, step != .connect { page.link = link }
        present(page, animated: false) { [weak self, weak page] in
            if let link, step == .connect, let page { self?.pair(link, from: page) }
        }
    }

    private func pair(_ link: String?, from host: UIViewController, demo: Bool = false) {
        let pairing = PairingController()
        pairing.initialLink = link
        pairing.demo = demo
        pairing.skipTitle = L("native.common.cancel")
        pairing.onSkip = { [weak host] in host?.dismiss(animated: true) }
        pairing.onPaired = { [weak self] in
            self?.dismiss(animated: true) {
                self?.startLink()
                if !demo { AppDelegate.askNotifications() }
            }
        }
        host.present(pairing, animated: true)
    }

    /// The Mac was checked: cover the page while it is too old, ask again when its AI service is another one.
    @objc private func gateChanged() {
        guard Front.on else { return }
        let need = mode == .link ? PublicGate.shared.need : .none
        if need == .update, updateView == nil {
            let cover = UpdateView()
            cover.frame = view.bounds
            cover.autoresizingMask = [.flexibleWidth, .flexibleHeight]
            cover.onRetry = { PublicGate.shared.check() }
            cover.onDevice = { [weak self] in self?.showSettings() }
            view.insertSubview(cover, belowSubview: banner)     // over the controls too
            updateView = cover
        } else if need != .update, let cover = updateView {
            cover.removeFromSuperview()
            updateView = nil
            web.reload()
        }
        guard case .consent(let service) = need, !(presentedViewController is OnboardingController) else { return }
        if presentedViewController != nil { dismiss(animated: false) }
        let page = OnboardingController(.reask(service))
        page.onAnswer = { [weak self] yes in
            if yes {
                PublicGate.shared.agree(service)
                self?.dismiss(animated: true)
            } else { LinkHub.shared.leave {} }       // wipes here too, then.linkBye → linkGone
        }
        present(page, animated: true)
    }

    func showPairing(link: String?) {
        if Front.on { return showOnboarding(link: link) }
        if presentedViewController != nil { dismiss(animated: false) }
        let pairing = PairingController()
        pairing.initialLink = link
        pairing.modalPresentationStyle = .fullScreen
        pairing.onPaired = { [weak self] in
            UserDefaults.standard.set(false, forKey: skipPairKey)
            self?.dismiss(animated: true) { self?.startLink() }
        }
        if origin != nil {
            pairing.onSkip = { [weak self] in
                UserDefaults.standard.set(true, forKey: skipPairKey)
                self?.dismiss(animated: true) { if self?.mode != .funnel { self?.connect() } }
            }
        }
        present(pairing, animated: link == nil ? false : true)
    }

    @objc private func barHeld(_ gesture: UILongPressGestureRecognizer) {
        if gesture.state == .began { showSettings() }
    }

    private func showSettings() {
        let sheet = LinkSettingsController()
        sheet.usingFallback = mode == .funnel && LinkHub.shared.isPaired
        sheet.onPair = { [weak self] in self?.showPairing(link: nil) }
        sheet.onUnpair = { [weak self] in self?.linkGone() }
        sheet.onLink = { [weak self] in self?.startLink() }
        let nav = UINavigationController(rootViewController: sheet)
        nav.sheetPresentationController?.detents = [.medium(), .large()]
        present(nav, animated: true)
    }

    // MARK: Funnel mode (unchanged fallback)

    private func connect() {
        mode = .funnel
        guard let origin, let host = origin.host else { return }
        var props: [HTTPCookiePropertyKey: Any] = [.name: "jv_session", .value: sessionToken, .domain: host, .path: "/", .secure: "TRUE",
                                                   .expires: Date().addingTimeInterval(89 * 86400)]
        if simOrigin != nil { props[.secure] = nil }     // the debug test server is plain http
        guard let cookie = HTTPCookie(properties: props) else { return }
        web.configuration.websiteDataStore.httpCookieStore.setCookie(cookie) { [weak self] in
            self?.web.load(URLRequest(url: origin, timeoutInterval: 15))
        }
    }

    // The Mac is out of reach (README 4.2.16): show the bundled offline page under the site's origin, so it shares the
    // page's storage (queued messages, when the Mac was last reached, his time zone). It probes the Mac itself and opens
    // the real page once the Mac answers. Without the bundled file (an old build) keep the plain retry screen.
    private func showOffline() {
        let base = mode == .link ? linkHome : origin
        showingOffline = mode == .link
        guard let file = Bundle.main.url(forResource: "offline", withExtension: "html"),
              let html = try? String(contentsOf: file, encoding: .utf8) else {
            let wait = """
            <meta name=viewport content="width=device-width,initial-scale=1,viewport-fit=cover">
            <body style="margin:0;height:100vh;display:grid;place-items:center;font:15px -apple-system;color:#c9beaf;background:#121110">
            <div>\(L("native.app.connecting"))</div></body>
            """
            web.loadHTMLString(wait, baseURL: nil)
            DispatchQueue.main.asyncAfter(deadline: .now() + 3) { [weak self] in self?.connect() }
            return
        }
        bar.isHidden = true
        web.loadHTMLString(html, baseURL: base)
    }

    // The page lays out its composer against this height, so the web content never hides under the native bar.
    private func publishBarHeight() {
        let height = keyboardUp || bar.isHidden ? 0 : view.bounds.maxY - bar.frame.minY
        guard height != lastHeight else { return }
        lastHeight = height
        web.evaluateJavaScript("document.documentElement.style.setProperty('--native-tabs','\(Int(height))px')")
    }

    override func viewDidLayoutSubviews() {
        super.viewDidLayoutSubviews()
        publishBarHeight()
    }

    @objc private func keyboardShown() { keyboardUp = true; bar.isHidden = true; publishBarHeight() }
    @objc private func keyboardHidden() { keyboardUp = false; bar.isHidden = !tabsWanted; publishBarHeight() }

    // The keyboard's end frame (accessory bar included) as the height it covers of the web view, with the web view's height, for
    // phone.js wireKeyboard: WebKit's own viewport resize sometimes leaves the accessory bar out (the user; 12/14 the
    // 68 pt test6Keyboard failures). Sent again once the frame has settled (did-change), and through `typeof Phone`: phone.js
    // declares it with const, so `window.Phone` was always undefined and no report ever reached the page (12/10-12/15).
    @objc private func keyboardFrame(_ note: Notification) {
        guard let end = (note.userInfo?[UIResponder.keyboardFrameEndUserInfoKey] as? NSValue)?.cgRectValue, web != nil else { return }
        let local = web.convert(end, from: nil)
        keyboardCovered = local.minY >= web.bounds.maxY ? 0 : web.bounds.maxY - max(local.minY, web.bounds.minY)
        traceKeyboard(note, covered: keyboardCovered)
        if #available(iOS 26.0, *) { (chrome as? GlassChrome)?.keyboardMoved(keyboardCovered, note) }
        keyboardSeq += 1
        let seq = keyboardSeq
        reportKeyboard()
        guard keyboardCovered > 0 else { return }
        for wait in [0.15, 0.4, 0.8, 1.5, 3] {
            DispatchQueue.main.asyncAfter(deadline: .now() + wait) { [weak self] in if self?.keyboardSeq == seq { self?.reportKeyboard() } }
        }
    }

    // What the page is told is the larger of the announced frame and where the form bar really sits: the announced frame can leave
    // the bar out, and WebKit's viewport follows the same announcement, so neither can correct the other (12/16 test6Keyboard).
    private func reportKeyboard() {
        var covered = keyboardCovered
        let top = formBarTop()
        if covered > 0, let top, top > web.bounds.midY / 2, top < web.bounds.maxY { covered = max(covered, web.bounds.maxY - top) }
        kbTrace("native report announced=\(keyboardCovered) bar.top=\(top.map { "\($0)" } ?? "-") covered=\(covered)")
        web.evaluateJavaScript("typeof Phone !== 'undefined' && Phone.nativeKb && Phone.nativeKb(\(Int(covered.rounded())), \(Int(web.bounds.height.rounded())))")
    }

    /// Top of WebKit's form accessory bar (Previous / Next / Done) in the web view's coordinates, nil while it is not on screen.
    private func formBarTop() -> CGFloat? {
        guard let bar = web.scrollView.subviews.lazy.compactMap({ $0.isFirstResponder ? $0.inputAccessoryView : nil }).first,
              let window = bar.window, let own = web.window, !bar.isHidden, bar.bounds.height > 0 else { return nil }
        return web.convert(own.convert(bar.convert(bar.bounds, to: window), from: window), from: own).minY
    }

    @objc private func announceWithoutBar(_ note: Notification) {
        guard var info = note.userInfo, let end = (info[UIResponder.keyboardFrameEndUserInfoKey] as? NSValue)?.cgRectValue, let top = formBarTop(),
              let height = web.scrollView.subviews.first(where: { $0.isFirstResponder })?.inputAccessoryView?.bounds.height, web.convert(end, from: nil).minY <= top + 1 else { return }
        info[UIResponder.keyboardFrameEndUserInfoKey] = NSValue(cgRect: CGRect(x: end.minX, y: end.minY + height, width: end.width, height: end.height - height))
        for name in [UIResponder.keyboardWillChangeFrameNotification, UIResponder.keyboardDidChangeFrameNotification] {
            NotificationCenter.default.post(name: name, object: note.object, userInfo: info)
        }
    }

    private func traceKeyboard(_ note: Notification, covered: CGFloat? = nil) {
        guard kbTraceTag != nil, let end = (note.userInfo?[UIResponder.keyboardFrameEndUserInfoKey] as? NSValue)?.cgRectValue else { return }
        let local = web.convert(end, from: nil)
        kbTrace("native \(note.name.rawValue) end=\(end) web=\(web.bounds) local.minY=\(local.minY) covered=\(covered.map { "\($0)" } ?? "-")")
    }

    func tabBar(_ tabBar: UITabBar, didSelect item: UITabBarItem) {
        web.evaluateJavaScript("Native.open('\(tabs[item.tag].page)')")
    }

    // Page to shell: which tab is showing, whether the chat has unread replies, and whether the app (not login) is up.
    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.name == "tenthlegion", let body = message.body as? [String: Any], let items = bar.items else { return }
        if let page = body["page"] as? String, let index = tabs.firstIndex(where: { $0.page == page }) { bar.selectedItem = items[index] }
        if let unread = body["unread"] as? Bool, let index = tabs.firstIndex(where: { $0.page == "chat" }) {
            items[index].badgeValue = unread ? "" : nil
        }
        if let code = body["lang"] as? String, Strings.langs.contains(code), code != Strings.lang {
            UserDefaults.standard.set(code, forKey: Strings.langKey)
            for (i, item) in items.enumerated() where i < tabs.count { item.title = L(tabs[i].title) }
        }
        if let code = body["lang"] as? String, Strings.langs.contains(code), code != Strings.lang {
            UserDefaults.standard.set(code, forKey: Strings.langKey)
            for (i, item) in items.enumerated() where i < tabs.count { item.title = L(tabs[i].title) }
        }
        if let tabs = body["tabs"] as? Bool { tabsWanted = tabs }
        if let visible = body["app"] as? Bool { bar.isHidden = !visible || !tabsWanted || keyboardUp; lastHeight = -1; publishBarHeight() }
        if body["settings"] as? Bool == true { showSettings() }
        if body["file"] != nil || body["files"] != nil { FileShelf.shared.heard(body, from: self) }
        if body["location"] as? String == "now" { LocationSense.shared.now() }
        if #available(iOS 26.0, *), let dock = body["dock"] as? [String: Any] { (chrome as? GlassChrome)?.apply(dock) }
        if let line = body["kbtrace"] as? String { kbTrace("page " + line) }
        if let kind = body["haptic"] as? String {
            let style: UIImpactFeedbackGenerator.FeedbackStyle = kind == "medium" ? .medium : kind == "rigid" ? .rigid : .light
            UIImpactFeedbackGenerator(style: style).impactOccurred()
        }
    }

    // The next page asks for the controls again once it is up; one that never does (offline, sign-in, an older page) has its own.
    func webView(_ webView: WKWebView, didCommit navigation: WKNavigation!) { clearChrome() }
    private func clearChrome() { if #available(iOS 26.0, *) { (chrome as? GlassChrome)?.hideAll() } }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        if mode == .link { Coldstart.shared.pageFinished(webView) }
        Self.live = self
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { [weak self] in self?.applyPendingConv() }
        LocationSense.shared.pageLoaded()
        lastHeight = -1
        publishBarHeight()
    }

    // The relay drops out on bad networks, or the Mac itself is offline: show the offline page instead of a blank view.
    // A navigation cancelled on purpose (a newer load, the relay page refused below) is not a failure.
    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        let e = error as NSError
        if (e.domain == NSURLErrorDomain && e.code == NSURLErrorCancelled) || (e.domain == "WebKitErrorDomain" && e.code == 102) { return }
        if mode == .link, origin != nil, case .relayDown = LinkHub.shared.state { return useFallback() }
        showOffline()
    }

    // iOS killed the page's process (memory, a long stay in the background): the view goes blank and stays blank
    // unless the shell loads it again.
    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        clearChrome()
        switch mode {
        case .link: if LinkHub.shared.state == .online { web.load(URLRequest(url: linkHome)) } else { showOffline() }
        case .funnel: connect()
        case .none: break
        }
    }

    // With the Mac offline the relay still answers, with its own error page (502 / 503 / 504, 530 on Cloudflare).
    func webView(_ webView: WKWebView, decidePolicyFor response: WKNavigationResponse,
                 decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        if response.isForMainFrame, let http = response.response as? HTTPURLResponse, [502, 503, 504, 530].contains(http.statusCode) {
            decisionHandler(.cancel)
            DispatchQueue.main.async { [weak self] in self?.showOffline() }
            return
        }
        decisionHandler(.allow)
    }

    // Links to other sites open in Safari, never inside the shell.
    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if let url = action.request.url, url.scheme != "tenthlegion", url.host != origin?.host, action.navigationType == .linkActivated {
            UIApplication.shared.open(url)
            decisionHandler(.cancel)
            return
        }
        decisionHandler(.allow)
    }

    // Hold to talk: the system's own microphone prompt is the one question, the page is ours.
    func webView(_ webView: WKWebView, requestMediaCapturePermissionFor origin: WKSecurityOrigin, initiatedByFrame frame: WKFrameInfo,
                 type: WKMediaCaptureType, decisionHandler: @escaping (WKPermissionDecision) -> Void) {
        decisionHandler(.grant)
    }

    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration, for action: WKNavigationAction,
                 windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = action.request.url {
            if url.scheme == "tenthlegion" { FileShelf.shared.open(url, from: self) } else { UIApplication.shared.open(url) }
        }
        return nil
    }
}
