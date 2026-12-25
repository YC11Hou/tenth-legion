// SPDX-License-Identifier: MIT
// The app's own notifications without APNs. In the background the app stays
// running on a silent, mixed audio session (UIBackgroundModes `audio`), so the relay socket lives on and the Base hands
// each new message over (`notify`, PROTOCOL.md 6.1); the app shows it as a local notification and answers `notified`.
// Only builds with JVKeepAlive (build.sh: the free-signed dev build and the simulator) do any of this; with a push token
// it is off, and an App Store / TestFlight build never carries the audio mode (App Review 2.5.4).
import AVFoundation
import BackgroundTasks
import UIKit
import UserNotifications
import WebKit

final class KeepAlive {
    static let shared = KeepAlive()
    static let allowed = LinkApp.info["JVKeepAlive"] as? String == "1"
    static let refreshID = (Bundle.main.bundleIdentifier ?? "tenthlegion") + ".refresh"
    static let pingEvery: TimeInterval = 120
    private static let offKey = "tenthlegion.keepalive.off"
    private static let grace: TimeInterval = 20         // requests under way when he leaves may still finish
    private static let tickEvery: TimeInterval = 60, reportEvery: TimeInterval = 600

    private(set) var on = false
    private(set) var since: Date?                       // when the app went to the background
    private var player: AVAudioPlayer?
    private var timer: DispatchSourceTimer?
    private var reported = Date.distantPast
    private var lost = 0                                // times the silent audio had stopped and was started again
    private var task = UIBackgroundTaskIdentifier.invalid
    private var muted: [() -> Void] = []

    private var wanted: Bool {
        Self.allowed && !UserDefaults.standard.bool(forKey: Self.offKey) && LinkHub.shared.isPaired && LinkHub.shared.pushToken == nil
    }

    private init() {
        let center = NotificationCenter.default
        center.addObserver(forName: AVAudioSession.interruptionNotification, object: nil, queue: .main) { [weak self] _ in self?.check() }
        center.addObserver(forName: AVAudioSession.mediaServicesWereResetNotification, object: nil, queue: .main) { [weak self] _ in
            self?.player = nil
            self?.check()
        }
    }

    /// The Base's switch (`keepalive`): off without reinstalling, should the battery cost be too high.
    func set(_ enabled: Bool) {
        UserDefaults.standard.set(!enabled, forKey: Self.offKey)
        if !enabled { stop() }
    }

    // MARK: background / foreground

    func enter(web: WKWebView?) {
        guard Self.allowed, since == nil else { return }
        let began = Date()
        since = began
        UIDevice.current.isBatteryMonitoringEnabled = true
        guard wanted else { return report("enter") }
        schedule()
        on = true
        // The background audio mode must not leave the page's microphone open once he has left the app.
        if let web, web.microphoneCaptureState == .active {
            web.setMicrophoneCaptureState(.muted)
            muted.append { [weak web] in web?.setMicrophoneCaptureState(.active) }
        }
        task = UIApplication.shared.beginBackgroundTask { [weak self] in self?.endTask() }
        let error = play()
        LinkHub.shared.client?.pingEvery = Self.pingEvery
        report("enter", error)
        let t = DispatchSource.makeTimerSource(queue: .main)
        t.schedule(deadline: .now() + Self.tickEvery, repeating: Self.tickEvery, leeway: .seconds(10))
        t.setEventHandler { [weak self] in self?.tick() }
        t.resume()
        timer = t
        DispatchQueue.main.asyncAfter(deadline: .now() + Self.grace) { [weak self] in
            guard let self, self.on, self.since == began else { return }
            LinkHub.shared.park(true)
            self.endTask()
        }
    }

    func leave() {
        guard since != nil else { return }
        report("leave")
        since = nil
        stop()
        muted.forEach { $0() }
        muted = []
    }

    private func stop() {
        guard on else { return }
        on = false
        timer?.cancel()
        timer = nil
        player?.stop()
        player = nil
        let session = AVAudioSession.sharedInstance()
        try? session.setActive(false, options: .notifyOthersOnDeactivation)
        try? session.setCategory(.soloAmbient)
        LinkHub.shared.client?.pingEvery = RelayClient.foregroundPing
        LinkHub.shared.park(false)
        endTask()
    }

    private func endTask() {
        guard task != .invalid else { return }
        UIApplication.shared.endBackgroundTask(task)
        task = .invalid
    }

    private func tick() {
        check()
        if Date().timeIntervalSince(reported) >= Self.reportEvery - 5 { report("tick") }
    }

    /// A call, an alarm or Siri stops the audio; without it iOS suspends the app, so it is started again.
    private func check() {
        guard on, player?.isPlaying != true else { return }
        lost += 1
        if let error = play() { report("audio", error) }
    }

    /// Nil when the silent loop is playing, else why it is not.
    private func play() -> String? {
        do {
            let session = AVAudioSession.sharedInstance()
            try session.setCategory(.playback, options: [.mixWithOthers])      // his music and calls are never touched
            try session.setActive(true)
            if player == nil {
                player = try AVAudioPlayer(data: Self.silence(seconds: 30))
                player?.numberOfLoops = -1
                player?.volume = 0
            }
            return player?.play() == true ? nil : "play refused"
        } catch {
            return "\((error as NSError).domain) \((error as NSError).code)"
        }
    }

    /// A mono 16-bit 8 kHz WAV of zeros.
    static func silence(seconds: Int) -> Data {
        let rate: UInt32 = 8000, bytes = rate * 2 * UInt32(seconds)
        var d = Data()
        func u32(_ v: UInt32) { withUnsafeBytes(of: v.littleEndian) { d.append(contentsOf: $0) } }
        func u16(_ v: UInt16) { withUnsafeBytes(of: v.littleEndian) { d.append(contentsOf: $0) } }
        d.append(Data("RIFF".utf8)); u32(36 + bytes); d.append(Data("WAVEfmt ".utf8)); u32(16)
        u16(1); u16(1); u32(rate); u32(rate * 2); u16(2); u16(16)
        d.append(Data("data".utf8)); u32(bytes); d.append(Data(count: Int(bytes)))
        return d
    }

    // MARK: what it costs and how long it lasts, measured on the phone (state/link/keepalive.jsonl on the Mac)

    func stats() -> [String: Any] {
        let device = UIDevice.current
        var use = rusage()
        getrusage(RUSAGE_SELF, &use)
        let cpu = Double(use.ru_utime.tv_sec + use.ru_stime.tv_sec) + Double(use.ru_utime.tv_usec + use.ru_stime.tv_usec) / 1e6
        return ["bg": since.map { Int(Date().timeIntervalSince($0)) } ?? 0, "bat": Int((device.batteryLevel * 100).rounded()),
                "chg": device.batteryState == .charging || device.batteryState == .full,
                "low": ProcessInfo.processInfo.isLowPowerModeEnabled, "cpu": (cpu * 10).rounded() / 10,
                "locked": !UIApplication.shared.isProtectedDataAvailable, "on": on, "lost": lost, "pid": Int(getpid())]
    }

    private func report(_ what: String, _ error: String? = nil) {
        reported = Date()
        var op = stats()
        op["op"] = "alive"
        op["what"] = what
        op["at"] = Date().timeIntervalSince1970
        if let error { op["err"] = error }
        // Back in front after iOS had suspended the app: its old socket is dead, so this waits for the new one.
        if what == "leave" { return DispatchQueue.main.asyncAfter(deadline: .now() + 5) { LinkHub.shared.send(op) } }
        LinkHub.shared.send(op)
    }

    // MARK: app refresh: iOS may start the app again after it was reclaimed

    static func register() {
        guard allowed else { return }
        BGTaskScheduler.shared.register(forTaskWithIdentifier: refreshID, using: .main) { task in shared.refresh(task) }
    }

    private func schedule() {
        let r = BGAppRefreshTaskRequest(identifier: Self.refreshID)
        r.earliestBeginDate = Date(timeIntervalSinceNow: 15 * 60)
        try? BGTaskScheduler.shared.submit(r)
    }

    private func refresh(_ task: BGTask) {
        schedule()
        var done = false
        let finish = { (ok: Bool) in if !done { done = true; task.setTaskCompleted(success: ok) } }
        task.expirationHandler = { finish(false) }
        guard wanted else { return finish(true) }
        if !on {                                // a fresh process, or one whose audio could not start
            since = nil
            LinkHub.shared.setForeground(false)
            LinkHub.shared.start()
            enter(web: nil)
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 20) { [weak self] in
            self?.report("refresh")
            finish(true)
        }
    }
}

/// A message from the Base as a local notification. The answer says whether iOS really has it: the Base sends its
/// iMessage unless it hears `shown`, so nothing is claimed that Notification Center does not list.
enum LocalNotice {
    private static let countKey = "tenthlegion.notice.badge"

    static func show(_ p: [String: Any], done: @escaping (_ shown: Bool, _ why: String) -> Void) {
        guard let id = p["id"] as? String, let body = p["body"] as? String else { return done(false, "bad notify") }
        // Woken late (the app was suspended): the Base has already sent the iMessage.
        if let until = p["until"] as? Double, Date().timeIntervalSince1970 > until { return done(false, "late") }
        if UIApplication.shared.applicationState == .active { return done(false, "front") }
        let center = UNUserNotificationCenter.current()
        center.getNotificationSettings { s in
            guard s.authorizationStatus == .authorized,
                  s.alertSetting == .enabled || s.lockScreenSetting == .enabled || s.notificationCenterSetting == .enabled else {
                return done(false, "denied")
            }
            let content = UNMutableNotificationContent()
            content.title = p["title"] as? String ?? L("native.notify.title")
            content.body = body
            content.sound = .default
            content.threadIdentifier = p["conv"] as? String ?? "home"
            content.userInfo = ["c": p["conv"] as? String ?? "home", "local": true]
            let n = UserDefaults.standard.integer(forKey: countKey) + 1
            UserDefaults.standard.set(n, forKey: countKey)
            content.badge = NSNumber(value: n)
            center.add(UNNotificationRequest(identifier: id, content: content, trigger: nil)) { error in
                if let error { return done(false, error.localizedDescription) }
                confirm(id, tries: 10, done: done)
            }
        }
    }

    private static func confirm(_ id: String, tries: Int, done: @escaping (Bool, String) -> Void) {
        UNUserNotificationCenter.current().getDeliveredNotifications { list in
            if list.contains(where: { $0.request.identifier == id }) { return done(true, "") }
            guard tries > 0 else { return done(false, "not delivered") }
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) { confirm(id, tries: tries - 1, done: done) }
        }
    }

    /// He opened AI Legion: the badge and what is still in Notification Center are read.
    static func clear() {
        UserDefaults.standard.set(0, forKey: countKey)
        let center = UNUserNotificationCenter.current()
        center.setBadgeCount(0)
        center.removeAllDeliveredNotifications()
    }
}
