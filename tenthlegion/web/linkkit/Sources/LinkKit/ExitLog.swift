// SPDX-License-Identifier: MIT
import Foundation
#if canImport(Darwin)
import Darwin
import MachO
#endif

/// How the last run ended: a run record (start, every
/// foreground / background switch, the bundle path) and a crash file the signal / exception handlers write. `begin` on
/// the next launch turns anything unclean into a report kept on disk until the Base took it (/api/client/crash,
/// tenthlegion/web/crashlog.py). Kinds: crash, reinstalled, exit-fg, exit-bg (plus metrickit, added by the app).
public final class ExitLog: @unchecked Sendable {
    public static let shared = ExitLog()

    public let dir: URL
    private let lock = NSLock()
    private var run: [String: Any] = [:]
    private var runFile: URL { dir.appendingPathComponent("run.json") }
    private var crashFile: URL { dir.appendingPathComponent("crash.txt") }
    private var reportDir: URL { dir.appendingPathComponent("reports", isDirectory: true) }

    public init(dir: URL? = nil) {
        let base = dir ?? FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("tenthlegion-exit", isDirectory: true)
        self.dir = base
        try? FileManager.default.createDirectory(at: base.appendingPathComponent("reports", isDirectory: true),
                                                 withIntermediateDirectories: true)
    }

    /// Reads how the previous run ended, files a report for anything unclean, starts this run's record and, unless
    /// `handlers` is false (tests), installs the crash handlers. Returns the reports filed now.
    @discardableResult
    public func begin(app: String, os: String, model: String, bundle: String, foreground: Bool, handlers: Bool = true,
                      now: Date = Date()) -> [[String: Any]] {
        let prev = (try? Data(contentsOf: runFile)).flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
        let crash = (try? String(contentsOf: crashFile, encoding: .utf8)).flatMap { $0.isEmpty ? nil : $0 }
        var filed: [[String: Any]] = []
        if crash != nil || (prev != nil && prev?["state"] as? String != "term") {
            var rep: [String: Any] = ["app": prev?["app"] ?? app, "os": prev?["os"] ?? os, "model": model,
                                      "detected": now.timeIntervalSince1970, "now_app": app]
            if let prev { rep["run"] = prev }
            if let crash {
                rep.merge(Self.parse(crash)) { $1 }
                rep["kind"] = "crash"
            } else if let was = prev?["bundle"] as? String, was != bundle {
                rep["kind"] = "reinstalled"
            } else {
                rep["kind"] = prev?["state"] as? String == "fg" ? "exit-fg" : "exit-bg"
            }
            add(rep)
            filed.append(rep)
        }
        try? FileManager.default.removeItem(at: crashFile)
        var info: [String: Any] = ["app": app, "os": os, "bundle": bundle, "pid": Int(getpid()),
                                   "start": now.timeIntervalSince1970, "last": now.timeIntervalSince1970,
                                   "state": foreground ? "fg" : "bg", "events": [[now.timeIntervalSince1970, foreground ? "fg" : "bg"]]]
        #if canImport(Darwin)
        info["slide"] = Int(_dyld_get_image_vmaddr_slide(0))      // to symbolicate a stack with atos on the Mac
        #endif
        lock.withLock { run = info }
        save()
        if handlers { install(path: crashFile.path) }
        return filed
    }

    /// The app came to the front ("fg"), went to the background ("bg") or is being terminated cleanly ("term").
    public func note(_ state: String, now: Date = Date()) {
        lock.withLock {
            guard !run.isEmpty else { return }
            run["state"] = state
            run["last"] = now.timeIntervalSince1970
            var events = run["events"] as? [[Any]] ?? []
            events.append([now.timeIntervalSince1970, state])
            run["events"] = Array(events.suffix(20))
        }
        save()
    }

    /// Files one more report (e.g. a MetricKit diagnostic) to send.
    public func add(_ report: [String: Any]) {
        guard let data = try? JSONSerialization.data(withJSONObject: report) else { return }
        let name = String(format: "%.3f-%@.json", Date().timeIntervalSince1970, (report["kind"] as? String) ?? "report")
        try? data.write(to: reportDir.appendingPathComponent(name), options: .atomic)
    }

    /// Reports not yet taken by the Base, oldest first.
    public func reports() -> [(url: URL, body: [String: Any])] {
        let files = (try? FileManager.default.contentsOfDirectory(at: reportDir, includingPropertiesForKeys: nil)) ?? []
        return files.filter { $0.pathExtension == "json" }.sorted { $0.lastPathComponent < $1.lastPathComponent }.compactMap { f in
            guard let d = try? Data(contentsOf: f), let o = try? JSONSerialization.jsonObject(with: d) as? [String: Any] else {
                try? FileManager.default.removeItem(at: f)
                return nil
            }
            return (f, o)
        }
    }

    /// The Base stored it: forget it here.
    public func delivered(_ url: URL) { try? FileManager.default.removeItem(at: url) }

    private func save() {
        let snapshot = lock.withLock { run }
        guard let data = try? JSONSerialization.data(withJSONObject: snapshot) else { return }
        try? data.write(to: runFile, options: .atomic)
    }

    /// The crash file's lines: `EXC <name>`, `REASON <text>`, `SIG <n>`, then stack lines.
    static func parse(_ text: String) -> [String: Any] {
        var out: [String: Any] = [:], stack: [String] = [], exc: [String: String] = [:]
        for line in text.split(separator: "\n", omittingEmptySubsequences: true).map(String.init) {
            if line.hasPrefix("EXC ") { exc["name"] = String(line.dropFirst(4)) }
            else if line.hasPrefix("REASON ") { exc["reason"] = String(line.dropFirst(7).prefix(1000)) }
            else if line.hasPrefix("SIG ") { out["signal"] = signalName(Int32(line.dropFirst(4).trimmingCharacters(in: .whitespaces)) ?? 0) }
            else if stack.count < 200 { stack.append(line) }
        }
        if !exc.isEmpty { out["exception"] = exc }
        out["stack"] = stack
        return out
    }

    static func signalName(_ sig: Int32) -> String {
        [SIGABRT: "SIGABRT", SIGSEGV: "SIGSEGV", SIGBUS: "SIGBUS", SIGILL: "SIGILL", SIGTRAP: "SIGTRAP", SIGFPE: "SIGFPE"][sig] ?? "SIG\(sig)"
    }

    private func install(path: String) {
        crashPathC = strdup(path)
        crashFrames = UnsafeMutablePointer<UnsafeMutableRawPointer?>.allocate(capacity: 128)
        NSSetUncaughtExceptionHandler(exitLogException)
        for sig in [SIGABRT, SIGSEGV, SIGBUS, SIGILL, SIGTRAP, SIGFPE] { signal(sig, exitLogSignal) }
    }
}

// Signal context: only async-signal-safe calls (open / write / backtrace_symbols_fd / close), no allocation.
nonisolated(unsafe) private var crashPathC: UnsafeMutablePointer<CChar>?
nonisolated(unsafe) private var crashFrames: UnsafeMutablePointer<UnsafeMutableRawPointer?>?

private func exitLogSignal(_ sig: Int32) {
    if let path = crashPathC, let frames = crashFrames {
        let fd = open(path, O_WRONLY | O_CREAT | O_APPEND, 0o644)
        if fd >= 0 {
            var head: (CChar, CChar, CChar, CChar, CChar, CChar, CChar) = (83, 73, 71, 32, 48 + CChar(sig / 10 % 10), 48 + CChar(sig % 10), 10)
            withUnsafeBytes(of: &head) { _ = write(fd, $0.baseAddress, 7) }      // "SIG nn\n"
            let n = backtrace(frames, 128)
            backtrace_symbols_fd(frames, n, fd)
            close(fd)
        }
    }
    signal(sig, SIG_DFL)          // let the system crash it too, so the phone keeps its own.ips report
    raise(sig)
}

private func exitLogException(_ e: NSException) {
    guard let path = crashPathC else { return }
    let text = "EXC \(e.name.rawValue)\nREASON \((e.reason ?? "").replacingOccurrences(of: "\n", with: " "))\n"
        + e.callStackSymbols.joined(separator: "\n") + "\n"
    if let h = FileHandle(forWritingAtPath: String(cString: path)) ?? {
        FileManager.default.createFile(atPath: String(cString: path), contents: nil)
        return FileHandle(forWritingAtPath: String(cString: path))
    }() {
        h.seekToEndOfFile()
        h.write(Data(text.utf8))
        h.closeFile()
    }
}
