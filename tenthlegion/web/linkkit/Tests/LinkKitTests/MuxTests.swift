// SPDX-License-Identifier: MIT
import XCTest
@testable import LinkKit

final class FakeSender: LinkSender {
    var sent: [[String: Any]] = []
    let lock = NSLock()
    func send(_ op: [String: Any]) async throws { lock.withLock { sent.append(op) } }
    func ops() -> [[String: Any]] { lock.lock(); defer { lock.unlock() }; return sent }
    var probes = 0
    func probe() { lock.withLock { probes += 1 } }
    func probeCount() -> Int { lock.lock(); defer { lock.unlock() }; return probes }
}

final class MuxTests: XCTestCase {
    // answers lost on a socket that still sent; a request with no head soon probes the socket.
    func testNoHeadProbesSocketOnce() async throws {
        let fake = FakeSender()
        let mux = RequestMux(sender: fake, headTimeout: 30, probeAfter: 1.0)
        let (_, waiting) = mux.start(URLRequest(url: URL(string: "tenthlegion://app/api/chat")!))   // kept: a dropped stream cancels
        let (id2, answered) = mux.start(URLRequest(url: URL(string: "tenthlegion://app/api/auth/state")!))
        await waitFor { fake.ops().count == 2 }
        XCTAssertTrue(mux.handle(["op": "res", "id": id2, "status": 200, "headers": [:]]))
        try await Task.sleep(nanoseconds: 1_600_000_000)
        XCTAssertEqual(fake.probeCount(), 1, "only the request still without a head probes")
        withExtendedLifetime((waiting, answered)) {}
    }

    func waitFor(_ cond: @escaping () -> Bool) async {
        for _ in 0..<200 where !cond() { try? await Task.sleep(nanoseconds: 5_000_000) }
    }

    func testRequestResponseStream() async throws {
        let fake = FakeSender()
        let mux = RequestMux(sender: fake)
        var req = URLRequest(url: URL(string: "tenthlegion://app/api/auth/state?x=1")!)
        req.setValue("text/event-stream", forHTTPHeaderField: "Accept")
        let (id, events) = mux.start(req)
        await waitFor { !fake.ops().isEmpty }
        let op = fake.ops()[0]
        XCTAssertEqual(op["op"] as? String, "req")
        XCTAssertEqual(op["id"] as? Int, id)
        XCTAssertEqual(op["method"] as? String, "GET")
        XCTAssertEqual(op["path"] as? String, "/api/auth/state?x=1")
        XCTAssertNil(op["body"])

        XCTAssertTrue(mux.handle(["op": "res", "id": id, "status": 200, "headers": ["Content-Type": "text/plain"]]))
        mux.handle(["op": "chunk", "id": id, "data": b64u(Data("he".utf8))])
        mux.handle(["op": "chunk", "id": id, "data": b64u(Data("llo".utf8))])
        mux.handle(["op": "end", "id": id])
        XCTAssertFalse(mux.handle(["op": "hello"]))

        var status = 0, body = Data()
        for try await e in events {
            switch e {
            case .head(let s, let h): status = s; XCTAssertEqual(h["Content-Type"], "text/plain")
            case .data(let d): body.append(d)
            }
        }
        XCTAssertEqual(status, 200)
        XCTAssertEqual(String(decoding: body, as: UTF8.self), "hello")
    }

    // PROTOCOL.md 5.2 (12/15): every body piece is reported, so the Base keeps only a small window on its way.
    func testReportsArrivedBytes() async throws {
        let fake = FakeSender()
        let mux = RequestMux(sender: fake)
        let (id, events) = mux.start(URLRequest(url: URL(string: "tenthlegion://app/api/media/d/a.pdf")!))
        await waitFor { fake.ops().count == 1 }
        XCTAssertEqual(fake.ops()[0]["ack"] as? Bool, true)
        mux.handle(["op": "res", "id": id, "status": 200, "headers": [:]])
        mux.handle(["op": "chunk", "id": id, "data": b64u(Data(count: 100))])
        mux.handle(["op": "chunk", "id": id, "data": b64u(Data(count: 50))])
        await waitFor { fake.ops().count == 3 }
        let got = fake.ops().filter { $0["op"] as? String == "got" }.compactMap { $0["n"] as? Int }.sorted()
        XCTAssertEqual(got, [100, 150])
        withExtendedLifetime(events) {}
    }

    func testEndWithErrorAndIncrementingIds() async {
        let fake = FakeSender()
        let mux = RequestMux(sender: fake)
        let a = mux.start(URLRequest(url: URL(string: "tenthlegion://app/")!))
        let b = mux.start(URLRequest(url: URL(string: "tenthlegion://app/x")!))
        XCTAssertEqual(b.id, a.id + 1)
        mux.handle(["op": "end", "id": a.id, "error": "upstream"])
        do {
            for try await _ in a.events {}
            XCTFail("should throw")
        } catch {
            XCTAssertEqual(error as? RequestMux.MuxError, .base("upstream"))
        }
    }

    func testCancelSendsCancel() async {
        let fake = FakeSender()
        let mux = RequestMux(sender: fake)
        let (id, events) = mux.start(URLRequest(url: URL(string: "tenthlegion://app/api/events")!))
        mux.cancel(id)
        await waitFor { fake.ops().count >= 2 }
        XCTAssertEqual(fake.ops().map { $0["op"] as! String }, ["req", "cancel"])
        withExtendedLifetime(events) {}
        XCTAssertEqual(fake.ops().last?["id"] as? Int, id)
        XCTAssertTrue(mux.handle(["op": "chunk", "id": id, "data": "aGk"]))
    }

    func testInlineAndStreamedBodies() async throws {
        let fake = FakeSender()
        let mux = RequestMux(sender: fake)
        var small = URLRequest(url: URL(string: "tenthlegion://app/api/chat")!)
        small.httpMethod = "POST"
        small.httpBody = Data("{\"text\":\"hi\"}".utf8)
        let first = mux.start(small)
        await waitFor { fake.ops().count == 1 }
        XCTAssertEqual(try unb64u(fake.ops()[0]["body"] as! String), small.httpBody)

        let big = Data((0..<(RequestMux.inlineBodyLimit * 2 + 10)).map { UInt8($0 % 251) })
        var upload = URLRequest(url: URL(string: "tenthlegion://app/api/upload")!)
        upload.httpMethod = "POST"
        upload.httpBodyStream = InputStream(data: big)
        let (id, events) = mux.start(upload)
        await waitFor { fake.ops().count == 6 }
        withExtendedLifetime((first, events)) {}
        let ops = Array(fake.ops().dropFirst())
        XCTAssertEqual(ops.map { $0["op"] as! String }, ["req", "bchunk", "bchunk", "bchunk", "bend"])
        XCTAssertEqual(ops[0]["stream"] as? Bool, true)
        XCTAssertNil(ops[0]["body"])
        XCTAssertTrue(ops.allSatisfy { $0["id"] as? Int == id })
        let joined = try ops[1...3].reduce(Data()) { $0 + (try unb64u($1["data"] as! String)) }
        XCTAssertEqual(joined, big)
    }

    func testStoresAndIdentity() throws {
        let store = MemoryStore()
        XCTAssertNil(try DeviceIdentity.load(store: store))
        let a = try DeviceIdentity.loadOrCreate(store: store, preferSecureEnclave: false)
        let b = try DeviceIdentity.loadOrCreate(store: store, preferSecureEnclave: false)
        XCTAssertEqual(a.spub, b.spub)
        XCTAssertEqual(a.kpub, b.kpub)
        XCTAssertEqual(a.deviceId.count, 16)
        let k = try DeviceIdentity.loadAgreement(store: store)
        XCTAssertEqual(k?.publicKeyRaw, a.kpub)
        let p = LinkPairing(relay: "wss://r.example/", hostId: "h", hostPub: Data([4]), cert: SignedDoc(c: "c", s: "s"), deviceId: a.deviceId)
        try p.save(store: store)
        XCTAssertEqual(LinkPairing.load(store: store), p)
        XCTAssertEqual(LinkPairing.endpoint(relay: p.relay, role: "device", hostId: "h")?.absoluteString, "wss://r.example/v1/device/h")
        LinkPairing.wipe(store: store)
        XCTAssertNil(LinkPairing.load(store: store))
        XCTAssertNil(try DeviceIdentity.load(store: store))
    }
}

final class RelayListTests: XCTestCase {
    func testEndpointsPreferBaseListThenPairingLink() throws {
        let doc = SignedDoc(c: "e30", s: "")
        var p = LinkPairing(relay: "wss://a.example", hostId: "h", hostPub: Data([4]), cert: doc, deviceId: "d")
        XCTAssertEqual(p.endpoints, ["wss://a.example"])
        p.relays = ["wss://b.example", "wss://a.example"]
        XCTAssertEqual(p.endpoints, ["wss://b.example", "wss://a.example"])
        let back = try JSONDecoder().decode(LinkPairing.self, from: try JSONEncoder().encode(p))
        XCTAssertEqual(back.relays, ["wss://b.example", "wss://a.example"])
        struct Old: Codable { let relay, hostId, hostPub: String; let cert: SignedDoc; let deviceId: String; let pairedAt: Date }
        let old = try JSONEncoder().encode(Old(relay: "wss://a.example", hostId: "h", hostPub: "BA", cert: doc, deviceId: "d", pairedAt: Date()))
        XCTAssertNil(try JSONDecoder().decode(LinkPairing.self, from: old).relays)   // pairings saved before this field still load
    }
}
