// LinkClient.swift: the Base manager's view of the local link daemon (tenthlegion/link) over its control socket,
// one JSON line per request and per reply (tenthlegion/link/PROTOCOL.md 4, dev/plan/2026-12-07-tenthlegion-app-design.md 7.2).
import Cocoa
import CoreImage

struct PendingPair {
    let sid: String, name: String, model: String, code: String, ts: Double
}

struct LinkDevice {
    let dev: String, name: String, model: String, role: String
    let paired: Double, lastSeen: Double?, online: Bool, push: Bool, app: String?
}

struct LinkState {
    var up = false                 // false: the socket is missing or does not answer (daemon not running)
    var relay = "off"
    var online: [String] = []
    var pending: [PendingPair] = []
    var pairURL: String?
    var pairExpires: Double?
    var devices: [LinkDevice] = []
    var error: String?

    var relayText: String {
        switch relay { case "connected": return L("native.relay.connected"); case "connecting": return L("native.relay.connecting"); default: return L("native.relay.off") }
    }
}

enum LinkClient {
    // TENTHLEGION_LINK_SOCK (tests) > Info.plist TenthLegionLinkSock > <TenthLegionHome>/tenthlegion/state/link/link.sock
    static let path: String = {
        if let p = ProcessInfo.processInfo.environment["TENTHLEGION_LINK_SOCK"], !p.isEmpty { return p }
        if let p = Bundle.main.infoDictionary?["TenthLegionLinkSock"] as? String, !p.isEmpty { return p }
        let home = Bundle.main.infoDictionary?["TenthLegionHome"] as? String ?? ""
        return home + "/tenthlegion/state/link/link.sock"
    }()

    // One request, one reply line; nil when the daemon cannot be reached. Blocking: call off the main thread.
    static func call(_ req: [String: Any]) -> [String: Any]? {
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else { return nil }
        defer { close(fd) }
        var tv = timeval(tv_sec: 3, tv_usec: 0)
        var one: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))
        setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, socklen_t(MemoryLayout<Int32>.size))
        var addr = sockaddr_un()
        addr.sun_family = sa_family_t(AF_UNIX)
        let bytes = Array(path.utf8)
        guard bytes.count < MemoryLayout.size(ofValue: addr.sun_path) else { return nil }
        withUnsafeMutableBytes(of: &addr.sun_path) { buf in
            buf.copyBytes(from: bytes)
            buf[bytes.count] = 0
        }
        addr.sun_len = UInt8(MemoryLayout<sockaddr_un>.size)
        let rc = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { connect(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size)) }
        }
        guard rc == 0, var out = try? JSONSerialization.data(withJSONObject: req) else { return nil }
        out.append(10)
        let sent = out.withUnsafeBytes { write(fd, $0.baseAddress, out.count) }
        guard sent == out.count else { return nil }
        var reply = Data()
        var chunk = [UInt8](repeating: 0, count: 4096)
        while !reply.contains(10) {
            let n = read(fd, &chunk, chunk.count)
            if n <= 0 { break }
            reply.append(contentsOf: chunk[0..<n])
        }
        if let nl = reply.firstIndex(of: 10) { reply = reply.prefix(upTo: nl) }
        return (try? JSONSerialization.jsonObject(with: reply)) as? [String: Any]
    }

    // status + devices (and a live pair URL when `wantPair`), folded into one state.
    static func fetch(wantPair: Bool) -> LinkState {
        var s = LinkState()
        guard let st = call(["cmd": "status"]) else { return s }
        s.up = true
        guard st["ok"] as? Bool == true else { s.error = st["error"] as? String ?? L("native.base.errorPlain"); return s }
        s.relay = st["relay_state"] as? String ?? "off"
        s.online = st["devices_online"] as? [String] ?? []
        s.pending = (st["pending"] as? [[String: Any]] ?? []).map {
            PendingPair(sid: str($0["sid"]), name: str($0["name"]), model: str($0["model"]), code: str($0["code"]),
                        ts: num($0["ts"]) ?? 0)
        }
        if let p = st["pair"] as? [String: Any] { s.pairURL = p["url"] as? String; s.pairExpires = num(p["expires"]) }
        if wantPair, s.pairURL == nil || (s.pairExpires ?? 0) <= Date().timeIntervalSince1970,
           let p = call(["cmd": "pair"]), p["ok"] as? Bool == true {
            s.pairURL = p["url"] as? String
            s.pairExpires = num(p["expires"])
        }
        if let d = call(["cmd": "devices"]), d["ok"] as? Bool == true {
            s.devices = (d["devices"] as? [[String: Any]] ?? []).map {
                LinkDevice(dev: str($0["dev"]), name: str($0["name"]), model: str($0["model"]), role: str($0["role"]),
                           paired: num($0["paired"]) ?? 0, lastSeen: num($0["last_seen"]),
                           online: $0["online"] as? Bool ?? false, push: $0["push"] as? Bool ?? false,
                           app: $0["app"] as? String)
            }
        }
        return s
    }

    // approve / deny / revoke: nil on success, else the reason to show.
    static func act(_ req: [String: Any]) -> String? {
        guard let r = call(req) else { return L("native.base.down") }
        return r["ok"] as? Bool == true ? nil : (r["error"] as? String ?? L("native.base.failedPlain"))
    }

    private static func str(_ v: Any?) -> String { v as? String ?? "" }
    private static func num(_ v: Any?) -> Double? { (v as? NSNumber)?.doubleValue }
}

// the user's local zone (tenthlegion/config.local.json `timezone`, as tenthlegion/core/localtz.py reads it), else the system one.
enum LocalClock {
    static let zone: TimeZone = {
        let home = Bundle.main.infoDictionary?["TenthLegionHome"] as? String ?? ""
        if let d = FileManager.default.contents(atPath: home + "/tenthlegion/config.local.json"),
           let j = (try? JSONSerialization.jsonObject(with: d)) as? [String: Any],
           let n = j["timezone"] as? String, let z = TimeZone(identifier: n) { return z }
        return .current
    }()

    // ""
    static func stamp(_ t: Double) -> String {
        let f = DateFormatter()
        f.timeZone = zone
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = "M/d HH:mm"
        let d = Date(timeIntervalSince1970: t)
        return f.string(from: d) + " " + abbr(d)
    }

    // Same labels as localtz.abbr: a fixed map, else the first locale that names the zone, else GMT±H.
    static func abbr(_ d: Date) -> String {
        let fixed = ["Asia/Singapore": "SGT", "Asia/Shanghai": "CST", "Asia/Hong_Kong": "HKT", "Asia/Taipei": "CST"]
        if let a = fixed[zone.identifier] { return a }
        let f = DateFormatter()
        f.timeZone = zone
        f.dateFormat = "zzz"
        for l in ["en_US", "en_GB", "en_AU", "en_SG"] {
            f.locale = Locale(identifier: l)
            let a = f.string(from: d)
            if !a.hasPrefix("GMT") { return a }
        }
        return zone.abbreviation(for: d) ?? ""
    }
}

enum QRCode {
    // A crisp QR: integer module scaling to about `side` points at the screen's backing scale, no interpolation.
    static func image(_ text: String, side: CGFloat) -> NSImage? {
        guard let f = CIFilter(name: "CIQRCodeGenerator") else { return nil }
        f.setValue(Data(text.utf8), forKey: "inputMessage")
        f.setValue("M", forKey: "inputCorrectionLevel")
        guard let raw = f.outputImage else { return nil }
        let px = side * (NSScreen.main?.backingScaleFactor ?? 2)
        let k = max(1, floor(px / raw.extent.width))
        let big = raw.transformed(by: CGAffineTransform(scaleX: k, y: k))
        guard let cg = CIContext(options: [.useSoftwareRenderer: false]).createCGImage(big, from: big.extent) else { return nil }
        let scale = px / side
        return NSImage(cgImage: cg, size: NSSize(width: big.extent.width / scale, height: big.extent.height / scale))
    }
}
