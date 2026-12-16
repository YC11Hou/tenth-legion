// SPDX-License-Identifier: MIT
import CryptoKit
import Foundation

public enum LinkError: Error, Equatable, CustomStringConvertible {
    case badEncoding
    case badKey
    case badBox
    case boxDoesNotOpen
    case badPayload
    case badDocument
    case badSignature
    case badPairURL(String)
    case pairExpired
    case pairRefused(String)
    case badCertificate(String)
    case keychain(Int32)
    case notConnected
    case notPaired
    case timeout
    case closed(Int)
    case tooLarge

    public var description: String {
        switch self {
        case .badEncoding: return "bad encoding"
        case .badKey: return "bad public key"
        case .badBox: return "bad box"
        case .boxDoesNotOpen: return "box does not open"
        case .badPayload: return "bad payload"
        case .badDocument: return "bad document"
        case .badSignature: return "bad signature"
        case .badPairURL(let why): return "bad pairing link: \(why)"
        case .pairExpired: return "pairing link expired"
        case .pairRefused(let why): return "pairing refused: \(why)"
        case .badCertificate(let why): return "bad certificate: \(why)"
        case .keychain(let status): return "keychain error \(status)"
        case .notConnected: return "not connected to the relay"
        case .notPaired: return "not paired"
        case .timeout: return "timed out"
        case .closed(let code): return "socket closed (\(code))"
        case .tooLarge: return "request body too large"
        }
    }
}

/// base64url without padding (PROTOCOL.md 1.1).
public func b64u(_ data: Data) -> String {
    data.base64EncodedString().replacingOccurrences(of: "+", with: "-").replacingOccurrences(of: "/", with: "_")
        .replacingOccurrences(of: "=", with: "")
}

public func unb64u(_ text: String) throws -> Data {
    var s = text.replacingOccurrences(of: "-", with: "+").replacingOccurrences(of: "_", with: "/")
    s += String(repeating: "=", count: (4 - s.count % 4) % 4)
    guard let data = Data(base64Encoded: s) else { throw LinkError.badEncoding }
    return data
}

public func hexString(_ data: Data) -> String { data.map { String(format: "%02x", $0) }.joined() }

/// Host / device id: lower-case base32 of the first 10 bytes of SHA-256(pub), 16 chars (PROTOCOL.md 1.2).
public func keyId(_ rawPub: Data) -> String {
    let alphabet = Array("abcdefghijklmnopqrstuvwxyz234567")
    let bytes = Array(SHA256.hash(data: rawPub)).prefix(10)
    var out = "", buffer = 0, bits = 0
    for byte in bytes {
        buffer = (buffer << 8) | Int(byte)
        bits += 8
        while bits >= 5 {
            out.append(alphabet[(buffer >> (bits - 5)) & 31])
            bits -= 5
        }
    }
    return out
}

/// Compact JSON for payloads; keys sorted so equal dicts give equal bytes.
public func jsonData(_ object: Any) throws -> Data {
    guard JSONSerialization.isValidJSONObject(object) else { throw LinkError.badPayload }
    return try JSONSerialization.data(withJSONObject: object, options: [.sortedKeys, .withoutEscapingSlashes])
}

public func jsonObject(_ data: Data) throws -> [String: Any] {
    guard let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else { throw LinkError.badPayload }
    return obj
}
