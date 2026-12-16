// SPDX-License-Identifier: MIT
import CryptoKit
import Foundation

/// The QR / link the Base shows (PROTOCOL.md 4.1): tenthlegion-pair://v1?r=&h=&k=&t=&e=
public struct PairInvite: Equatable {
    public let relay: String
    public let hostId: String
    public let hostPub: Data
    public let token: Data
    public let expires: Date

    /// Parses and checks key_id(k) == h; pass `now: nil` to skip the expiry check (vectors).
    public init(url text: String, now: Date? = Date()) throws {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let parts = URLComponents(string: trimmed), parts.scheme == "tenthlegion-pair" else {
            throw LinkError.badPairURL("not a tenthlegion-pair link")
        }
        guard parts.host == "v1" else { throw LinkError.badPairURL("unknown version") }
        var q: [String: String] = [:]
        for item in parts.queryItems ?? [] { q[item.name] = item.value }
        guard let r = q["r"], let h = q["h"], let k = q["k"], let t = q["t"], let e = q["e"], let exp = Int(e) else {
            throw LinkError.badPairURL("missing fields")
        }
        guard r.hasPrefix("wss://") || r.hasPrefix("ws://") else { throw LinkError.badPairURL("relay is not a WebSocket URL") }
        let pub = try unb64u(k)
        guard pub.count == 65, keyId(pub) == h else { throw LinkError.badPairURL("host key does not match host id") }
        relay = r
        hostId = h
        hostPub = pub
        token = try unb64u(t)
        expires = Date(timeIntervalSince1970: TimeInterval(exp))
        if let now, expires <= now { throw LinkError.pairExpired }
    }
}

public func pairProof(token: Data, hostId: String, spub: Data, kpub: Data) -> Data {
    let msg = Data("\(pairTag)|\(hostId)|\(b64u(spub))|\(b64u(kpub))".utf8)
    return Data(HMAC<SHA256>.authenticationCode(for: msg, using: SymmetricKey(data: token)))
}

/// 4 digits of SHA-256(token || host_pub || spub || kpub), first 4 bytes big-endian mod 10000.
public func pairCode(token: Data, hostPub: Data, spub: Data, kpub: Data) -> String {
    let h = Array(SHA256.hash(data: token + hostPub + spub + kpub))
    let n = (UInt32(h[0]) << 24) | (UInt32(h[1]) << 16) | (UInt32(h[2]) << 8) | UInt32(h[3])
    return String(format: "%04d", n % 10000)
}

/// What a paired device keeps: enough to reconnect and to open push boxes.
public struct LinkPairing: Codable, Equatable {
    public let relay: String
    /// Every ingress to the same relay, preferred first, as last sent by the Base (op `relays`); nil until then.
    public var relays: [String]?
    /// Addresses to try in order: the Base's list, then the one from the pairing link.
    public var endpoints: [String] {
        var out: [String] = []
        for r in (relays ?? []) + [relay] where !out.contains(r) { out.append(r) }
        return out
    }
    public let hostId: String
    public let hostPub: String
    public let cert: SignedDoc
    public let deviceId: String
    public let pairedAt: Date

    public var hostPubRaw: Data { (try? unb64u(hostPub)) ?? Data() }

    public init(relay: String, hostId: String, hostPub: Data, cert: SignedDoc, deviceId: String, pairedAt: Date = Date()) {
        self.relay = relay
        self.hostId = hostId
        self.hostPub = b64u(hostPub)
        self.cert = cert
        self.deviceId = deviceId
        self.pairedAt = pairedAt
    }

    static let account = "link.pairing"

    public static func load(store: LinkStore) -> LinkPairing? {
        guard let data = try? store.get(account) else { return nil }
        return try? JSONDecoder().decode(LinkPairing.self, from: data)
    }

    public func save(store: LinkStore) throws { try store.set(Self.account, try JSONEncoder().encode(self)) }

    /// Forget the host and the device keys (unpair, or `bye` from the Base).
    public static func wipe(store: LinkStore) {
        try? store.delete(account)
        DeviceIdentity.wipe(store: store)
    }

    /// wss://relay[/prefix]/v1/<role>/<host_id>
    public static func endpoint(relay: String, role: String, hostId: String) -> URL? {
        var base = relay
        while base.hasSuffix("/") { base.removeLast() }
        return URL(string: "\(base)/v1/\(role)/\(hostId)")
    }
}

public enum Pairing {
    /// The pair_req frame and the code both screens show.
    public static func request(invite: PairInvite, identity: DeviceIdentity, name: String, model: String) -> (frame: [String: Any], code: String) {
        let frame: [String: Any] = [
            "t": "pair_req", "spub": b64u(identity.spub), "kpub": b64u(identity.kpub), "name": name, "model": model,
            "proof": b64u(pairProof(token: invite.token, hostId: invite.hostId, spub: identity.spub, kpub: identity.kpub)),
        ]
        return (frame, pairCode(token: invite.token, hostPub: invite.hostPub, spub: identity.spub, kpub: identity.kpub))
    }

    /// Checks a pair_ok certificate: signed by the QR's host key and naming exactly this device's two keys.
    public static func accept(cert doc: SignedDoc, invite: PairInvite, identity: DeviceIdentity) throws -> LinkPairing {
        let cert = try DeviceCert(doc: doc, hostPub: invite.hostPub)
        guard cert.spub == identity.spub, cert.kpub == identity.kpub else { throw LinkError.badCertificate("not this device") }
        return LinkPairing(relay: invite.relay, hostId: invite.hostId, hostPub: invite.hostPub, cert: doc, deviceId: cert.dev)
    }

    /// Full pairing over /v1/pair: sends pair_req, reports the code, waits (up to `wait`) for the Base's allow.
    public static func pair(invite: PairInvite, identity: DeviceIdentity, name: String, model: String,
                            store: LinkStore?, session: URLSession = .shared, wait: TimeInterval = 150,
                            onCode: @escaping (String) -> Void) async throws -> LinkPairing {
        guard let url = LinkPairing.endpoint(relay: invite.relay, role: "pair", hostId: invite.hostId) else {
            throw LinkError.badPairURL("bad relay URL")
        }
        let (frame, code) = request(invite: invite, identity: identity, name: name, model: model)
        let socket = session.webSocketTask(with: url)
        socket.resume()
        defer { socket.cancel(with: .normalClosure, reason: nil) }
        try await socket.send(.string(String(decoding: try jsonData(frame), as: UTF8.self)))
        onCode(code)
        let reply: [String: Any] = try await withThrowingTaskGroup(of: [String: Any].self) { group in
            group.addTask {
                while true {
                    let msg = try await socket.receive()
                    guard case .string(let text) = msg, let obj = try? jsonObject(Data(text.utf8)),
                          let t = obj["t"] as? String, t == "pair_ok" || t == "pair_no" else { continue }
                    return obj
                }
            }
            group.addTask {
                try await Task.sleep(nanoseconds: UInt64(wait * 1e9))
                throw LinkError.timeout
            }
            let first = try await group.next()!
            group.cancelAll()
            return first
        }
        if reply["t"] as? String == "pair_no" { throw LinkError.pairRefused(reply["why"] as? String ?? "refused") }
        guard let certDict = reply["cert"] as? [String: Any] else { throw LinkError.badCertificate("missing") }
        let pairing = try accept(cert: try SignedDoc(certDict), invite: invite, identity: identity)
        if let store { try pairing.save(store: store) }
        return pairing
    }
}
