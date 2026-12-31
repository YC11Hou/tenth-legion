// SPDX-License-Identifier: MIT
import Foundation

/// Anything that carries ops to the Base (RelayClient; a fake in tests).
public protocol LinkSender: AnyObject {
    func send(_ op: [String: Any]) async throws
    /// A request has waited `probeAfter` s for its head: check the socket still hears the relay (RelayClient.probe).
    func probe()
}

public extension LinkSender { func probe() {} }

extension RelayClient: LinkSender {
    public func probe() { probe(within: 4) }
}

/// One piece of a response: the head first, then body pieces; the stream finishes on `end`.
public enum MuxEvent {
    case head(status: Int, headers: [String: String])
    case data(Data)
}

/// Turns page requests into `req` ops and routes `res` / `chunk` / `end` back by id (PROTOCOL.md 5).
public final class RequestMux: @unchecked Sendable {
    public static let inlineBodyLimit = 512 * 1024
    public static let maxBody = 64 * 1024 * 1024

    private weak var sender: LinkSender?
    private let lock = NSLock()
    private var nextId = 0
    private var open: [Int: AsyncThrowingStream<MuxEvent, Error>.Continuation] = [:]
    private var headTimers: [Int: DispatchWorkItem] = [:]
    private var probeTimers: [Int: DispatchWorkItem] = [:]
    private var sending: [Int: Task<Void, Never>] = [:]
    private var arrived: [Int: Int] = [:]       // body bytes that came, per request, reported to the Base as `got`
    public var headTimeout: TimeInterval
    /// No head this long → the socket is probed: one that sends but no longer receives (posts reached
    /// the Mac, every answer was lost for ~90 s, the page called the Mac offline) is swapped in seconds, not after 75 s.
    public var probeAfter: TimeInterval

    public init(sender: LinkSender, headTimeout: TimeInterval = 45, probeAfter: TimeInterval = 5) {
        self.sender = sender
        self.headTimeout = headTimeout
        self.probeAfter = probeAfter
    }

    /// Asks the socket for a sign of life (a body that stopped coming, FileFetcher).
    public func probe() { sender?.probe() }

    /// Sends the request; the returned stream yields its head and body and finishes on `end` (throws on error).
    /// `extras`: further fields of the `req` op (`raw`, `bg`: PROTOCOL.md 5.3).
    public func start(_ request: URLRequest, extras: [String: Any] = [:]) -> (id: Int, events: AsyncThrowingStream<MuxEvent, Error>) {
        lock.lock(); nextId += 1; let id = nextId; lock.unlock()
        var cont: AsyncThrowingStream<MuxEvent, Error>.Continuation!
        let events = AsyncThrowingStream<MuxEvent, Error>(bufferingPolicy: .unbounded) { cont = $0 }
        let timer = DispatchWorkItem { [weak self] in self?.finish(id, error: LinkError.timeout, tellBase: true) }
        let probe = DispatchWorkItem { [weak self] in self?.sender?.probe() }
        lock.lock(); open[id] = cont; headTimers[id] = timer; probeTimers[id] = probe; lock.unlock()
        DispatchQueue.global().asyncAfter(deadline: .now() + headTimeout, execute: timer)
        DispatchQueue.global().asyncAfter(deadline: .now() + probeAfter, execute: probe)
        cont.onTermination = { [weak self] reason in
            if case .cancelled = reason { self?.cancel(id) }
        }
        let sender = Task { [weak self] in
            do { try await self?.transmit(id: id, request: request, extras: extras) } catch { self?.finish(id, error: error, tellBase: false) }
        }
        lock.lock(); sending[id] = sender; lock.unlock()
        return (id, events)
    }

    /// The page dropped the request: tell the Base and close the stream.
    public func cancel(_ id: Int) {
        lock.lock(); let live = open[id] != nil; lock.unlock()
        guard live else { return }
        finish(id, error: nil, tellBase: true)
    }

    /// Fails every open request (socket lost, unpaired).
    public func failAll(_ error: Error, tellBase: Bool = false) {
        lock.lock(); let ids = Array(open.keys); lock.unlock()
        ids.forEach { finish($0, error: error, tellBase: tellBase) }
    }

    /// Feed every payload from the Base here; returns true when it was a response op.
    @discardableResult
    public func handle(_ payload: [String: Any]) -> Bool {
        guard let op = payload["op"] as? String, ["res", "chunk", "end"].contains(op), let id = payload["id"] as? Int else { return false }
        lock.lock(); let cont = open[id]; lock.unlock()
        guard let cont else { return true }
        switch op {
        case "res":
            lock.lock(); headTimers.removeValue(forKey: id)?.cancel(); probeTimers.removeValue(forKey: id)?.cancel(); lock.unlock()
            var headers: [String: String] = [:]
            if let h = payload["headers"] as? [String: Any] {
                for (k, v) in h { headers[k] = (v as? String) ?? (v as? [String])?.joined(separator: ", ") ?? "\(v)" }
            } else if let pairs = payload["headers"] as? [[String]] {
                for p in pairs where p.count == 2 { headers[p[0]] = headers[p[0]].map { $0 + ", " + p[1] } ?? p[1] }
            }
            cont.yield(.head(status: payload["status"] as? Int ?? 502, headers: headers))
        case "chunk":
            if let data = payload["bytes"] as? Data ?? (payload["data"] as? String).flatMap({ try? unb64u($0) }) {
                cont.yield(.data(data))
                let n: Int = lock.withLock { arrived[id, default: 0] += data.count; return arrived[id] ?? 0 }
                if let sender { Task { try? await sender.send(["op": "got", "id": id, "n": n]) } }
            }
        default:
            let err = payload["error"] as? String
            finish(id, error: err.map { MuxError.base($0) }, tellBase: false)
        }
        return true
    }

    public enum MuxError: Error, Equatable { case base(String) }

    private func finish(_ id: Int, error: Error?, tellBase: Bool) {
        lock.lock()
        let cont = open.removeValue(forKey: id)
        headTimers.removeValue(forKey: id)?.cancel()
        probeTimers.removeValue(forKey: id)?.cancel()
        let upload = sending.removeValue(forKey: id)
        arrived.removeValue(forKey: id)
        lock.unlock()
        guard let cont else { return }
        if let error { cont.finish(throwing: error) } else { cont.finish() }
        // The cancel goes out only after the req (and its body pieces), so the Base never sees it first.
        if tellBase, let sender { Task { await upload?.value; try? await sender.send(["op": "cancel", "id": id]) } }
    }

    private func transmit(id: Int, request: URLRequest, extras: [String: Any]) async throws {
        guard let sender else { throw LinkError.notConnected }
        let body = try Self.body(of: request)
        var op: [String: Any] = ["op": "req", "id": id, "method": request.httpMethod ?? "GET", "path": Self.path(of: request.url),
                                 "headers": request.allHTTPHeaderFields ?? [:], "ack": true]     // PROTOCOL.md 5.2
        op.merge(extras) { mine, _ in mine }
        guard body.count <= Self.maxBody else { throw LinkError.tooLarge }
        if body.count <= Self.inlineBodyLimit {
            if !body.isEmpty { op["body"] = b64u(body) }
            try await sender.send(op)
            return
        }
        op["stream"] = true
        try await sender.send(op)
        var offset = 0
        while offset < body.count {
            let end = min(offset + Self.inlineBodyLimit, body.count)
            try await sender.send(["op": "bchunk", "id": id, "data": b64u(body.subdata(in: offset..<end))])
            offset = end
        }
        try await sender.send(["op": "bend", "id": id])
    }

    /// "/path?query" of a tenthlegion://app/... URL.
    public static func path(of url: URL?) -> String {
        guard let url, let parts = URLComponents(url: url, resolvingAgainstBaseURL: false) else { return "/" }
        let p = parts.percentEncodedPath.isEmpty ? "/" : parts.percentEncodedPath
        return parts.percentEncodedQuery.map { "\(p)?\($0)" } ?? p
    }

    static func body(of request: URLRequest) throws -> Data {
        if let data = request.httpBody { return data }
        guard let stream = request.httpBodyStream else { return Data() }
        stream.open()
        defer { stream.close() }
        var out = Data()
        var buffer = [UInt8](repeating: 0, count: 64 * 1024)
        while true {
            let n = stream.read(&buffer, maxLength: buffer.count)
            if n < 0 { throw stream.streamError ?? LinkError.badPayload }
            if n == 0 { break }
            out.append(buffer, count: n)
            if out.count > maxBody { throw LinkError.tooLarge }
        }
        return out
    }
}
