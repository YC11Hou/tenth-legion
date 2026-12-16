// SPDX-License-Identifier: MIT
// Crash and abnormal-exit reports to the Base:
// ExitLog (LinkKit) keeps the run record and the crash handlers' file, MetricKit adds Apple's own crash / hang
// diagnostics, and every report waits on the phone until the Mac stored it (POST /api/client/crash → tenthlegion/web/crashlog.py;
// read back with `python3 tenthlegion/web/crashlog.py list`). Sent through the relay when it is up, else the Funnel origin.
import MetricKit
import UIKit

final class CrashReporter: NSObject, MXMetricManagerSubscriber {
    static let shared = CrashReporter()
    private var sending = false

    /// First thing at launch: files the last run's report, starts this run's record and the handlers.
    func start() {
        let info = Bundle.main.infoDictionary ?? [:]
        let app = "\(info["CFBundleShortVersionString"] as? String ?? "?") (\(info["CFBundleVersion"] as? String ?? "?"))"
        ExitLog.shared.begin(app: app, os: "iOS \(UIDevice.current.systemVersion)", model: Self.model(),
                             bundle: Bundle.main.bundlePath, foreground: UIApplication.shared.applicationState != .background)
        MXMetricManager.shared.add(self)
        NotificationCenter.default.addObserver(forName: .linkState, object: nil, queue: .main) { [weak self] _ in
            if LinkHub.shared.state == .online { self?.flush() }
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 4) { [weak self] in self?.flush() }
        #if DEBUG
        // Debug builds only: `-TenthLegionCrashTest trap|exc` crashes on purpose, so the next launch's report can be read
        // back on the Base end to end (simulator, tests/32-link 16).
        switch UserDefaults.standard.string(forKey: "TenthLegionCrashTest") {
        case "trap": DispatchQueue.main.asyncAfter(deadline: .now() + 1) { let none: Int? = nil; print(none!) }
        case "exc": DispatchQueue.main.asyncAfter(deadline: .now() + 1) { _ = NSArray().object(at: 3) }
        default: break
        }
        #endif
    }

    func didReceive(_ payloads: [MXDiagnosticPayload]) {
        for p in payloads {
            let crashes = (p.crashDiagnostics ?? []).map { d in
                [d.exceptionType?.stringValue, d.signal?.stringValue, d.terminationReason].compactMap { $0 }.joined(separator: " ")
            }
            let hangs = (p.hangDiagnostics ?? []).map { "hang \($0.hangDuration)" }
            let json = (try? JSONSerialization.jsonObject(with: p.jsonRepresentation())) ?? [:]
            ExitLog.shared.add(["kind": "metrickit", "summary": (crashes + hangs).joined(separator: "; "), "metrickit": json,
                                "model": Self.model(), "detected": Date().timeIntervalSince1970,
                                "run": ["last": p.timeStampEnd.timeIntervalSince1970]])
        }
        DispatchQueue.main.async { self.flush() }
    }

    /// Sends every waiting report, oldest first; one that fails stays for the next try.
    func flush() {
        guard !sending else { return }
        let pending = ExitLog.shared.reports()
        guard !pending.isEmpty else { return }
        sending = true
        Task { @MainActor in
            for (url, body) in pending {
                guard await self.post(body) else { break }
                ExitLog.shared.delivered(url)
            }
            self.sending = false
        }
    }

    @MainActor
    private func post(_ body: [String: Any]) async -> Bool {
        guard let data = try? JSONSerialization.data(withJSONObject: body) else { return true }     // unsendable: drop
        if LinkHub.shared.state == .online, let mux = LinkHub.shared.mux {
            var req = URLRequest(url: URL(string: "tenthlegion://app/api/client/crash")!)
            req.httpMethod = "POST"
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = data
            var status = 0
            do {
                for try await event in mux.start(req).events { if case .head(let s, _) = event { status = s } }
            } catch { return false }
            return status == 200
        }
        let info = Bundle.main.infoDictionary ?? [:]
        var raw = info["TenthLegionOrigin"] as? String ?? "", session = info["TenthLegionSession"] as? String ?? ""
        #if DEBUG
        if let o = UserDefaults.standard.string(forKey: "TenthLegionSimOrigin") { raw = o; session = UserDefaults.standard.string(forKey: "TenthLegionSimSession") ?? "" }
        #endif
        guard raw.hasPrefix("http"), let full = URL(string: raw), !session.isEmpty,
              let origin = URL(string: "/", relativeTo: full)?.absoluteURL else { return false }
        var req = URLRequest(url: origin.appendingPathComponent("api/client/crash"), timeoutInterval: 20)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.setValue("jv_session=\(session)", forHTTPHeaderField: "Cookie")
        req.httpBody = data
        guard let (_, resp) = try? await URLSession.shared.data(for: req) else { return false }
        return (resp as? HTTPURLResponse)?.statusCode == 200
    }

    static func model() -> String {
        var sys = utsname()
        uname(&sys)
        return withUnsafeBytes(of: &sys.machine) { String(decoding: $0.prefix { $0 != 0 }, as: UTF8.self) }
    }
}
