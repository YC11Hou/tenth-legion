// SPDX-License-Identifier: MIT
import CryptoKit
import Foundation

let sealVersion: UInt8 = 1
let sealInfo = Data("tenthlegion-link-v1 seal".utf8)
let sealAAD = Data("tenthlegion-link-v1".utf8)
public let pairTag = "tenthlegion-pair-v1"
public let relayTag = "tenthlegion-relay-v1"

/// A static key-agreement key: software or Secure Enclave, so seal / open work with either.
public protocol LinkAgreementKey {
    var publicKeyRaw: Data { get }
    func sharedSecret(with peerRaw: Data) throws -> Data
}

/// A signing key producing raw r||s signatures (64 bytes).
public protocol LinkSigningKey {
    var publicKeyRaw: Data { get }
    func sign(_ message: Data) throws -> Data
}

extension P256.KeyAgreement.PrivateKey: LinkAgreementKey {
    public var publicKeyRaw: Data { publicKey.x963Representation }
    public func sharedSecret(with peerRaw: Data) throws -> Data {
        let secret = try sharedSecretFromKeyAgreement(with: try agreementPublicKey(peerRaw))
        return secret.withUnsafeBytes { Data($0) }
    }
}

extension P256.Signing.PrivateKey: LinkSigningKey {
    public var publicKeyRaw: Data { publicKey.x963Representation }
    public func sign(_ message: Data) throws -> Data { try signature(for: message).rawRepresentation }
}

#if !os(Linux)
extension SecureEnclave.P256.KeyAgreement.PrivateKey: LinkAgreementKey {
    public var publicKeyRaw: Data { publicKey.x963Representation }
    public func sharedSecret(with peerRaw: Data) throws -> Data {
        let secret = try sharedSecretFromKeyAgreement(with: try agreementPublicKey(peerRaw))
        return secret.withUnsafeBytes { Data($0) }
    }
}

extension SecureEnclave.P256.Signing.PrivateKey: LinkSigningKey {
    public var publicKeyRaw: Data { publicKey.x963Representation }
    public func sign(_ message: Data) throws -> Data { try signature(for: message).rawRepresentation }
}
#endif

func agreementPublicKey(_ raw: Data) throws -> P256.KeyAgreement.PublicKey {
    guard raw.count == 65, raw.first == 4, let key = try? P256.KeyAgreement.PublicKey(x963Representation: raw) else {
        throw LinkError.badKey
    }
    return key
}

/// ECDSA P-256 / SHA-256 over raw r||s (PROTOCOL.md 1.1).
public func verifySignature(publicKey raw: Data, message: Data, signature: Data) -> Bool {
    guard signature.count == 64, raw.count == 65,
          let key = try? P256.Signing.PublicKey(x963Representation: raw),
          let sig = try? P256.Signing.ECDSASignature(rawRepresentation: signature) else { return false }
    return key.isValidSignature(sig, for: message)
}

public func relayChallengeMessage(role: String, hostId: String, nonce: String) -> Data {
    Data("\(relayTag)|\(role)|\(hostId)|\(nonce)".utf8)
}

/// Sender-authenticated sealed box (PROTOCOL.md 2.3): 0x01 || eph_pub || nonce || AES-256-GCM(ct || tag).
public enum SealedBox {
    public static func seal(_ plaintext: Data, from sender: LinkAgreementKey, to recipientRaw: Data) throws -> Data {
        let nonce = AES.GCM.Nonce().withUnsafeBytes { Data($0) }
        return try seal(plaintext, from: sender, to: recipientRaw, eph: P256.KeyAgreement.PrivateKey(), nonce: nonce)
    }

    /// Fixed ephemeral key and nonce, only for the byte-exact test vectors.
    static func seal(_ plaintext: Data, from sender: LinkAgreementKey, to recipientRaw: Data,
                     eph: P256.KeyAgreement.PrivateKey, nonce: Data) throws -> Data {
        let ePub = eph.publicKeyRaw, sPub = sender.publicKeyRaw
        let z1 = try eph.sharedSecret(with: recipientRaw)
        let z2 = try sender.sharedSecret(with: recipientRaw)
        let key = derive(ePub: ePub, sPub: sPub, rPub: recipientRaw, ikm: z1 + z2)
        let box = try AES.GCM.seal(plaintext, using: key, nonce: AES.GCM.Nonce(data: nonce),
                                   authenticating: sealAAD + sPub + recipientRaw)
        return Data([sealVersion]) + ePub + nonce + box.ciphertext + box.tag
    }

    public static func open(_ box: Data, by recipient: LinkAgreementKey, from senderRaw: Data) throws -> Data {
        let b = Data(box)
        guard b.count >= 1 + 65 + 12 + 16, b.first == sealVersion else { throw LinkError.badBox }
        let ePub = b.subdata(in: 1..<66), nonce = b.subdata(in: 66..<78)
        let body = b.subdata(in: 78..<b.count)
        let rPub = recipient.publicKeyRaw
        let z1 = try recipient.sharedSecret(with: ePub)
        let z2 = try recipient.sharedSecret(with: senderRaw)
        let key = derive(ePub: ePub, sPub: senderRaw, rPub: rPub, ikm: z1 + z2)
        do {
            let sealed = try AES.GCM.SealedBox(nonce: AES.GCM.Nonce(data: nonce), ciphertext: body.prefix(body.count - 16),
                                               tag: body.suffix(16))
            return try AES.GCM.open(sealed, using: key, authenticating: sealAAD + senderRaw + rPub)
        } catch {
            throw LinkError.boxDoesNotOpen
        }
    }

    public static func sealJSON(_ object: [String: Any], from sender: LinkAgreementKey, to recipientRaw: Data) throws -> String {
        b64u(try seal(try jsonData(object), from: sender, to: recipientRaw))
    }

    public static func openJSON(_ box: String, by recipient: LinkAgreementKey, from senderRaw: Data) throws -> [String: Any] {
        let plain = try open(try unb64u(box), by: recipient, from: senderRaw)
        // PROTOCOL.md 5.3: a body piece as plain bytes: 0x00, the request's id in 4 bytes, the piece.
        if plain.first == 0, plain.count >= 5 {
            let id = plain.dropFirst().prefix(4).reduce(0) { $0 << 8 | Int($1) }
            return ["op": "chunk", "id": id, "bytes": Data(plain.dropFirst(5))]
        }
        return try jsonObject(plain)
    }

    static func derive(ePub: Data, sPub: Data, rPub: Data, ikm: Data) -> SymmetricKey {
        let salt = Data(SHA256.hash(data: ePub + sPub + rPub))
        return HKDF<SHA256>.deriveKey(inputKeyMaterial: SymmetricKey(data: ikm), salt: salt, info: sealInfo, outputByteCount: 32)
    }
}

/// Signed document {"c": b64u(json), "s": b64u(sig)}: verify the bytes, then parse, never re-serialise.
public struct SignedDoc: Codable, Equatable {
    public let c: String
    public let s: String

    public init(c: String, s: String) { self.c = c; self.s = s }

    public init(_ dict: [String: Any]) throws {
        guard let c = dict["c"] as? String, let s = dict["s"] as? String else { throw LinkError.badDocument }
        self.init(c: c, s: s)
    }

    public var dict: [String: Any] { ["c": c, "s": s] }

    public func read(signer: Data) throws -> [String: Any] {
        let raw = try unb64u(c), sig = try unb64u(s)
        guard verifySignature(publicKey: signer, message: raw, signature: sig) else { throw LinkError.badSignature }
        return try jsonObject(raw)
    }
}

/// Device certificate signed by the Base (PROTOCOL.md 2.5).
public struct DeviceCert: Equatable {
    public let doc: SignedDoc
    public let host: String
    public let dev: String
    public let spub: Data
    public let kpub: Data
    public let name: String
    public let model: String
    public let role: String
    public let iat: Int

    /// Verifies with the host pub and checks it belongs to that host.
    public init(doc: SignedDoc, hostPub: Data) throws {
        let body = try doc.read(signer: hostPub)
        guard (body["v"] as? Int) == 1, let host = body["host"] as? String, let dev = body["dev"] as? String,
              let spub = body["spub"] as? String, let kpub = body["kpub"] as? String else {
            throw LinkError.badCertificate("missing fields")
        }
        guard host == keyId(hostPub) else { throw LinkError.badCertificate("other host") }
        self.doc = doc
        self.host = host
        self.dev = dev
        self.spub = try unb64u(spub)
        self.kpub = try unb64u(kpub)
        guard keyId(self.spub) == dev else { throw LinkError.badCertificate("device id does not match its key") }
        name = body["name"] as? String ?? ""
        model = body["model"] as? String ?? ""
        role = body["role"] as? String ?? "owner"
        iat = body["iat"] as? Int ?? 0
    }
}
