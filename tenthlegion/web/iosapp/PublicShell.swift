// SPDX-License-Identifier: MIT
// App Store build only (Front.on): what the Mac says about itself before the page may use it (api_version, AI service),
// the recorded consent to that AI service (App Review 5.1.2(i)), the demo Base, and the "update your Mac" screen.
import UIKit
import WebKit

/// The AI service he agreed to on this phone; nil = never asked or not agreed. Forgotten with the pairing.
enum Consent {
    static let usual = "Anthropic Claude"       // what a Base that names no service uses
    private static let key = "tenthlegion.consent"

    static var service: String? { (UserDefaults.standard.dictionary(forKey: key)?["service"] as? String) }
    static func agree(_ service: String) {
        UserDefaults.standard.set(["service": service, "at": ISO8601DateFormatter().string(from: Date())], forKey: key)
    }
    static func clear() { UserDefaults.standard.removeObject(forKey: key) }
}

enum Demo {
    /// The demo Base's pairing link built into the app (release.sh); empty hides the button.
    static var link: String {
        #if DEBUG
        if let s = UserDefaults.standard.string(forKey: "JVDemoPairing") { return s }     // launch argument (tests/33-native/public.py)
        #endif
        return LinkApp.info["JVDemoPairing"] as? String ?? ""
    }
    static var invite: PairInvite? { try? PairInvite(url: link, now: nil) }
    static var active: Bool { LinkHub.shared.pairing.map { $0.hostId == invite?.hostId } ?? false }
}

/// Checks the Mac each time the link comes up; until it passed, nothing is sent to it (LinkSchemeHandler holds every
/// request that is not a plain read).
final class PublicGate {
    static let shared = PublicGate()
    static let changed = Notification.Name("tenthlegion.public.gate")
    enum Need: Equatable { case none, update, consent(String) }

    private(set) var need = Need.none
    private var checked = false
    private var checking = false
    private var rendered: PageHead?
    private let headKey = "tenthlegion.front.head"

    var holds: Bool { Front.on && (!checked || need != .none) }
    var hasHead: Bool { stored != nil }

    private var stored: PageHead? {
        UserDefaults.standard.data(forKey: headKey).flatMap { try? JSONDecoder().decode(PageHead.self, from: $0) }
    }

    /// The head to draw the page with: asked of the Mac while linked (a language switch reloads the page), else the last one.
    @MainActor func head() async -> PageHead {
        if LinkHub.shared.state == .online, let fresh = await fetchHead() { keep(fresh) }
        var neutral = PageHead()
        neutral.lang = Strings.lang
        let out = stored ?? neutral
        rendered = out
        return out
    }

    /// Runs when the link is up and when the app comes forward.
    @MainActor func check() {
        guard Front.on, !checking, LinkHub.shared.state == .online else { return }
        checking = true
        Task { @MainActor in
            defer { checking = false }
            while LinkHub.shared.state == .online {
                let (status, about) = await Self.read("/api/about")
                guard status == 200 || status == 404 else {
                    try? await Task.sleep(nanoseconds: 3_000_000_000)
                    continue
                }
                settle(api: about["api_version"] as? Int ?? 0, service: about["ai_service"] as? String ?? "")
                break
            }
            if checked, let fresh = await fetchHead(), let old = rendered, fresh != old {
                keep(fresh)
                NotificationCenter.default.post(name: PageCache.indexChanged, object: nil)
            }
        }
    }

    /// Too old for this page → update; a service he has not agreed to → ask. The demo Base and a pairing made before this
    /// build asked (no record) are never asked.
    private func settle(api: Int, service: String) {
        let now = service.isEmpty ? Consent.usual : service
        checked = true
        if api < Front.apiMin { need = .update }
        else if let agreed = Consent.service, agreed != now, !Demo.active { need = .consent(now) }
        else { need = .none }
        NotificationCenter.default.post(name: Self.changed, object: nil)
    }

    func agree(_ service: String) {
        Consent.agree(service)
        need = .none
        NotificationCenter.default.post(name: Self.changed, object: nil)
    }

    /// Unpaired: the next Mac is another one.
    func reset() {
        checked = false
        need = .none
        rendered = nil
        UserDefaults.standard.removeObject(forKey: headKey)
        Consent.clear()
    }

    private func keep(_ head: PageHead) {
        if let data = try? JSONEncoder().encode(head) { UserDefaults.standard.set(data, forKey: headKey) }
    }

    private func fetchHead() async -> PageHead? {
        let (status, json) = await Self.read("/api/page")
        return status == 200 ? PageHead(json: json) : nil
    }

    /// GET a small JSON answer from the Mac, at most 4 s; status 0 = no answer.
    private static func read(_ path: String) async -> (Int, [String: Any]) {
        guard let mux = LinkHub.shared.mux, let url = URL(string: "tenthlegion://app" + path) else { return (0, [:]) }
        let (id, events) = mux.start(URLRequest(url: url))
        let stop = Task { try await Task.sleep(nanoseconds: 4_000_000_000); mux.cancel(id) }
        defer { stop.cancel() }
        var status = 0, body = Data(), whole = false
        do {
            for try await event in events {
                switch event {
                case .head(let code, _): status = code
                case .data(let d): body.append(d)
                }
            }
            whole = true
        } catch { return (0, [:]) }
        guard whole, status != 0 else { return (0, [:]) }
        let json = (try? JSONSerialization.jsonObject(with: body)) as? [String: Any]
        return status == 200 && json == nil ? (0, [:]) : (status, json ?? [:])
    }
}

/// "Tenth Legion on your Mac needs an update": covers the page while the Mac is older than the bundled front end can use.
final class UpdateView: UIView {
    var onRetry: (() -> Void)?
    var onDevice: (() -> Void)?

    init() {
        super.init(frame: .zero)
        backgroundColor = tenthlegionPaper
        let icon = UIImageView(image: UIImage(systemName: "arrow.down.circle"))
        icon.tintColor = tenthlegionAccent
        icon.contentMode = .scaleAspectFit
        icon.heightAnchor.constraint(equalToConstant: 56).isActive = true
        let title = OnboardingController.label(L("native.update.title"), .title2, bold: true)
        title.accessibilityTraits = .header
        let body = OnboardingController.label(L("native.update.body"), .body)
        body.textColor = tenthlegionSoft
        let retry = OnboardingController.button(L("native.update.retry"), .tenthlegion) { [weak self] in self?.onRetry?() }
        let device = OnboardingController.button(L("native.settings.title"), .plain()) { [weak self] in self?.onDevice?() }
        let stack = UIStackView(arrangedSubviews: [icon, title, body, retry, device])
        stack.axis = .vertical
        stack.spacing = 14
        stack.setCustomSpacing(26, after: body)
        stack.translatesAutoresizingMaskIntoConstraints = false
        addSubview(stack)
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 24),
            stack.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -24),
            stack.centerYAnchor.constraint(equalTo: centerYAnchor),
        ])
    }

    required init?(coder: NSCoder) { fatalError() }
}

/// Privacy policy / terms from the app bundle (front/static/legal, the same files the Mac serves): readable unpaired, offline.
final class LegalController: UIViewController, WKNavigationDelegate {
    private let page: String

    init(_ page: String) {
        self.page = page
        super.init(nibName: nil, bundle: nil)
        title = L("native.legal." + page)
    }

    required init?(coder: NSCoder) { fatalError() }

    static func present(_ page: String, from host: UIViewController) {
        let legal = LegalController(page)
        legal.navigationItem.rightBarButtonItem = UIBarButtonItem(systemItem: .done, primaryAction: UIAction { [weak legal] _ in
            legal?.dismiss(animated: true)
        })
        let nav = UINavigationController(rootViewController: legal)
        nav.view.tintColor = tenthlegionAccent
        host.present(nav, animated: true)
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = tenthlegionPaper
        let web = WKWebView()
        web.navigationDelegate = self
        web.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(web)
        NSLayoutConstraint.activate([            // below the bar, so the jump to this language's section shows its title
            web.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor),
            web.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            web.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            web.bottomAnchor.constraint(equalTo: view.bottomAnchor),
        ])
        let file = Front.root.appendingPathComponent("legal/\(page).html")
        var parts = URLComponents(url: file, resolvingAgainstBaseURL: false)
        parts?.fragment = Strings.lang.hasPrefix("zh") ? "zh" : "en"
        web.loadFileURL(parts?.url ?? file, allowingReadAccessTo: file.deletingLastPathComponent())
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url, !url.isFileURL, action.navigationType == .linkActivated else { return decisionHandler(.allow) }
        UIApplication.shared.open(url)
        decisionHandler(.cancel)
    }
}
