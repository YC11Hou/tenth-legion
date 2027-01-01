// SPDX-License-Identifier: MIT
import CryptoKit
import XCTest
@testable import LinkKit

/// The Mac's side of a file request, answered through the mux: honours Range / If-None-Match as aiohttp does.
final class FakeMac: LinkSender, @unchecked Sendable {
    var files: [String: Data] = [:], etag: [String: String] = [:]
    var reqs: [[String: Any]] = [], probes = 0
    var cutAfter: Int?          // the link breaks after so many body bytes, once
    var hold = false            // nothing of the body comes
    var noEnd = false           // every byte comes, the end does not
    var late: (path: String, secs: Double)?     // the answer of one path takes so long
    weak var mux: RequestMux?
    private(set) var lastID = 0
    private let lock = NSLock()
    func probe() { lock.withLock { probes += 1 } }
    func all() -> [[String: Any]] { lock.withLock { reqs } }
    /// Requests for files themselves, without those for pictures of first pages.
    func asked() -> [[String: Any]] { all().filter { !ShelfStore.isPicture($0["path"] as? String ?? "") } }

    func send(_ op: [String: Any]) async throws {
        guard op["op"] as? String == "req", let id = op["id"] as? Int, let path = op["path"] as? String else { return }
        lock.withLock { reqs.append(op) }
        if let l = late, l.path == path { try await Task.sleep(nanoseconds: UInt64(l.secs * 1e9)) }
        let heads = op["headers"] as? [String: String] ?? [:]
        guard let body = files[path] else { mux?.handle(["op": "res", "id": id, "status": 404, "headers": [:]]); mux?.handle(["op": "end", "id": id]); return }
        let tag = etag[path] ?? "\"1\""
        if heads["If-None-Match"] == tag { mux?.handle(["op": "res", "id": id, "status": 304, "headers": [:]]); mux?.handle(["op": "end", "id": id]); return }
        var from = 0, out: [String: Any] = ["ETag": tag, "Last-Modified": "Wed, 30 Dec 2026 12:00:00 GMT"]
        if let r = heads["Range"], let n = Int(r.dropFirst(6).prefix { $0 != "-" }) {
            from = n
            out["Content-Range"] = "bytes \(n)-\(body.count - 1)/\(body.count)"
        }
        out["X-Link-Length"] = String(body.count - from)
        mux?.handle(["op": "res", "id": id, "status": from > 0 ? 206 : 200, "headers": out])
        if hold { return }
        var at = from
        while at < body.count {
            let n = min(1000, body.count - at)
            if let c = cutAfter, at - from >= c { cutAfter = nil; mux?.failAll(LinkError.notConnected); return }
            mux?.handle(["op": "chunk", "id": id, "bytes": body.subdata(in: at..<at + n)])
            at += n
        }
        lastID = id
        if !noEnd { mux?.handle(["op": "end", "id": id]) }
    }
}

@MainActor
final class FileTests: XCTestCase {
    var dir: URL!
    let mac = FakeMac()
    var online = true, wifi = true, mobile = false
    lazy var mux: RequestMux = { let m = RequestMux(sender: mac); mac.mux = m; return m }()

    override func setUp() async throws {
        dir = FileManager.default.temporaryDirectory.appendingPathComponent("jv-files-\(UUID().uuidString)")
    }
    override func tearDown() async throws { try? FileManager.default.removeItem(at: dir) }

    func fetcher(limit: Int = 1 << 30) -> FileFetcher {
        let f = FileFetcher(store: ShelfStore(dir: dir, limit: limit), mux: { self.mux }, online: { self.online }, mayAhead: { self.wifi ? .free : self.mobile ? .mobile : nil })
        f.retryAfter = 0.02
        return f
    }
    static func body(_ n: Int, _ seed: UInt8 = 7) -> Data { Data((0..<n).map { UInt8(truncatingIfNeeded: $0 &* 31 &+ Int(seed)) }) }
    static func path(_ d: Data, _ ext: String = "pdf") -> String {
        "/api/media/2026-12-30/rich-" + Insecure.SHA1.hash(data: d).map { String(format: "%02x", $0) }.joined().prefix(12) + "." + ext
    }
    @nonobjc func until(_ why: String, _ cond: () -> Bool) async {
        var left = 400
        while left > 0, !cond() { left -= 1; try? await Task.sleep(nanoseconds: 5_000_000) }
        if left == 0 { XCTFail("timed out: \(why)") }
    }
    func ready(_ f: FileFetcher, _ p: String) -> URL? { if case .ready(let u)? = f.state(p) { return u }; return nil }

    func testSecondOpenNeedsNoNetwork() async throws {
        let d = Self.body(5000), p = Self.path(d), f = fetcher()
        mac.files[p] = d
        f.open(p, name: "\u{590d}\u{76d8}", conv: "c1")
        await until("first") { ready(f, p) != nil }
        XCTAssertEqual(mac.asked()[0]["raw"] as? Bool, true)
        XCTAssertNil(mac.asked()[0]["bg"])
        online = false
        guard case .ready(let u) = fetcher().open(p, name: "\u{590d}\u{76d8}") else { return XCTFail("not local") }     // a new launch, no link
        XCTAssertEqual(u.lastPathComponent, "\u{590d}\u{76d8}.pdf")
        XCTAssertEqual(try Data(contentsOf: u), d)
        XCTAssertEqual(mac.asked().count, 1)
    }

    func testEveryKindGoesTheSameWay() async throws {
        let f = fetcher()
        for (i, ext) in ["docx", "xlsx", "png", "zip"].enumerated() {
            let d = Self.body(3000 + i), p = Self.path(d, ext)
            mac.files[p] = d
            f.open(p, name: "a")
            await until(ext) { ready(f, p) != nil }
            XCTAssertEqual(ready(f, p)?.lastPathComponent, "a.\(ext)")
        }
    }

    func testBrokenOffGoesOnFromTheLastByte() async throws {
        let d = Self.body(9000), p = Self.path(d), f = fetcher()
        mac.files[p] = d
        mac.cutAfter = 4000
        f.onChange = { _, s in if case .getting(let got, _) = s, got == 4000 { self.online = false } }
        f.open(p, name: "a")
        await until("paused") { f.state(p) == .waiting(got: 4000, total: 9000) }
        online = true
        let later = fetcher()       // the app was closed meanwhile
        later.resume()
        await until("resumed") { ready(later, p) != nil }
        XCTAssertEqual((mac.asked()[1]["headers"] as? [String: String])?["Range"], "bytes=4000-")
        XCTAssertEqual(try Data(contentsOf: ready(later, p)!), d)
        XCTAssertEqual(ready(later, p)?.lastPathComponent, "a.pdf")
    }

    func testDamagedBytesAreNeverShown() async throws {
        let d = Self.body(5000), p = Self.path(d), f = fetcher()
        mac.files[p] = Self.body(5000, 9)       // same length, other bytes
        f.open(p, name: "a")
        await until("gave up") { f.state(p) == .failed(status: 0) }
        XCTAssertNil(f.store.file(p))
        XCTAssertEqual(f.store.partial(p), 0)
    }

    func testChangedContentUnderOneNameIsFetchedAnew() async throws {
        let p = "/api/media/2026-12-30/notes.txt", f = fetcher()
        mac.files[p] = Data("one".utf8)
        f.open(p, name: "notes")
        await until("one") { ready(f, p) != nil }
        f.open(p, name: "notes")
        await until("asked") { mac.asked().count == 2 }
        XCTAssertEqual((mac.asked()[1]["headers"] as? [String: String])?["If-None-Match"], "\"1\"")
        mac.files[p] = Data("two!".utf8); mac.etag[p] = "\"2\""
        try await Task.sleep(nanoseconds: 30_000_000)
        f.open(p, name: "notes")
        await until("two") { f.store.file(p).flatMap { try? Data(contentsOf: $0) } == Data("two!".utf8) }
    }

    /// The kept version opens until the newer one is whole, and a newer one that broke off is not taken for the kept one.
    func testOldVersionStaysWhileTheNewOneComes() async throws {
        let p = "/api/media/2026-12-30/notes.txt", f = fetcher(), new = Data(repeating: 65, count: 5000)
        let text = { f.store.file(p).flatMap { try? Data(contentsOf: $0) } }
        mac.files[p] = Data("one".utf8)
        f.open(p, name: "notes")
        await until("one") { text() == Data("one".utf8) }
        mac.files[p] = new; mac.etag[p] = "\"2\""; mac.hold = true
        f.open(p, name: "notes")
        await until("asked") { mac.asked().count == 2 }
        try await Task.sleep(nanoseconds: 30_000_000)
        XCTAssertEqual(text(), Data("one".utf8))
        f.reset()                                // the app is closed in the middle
        mac.hold = false
        let g = fetcher()
        g.open(p, name: "notes")
        await until("new") { text() == new }
        XCTAssertEqual((mac.asked()[2]["headers"] as? [String: String])?["If-None-Match"], "\"1\"")
    }

    func testAheadOnlyOnWifiSmallAndBehindATap() async throws {
        let a = Self.body(4000, 1), b = Self.body(4000, 2), f = fetcher()
        let pa = Self.path(a), pb = Self.path(b)
        mac.files = [pa: a, pb: b]
        let list = [FileFetcher.Ahead(path: pa, name: "a", size: a.count), .init(path: "/api/media/d/rich-000000000000.pdf", name: "big", size: 21 << 20)]
        wifi = false
        f.ahead(list, conv: "c1")
        try await Task.sleep(nanoseconds: 50_000_000)
        XCTAssertEqual(mac.asked().count, 0)
        wifi = true
        mac.hold = true
        f.ahead(list, conv: "c1")
        await until("ahead") { mac.asked().count == 1 }
        XCTAssertEqual(mac.asked()[0]["bg"] as? Bool, true)
        mac.hold = false
        f.open(pb, name: "b")                   // the tap goes first, then the one ahead
        await until("both") { ready(f, pb) != nil && f.store.file(pa) != nil }
        XCTAssertEqual(mac.asked().compactMap { $0["path"] as? String }, [pa, pb, pa])
    }

    /// on the simulator: fetched ahead, its last byte in and only the end missing, a tap fetched all of it once more.
    func testMobileDataBringsOnlyTheNewestSmallOnes() async throws {
        wifi = false; mobile = true
        let f = fetcher(), d = (0..<3).map { Self.body(2000 + $0) }, big = "/api/media/d/rich-0123456789ab.pdf"
        d.forEach { mac.files[Self.path($0)] = $0 }
        // As the page names them, the newest first; the sizes are what counts: 5 MB is too much for one, 3 + 3 + 3 for all.
        let list = [FileFetcher.Ahead(path: big, name: "b.pdf", size: 5 << 20)] + d.map { .init(path: Self.path($0), name: "a.pdf", size: 3 << 20) }
        f.ahead(list, conv: "c")
        await until("two") { ready(f, Self.path(d[1])) != nil }
        f.ahead(list, conv: "c")            // looking at the chat again brings nothing more
        try await Task.sleep(nanoseconds: 60_000_000)
        XCTAssertEqual(mac.asked().compactMap { $0["path"] as? String }, [Self.path(d[0]), Self.path(d[1])])
        XCTAssertTrue(mac.asked().allSatisfy { $0["bg"] as? Bool == true })
    }

    func testWhatWifiBeganDoesNotGoOnOverMobileData() async throws {
        let f = fetcher(), d = Self.body(2000), p = Self.path(d)
        mac.files[p] = d
        online = false
        f.ahead([.init(path: p, name: "a.pdf", size: 9 << 20)], conv: "c")
        wifi = false; mobile = true; online = true
        f.resume()
        try await Task.sleep(nanoseconds: 60_000_000)
        XCTAssertEqual(mac.asked().count, 0)
    }

    func testCutTapGoesBeforeWhatIsFetchedAhead() async throws {
        let a = Self.body(9000, 1), b = Self.body(8000, 2), f = fetcher()
        mac.files[Self.path(a)] = a; mac.files[Self.path(b)] = b
        mac.hold = true
        f.ahead([.init(path: Self.path(a), name: "a.pdf", size: a.count)], conv: "c")
        await until("ahead asked") { mac.asked().count == 1 }
        f.store.note(Self.path(b), conv: "c", wanted: true, title: "b")      // tapped in an earlier launch
        mac.hold = false
        f.resume()
        await until("tapped") { ready(f, Self.path(b)) != nil }
        XCTAssertEqual(mac.asked()[1]["path"] as? String, Self.path(b))
        XCTAssertNil(mac.asked()[1]["bg"])
    }

    func testWhereTheWaitWent() async throws {
        let d = Self.body(5000), p = Self.path(d), f = fetcher()
        mac.files[p] = d
        XCTAssertNil(f.leg(p).asked)
        f.open(p, name: "a.pdf")
        await until("there") { ready(f, p) != nil }
        let l = f.leg(p), times = [l.asked, l.head, l.first, l.last].compactMap { $0 }
        XCTAssertEqual(times.count, 4)
        XCTAssertEqual(times, times.sorted())
        XCTAssertEqual([l.had, l.requests], [0, 1])
    }

    func testNotesWaitForTheLink() async throws {
        let at = dir.appendingPathComponent("opened.json")
        var up = false, sent: [Int] = []
        let send: ([String: Any]) async -> Bool = { op in if up { sent.append(op["ms"] as? Int ?? -1) }; return up }
        let first = OpenNotes(file: at, send: send)
        (1...70).forEach { first.add(["op": "opened", "ms": $0]) }
        try await Task.sleep(nanoseconds: 30_000_000)
        up = true
        let second = OpenNotes(file: at, send: send)         // the app was closed in between
        second.flush(); second.flush()
        await until("all sent") { sent.count == OpenNotes.most }
        XCTAssertEqual(sent, Array(11...70))                 // in order, once each, the oldest let go
        await until("file gone") { !FileManager.default.fileExists(atPath: at.path) }
        XCTAssertEqual(OpenNotes(file: at, send: send).waitingCount, 0)
    }

    func testTapWhenOnlyTheEndIsMissing() async throws {
        let d = Self.body(200_000), p = Self.path(d), f = fetcher()
        mac.files[p] = d; mac.noEnd = true
        f.ahead([.init(path: p, name: "a.pdf", size: d.count)], conv: "")
        await until("all bytes") { f.store.partial(p) == d.count }
        f.open(p, name: "a.pdf")
        mac.mux?.handle(["op": "end", "id": mac.lastID])
        await until("ready") { self.ready(f, p) != nil }
        XCTAssertEqual(mac.asked().count, 1)

        let d2 = Self.body(3000, 9), p2 = Self.path(d2), f2 = fetcher()      // and an app closed in that moment
        mac.files[p2] = d2
        f2.open(p2, name: "b.pdf")
        await until("all bytes") { f2.store.partial(p2) == d2.count }
        f2.reset()
        let f3 = fetcher()
        f3.open(p2, name: "b.pdf")
        await until("ready") { self.ready(f3, p2) != nil }
        XCTAssertEqual(mac.asked().count, 2)
    }

    func testGoneOnTheMac() async throws {
        let f = fetcher()
        f.open("/api/media/d/rich-000000000000.pdf", name: "a")
        await until("404") { f.state("/api/media/d/rich-000000000000.pdf") == .failed(status: 404) }
        XCTAssertTrue(f.store.all().isEmpty)
    }

    func testSilentBodyProbesTheSocket() async throws {
        let d = Self.body(4000), p = Self.path(d), f = fetcher()
        mac.files[p] = d; mac.hold = true
        f.quietAfter = 0.1
        f.open(p, name: "a")
        await until("probe") { mac.probes > 0 }
        f.reset()
    }

    func testLeastRecentlyOpenedGoesFirst() async throws {
        let f = fetcher(limit: 10_000), ds = (1...3).map { Self.body(4000, UInt8($0)) }, ps = ds.map { Self.path($0) }
        for (p, d) in zip(ps, ds) { mac.files[p] = d }
        for p in ps.prefix(2) { f.open(p, name: "a"); await until(p) { ready(f, p) != nil } }
        f.open(ps[0], name: "a")
        f.open(ps[2], name: "a")
        await until("third") { ready(f, ps[2]) != nil }
        XCTAssertNotNil(f.store.file(ps[0]))
        XCTAssertNil(f.store.file(ps[1]))
    }

    func testDeletedConversationAndUnpairing() async throws {
        let a = Self.body(100, 1), b = Self.body(100, 2), f = fetcher(), pa = Self.path(a), pb = Self.path(b)
        mac.files = [pa: a, pb: b]
        for (p, c) in [(pa, "c1"), (pb, "c1"), (pb, "c2")] { f.open(p, name: "a", conv: c); await until(p) { f.store.file(p) != nil } }
        f.forget(conv: "c1")
        XCTAssertNil(f.store.file(pa))
        XCTAssertNotNil(f.store.file(pb), "another conversation shows it too")
        f.keep(convs: ["home"])                 // deleted on another device
        XCTAssertNil(f.store.file(pb))
        f.open(pa, name: "a"); await until("again") { f.store.file(pa) != nil }
        f.reset(); f.store.clear()
        XCTAssertTrue(f.store.all().isEmpty)
    }

    // MARK: the picture of the first page

    /// A PDF of N bytes with both its pictures on the Mac.
    private func withPictures(_ n: Int, _ seed: UInt8 = 7) -> (path: String, sharp: String, quick: String) {
        let d = Self.body(n, seed), p = Self.path(d)
        mac.files[p] = d; mac.files[p + "?first=1"] = Self.body(800, 1); mac.files[p + "?first=2"] = Self.body(300, 2)
        return (p, p + "?first=1", p + "?first=2")
    }
    private var paths: [String] { mac.all().compactMap { $0["path"] as? String } }

    func testTapBringsTheQuickPictureThenTheFile() async throws {
        let f = fetcher(), one = withPictures(5000)
        var order: [String] = []
        f.onChange = { p, s in if case .ready = s { order.append(p) } }
        f.open(one.path, name: "a.pdf", conv: "c1")
        await until("whole") { ready(f, one.path) != nil }
        XCTAssertEqual(paths, [one.quick, one.path], "a small file needs no sharp picture")
        XCTAssertTrue(mac.all().allSatisfy { $0["bg"] == nil })
        XCTAssertEqual(order, [one.quick, one.path])
        XCTAssertEqual(try f.picture(one.path).map { try Data(contentsOf: $0) }, Self.body(300, 2))
        XCTAssertEqual(try Data(contentsOf: ready(f, one.path)!).count, 5000)
    }

    /// The file is asked for at the picture's head, not a round trip later at its end.
    func testTheFileFollowsAtThePicturesHead() async throws {
        let f = fetcher(), one = withPictures(5000)
        mac.hold = true
        f.open(one.path, name: "a.pdf")
        await until("both asked") { mac.all().count == 2 }
        XCTAssertEqual(paths, [one.quick, one.path])
        f.reset()
    }

    func testALargeFileGetsTheSharpPictureToo() async throws {
        let f = fetcher(), one = withPictures(900_000)
        f.open(one.path, name: "a.pdf")
        await until("sharp") { f.store.file(one.sharp) != nil }
        await until("whole") { ready(f, one.path) != nil }
        XCTAssertEqual(paths, [one.quick, one.path, one.sharp])
        XCTAssertEqual(try f.picture(one.path).map { try Data(contentsOf: $0) }, Self.body(800, 1), "the sharp one is the one shown")
    }

    /// A weak link: the quick picture is whole before the file's head tells its size (2027-01-01: 74 KB more before a 200 KB file, 3 s).
    func testTheSharpPictureWaitsForTheFilesSize() async throws {
        for (size, sharp) in [(5000, false), (900_000, true)] {
            let f = fetcher(), one = withPictures(size, UInt8(size % 251)), before = paths.count
            mac.late = (one.path, 0.15)
            f.open(one.path, name: "a.pdf")
            await until("quick") { f.store.file(one.quick) != nil }
            XCTAssertEqual(f.store.total(one.path), 0)
            await until("whole") { ready(f, one.path) != nil }
            if sharp { await until("sharp") { f.store.file(one.sharp) != nil } }
            XCTAssertEqual(Array(paths.dropFirst(before)), [one.quick, one.path] + (sharp ? [one.sharp] : []))
        }
    }

    func testPicturesComeBeforeAnyFileAheadAndOpenWithoutTheLink() async throws {
        let f = fetcher(), a = withPictures(4000, 1), b = withPictures(4100, 2)
        f.ahead([.init(path: a.path, name: "a.pdf", size: 9 << 20)], conv: "c1")          // on mobile data too large to fetch ahead
        f.reset()
        wifi = false; mobile = true
        let g = fetcher(), before = mac.all().count
        online = false
        g.pictures([a.path, b.path, "/api/media/d/rich-0123456789ab.docx"], conv: "c1")
        g.ahead([.init(path: b.path, name: "b.pdf", size: 4100)], conv: "c1")
        online = true
        g.resume()
        await until("all") { g.store.file(b.path) != nil }
        XCTAssertEqual(Array(paths.dropFirst(before)), [a.sharp, b.sharp, b.path])
        XCTAssertTrue(mac.all().dropFirst(before).allSatisfy { $0["bg"] as? Bool == true })
        online = false
        XCTAssertNotNil(g.picture(a.path), "its first page is here before the tap")
        XCTAssertEqual(g.open(a.path, name: "a.pdf"), .waiting(got: 0, total: 0))
        g.pictures([a.path, b.path], conv: "c1")
        online = true
        g.resume()
        await until("tapped") { ready(g, a.path) != nil }
        XCTAssertEqual(paths.last, a.path, "the picture here is not asked for again")
        g.forget(conv: "c1")
        XCTAssertTrue(g.store.all().isEmpty, "they go with their conversation")
    }

    func testSparedNetworkBringsNoPictureAhead() async throws {
        wifi = false
        let f = fetcher(), a = withPictures(4000)
        f.pictures([a.path], conv: "c")
        try await Task.sleep(nanoseconds: 50_000_000)
        XCTAssertEqual(mac.all().count, 0)
        f.open(a.path, name: "a.pdf")                       // a tap is a tap
        await until("whole") { ready(f, a.path) != nil }
    }

    /// The sharp one is on its way when he taps: it is waited for. One of another file gives way.
    func testTapWhileAPictureComes() async throws {
        let f = fetcher(), a = withPictures(4000, 1), b = withPictures(4100, 2)
        mac.hold = true
        f.pictures([a.path], conv: "c")
        await until("head") { mac.all().count == 1 && f.store.meta(a.sharp)?.total == 800 }
        f.open(a.path, name: "a.pdf")
        await until("the file beside it") { mac.all().count == 2 }
        XCTAssertEqual(paths, [a.sharp, a.path])
        mac.hold = false
        f.open(b.path, name: "b.pdf")
        await until("b") { ready(f, b.path) != nil }
        XCTAssertEqual(Array(paths.dropFirst(2).prefix(2)), [b.quick, b.path])
        await until("a") { ready(f, a.path) != nil }
    }

    func testNoPictureNeverHoldsTheFileBack() async throws {
        let f = fetcher(), d = Self.body(4000), p = Self.path(d)
        mac.files[p] = d                                    // locked: the Mac has no picture of it
        f.open(p, name: "a.pdf")
        await until("whole") { ready(f, p) != nil }
        XCTAssertNil(f.picture(p))
        f.store.remove(p)
        f.pictures([p], conv: "c")
        f.open(p, name: "a.pdf")
        await until("again") { mac.all().count == 3 }
        XCTAssertEqual(paths, [p + "?first=2", p, p], "asked for once only")
        let old = Self.body(300_000, 3), q = Self.path(old), g = fetcher()
        mac.files[q] = old; mac.files[q + "?first=2"] = old // an older Mac answers with the file itself
        g.open(q, name: "a.pdf")
        await until("whole") { ready(g, q) != nil }
        XCTAssertNil(g.picture(q))
    }

    func testPictureNames() {
        XCTAssertEqual(ShelfStore.picture(of: "/api/media/d/rich-0123456789ab.PDF", "1"), "/api/media/d/rich-0123456789ab.PDF?first=1")
        XCTAssertEqual(ShelfStore.picture(of: "/api/ini/a.pdf?id=3", "2"), "/api/ini/a.pdf?id=3&first=2")
        XCTAssertNil(ShelfStore.picture(of: "/api/media/d/a.docx", "1"))
        XCTAssertNil(ShelfStore.picture(of: "/api/media/d/a.pdf?first=1", "2"))
        XCTAssertEqual(ShelfStore.file(ofPicture: "/a.pdf?id=3&first=2"), "/a.pdf?id=3")
        XCTAssertNil(ShelfStore.file(ofPicture: "/a.pdf"))
    }

    func testNames() {
        let u = URL(string: "tenthlegion://app/api/media/d/rich-0123456789ab.pdf?sig=1.2&view=1&as=%E5%A4%8D")!
        XCTAssertEqual(ShelfStore.path(of: u), "/api/media/d/rich-0123456789ab.pdf")
        XCTAssertEqual(ShelfStore.path(of: URL(string: "tenthlegion://app/api/ini/file?id=3&as=x")!), "/api/ini/file?id=3")
        XCTAssertNil(ShelfStore.contentHash("/api/media/d/rich-abc.pdf"))
        XCTAssertEqual(ShelfStore.safeName("a/b", path: "/x/f.pdf"), "a_b.pdf")
        XCTAssertEqual(ShelfStore.safeName("a.PDF", path: "/x/f.pdf"), "a.pdf")
        XCTAssertEqual(ShelfStore.safeName("", path: "/x/f.pdf"), "f.pdf")
        XCTAssertLessThanOrEqual(ShelfStore.safeName(String(repeating: "\u{590d}", count: 300), path: "/x/f.pdf").utf8.count, 255)
    }

    func testRawPieceOpens() throws {
        let host = P256.KeyAgreement.PrivateKey(), dev = P256.KeyAgreement.PrivateKey()
        let plain = Data([0, 0, 0, 1, 2]) + Data("%PDF".utf8)
        let box = b64u(try SealedBox.seal(plain, from: host, to: dev.publicKeyRaw))
        let op = try SealedBox.openJSON(box, by: dev, from: host.publicKeyRaw)
        XCTAssertEqual(op["id"] as? Int, 258)
        XCTAssertEqual(op["bytes"] as? Data, Data("%PDF".utf8))
    }
}
