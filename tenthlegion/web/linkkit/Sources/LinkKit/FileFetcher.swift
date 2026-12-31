// SPDX-License-Identifier: MIT
import Foundation

/// Brings the chat's files into the ShelfStore, one at a time: what he tapped before what is fetched ahead. A lost link, a
/// closed reader or a closed app only pauses: the bytes stay and the next try asks for the rest.
@MainActor
public final class FileFetcher {
    public enum State: Equatable {
        case waiting(got: Int, total: Int)      // its turn or the link has not come yet
        case getting(got: Int, total: Int)
        case ready(URL)
        case failed(status: Int)                // the Mac refused it (404: gone); 0 = it broke off again and again
    }

    public struct Ahead: Equatable {
        public let path: String, name: String, size: Int
        public init(path: String, name: String, size: Int) { self.path = path; self.name = name; self.size = size }
    }

    /// How much may be fetched ahead: a file at most, and the newest cards together.
    public struct Room: Equatable {
        public let each: Int, together: Int
        public static let free = Room(each: 20 << 20, together: 60 << 20)
        /// Paid for by the byte: only what opens at a tap anyway, documents of a few MB.
        public static let mobile = Room(each: 3 << 20, together: 8 << 20)
    }

    /// Where the wait of an opened file went; nil = that point was never reached.
    public struct Leg: Equatable {
        public var had = 0, requests = 0
        public var asked: Date?, head: Date?, first: Date?, last: Date?
    }

    private struct Job { let path: String; var name: String; var tapped: Bool; var size = 0; var tries = 0 }

    public let store: ShelfStore
    public var onChange: ((String, State) -> Void)?
    /// Nothing came for this long: the socket is probed, a dead one is swapped in seconds (RelayClient.probe).
    public var quietAfter: TimeInterval = 6
    public var retryAfter: TimeInterval = 1
    private let mux: () -> RequestMux?
    private let online: () -> Bool
    private let mayAhead: () -> Room?
    private var legs: [String: Leg] = [:]
    private var queue: [Job] = []
    private var current: (path: String, id: Int, mux: RequestMux, turn: Int)?
    private var turn = 0
    private var states: [String: State] = [:]

    public init(store: ShelfStore, mux: @escaping () -> RequestMux?, online: @escaping () -> Bool, mayAhead: @escaping () -> Room?) {
        self.store = store
        self.mux = mux
        self.online = online
        self.mayAhead = mayAhead
    }

    /// A tapped file is still on its way.
    public var busy: Bool { queue.contains { $0.tapped } }
    public func state(_ path: String) -> State? { states[path] }
    public func leg(_ path: String) -> Leg { legs[path] ?? Leg() }

    /// He opened it: whole already → ready at once, no network; else it goes first and is finished whatever he does next.
    @discardableResult
    public func open(_ path: String, name: String, conv: String = "") -> State {
        legs[path] = Leg(had: store.partial(path))
        if let url = store.file(path, as: name) {
            store.note(path, conv: conv)
            if ShelfStore.contentHash(path) == nil { put(Job(path: path, name: name, tapped: true)) }   // the name does not tell its version: ask
            return .ready(url)
        }
        store.note(path, conv: conv, wanted: true, title: name)
        put(Job(path: path, name: name, tapped: true))
        return states[path] ?? .waiting(got: store.partial(path), total: store.meta(path)?.total ?? 0)
    }

    /// File cards on screen, the newest first: as much as this network gives room for, never beside a tapped one. One that is
    /// here already counts too, or every look at the chat would bring the next few MB.
    public func ahead(_ files: [Ahead], conv: String) {
        guard let room = mayAhead() else { return }
        var left = room.together
        for f in files where f.size > 0 && f.size <= room.each && f.size <= left {
            left -= f.size
            guard store.file(f.path) == nil else { continue }
            store.note(f.path, conv: conv)
            if !queue.contains(where: { $0.path == f.path }), current?.path != f.path { queue.append(Job(path: f.path, name: f.name, tapped: false, size: f.size)) }
        }
        next()
    }

    /// The link is back (or the app is): tapped files not finished yet go on, also those of an earlier launch.
    public func resume() {
        for m in store.all() where m.wanted && m.name.isEmpty && !queue.contains(where: { $0.path == m.path }) {
            queue.append(Job(path: m.path, name: m.title, tapped: true))
        }
        for i in queue.indices { queue[i].tries = 0 }
        if busy, current != nil, !currentTapped { stopCurrent() }
        next()
    }

    public func reset() {
        stopCurrent()
        queue = []; states = [:]; legs = [:]
    }

    public func forget(conv: String) { store.forget(conv: conv); dropGone() }
    public func keep(convs: Set<String>) { store.keep(convs: convs); dropGone() }

    private func dropGone() {
        queue.removeAll { store.meta($0.path) == nil }
        if let c = current, store.meta(c.path) == nil { stopCurrent(); next() }
    }

    /// Fetched ahead and all but here when he taps it: what is left is on its way already, asking again would only cost a round trip.
    private static let nearlyHere = 96 << 10

    private func put(_ job: Job) {
        queue.removeAll { $0.path == job.path }
        queue.insert(job, at: 0)
        if let c = current, c.path == job.path, !currentTapped, let m = store.meta(job.path), m.total > 0,
           m.total - store.partial(job.path) <= Self.nearlyHere { currentTapped = true }
        if let c = current, c.path != job.path || !currentTapped { stopCurrent() }
        next()
    }

    private var currentTapped = false

    /// Ends the running request but keeps its bytes; the job itself stays in the queue.
    private func stopCurrent() {
        guard let c = current else { return }
        current = nil
        turn += 1
        c.mux.cancel(c.id)
        store.pause(c.path)
    }

    private func tell(_ path: String, _ s: State) {
        states[path] = s
        onChange?(path, s)
    }

    private func next() {
        guard current == nil, online(), let mux = mux() else { return }
        guard let job = queue.first(where: { $0.tapped }) ?? mayAhead().flatMap({ room in queue.first { $0.size <= room.each } }) else { return }
        // Every byte is here, only the end was missed (a cut, a closed app).
        if let m = store.meta(job.path), m.name.isEmpty, m.total > 0, store.partial(job.path) == m.total, let url = store.finish(job.path, as: job.name) {
            queue.removeAll { $0.path == job.path }
            tell(job.path, .ready(url))
            return next()
        }
        turn += 1
        currentTapped = job.tapped
        var request = URLRequest(url: URL(string: "tenthlegion://app" + job.path) ?? URL(string: "tenthlegion://app/")!)
        store.headers(job.path).forEach { request.setValue($1, forHTTPHeaderField: $0) }
        var extras: [String: Any] = ["raw": true]
        if !job.tapped { extras["bg"] = true }
        legs[job.path, default: Leg()].requests += 1
        if legs[job.path]?.asked == nil { legs[job.path]?.asked = Date() }
        let (id, events) = mux.start(request, extras: extras)
        current = (job.path, id, mux, turn)
        let mine = turn
        Task { [weak self] in await self?.run(job, events, mine, mux) }
    }

    private func run(_ job: Job, _ events: AsyncThrowingStream<MuxEvent, Error>, _ mine: Int, _ mux: RequestMux) async {
        let path = job.path
        var got = store.partial(path), total = store.meta(path)?.total ?? 0, heard = Date(), broke = false, answer = 0, opened = false
        let current = { [weak self] in self?.turn == mine }
        let watch = Task { [weak self] in
            while !Task.isCancelled, let s = self {
                try? await Task.sleep(nanoseconds: UInt64(s.quietAfter * 1e9 / 2))
                if !Task.isCancelled, Date().timeIntervalSince(heard) > s.quietAfter { heard = Date(); mux.probe() }
            }
        }
        defer { watch.cancel() }
        if store.file(path) == nil { tell(path, .getting(got: got, total: total)) }
        do {
            for try await event in events {
                guard current() else { return }
                heard = Date()
                switch event {
                case .head(let status, let headers):
                    answer = status
                    if legs[path]?.head == nil { legs[path]?.head = heard }
                    if case .from(let at) = store.begin(path, status: status, headers: headers) {
                        opened = true
                        got = at
                        total = store.total(path)
                    }
                case .data(let data) where opened:
                    try store.append(path, data)
                    got += data.count
                    if legs[path]?.first == nil { legs[path]?.first = heard }
                    legs[path]?.last = heard
                    if store.meta(path)?.name.isEmpty != false { tell(path, .getting(got: got, total: total)) }
                case .data: break
                }
            }
        } catch { broke = true }
        guard current() else { return }
        self.current = nil
        store.pause(path)
        settle(job, answer: answer, opened: opened, whole: opened && !broke && (total == 0 || got == total))
        next()
    }

    private func settle(_ job: Job, answer: Int, opened: Bool, whole: Bool) {
        let path = job.path
        if whole, let url = store.finish(path, as: job.name) {
            queue.removeAll { $0.path == path }
            store.trim(keeping: path)
            return tell(path, .ready(url))
        }
        if answer == 304 { queue.removeAll { $0.path == path }; return }
        // 416 / a 206 that does not fit: the half file was thrown away, the next try starts over
        let refused = answer >= 400 && answer < 500 && answer != 416
        if answer == 416 { store.remove(path); store.note(path, wanted: job.tapped) }
        if refused {
            queue.removeAll { $0.path == path }
            if answer == 404 || answer == 410 { store.remove(path) } else { store.note(path, wanted: false) }
            return tell(path, .failed(status: answer))
        }
        guard let i = queue.firstIndex(where: { $0.path == path }) else { return }
        guard online() else {
            if store.file(path) == nil { tell(path, .waiting(got: store.partial(path), total: store.meta(path)?.total ?? 0)) }
            return
        }
        queue[i].tries += 1
        if queue[i].tries > 3 {
            queue.remove(at: i)
            if store.file(path) == nil { tell(path, .failed(status: answer >= 500 ? answer : 0)) }
            return
        }
        let again = queue.remove(at: i)
        DispatchQueue.main.asyncAfter(deadline: .now() + retryAfter * Double(again.tries)) { [weak self] in
            guard let self, self.store.meta(path) != nil, !self.queue.contains(where: { $0.path == path }), self.current?.path != path else { return }
            self.queue.insert(again, at: 0)
            self.next()
        }
    }
}
