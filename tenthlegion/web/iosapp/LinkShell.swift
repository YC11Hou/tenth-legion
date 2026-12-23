// SPDX-License-Identifier: MIT
// Link mode (design 3.2): the page is served as tenthlegion://app/ through the relay, sealed end to end to the Mac.
import QuickLook
import UIKit
import WebKit

extension Notification.Name {
    static let linkState = Notification.Name("tenthlegion.link.state")
    static let linkBye = Notification.Name("tenthlegion.link.bye")
}

/// One per app: the stored pairing, the relay socket, the request mux, push token and foreground flag.
final class LinkHub {
    static let shared = LinkHub()

    let store: LinkStore = LinkApp.makeStore()
    private(set) var pairing: LinkPairing?
    private(set) var client: RelayClient?
    private(set) var mux: RequestMux?
    private(set) var state: LinkState = .idle
    var pushToken: String? { didSet { sendPush() } }
    private var foreground = true

    private init() { pairing = LinkPairing.load(store: store) }

    var isPaired: Bool { pairing != nil }

    func identity() throws -> DeviceIdentity { try DeviceIdentity.loadOrCreate(store: store) }

    func adopt(_ pairing: LinkPairing) {
        stop()
        self.pairing = pairing
    }

    func start() {
        guard client == nil, let pairing, let identity = try? DeviceIdentity.load(store: store) else { return }
        let client = RelayClient(pairing: pairing, identity: identity, store: store)
        let mux = RequestMux(sender: client)
        client.onState = { [weak self] state in
            DispatchQueue.main.async {
                self?.state = state
                if state == .revoked { self?.wipe(why: "revoked") }
                // The socket is gone: requests sent on it get no answer, so fail them now (the page retries) instead
                // of leaving an event stream or a page load hanging on a dead socket.
                switch state {
                case .relayDown, .noNetwork: self?.mux?.failAll(LinkError.notConnected)
                default: break
                }
                NotificationCenter.default.post(name: .linkState, object: state)
            }
        }
        client.onReady = { [weak self] in self?.hello() }
        client.onMessage = { [weak self, weak mux] payload in
            if mux?.handle(payload) == true { return }
            switch payload["op"] as? String {
            case "bye": DispatchQueue.main.async { self?.wipe(why: payload["why"] as? String ?? "removed") }
            case "notify": DispatchQueue.main.async { self?.notice(payload) }
            case "keepalive": DispatchQueue.main.async { KeepAlive.shared.set(payload["on"] as? Bool ?? true) }
            default: break
            }
        }
        self.client = client
        self.mux = mux
        client.start()
    }

    func stop() {
        mux?.failAll(LinkError.notConnected)
        client?.stop()
        client = nil
        mux = nil
        state = .idle
    }

    /// Unpair here (Settings) or by the Base (`bye`, revoked): forget keys, pairing and the page's local data.
    func wipe(why: String) {
        stop()
        LinkPairing.wipe(store: store)
        pairing = nil
        PageCache.clear()
        PublicGate.shared.reset()
        WKWebsiteDataStore.default().removeData(ofTypes: WKWebsiteDataStore.allWebsiteDataTypes(), modifiedSince: .distantPast) {}
        NotificationCenter.default.post(name: .linkBye, object: why)
    }

    /// Unpair from Settings: tell the Base first so it forgets this device too (App Review 5.1.1(v)), then wipe here.
    /// An offline Base never holds the wipe more than 2 s; the owner can still remove the device there.
    func leave(_ done: @escaping () -> Void) {
        var finished = false
        let finish = { [weak self] in
            guard !finished else { return }
            finished = true
            self?.wipe(why: "unpaired")
            done()
        }
        guard let c = client else { return finish() }
        Task { @MainActor in
            try? await c.send(["op": "leave"])
            finish()
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 2) { finish() }
    }

    func setForeground(_ on: Bool) {
        foreground = on
        // a socket iOS killed is found now, not by the first request; one kept alive in the background pings less often
        if on { client?.reconnectNow(staleAfter: KeepAlive.shared.on ? KeepAlive.pingEvery + 30 : 20); client?.probe(within: 2) }
        send(["op": "fg", "on": on])
    }

    private func hello() {
        let version = LinkApp.info["CFBundleShortVersionString"] as? String ?? "?"
        send(["op": "hello", "app": "ios/\(version)", "os": "iOS \(UIDevice.current.systemVersion)", "fg": foreground,
              "local": KeepAlive.allowed])
        sendPush()
    }

    private func sendPush() {
        guard let token = pushToken, let topic = Bundle.main.bundleIdentifier else { return }
        let env = LinkApp.info["TenthLegionAPSEnv"] as? String ?? "production"
        send(["op": "push", "token": token, "env": env == "development" ? "sandbox" : "production", "topic": topic])
    }

    func send(_ op: [String: Any]) {
        guard let client else { return }
        Task { try? await client.send(op) }
    }

    private func notice(_ payload: [String: Any]) {
        LocalNotice.show(payload) { [weak self] shown, why in
            DispatchQueue.main.async {
                var op = KeepAlive.shared.stats()
                op["op"] = "notified"
                op["id"] = payload["id"] as? String ?? ""
                op["shown"] = shown
                op["why"] = why
                self?.send(op)
            }
        }
    }

    // MARK: the page while the app is kept alive in the background

    private(set) var parked = false
    private var whenBack: [() -> Void] = []

    /// Parked: the page's open requests (its event stream above all) end and new ones wait until he is back, so the
    /// background costs one quiet socket and no page traffic.
    func park(_ on: Bool) {
        parked = on
        if on { mux?.failAll(LinkError.notConnected, tellBase: true); return }
        let go = whenBack
        whenBack = []
        go.forEach { $0() }
    }

    func afterParked(_ go: @escaping () -> Void) { parked ? whenBack.append(go) : go() }
}

/// Cold start: every open fetched ~1.6 MB of page files through the
/// relay. A `/static/…?v=<mtime>` URL never changes content, so its answer is kept on the phone and served locally; the
/// page itself (`/`) is served from its last copy at once and checked in the background (indexChanged when it moved).
/// A runtime cache in Caches/, not a copy of the page in the app bundle (tests/32-link group 11).
enum PageCache {
    static let indexChanged = Notification.Name("tenthlegion.page.indexChanged")
    private static let limit = 60 << 20
    private static let dir: URL = {
        let d = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("tenthlegion-page", isDirectory: true)
        try? FileManager.default.createDirectory(at: d, withIntermediateDirectories: true)
        return d
    }()

    /// The cache name of a GET for URL, or nil when it must always go to the Mac (APIs, events, unstamped files).
    static func key(_ url: URL) -> String? {
        if url.path == "/" || url.path.isEmpty { return url.query == nil ? "index" : nil }
        guard url.path.hasPrefix("/static/"), let q = url.query, q.hasPrefix("v=") || q.contains("&v=") else { return nil }
        return (url.path + "?" + q).addingPercentEncoding(withAllowedCharacters: .alphanumerics)
    }

    static func has(_ key: String) -> Bool { FileManager.default.fileExists(atPath: dir.appendingPathComponent(key + ".body").path) }

    /// Unpaired: the last copy of that Mac's page goes too.
    static func clear() {
        for f in (try? FileManager.default.contentsOfDirectory(at: dir, includingPropertiesForKeys: nil)) ?? [] {
            try? FileManager.default.removeItem(at: f)
        }
    }

    static var hasIndex: Bool { FileManager.default.fileExists(atPath: dir.appendingPathComponent("index.body").path) }

    static func load(_ key: String) -> (status: Int, headers: [String: String], body: Data)? {
        let b = dir.appendingPathComponent(key + ".body"), h = dir.appendingPathComponent(key + ".head")
        guard let body = try? Data(contentsOf: b), let raw = try? Data(contentsOf: h),
              let head = (try? JSONSerialization.jsonObject(with: raw)) as? [String: Any] else { return nil }
        try? FileManager.default.setAttributes([.modificationDate: Date()], ofItemAtPath: b.path)
        return (head["status"] as? Int ?? 200, head["headers"] as? [String: String] ?? [:], body)
    }

    static func save(_ key: String, status: Int, headers: [String: String], body: Data) {
        let keep = headers.filter { !["set-cookie", "date", "content-encoding", "transfer-encoding"].contains($0.key.lowercased()) }
        guard let head = try? JSONSerialization.data(withJSONObject: ["status": status, "headers": keep]) else { return }
        try? head.write(to: dir.appendingPathComponent(key + ".head"), options: .atomic)
        try? body.write(to: dir.appendingPathComponent(key + ".body"), options: .atomic)
    }

    /// Past `limit`, drop the least recently used files down to half of it.
    static func trim() {
        let fm = FileManager.default
        let keys: [URLResourceKey] = [.contentModificationDateKey, .fileSizeKey]
        guard let files = try? fm.contentsOfDirectory(at: dir, includingPropertiesForKeys: keys) else { return }
        let rows = files.filter { $0.pathExtension == "body" }.compactMap { f -> (URL, Date, Int)? in
            guard let v = try? f.resourceValues(forKeys: Set(keys)) else { return nil }
            return (f, v.contentModificationDate ?? .distantPast, v.fileSize ?? 0)
        }.sorted { $0.1 < $1.1 }
        var total = rows.reduce(0) { $0 + $1.2 }
        guard total > limit else { return }
        for (f, _, size) in rows where total > limit / 2 && f.lastPathComponent != "index.body" {
            try? fm.removeItem(at: f)
            try? fm.removeItem(at: f.deletingPathExtension().appendingPathExtension("head"))
            total -= size
        }
    }
}

/// Cold-start timing of this launch, measured on the phone (ms from process start: appear, link, online, load, dom,
/// chat = first message drawn) and sent to the Mac's log once the chat shows: tenthlegion.log `client metrics {"kind":
/// "coldstart", …}`.
final class Coldstart {
    static let shared = Coldstart()
    let cached = Front.on ? PublicGate.shared.hasHead : PageCache.hasIndex                 // the page came from the phone's own copy on this launch
    private var marks: [String: Int] = [:]
    private var sent = false
    private let prewarmed = ProcessInfo.processInfo.environment["ActivePrewarm"] == "1"
    private let t0: Date = {
        var info = kinfo_proc()
        var size = MemoryLayout<kinfo_proc>.stride
        var mib: [Int32] = [CTL_KERN, KERN_PROC, KERN_PROC_PID, getpid()]
        guard sysctl(&mib, 4, &info, &size, nil, 0) == 0 else { return Date() }
        let t = info.kp_proc.p_un.__p_starttime
        return Date(timeIntervalSince1970: Double(t.tv_sec) + Double(t.tv_usec) / 1e6)
    }()

    func mark(_ name: String) {
        if marks[name] == nil { marks[name] = Int(Date().timeIntervalSince(t0) * 1000) }
    }

    /// Seconds since MARK was set (infinity when it never was).
    func since(_ name: String) -> Double {
        marks[name].map { Date().timeIntervalSince(t0) - Double($0) / 1000 } ?? .infinity
    }

    func pageFinished(_ web: WKWebView) {
        guard !sent, marks["dom"] == nil else { return }
        mark("dom")
        poll(web, tries: 0)
    }

    private func poll(_ web: WKWebView, tries: Int) {
        web.evaluateJavaScript("document.querySelectorAll('#chat [data-mid]').length") { [weak self, weak web] n, _ in
            guard let self, let web else { return }
            if (n as? Int ?? 0) > 0 { self.mark("chat"); return self.waitOnline(web, tries: 0) }
            if tries >= 300 { return self.waitOnline(web, tries: 0) }
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.05) { self.poll(web, tries: tries + 1) }
        }
    }

    /// The cached chat is drawn before the relay is up: wait for it, up to 15 s.
    private func waitOnline(_ web: WKWebView, tries: Int) {
        if marks["online"] != nil || tries >= 300 { return send(web) }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.05) { [weak self, weak web] in
            guard let self, let web else { return }
            self.waitOnline(web, tries: tries + 1)
        }
    }

    /// Every banner shown before the report went out (none = the cold start never showed him a connection problem).
    func sawBanner(_ what: String) {
        guard !sent, banners.count < 6 else { return }
        banners.append(["what": what, "ms": Int(Date().timeIntervalSince(t0) * 1000)])
    }
    private var banners: [[String: Any]] = []

    private func send(_ web: WKWebView) {
        guard !sent else { return }
        sent = true
        let version = "\(LinkApp.info["CFBundleShortVersionString"] as? String ?? "?") (\(LinkApp.info["CFBundleVersion"] as? String ?? "?"))"
        let t0s = t0.timeIntervalSince1970
        let link = (LinkHub.shared.client?.trace ?? []).map { e -> [String: Any] in
            ["ms": Int(((e["t"] as? Double ?? t0s) - t0s) * 1000), "what": e["what"] ?? "", "relay": e["relay"] ?? ""]
        }
        // prewarm: iOS started the process ahead of his tap, so the time before "appear" is not his wait
        let body: [String: Any] = ["kind": "coldstart", "ms": marks, "cached": cached, "app": version, "link": link,
                                   "prewarm": prewarmed, "banners": banners]
        guard let json = try? JSONSerialization.data(withJSONObject: body), let text = String(data: json, encoding: .utf8) else { return }
        web.evaluateJavaScript("fetch('/api/client/metrics',{method:'POST',headers:{'Content-Type':'application/json'},"
                               + "body:JSON.stringify(\(text))}).catch(()=>{})")
    }
}

/// WKURLSchemeHandler for tenthlegion://: each request becomes a `req`, the response streams back piece by piece; stamped
/// page files and the page itself are answered from PageCache first.
final class LinkSchemeHandler: NSObject, WKURLSchemeHandler {
    private var live: [ObjectIdentifier: (id: Int, reader: Task<Void, Never>)] = [:]
    private var waiting: Set<ObjectIdentifier> = []
    private var trimmed = false
    private var checking = false            // a newer page is being fetched (revalidate)

    func webView(_ webView: WKWebView, start task: WKURLSchemeTask) {
        let method = task.request.httpMethod ?? "GET"
        let url = task.request.url ?? URL(string: "tenthlegion://app/")!
        if Front.on, !Front.isData(url.path) { return bundled(task, url) }
        let held = method != "GET" && PublicGate.shared.holds       // App Store build: nothing is sent before the Mac was checked
        let cacheKey = method == "GET" ? PageCache.key(url) : nil
        if !trimmed { trimmed = true; DispatchQueue.global(qos: .utility).async { PageCache.trim() } }
        if let cacheKey, let hit = PageCache.load(cacheKey) {
            task.didReceive(HTTPURLResponse(url: url, statusCode: hit.status, httpVersion: "HTTP/1.1", headerFields: hit.headers)!)
            task.didReceive(hit.body)
            task.didFinish()
            if cacheKey == "index" { revalidate(task.request, cached: hit.body) }
            return
        }
        let hub = LinkHub.shared
        if hub.parked {
            let key = ObjectIdentifier(task)
            waiting.insert(key)
            return hub.afterParked { [weak self] in
                guard let self, self.waiting.remove(key) != nil else { return }
                self.webView(webView, start: task)
            }
        }
        guard hub.mux != nil else { return fail(task, NSURLErrorNotConnectedToInternet) }
        switch hub.state {
        case _ where held, .connecting, .idle, .relayDown:
            // The page now loads before the relay is up (cached files): its first API calls wait for the link, also
            // between two ingress attempts (relayDown), instead of failing into the page's 1.5 s retry.
            let key = ObjectIdentifier(task)
            waiting.insert(key)
            Task { @MainActor [weak self] in
                for _ in 0..<120 {
                    if case .connecting = LinkHub.shared.state { try? await Task.sleep(nanoseconds: 100_000_000); continue }
                    if case .idle = LinkHub.shared.state { try? await Task.sleep(nanoseconds: 100_000_000); continue }
                    if case .relayDown = LinkHub.shared.state { try? await Task.sleep(nanoseconds: 100_000_000); continue }
                    if held, PublicGate.shared.holds { try? await Task.sleep(nanoseconds: 100_000_000); continue }
                    break
                }
                guard let self, self.waiting.remove(key) != nil else { return }
                if held, PublicGate.shared.holds { return self.fail(task, NSURLErrorCannotConnectToHost) }
                self.forward(task, method: method, url: url, cacheKey: cacheKey)
            }
        default:
            forward(task, method: method, url: url, cacheKey: cacheKey)
        }
    }

    /// App Store build: page files are the app's own (Front.swift); a path it does not ship is a 404, never asked of the Mac.
    private func bundled(_ task: WKURLSchemeTask, _ url: URL) {
        let answer = { (f: Front.File) in
            let heads = ["Content-Type": f.type, "Content-Length": String(f.body.count), "Cache-Control": "no-cache"]
            task.didReceive(HTTPURLResponse(url: url, statusCode: f.status, httpVersion: "HTTP/1.1", headerFields: heads)!)
            task.didReceive(f.body)
            task.didFinish()
        }
        guard Front.isPage(url.path) else { return answer(Front.file(url.path)) }
        let key = ObjectIdentifier(task)
        waiting.insert(key)
        Task { @MainActor [weak self] in
            let page = Front.page(await PublicGate.shared.head())
            guard let self, self.waiting.remove(key) != nil else { return }
            guard let page else { return self.fail(task, NSURLErrorFileDoesNotExist) }
            answer(Front.File(status: 200, type: "text/html; charset=utf-8", body: page))
        }
    }

    private func forward(_ task: WKURLSchemeTask, method: String, url: URL, cacheKey: String?) {
        let hub = LinkHub.shared
        guard let mux = hub.mux else { return fail(task, NSURLErrorNotConnectedToInternet) }
        if case .hostOffline = hub.state, method == "GET" { return fail(task, NSURLErrorCannotConnectToHost) }
        switch hub.state {
        case .online, .hostOffline: break
        case .noNetwork: return fail(task, NSURLErrorNotConnectedToInternet)
        default: return fail(task, NSURLErrorCannotConnectToHost)
        }
        let key = ObjectIdentifier(task)
        var request = task.request
        request.setValue("deflate", forHTTPHeaderField: "X-Link-Accept")    // PROTOCOL.md 5.1: page files come compressed
        let (id, events) = mux.start(request)
        let reader = Task { @MainActor [weak self] in
            var headSent = false, packed = false
            var status = 200, heads: [String: String] = [:], body = Data()
            do {
                for try await event in events {
                    guard self?.live[key] != nil else { return }
                    switch event {
                    case .head(let code, let headers):
                        status = code
                        heads = headers
                        packed = headers.contains { $0.key.lowercased() == "x-link-encoding" && $0.value.lowercased() == "deflate" }
                        if packed { continue }
                        task.didReceive(HTTPURLResponse(url: url, statusCode: code, httpVersion: "HTTP/1.1", headerFields: headers)!)
                        headSent = true
                    case .data(let data):
                        if packed { body.append(data); continue }
                        if !headSent {
                            task.didReceive(HTTPURLResponse(url: url, statusCode: 200, httpVersion: "HTTP/1.1", headerFields: nil)!)
                            headSent = true
                        }
                        if cacheKey != nil { body.append(data) }
                        task.didReceive(data)
                    }
                }
                guard self?.live.removeValue(forKey: key) != nil else { return }
                if packed {
                    // A compressed answer is buffered whole, inflated (Apple's.zlib = raw deflate), then handed over.
                    guard let plain = try? (body as NSData).decompressed(using: .zlib) as Data else {
                        return task.didFailWithError(NSError(domain: NSURLErrorDomain, code: NSURLErrorCannotDecodeContentData, userInfo: nil))
                    }
                    body = plain
                    heads = heads.filter { !["x-link-encoding", "x-link-length", "content-length"].contains($0.key.lowercased()) }
                    heads["Content-Length"] = String(body.count)
                    task.didReceive(HTTPURLResponse(url: url, statusCode: status, httpVersion: "HTTP/1.1", headerFields: heads)!)
                    task.didReceive(body)
                    headSent = true
                }
                if !headSent { task.didReceive(HTTPURLResponse(url: url, statusCode: 204, httpVersion: "HTTP/1.1", headerFields: nil)!) }
                task.didFinish()
                if let cacheKey, status == 200, !body.isEmpty {
                    DispatchQueue.global(qos: .utility).async { PageCache.save(cacheKey, status: status, headers: heads, body: body) }
                }
            } catch {
                guard self?.live.removeValue(forKey: key) != nil else { return }
                task.didFailWithError(NSError(domain: NSURLErrorDomain, code: NSURLErrorNetworkConnectionLost,
                                              userInfo: [NSLocalizedDescriptionKey: "\(error)"]))
            }
        }
        live[key] = (id, reader)
    }

    /// The page was answered from its last copy: fetch it once the link is up; a different one is kept for the next
    /// load and announced (the shell reloads a page opened moments ago, so a new front end is not a launch late).
    private func revalidate(_ request: URLRequest, cached: Data) {
        Task { @MainActor in
            guard !checking else { return }     // one at a time: the page asks again while it waits (fresh.js), each ask fetched every file anew
            checking = true
            defer { checking = false }
            for _ in 0..<300 {
                if LinkHub.shared.state == .online { break }
                try? await Task.sleep(nanoseconds: 100_000_000)
            }
            guard LinkHub.shared.state == .online, let mux = LinkHub.shared.mux else { return }
            var status = 0, heads: [String: String] = [:], body = Data()
            do {
                for try await event in mux.start(request).events {
                    switch event {
                    case .head(let code, let headers): status = code; heads = headers
                    case .data(let data): body.append(data)
                    }
                }
            } catch { return }
            guard status == 200, !body.isEmpty, body != cached else { return }
            // Every file the new page names is fetched into the cache first, so switching to it never waits on the
            // relay.
            guard await prefetch(page: body, mux: mux) else { return }
            PageCache.save("index", status: status, headers: heads, body: body)
            NotificationCenter.default.post(name: PageCache.indexChanged, object: nil)
        }
    }

    /// Fetches the stamped /static/ files PAGE names that the cache lacks, four at a time; true once all are stored.
    private func prefetch(page: Data, mux: RequestMux) async -> Bool {
        let html = String(decoding: page, as: UTF8.self)
        let rx = try! NSRegularExpression(pattern: #"(?:src|href)="(/static/[^"?]+\?v=[^"]+)""#)
        let paths = Set(rx.matches(in: html, range: NSRange(html.startIndex..., in: html)).compactMap {
            Range($0.range(at: 1), in: html).map { String(html[$0]) }
        })
        let missing = paths.compactMap { p -> (URL, String)? in
            guard let url = URL(string: "tenthlegion://app" + p), let key = PageCache.key(url), !PageCache.has(key) else { return nil }
            return (url, key)
        }
        return await withTaskGroup(of: Bool.self) { group in
            var ok = true, next = 0
            func add() {
                guard next < missing.count else { return }
                let (url, key) = missing[next]
                next += 1
                group.addTask {
                    var status = 0, heads: [String: String] = [:], body = Data()
                    var request = URLRequest(url: url)
                    request.setValue("deflate", forHTTPHeaderField: "X-Link-Accept")    // PROTOCOL.md 5.1
                    do {
                        for try await event in mux.start(request).events {
                            switch event {
                            case .head(let code, let headers): status = code; heads = headers
                            case .data(let data): body.append(data)
                            }
                        }
                    } catch { return false }
                    guard status == 200, !body.isEmpty else { return false }
                    if heads.contains(where: { $0.key.lowercased() == "x-link-encoding" && $0.value.lowercased() == "deflate" }) {
                        guard let plain = try? (body as NSData).decompressed(using: .zlib) as Data else { return false }
                        body = plain
                        heads = heads.filter { !["x-link-encoding", "x-link-length", "content-length"].contains($0.key.lowercased()) }
                        heads["Content-Length"] = String(body.count)
                    }
                    PageCache.save(key, status: status, headers: heads, body: body)
                    return true
                }
            }
            for _ in 0..<4 { add() }
            for await done in group {
                ok = ok && done
                add()
            }
            return ok
        }
    }

    func webView(_ webView: WKWebView, stop task: WKURLSchemeTask) {
        waiting.remove(ObjectIdentifier(task))
        guard let entry = live.removeValue(forKey: ObjectIdentifier(task)) else { return }
        LinkHub.shared.mux?.cancel(entry.id)
        entry.reader.cancel()
    }

    private func fail(_ task: WKURLSchemeTask, _ code: Int) {
        task.didFailWithError(NSError(domain: NSURLErrorDomain, code: code))
    }
}

/// The native three-state line on top of the page (design 5.1); hidden while the link is up.
final class LinkBanner: UIView {
    enum Kind { case none, noNetwork, hostOffline(Date?), relayDown }

    private let label = UILabel()
    var onTap: (() -> Void)?

    override init(frame: CGRect) {
        super.init(frame: frame)
        label.font = .systemFont(ofSize: 13, weight: .medium)
        label.numberOfLines = 2
        label.textAlignment = .center
        label.translatesAutoresizingMaskIntoConstraints = false
        addSubview(label)
        NSLayoutConstraint.activate([
            label.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 16),
            label.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -16),
            label.topAnchor.constraint(equalTo: safeAreaLayoutGuide.topAnchor, constant: 6),
            label.bottomAnchor.constraint(equalTo: bottomAnchor, constant: -7),
        ])
        addGestureRecognizer(UITapGestureRecognizer(target: self, action: #selector(tapped)))
        isHidden = true
    }

    required init?(coder: NSCoder) { fatalError() }

    @objc private func tapped() { onTap?() }

    func show(_ kind: Kind) {
        switch kind {
        case .none:
            isHidden = true
            return
        case .noNetwork:
            Coldstart.shared.sawBanner("noNetwork")
            label.text = L("native.banner.noNetwork")
            backgroundColor = UIColor.systemGray.withAlphaComponent(0.92)
        case .hostOffline(let since):
            Coldstart.shared.sawBanner("hostOffline")
            label.text = since.map { L("native.banner.hostOfflineSince", ["since": LinkApp.sinceLabel($0)]) } ?? L("native.banner.hostOffline")
            backgroundColor = UIColor.systemOrange.withAlphaComponent(0.92)
        case .relayDown:
            Coldstart.shared.sawBanner("relayDown")
            label.text = L("native.banner.reconnecting")
            backgroundColor = UIColor.systemRed.withAlphaComponent(0.85)
        }
        label.textColor = .black
        isHidden = false
    }
}

/// A tenthlegion:// file the page opens in a new window (a PDF card, rich.js openNative): iOS has no app for tenthlegion://, so the
/// file is fetched through the relay and shown in the system viewer, QuickLook.
final class LinkFileOpener: NSObject, QLPreviewControllerDataSource {
    static let shared = LinkFileOpener()
    private var file: URL?

    func open(_ url: URL, from host: UIViewController) {
        guard let mux = LinkHub.shared.mux else { return alert(host, L("native.file.noMac")) }
        let name = Self.fileName(url)
        let (id, events) = mux.start(URLRequest(url: url))
        // Progress shows at once: over mobile data a report PDF takes seconds, and a tap with nothing on screen
        // looked like "the PDF won't open".
        let sheet = UIAlertController(title: L("native.file.opening", ["name": name]), message: L("native.file.fetching"), preferredStyle: .alert)
        var stopped = false
        sheet.addAction(UIAlertAction(title: L("native.common.cancel"), style: .cancel) { _ in stopped = true; mux.cancel(id) })
        (host.presentedViewController ?? host).present(sheet, animated: true)
        Task { @MainActor in
            var data = Data(), status = 200, total = 0
            do {
                for try await event in events {
                    switch event {
                    case .head(let s, let h):
                        status = s
                        total = Int(h.first { $0.key.lowercased() == "x-link-length" }?.value ?? "") ?? 0
                    case .data(let d):
                        data.append(d)
                        sheet.message = Self.progress(data.count, total)
                    }
                }
            } catch {
                return sheet.dismiss(animated: true) { if !stopped { self.alert(host, L("native.file.interrupted")) } }
            }
            if stopped { return }
            sheet.dismiss(animated: true) { self.show(data, status: status, name: name, from: host) }
        }
    }

    static func progress(_ got: Int, _ total: Int) -> String {
        let mb = { (n: Int) in String(format: "%.1f MB", Double(n) / 1_048_576) }
        return total > 0 ? L("native.file.progress", ["got": mb(got), "total": mb(total), "pct": got * 100 / max(total, 1)]) : L("native.file.got", ["got": mb(got)])
    }

    private func show(_ data: Data, status: Int, name: String, from host: UIViewController) {
        guard status == 200, !data.isEmpty else { return alert(host, L("native.file.cantOpen", ["status": status])) }
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("tenthlegion-open", isDirectory: true)
        try? FileManager.default.removeItem(at: dir)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let dest = dir.appendingPathComponent(name)
        do { try data.write(to: dest) } catch { return alert(host, L("native.file.cantSave", ["error": error.localizedDescription])) }
        file = dest
        let ql = QLPreviewController()
        ql.dataSource = self
        (host.presentedViewController ?? host).present(ql, animated: true)
    }

    /// The name the page asked for (`as=`), else the last path part.
    static func fileName(_ url: URL) -> String {
        let q = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems ?? []
        let raw = q.first { $0.name == "as" }?.value ?? url.lastPathComponent
        let safe = raw.replacingOccurrences(of: "/", with: "_").trimmingCharacters(in: .whitespaces)
        return safe.isEmpty ? "file" : safe
    }

    private func alert(_ host: UIViewController, _ text: String) {
        let a = UIAlertController(title: nil, message: text, preferredStyle: .alert)
        a.addAction(UIAlertAction(title: L("native.common.ok"), style: .default))
        host.present(a, animated: true)
    }

    func numberOfPreviewItems(in controller: QLPreviewController) -> Int { file == nil ? 0 : 1 }
    func previewController(_ controller: QLPreviewController, previewItemAt index: Int) -> QLPreviewItem { file! as NSURL }
}
