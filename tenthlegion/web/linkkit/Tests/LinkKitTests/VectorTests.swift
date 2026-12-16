// SPDX-License-Identifier: MIT
import CryptoKit
import XCTest
@testable import LinkKit

/// Byte-exact checks against tenthlegion/link/vectors.json (written by tenthlegion/link/crypto.py).
final class VectorTests: XCTestCase {
    static let vectors: [String: Any] = {
        let url = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("link/vectors.json")
        let data = try! Data(contentsOf: url)
        return try! JSONSerialization.jsonObject(with: data) as! [String: Any]
    }()

    var v: [String: Any] { Self.vectors }
    func sub(_ k: String) -> [String: Any] { v[k] as! [String: Any] }
    func bytes(_ s: Any?) -> Data { try! unb64u(s as! String) }

    var host: P256.KeyAgreement.PrivateKey { try! .init(rawRepresentation: bytes(sub("host")["d"])) }
    var devAgree: P256.KeyAgreement.PrivateKey { try! .init(rawRepresentation: bytes(sub("dev_agree")["d"])) }
    var devSign: P256.Signing.PrivateKey { try! .init(rawRepresentation: bytes(sub("dev_sign")["d"])) }
    var eph: P256.KeyAgreement.PrivateKey { try! .init(rawRepresentation: bytes(sub("eph")["d"])) }
    var plaintext: Data { Data((v["plaintext"] as! String).utf8) }

    func testPublicKeysAndIds() {
        XCTAssertEqual(b64u(host.publicKeyRaw), sub("host")["pub"] as? String)
        XCTAssertEqual(keyId(host.publicKeyRaw), sub("host")["id"] as? String)
        XCTAssertEqual(b64u(devSign.publicKeyRaw), sub("dev_sign")["pub"] as? String)
        XCTAssertEqual(keyId(devSign.publicKeyRaw), sub("dev_sign")["id"] as? String)
        XCTAssertEqual(b64u(devAgree.publicKeyRaw), sub("dev_agree")["pub"] as? String)
        XCTAssertEqual(b64u(eph.publicKeyRaw), sub("eph")["pub"] as? String)
    }

    func testOpenBothSeals() throws {
        let h2d = try SealedBox.open(bytes(v["seal_host_to_device"]), by: devAgree, from: host.publicKeyRaw)
        XCTAssertEqual(h2d, plaintext)
        let d2h = try SealedBox.open(bytes(v["seal_device_to_host"]), by: host, from: devAgree.publicKeyRaw)
        XCTAssertEqual(d2h, plaintext)
    }

    func testResealIsByteExact() throws {
        let nonce = bytes(v["nonce"])
        let h2d = try SealedBox.seal(plaintext, from: host, to: devAgree.publicKeyRaw, eph: eph, nonce: nonce)
        XCTAssertEqual(b64u(h2d), v["seal_host_to_device"] as? String)
        let d2h = try SealedBox.seal(plaintext, from: devAgree, to: host.publicKeyRaw, eph: eph, nonce: nonce)
        XCTAssertEqual(b64u(d2h), v["seal_device_to_host"] as? String)
    }

    func testWrongSenderOrTamperDoesNotOpen() throws {
        let box = bytes(v["seal_host_to_device"])
        let other = P256.KeyAgreement.PrivateKey()
        XCTAssertThrowsError(try SealedBox.open(box, by: devAgree, from: other.publicKeyRaw))
        var bad = box
        bad[bad.count - 1] ^= 1
        XCTAssertThrowsError(try SealedBox.open(bad, by: devAgree, from: host.publicKeyRaw))
        XCTAssertThrowsError(try SealedBox.open(Data([2]) + box.dropFirst(), by: devAgree, from: host.publicKeyRaw))
    }

    func testRandomSealRoundTrip() throws {
        let obj: [String: Any] = ["op": "req", "id": 7, "path": "/api/auth/state"]
        let box = try SealedBox.sealJSON(obj, from: devAgree, to: host.publicKeyRaw)
        let back = try SealedBox.openJSON(box, by: host, from: devAgree.publicKeyRaw)
        XCTAssertEqual(back["path"] as? String, "/api/auth/state")
        XCTAssertEqual(back["id"] as? Int, 7)
    }

    func testCertificate() throws {
        let doc = try SignedDoc(sub("cert"))
        let cert = try DeviceCert(doc: doc, hostPub: host.publicKeyRaw)
        XCTAssertEqual(cert.host, sub("host")["id"] as? String)
        XCTAssertEqual(cert.dev, sub("dev_sign")["id"] as? String)
        XCTAssertEqual(cert.spub, devSign.publicKeyRaw)
        XCTAssertEqual(cert.kpub, devAgree.publicKeyRaw)
        XCTAssertEqual(cert.name, "iPhone")
        XCTAssertEqual(cert.model, "iPhone17,1")
        XCTAssertEqual(cert.role, "owner")
        XCTAssertEqual(cert.iat, 1765170000)
        XCTAssertThrowsError(try DeviceCert(doc: doc, hostPub: devAgree.publicKeyRaw))
        let forged = SignedDoc(c: doc.c, s: b64u(Data(repeating: 1, count: 64)))
        XCTAssertThrowsError(try DeviceCert(doc: forged, hostPub: host.publicKeyRaw))
    }

    func testChallengeSignature() throws {
        let ch = sub("challenge")
        let msg = relayChallengeMessage(role: "device", hostId: sub("host")["id"] as! String, nonce: "bm9uY2U")
        XCTAssertEqual(String(decoding: msg, as: UTF8.self), ch["msg"] as? String)
        XCTAssertTrue(verifySignature(publicKey: devSign.publicKeyRaw, message: msg, signature: bytes(ch["sig"])))
        XCTAssertFalse(verifySignature(publicKey: host.publicKeyRaw, message: msg, signature: bytes(ch["sig"])))
        let identity = DeviceIdentity(signing: devSign, agreement: devAgree)
        let mine = try identity.signChallenge(hostId: sub("host")["id"] as! String, nonce: "bm9uY2U")
        XCTAssertEqual(mine.count, 64)
        XCTAssertTrue(verifySignature(publicKey: devSign.publicKeyRaw, message: msg, signature: mine))
    }

    func testPairProofCodeAndURL() throws {
        let pair = sub("pair")
        let token = bytes(v["token"])
        let hostId = sub("host")["id"] as! String
        XCTAssertEqual(b64u(pairProof(token: token, hostId: hostId, spub: devSign.publicKeyRaw, kpub: devAgree.publicKeyRaw)),
                       pair["proof"] as? String)
        XCTAssertEqual(pairCode(token: token, hostPub: host.publicKeyRaw, spub: devSign.publicKeyRaw, kpub: devAgree.publicKeyRaw),
                       pair["code"] as? String)

        let url = pair["url"] as! String
        let invite = try PairInvite(url: url, now: nil)
        XCTAssertEqual(invite.relay, "wss://relay.example.workers.dev")
        XCTAssertEqual(invite.hostId, hostId)
        XCTAssertEqual(invite.hostPub, host.publicKeyRaw)
        XCTAssertEqual(invite.token, token)
        XCTAssertEqual(invite.expires, Date(timeIntervalSince1970: 1765170300))
        XCTAssertThrowsError(try PairInvite(url: url, now: Date(timeIntervalSince1970: 1765170301))) {
            XCTAssertEqual($0 as? LinkError, .pairExpired)
        }
        XCTAssertNoThrow(try PairInvite(url: url, now: Date(timeIntervalSince1970: 1765170000)))
        let wrongHost = url.replacingOccurrences(of: "h=\(hostId)", with: "h=aaaaaaaaaaaaaaaa")
        XCTAssertThrowsError(try PairInvite(url: wrongHost, now: nil))
        XCTAssertThrowsError(try PairInvite(url: "https://example.com/?r=x", now: nil))

        let identity = DeviceIdentity(signing: devSign, agreement: devAgree)
        let (frame, code) = Pairing.request(invite: invite, identity: identity, name: "iPhone", model: "iPhone17,1")
        XCTAssertEqual(code, pair["code"] as? String)
        XCTAssertEqual(frame["proof"] as? String, pair["proof"] as? String)
        XCTAssertEqual(frame["t"] as? String, "pair_req")
        let pairing = try Pairing.accept(cert: try SignedDoc(sub("cert")), invite: invite, identity: identity)
        XCTAssertEqual(pairing.deviceId, sub("dev_sign")["id"] as? String)
        XCTAssertThrowsError(try Pairing.accept(cert: try SignedDoc(sub("cert")), invite: invite, identity: .ephemeral()))
    }
}
