// SPDX-License-Identifier: MIT
// TenthLegionNotify: opens the sealed `e` box of a push (PROTOCOL.md 6.2) with this device's key from the shared keychain,
// so APNs and the relay only ever carry ciphertext; host_offline / host_back get the time in the phone's zone.
import UserNotifications

final class NotificationService: UNNotificationServiceExtension {
    private var deliver: ((UNNotificationContent) -> Void)?
    private var content: UNMutableNotificationContent?

    override func didReceive(_ request: UNNotificationRequest, withContentHandler handler: @escaping (UNNotificationContent) -> Void) {
        let content = (request.content.mutableCopy() as? UNMutableNotificationContent) ?? UNMutableNotificationContent()
        self.content = content
        deliver = handler
        let info = request.content.userInfo
        Notice.word(content, info, opened: (info["e"] as? String).flatMap(Self.open))
        handler(content)
        deliver = nil
    }

    // Out of time: show the generic text the push already carries.
    override func serviceExtensionTimeWillExpire() {
        if let deliver, let content { deliver(content) }
        deliver = nil
    }

    static func open(_ box: String) -> [String: Any]? {
        let store = LinkApp.makeStore()
        guard let pairing = LinkPairing.load(store: store),
              let key = try? DeviceIdentity.loadAgreement(store: store) else { return nil }
        return try? SealedBox.openJSON(box, by: key, from: pairing.hostPubRaw)
    }
}
