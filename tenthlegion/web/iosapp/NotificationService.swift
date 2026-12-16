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
        switch info["k"] as? String {
        case "host_offline":
            let since = (info["since"] as? Double).map { Date(timeIntervalSince1970: $0 / 1000) }
            content.body = since.map { L("native.notify.offlineSince", ["since": LinkApp.sinceLabel($0)]) } ?? L("native.notify.offline")
        case "host_back":
            content.body = L("native.notify.back")
        default:
            if let box = info["e"] as? String, let opened = Self.open(box) {
                if let title = opened["title"] as? String, !title.isEmpty { content.title = title }
                if let body = opened["body"] as? String, !body.isEmpty { content.body = body }
            }
        }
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
