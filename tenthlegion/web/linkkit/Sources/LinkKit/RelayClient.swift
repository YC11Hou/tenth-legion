// SPDX-License-Identifier: MIT
import Foundation
#if canImport(Network)
import Network
#endif

/// What the device can tell the user (design 5.1): its own network, the relay, the Mac.
public enum LinkState: Equatable, CustomStringConvertible {
    case idle
    case connecting
    case noNetwork
    case relayDown
    case hostOffline(since: Date?)
    case online
    case revoked

    public var description: String {
        switch self {
        case .idle: return "idle"
        case .connecting: return "connecting"
        case .noNetwork: return "noNetwork"
        case .relayDown: return "relayDown"
        case .hostOffline(let since): return "hostOffline(since: \(since.map { "\($0)" } ?? "-"))"
        case .online: return "online"
        case .revoked: return "revoked"
        }
    }
}

/// Device socket to the relay (PROTOCOL.md 3.2): challenge, ping every 30 s, reconnect with backoff, sealed messages.
public final class RelayClient: @unchecked Sendable {
    public private(set) var pairing: LinkPairing
    /// Where an updated relay list is saved (op `relays`); nil keeps it in memory only.
    private let store: LinkStore?
    private var endpointAt = 0
    /// Set when the app comes back or the network changes: the next attempt starts again at the Base's first ingress.
    private var fromTop = false
    public let identity: DeviceIdentity

    /// Called on an arbitrary queue; hop to the main queue for UI.
    public var onState: ((LinkState) -> Void)?
    /// Called after every successful auth (send hello / push here).
    public var onReady: (() -> Void)?
    /// Every decrypted payload from the Base, in order (also yielded to `messages`).
    public var onMessage: (([String: Any]) -> Void)?
    public let messages: AsyncStream<[String: Any]>

    public private(set) var state: LinkState = .idle {
        didSet { if state != oldValue { onState?(state) } }
    }

    private let session: URLSession
    private let lock = NSLock()
    private var socket: URLSessionWebSocketTask?
    private var loop: Task<Void, Never>?
    private var wake: (id: Int, fire: () -> Void)?
    private var wakeSeq = 0
    private var stopped = true
    private var hostOnline = false
    private var lastPong = Date()
    private var probing = false
    private let yield: AsyncStream<[String: Any]>.Continuation
    public static let foregroundPing: TimeInterval = 30
    /// Longer while the app is kept alive in the background: each ping wakes the radio.
    public var pingEvery: TimeInterval
    /// One ingress gets this long to say `ready`; a stopped one (no answer at all) would otherwise hold the socket for
    /// URLSession's 60 s while the shell gave up after 8 s and fell back to the Funnel.
    public var connectTimeout: TimeInterval = 6
    /// What the first connection of this launch did and when (ingress tried, challenge, ready), for the cold-start report.
    public private(set) var trace: [[String: Any]] = []
    private func note(_ what: String, _ relay: String) {
        lock.withLock { if trace.count < 12 { trace.append(["t": Date().timeIntervalSince1970, "what": what, "relay": relay]) } }
    }
    /// Seconds one round over every ingress can take before the relay counts as down (the shell's fallback timer).
    public var roundSeconds: TimeInterval { Double(max(1, pairing.endpoints.count)) * (connectTimeout + 1.5) + 1 }
    #if canImport(Network)
    private let monitor = NWPathMonitor()
    private var pathOK = true
    private var pathVia = ""
    #endif

    public init(pairing: LinkPairing, identity: DeviceIdentity, session: URLSession = .shared, pingEvery: TimeInterval = RelayClient.foregroundPing,
                store: LinkStore? = nil) {
        self.store = store
        self.pairing = pairing
        self.identity = identity
        self.session = session
        self.pingEvery = pingEvery
        // Start at the Base's first ingress, never at the one the last launch used: the Base already leaves a parked one
        // out of `relays`, while "last used" kept a phone that moved to another network on an ingress that network blocks
        //.
        var cont: AsyncStream<[String: Any]>.Continuation!
        messages = AsyncStream(bufferingPolicy: .bufferingNewest(256)) { cont = $0 }
        yield = cont
        #if canImport(Network)
        monitor.pathUpdateHandler = { [weak self] path in
            guard let self else { return }
            let ok = path.status == .satisfied
            let via = path.availableInterfaces.first.map { "\($0.type)" } ?? ""
            let (was, moved): (Bool, Bool) = self.lock.withLock {      // the first report at start is no move
                let r = (self.pathOK, !self.pathVia.isEmpty && self.pathVia != via)
                self.pathOK = ok; self.pathVia = via
                if ok && r.1 { self.fromTop = true }
                return r
            }
            if !ok { self.setState(.noNetwork) } else if !was || moved { self.reconnectNow() }
        }
        monitor.start(queue: DispatchQueue(label: "tenthlegion.link.path"))
        #endif
    }

    deinit {
        #if canImport(Network)
        monitor.cancel()
        #endif
        loop?.cancel()
    }

    public var isOnline: Bool { lock.lock(); defer { lock.unlock() }; return state == .online }

    private func setState(_ s: LinkState) { lock.lock(); let changed = state != s; lock.unlock(); if changed { state = s } }

    public func start() {
        lock.lock()
        guard stopped else { lock.unlock(); return }
        stopped = false
        lock.unlock()
        loop = Task { [weak self] in await self?.run() }
    }

    public func stop() {
        lock.lock(); stopped = true; let s = socket; socket = nil; lock.unlock()
        s?.cancel(with: .normalClosure, reason: nil)
        loop?.cancel()
        loop = nil
        setState(.idle)
    }

    /// Skip the current backoff wait (app came to the foreground, network came back).
    /// A socket that has heard nothing for `staleAfter` s is dropped too: iOS kills sockets of a suspended app without
    /// telling us, so "online" after a stay in the background may be a dead socket.
    public func reconnectNow(staleAfter: TimeInterval = 20) {
        lock.lock(); let w = wake?.fire; wake = nil; let s = socket
        if state != .online { fromTop = true }
        lock.unlock()
        let stale = Date().timeIntervalSince(lastPong) > staleAfter
        // A socket still in its handshake is left alone: cancelling it at launch (the app comes to the foreground
        // right after start) counted as a failed ingress and sent the phone to a parked one for ~5 s.
        if case .connecting = state, s != nil { if let w { w() }; return }
        if let w { w() } else if s == nil || state != .online || stale { s?.cancel(with: .goingAway, reason: nil) }
    }

    /// Pings now; a socket that hears nothing back within `within` s is dropped and reconnected (a request with no
    /// answer for RequestMux.probeAfter s asks for this). One probe at a time.
    public func probe(within: TimeInterval = 4) {
        let (s, current, busy) = lock.withLock { (socket, state, probing) }
        guard let s, case .online = current, !busy else { return }
        let asked = Date()
        lock.withLock { probing = true }
        Task { [weak self] in
            try? await s.send(.string("ping"))
            try? await Task.sleep(nanoseconds: UInt64(within * 1e9))
            guard let self else { return }
            self.lock.withLock { self.probing = false }
            if self.lastPong < asked, self.lock.withLock({ self.socket === s }) { s.cancel(with: .goingAway, reason: nil) }
        }
    }

    /// Seals one op to the Base and sends it. Throws `notConnected` when the relay socket is not ready.
    public func send(_ op: [String: Any]) async throws {
        let (s, current) = lock.withLock { (socket, state) }
        let ready: Bool
        switch current {
        case .online, .hostOffline: ready = true
        default: ready = false
        }
        guard let s, ready else { throw LinkError.notConnected }
        let box = try SealedBox.sealJSON(op, from: identity.agreement, to: pairing.hostPubRaw)
        try await s.send(.string(String(decoding: try jsonData(["t": "msg", "d": box]), as: UTF8.self)))
    }

    private func run() async {
        var delay: TimeInterval = 1, failed = 0
        while !Task.isCancelled {
            if lock.withLock({ stopped }) { return }
            let authed = await connectOnce()
            if state == .revoked || Task.isCancelled { return }
            var untried = false
            if authed { failed = 0 } else {
                failed += 1                                       // that ingress failed: try the next one at once,
                let top: Bool = lock.withLock {                   // backing off only once a whole round failed;
                    let again = fromTop && endpointAt % max(1, pairing.endpoints.count) != 0
                    fromTop = false                               // back in front / new network: a fresh round
                    if again { endpointAt = 0 } else { endpointAt += 1 }   // from the Base's first ingress
                    return again
                }
                if top { failed = 0 }
                untried = top || failed % max(1, pairing.endpoints.count) != 0
            }
            delay = authed ? 1 : untried ? 0.2 : min(delay * 2, 30)
            #if canImport(Network)
            setState(lock.withLock { pathOK } ? .relayDown : .noNetwork)
            #else
            setState(.relayDown)
            #endif
            await pause(untried ? delay : delay * Double.random(in: 0.8...1.2))
        }
    }

    /// Waits SECONDS or until reconnectNow. Each wait resumes only its own continuation, exactly once: the timer used to
    /// resume it again when the client was gone after an early wake (a fatal double resume), or wake a later wait early.
    private func pause(_ seconds: TimeInterval) async {
        await withCheckedContinuation { (c: CheckedContinuation<Void, Never>) in
            let once = Once()
            let fire = { if once.take() { c.resume() } }
            let id: Int = lock.withLock { wakeSeq += 1; wake = (wakeSeq, fire); return wakeSeq }
            DispatchQueue.global().asyncAfter(deadline: .now() + seconds) { [weak self] in
                self?.lock.withLock { if self?.wake?.id == id { self?.wake = nil } }
                fire()
            }
        }
    }

    /// The next frame; before `ready` it must come by `deadline`. A callback receive with its own timer, because a
    /// socket cancelled mid-handshake can leave an async receive pending for good (seen with a dead ingress).
    private func receive(_ s: URLSessionWebSocketTask, by deadline: Date?) async throws -> URLSessionWebSocketTask.Message {
        guard let deadline else { return try await s.receive() }
        return try await withCheckedThrowingContinuation { (c: CheckedContinuation<URLSessionWebSocketTask.Message, Error>) in
            let once = Once()
            s.receive { r in if once.take() { c.resume(with: r) } }
            DispatchQueue.global().asyncAfter(deadline: .now() + max(0, deadline.timeIntervalSinceNow)) {
                if once.take() { s.cancel(with: .goingAway, reason: nil); c.resume(throwing: LinkError.timeout) }
            }
        }
    }

    /// One socket lifetime; returns whether auth succeeded (resets the backoff).
    private func connectOnce() async -> Bool {
        let relay = lock.withLock { () -> String in
            let list = pairing.endpoints
            return list[endpointAt % list.count]
        }
        guard let url = LinkPairing.endpoint(relay: relay, role: "device", hostId: pairing.hostId) else { return false }
        if state != .online { setState(.connecting) }
        note("try", relay)
        let s = session.webSocketTask(with: url)
        s.maximumMessageSize = 2 << 20
        lock.withLock { socket = s }
        s.resume()
        var authed = false
        let deadline = Date().addingTimeInterval(connectTimeout)
        let pinger = Task { [weak self] in
            var asked = Date.distantPast, unanswered = 0
            while !Task.isCancelled {
                let every = self?.pingEvery ?? Self.foregroundPing
                try? await Task.sleep(nanoseconds: UInt64(every * 1e9))
                guard let self, !Task.isCancelled else { return }
                unanswered = self.lastPong < asked ? unanswered + 1 : 0       // counted per ping, so the pace may change
                if unanswered >= (every > 60 ? 1 : 2) { s.cancel(with: .goingAway, reason: nil); return }
                asked = Date()
                try? await s.send(.string("ping"))
            }
        }
        defer {
            pinger.cancel()
            lock.withLock { if socket === s { socket = nil } }
            s.cancel(with: .goingAway, reason: nil)
        }
        do {
            while true {
                let message = try await receive(s, by: authed ? nil : deadline)
                lastPong = Date()
                guard case .string(let text) = message else { continue }
                if text == "pong" { continue }
                guard let frame = try? jsonObject(Data(text.utf8)), let t = frame["t"] as? String else { continue }
                switch t {
                case "challenge":
                    guard let n = frame["n"] as? String else { continue }
                    note("challenge", relay)
                    let sig = try identity.signChallenge(hostId: pairing.hostId, nonce: n)
                    let auth: [String: Any] = ["t": "auth", "cert": pairing.cert.dict, "sig": b64u(sig)]
                    try await s.send(.string(String(decoding: try jsonData(auth), as: UTF8.self)))
                case "ready":
                    authed = true
                    note("ready", relay)
                    applyHost(frame["host"] as? [String: Any])
                    onReady?()
                case "host":
                    applyHost(frame)
                case "msg":
                    guard let d = frame["d"] as? String,
                          let payload = try? SealedBox.openJSON(d, by: identity.agreement, from: pairing.hostPubRaw) else { continue }
                    if payload["op"] as? String == "bye" { setState(.revoked) }
                    if payload["op"] as? String == "relays", let urls = payload["urls"] as? [String] { applyRelays(urls) }
                    onMessage?(payload)
                    yield.yield(payload)
                default:
                    continue
                }
            }
        } catch {
            if s.closeCode.rawValue == 4403 { setState(.revoked) }
        }
        return authed
    }

    /// The Base's ingress list (sealed by the host key, so the relay cannot forge it): kept, saved, used on the next reconnect.
    private func applyRelays(_ urls: [String]) {
        let ok = urls.filter { ($0.hasPrefix("wss://") || $0.hasPrefix("ws://")) && URL(string: $0) != nil }
        guard !ok.isEmpty else { return }
        let updated: LinkPairing? = lock.withLock {
            guard pairing.relays != ok else { return nil }
            let current = pairing.endpoints[endpointAt % pairing.endpoints.count]
            pairing.relays = ok
            endpointAt = pairing.endpoints.firstIndex(of: current) ?? 0
            return pairing
        }
        if let updated, let store { try? updated.save(store: store) }
    }

    private func applyHost(_ host: [String: Any]?) {
        let online = host?["online"] as? Bool ?? false
        let since = (host?["since"] as? Double).map { Date(timeIntervalSince1970: $0 / 1000) }
        hostOnline = online
        setState(online ? .online : .hostOffline(since: since))
    }
}

/// True exactly once, from any thread.
private final class Once: @unchecked Sendable {
    private let lock = NSLock()
    private var done = false
    func take() -> Bool { lock.withLock { defer { done = true }; return !done } }
}
