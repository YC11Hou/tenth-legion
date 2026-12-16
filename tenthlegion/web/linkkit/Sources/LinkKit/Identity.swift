// SPDX-License-Identifier: MIT
import CryptoKit
import Foundation
#if canImport(Security)
import Security
#endif

/// Where keys and the pairing record live: the keychain on devices, memory in tests, files for the probe.
public protocol LinkStore: AnyObject {
    func get(_ account: String) throws -> Data?
    func set(_ account: String, _ data: Data) throws
    func delete(_ account: String) throws
}

public final class MemoryStore: LinkStore {
    private var items: [String: Data] = [:]
    private let lock = NSLock()
    public init() {}
    public func get(_ account: String) throws -> Data? { lock.lock(); defer { lock.unlock() }; return items[account] }
    public func set(_ account: String, _ data: Data) throws { lock.lock(); items[account] = data; lock.unlock() }
    public func delete(_ account: String) throws { lock.lock(); items[account] = nil; lock.unlock() }
}

/// One file per item in a private folder (0600); for the command-line probe and keychain-less test builds.
public final class FileStore: LinkStore {
    public let folder: URL
    public init(folder: URL) throws {
        self.folder = folder
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true,
                                                attributes: [.posixPermissions: 0o700])
    }
    private func url(_ account: String) -> URL { folder.appendingPathComponent(account) }
    public func get(_ account: String) throws -> Data? { try? Data(contentsOf: url(account)) }
    public func set(_ account: String, _ data: Data) throws {
        try data.write(to: url(account), options: .atomic)
        try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: url(account).path)
    }
    public func delete(_ account: String) throws { try? FileManager.default.removeItem(at: url(account)) }
}

#if canImport(Security)
/// Generic-password items, this device only, readable after first unlock (the notification extension runs locked).
/// With an access group the app and its extension share items; a build without that entitlement falls back to none.
public final class KeychainStore: LinkStore {
    public let service: String
    public private(set) var accessGroup: String?

    public init(service: String = "tenthlegion.link", accessGroup: String? = nil) {
        self.service = service
        self.accessGroup = (accessGroup?.isEmpty ?? true) || accessGroup!.hasPrefix(".") || accessGroup!.contains("$(")
            ? nil : accessGroup
    }

    private func query(_ account: String) -> [String: Any] {
        var q: [String: Any] = [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: service,
                                kSecAttrAccount as String: account]
        if let group = accessGroup { q[kSecAttrAccessGroup as String] = group }
        #if os(macOS)
        if accessGroup != nil { q[kSecUseDataProtectionKeychain as String] = true }
        #endif
        return q
    }

    private func run<T>(_ body: () -> (OSStatus, T)) throws -> (OSStatus, T) {
        var result = body()
        if result.0 == errSecMissingEntitlement, accessGroup != nil {
            accessGroup = nil
            result = body()
        }
        return result
    }

    public func get(_ account: String) throws -> Data? {
        let (status, data): (OSStatus, Data?) = try run {
            var q = query(account)
            q[kSecReturnData as String] = true
            q[kSecMatchLimit as String] = kSecMatchLimitOne
            var out: CFTypeRef?
            let status = SecItemCopyMatching(q as CFDictionary, &out)
            return (status, out as? Data)
        }
        if status == errSecItemNotFound { return nil }
        guard status == errSecSuccess else { throw LinkError.keychain(status) }
        return data
    }

    public func set(_ account: String, _ data: Data) throws {
        let (status, _): (OSStatus, Void) = try run {
            SecItemDelete(query(account) as CFDictionary)
            var q = query(account)
            q[kSecValueData as String] = data
            q[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
            return (SecItemAdd(q as CFDictionary, nil), ())
        }
        guard status == errSecSuccess else { throw LinkError.keychain(status) }
    }

    public func delete(_ account: String) throws {
        let (status, _): (OSStatus, Void) = try run { (SecItemDelete(query(account) as CFDictionary), ()) }
        guard status == errSecSuccess || status == errSecItemNotFound else { throw LinkError.keychain(status) }
    }
}
#endif

/// The device's two keys (PROTOCOL.md 2.2): signing (spub, device id) and key agreement (kpub, seals).
public struct DeviceIdentity {
    public let signing: LinkSigningKey
    public let agreement: LinkAgreementKey
    public let inSecureEnclave: Bool

    public var spub: Data { signing.publicKeyRaw }
    public var kpub: Data { agreement.publicKeyRaw }
    public var deviceId: String { keyId(spub) }

    public init(signing: LinkSigningKey, agreement: LinkAgreementKey, inSecureEnclave: Bool = false) {
        self.signing = signing
        self.agreement = agreement
        self.inSecureEnclave = inSecureEnclave
    }

    /// Fresh software keys held only in memory (tests).
    public static func ephemeral() -> DeviceIdentity {
        DeviceIdentity(signing: P256.Signing.PrivateKey(), agreement: P256.KeyAgreement.PrivateKey())
    }

    static let signAccount = "link.key.sign"
    static let agreeAccount = "link.key.agree"
    // Stored item = kind byte + key bytes: 1 = software raw scalar, 2 = Secure Enclave dataRepresentation.
    static let software: UInt8 = 1
    static let enclave: UInt8 = 2

    /// Loads the stored keys, or makes them (Secure Enclave when the device has one) and stores them.
    public static func loadOrCreate(store: LinkStore, preferSecureEnclave: Bool = true) throws -> DeviceIdentity {
        if let found = try load(store: store) { return found }
        #if !os(Linux)
        if preferSecureEnclave && SecureEnclave.isAvailable {
            let s = try SecureEnclave.P256.Signing.PrivateKey()
            let k = try SecureEnclave.P256.KeyAgreement.PrivateKey()
            try store.set(signAccount, Data([enclave]) + s.dataRepresentation)
            try store.set(agreeAccount, Data([enclave]) + k.dataRepresentation)
            return DeviceIdentity(signing: s, agreement: k, inSecureEnclave: true)
        }
        #endif
        let s = P256.Signing.PrivateKey(), k = P256.KeyAgreement.PrivateKey()
        try store.set(signAccount, Data([software]) + s.rawRepresentation)
        try store.set(agreeAccount, Data([software]) + k.rawRepresentation)
        return DeviceIdentity(signing: s, agreement: k)
    }

    public static func load(store: LinkStore) throws -> DeviceIdentity? {
        guard let s = try store.get(signAccount), let k = try store.get(agreeAccount), let sk = s.first, let kk = k.first else {
            return nil
        }
        let sBody = s.dropFirst(), kBody = k.dropFirst()
        if sk == enclave && kk == enclave {
            #if !os(Linux)
            return DeviceIdentity(signing: try SecureEnclave.P256.Signing.PrivateKey(dataRepresentation: sBody),
                                  agreement: try SecureEnclave.P256.KeyAgreement.PrivateKey(dataRepresentation: kBody),
                                  inSecureEnclave: true)
            #endif
        }
        return DeviceIdentity(signing: try P256.Signing.PrivateKey(rawRepresentation: sBody),
                              agreement: try P256.KeyAgreement.PrivateKey(rawRepresentation: kBody))
    }

    /// Only the agreement key: what the notification extension needs to open a push box.
    public static func loadAgreement(store: LinkStore) throws -> LinkAgreementKey? {
        guard let k = try store.get(agreeAccount), let kind = k.first else { return nil }
        #if !os(Linux)
        if kind == enclave { return try SecureEnclave.P256.KeyAgreement.PrivateKey(dataRepresentation: k.dropFirst()) }
        #endif
        return try P256.KeyAgreement.PrivateKey(rawRepresentation: k.dropFirst())
    }

    public static func wipe(store: LinkStore) {
        try? store.delete(signAccount)
        try? store.delete(agreeAccount)
    }

    public func signChallenge(hostId: String, nonce: String) throws -> Data {
        try signing.sign(relayChallengeMessage(role: "device", hostId: hostId, nonce: nonce))
    }
}
