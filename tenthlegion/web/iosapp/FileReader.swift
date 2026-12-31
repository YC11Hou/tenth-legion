// SPDX-License-Identifier: MIT
// The chat's files in the iPhone app: kept on the phone
// (LinkKit ShelfStore), fetched ahead (on mobile data small ones only), shown in a native reader that is up at once and fills in as the file comes.
import Network
import QuickLook
import UIKit

/// One per app: the kept files, the one download queue, and what the page says about them.
@MainActor
final class FileShelf {
    static let shared = FileShelf()
    private static let limit = 500 << 20
    let files: FileFetcher
    private let path = NWPathMonitor()
    private(set) var net = "none"           // wifi / cell / low (Low Data Mode) / none, by cost
    let notes: OpenNotes
    private var task = UIBackgroundTaskIdentifier.invalid

    private init() {
        let dir = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0].appendingPathComponent("tenthlegion-files", isDirectory: true)
        files = FileFetcher(store: ShelfStore(dir: dir, limit: Self.limit), mux: { LinkHub.shared.mux },
                            online: { LinkHub.shared.state == .online && !LinkHub.shared.parked },
                            mayAhead: { MainActor.assumeIsolated { ["wifi": .free, "cell": .mobile][FileShelf.shared.net] } })
        notes = OpenNotes(file: dir.deletingLastPathComponent().appendingPathComponent("tenthlegion-opened.json")) { await LinkHub.shared.sent($0) }
        // Judged by cost, not by interface name: with a VPN on, the interface is the tunnel's.
        path.pathUpdateHandler = { p in
            let net = p.status != .satisfied ? "none" : p.isConstrained ? "low" : p.isExpensive ? "cell" : "wifi"
            Task { @MainActor in FileShelf.shared.net = net }
        }
        path.start(queue: DispatchQueue(label: "tenthlegion.files.path"))
        files.onChange = { [weak self] path, state in
            NotificationCenter.default.post(name: FileReader.changed, object: path, userInfo: ["state": state])
            if self?.files.busy == false { self?.endTask() }
        }
        let center = NotificationCenter.default
        for name in [Notification.Name.linkState, UIApplication.didBecomeActiveNotification] {
            center.addObserver(forName: name, object: nil, queue: .main) { _ in
                MainActor.assumeIsolated {
                    FileShelf.shared.files.resume()
                    if LinkHub.shared.state == .online { FileShelf.shared.notes.flush() }
                }
            }
        }
        center.addObserver(forName: UIApplication.didEnterBackgroundNotification, object: nil, queue: .main) { _ in
            MainActor.assumeIsolated { FileShelf.shared.finishBehind() }
        }
    }

    /// At launch: from here on it hears the link come up (made only at the first card, it missed that, and a file cut off by a
    /// closed app waited for his next return, 59 to 23:).
    static func wake() { _ = shared }

    /// He left the app while a file was coming: iOS gives about half a minute more; what is missing then comes next time.
    private func finishBehind() {
        guard files.busy, task == .invalid else { return }
        task = UIApplication.shared.beginBackgroundTask { MainActor.assumeIsolated { FileShelf.shared.endTask() } }
    }

    private func endTask() {
        guard task != .invalid else { return }
        UIApplication.shared.endBackgroundTask(task)
        task = .invalid
    }

    /// Unpaired: nothing of that Mac stays on the phone.
    nonisolated static func clear() {
        Task { @MainActor in
            shared.files.reset()
            shared.files.store.clear()
            shared.notes.clear()
        }
    }

    /// From the page (rich.js, convs.js): `file` = open this one; `files` = cards on screen, a deleted conversation, or those left.
    func heard(_ body: [String: Any], from host: UIViewController) {
        if let f = body["file"] as? [String: Any], let at = Self.path(f["url"]) {
            FileReader.show(at, name: f["name"] as? String ?? "", conv: f["conv"] as? String ?? "", from: host)
        }
        guard let m = body["files"] as? [String: Any] else { return }
        if let list = m["ahead"] as? [[String: Any]] {
            files.ahead(list.compactMap { f in
                Self.path(f["url"]).map { FileFetcher.Ahead(path: $0, name: f["name"] as? String ?? "", size: f["size"] as? Int ?? 0) }
            }, conv: m["conv"] as? String ?? "")
        }
        if let id = m["forget"] as? String { files.forget(conv: id) }
        if let ids = m["keep"] as? [String], !ids.isEmpty { files.keep(convs: Set(ids)) }
    }

    /// Only a path of the Mac's own API, never another address.
    private static func path(_ url: Any?) -> String? {
        guard let s = url as? String, s.hasPrefix("/api/"), let u = URL(string: "tenthlegion://app" + s) else { return nil }
        return ShelfStore.path(of: u)
    }

    /// A tenthlegion:// file in a new window.
    func open(_ url: URL, from host: UIViewController) {
        let name = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems?.first { $0.name == "as" }?.value
        FileReader.show(ShelfStore.path(of: url), name: name ?? url.lastPathComponent, conv: "", from: host)
    }
}

/// The reader: the system's bar and QuickLook, up at the tap; while the file is on its way its progress stands in the page's
/// place. Closing it never stops the download.
final class FileReader: UIViewController, QLPreviewControllerDataSource {
    static let changed = Notification.Name("tenthlegion.file.changed")

    private let path: String, name: String, conv: String
    private let tapped = Date()
    private var ready: Date?
    private var file: URL?
    private var local = true, told = false, appeared = false
    private var shown: UIViewController?
    private let wait = UIStackView(), icon = UIImageView(), titleLine = UILabel(), bar = UIProgressView(progressViewStyle: .default), line = UILabel()
    private let again = UIButton(configuration: .bordered())

    static func show(_ path: String, name: String, conv: String, from host: UIViewController) {
        guard host.presentedViewController == nil else { return }       // a second tap while it comes up
        let nav = UINavigationController(rootViewController: FileReader(path, name: name, conv: conv))
        nav.modalPresentationStyle = .fullScreen
        // The system's own transitions hold a kept file back for 0.5 s; a short fade does not.
        let fade = CATransition()
        fade.type = .fade
        fade.duration = 0.15
        host.view.window?.layer.add(fade, forKey: "file")
        host.present(nav, animated: false)
    }

    private init(_ path: String, name: String, conv: String) {
        self.path = path
        self.name = ShelfStore.safeName(name, path: path)
        self.conv = conv
        super.init(nibName: nil, bundle: nil)
    }

    required init?(coder: NSCoder) { fatalError() }

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        title = (name as NSString).deletingPathExtension
        navigationItem.leftBarButtonItem = UIBarButtonItem(systemItem: .close, primaryAction: UIAction { [weak self] _ in self?.dismiss(animated: true) })
        let share = UIBarButtonItem(systemItem: .action, primaryAction: UIAction { [weak self] _ in self?.share() })
        share.isEnabled = false
        navigationItem.rightBarButtonItem = share
        buildWait()
        NotificationCenter.default.addObserver(self, selector: #selector(moved), name: Self.changed, object: nil)
        start()
    }

    private func start() {
        let state = FileShelf.shared.files.open(path, name: name, conv: conv)
        if case .ready = state {} else { local = false }
        apply(state)
    }

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        appeared = true
        tell()
        if shown == nil { DispatchQueue.main.async { Self.warm() } }
    }

    private static var warmed = false

    /// QuickLook's first page after a launch takes long to make (2 s in the simulator): made while the file is still coming, not after it.
    private static func warm() {
        guard !warmed else { return }
        warmed = true
        _ = QLPreviewController.canPreview(URL(fileURLWithPath: "/a.pdf") as NSURL)
        QLPreviewController().loadViewIfNeeded()
    }

    override func viewDidDisappear(_ animated: Bool) {
        super.viewDidDisappear(animated)
        if !told, navigationController?.isBeingDismissed != false { note(from: "none", bytes: FileShelf.shared.files.store.partial(path)) }
    }

    private func buildWait() {
        icon.image = UIImage(systemName: "doc.text")
        icon.preferredSymbolConfiguration = .init(pointSize: 44, weight: .light)
        icon.tintColor = .secondaryLabel
        icon.contentMode = .center
        titleLine.text = name
        titleLine.font = .preferredFont(forTextStyle: .headline)
        titleLine.numberOfLines = 3
        line.font = .monospacedDigitSystemFont(ofSize: UIFont.preferredFont(forTextStyle: .footnote).pointSize, weight: .regular)
        line.textColor = .secondaryLabel
        line.numberOfLines = 0
        line.accessibilityIdentifier = "file-progress"
        for l in [titleLine, line] { l.textAlignment = .center }
        again.setTitle(L("native.file.retry"), for: .normal)
        again.addAction(UIAction { [weak self] _ in self?.start() }, for: .touchUpInside)
        wait.axis = .vertical
        wait.spacing = 14
        [icon, titleLine, bar, line, again].forEach(wait.addArrangedSubview)
        wait.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(wait)
        NSLayoutConstraint.activate([
            wait.centerXAnchor.constraint(equalTo: view.centerXAnchor),
            wait.centerYAnchor.constraint(equalTo: view.safeAreaLayoutGuide.centerYAnchor),
            wait.widthAnchor.constraint(equalTo: view.widthAnchor, multiplier: 0.7),
        ])
    }

    @objc private func moved(_ n: Notification) {
        // By value: the centre's own filter compares objects, and a file tapped twice has two equal strings.
        if n.object as? String == path, let s = n.userInfo?["state"] as? FileFetcher.State { apply(s) }
    }

    private func apply(_ state: FileFetcher.State) {
        switch state {
        case .ready(let url): return fill(url)
        case .waiting(let got, let total): progress(got, total, note: LinkHub.shared.state == .online ? nil : L("native.file.waiting"))
        case .getting(let got, let total): progress(got, total, note: nil)
        case .failed(let status):
            guard shown == nil else { return }
            bar.isHidden = true
            again.isHidden = status == 404 || status == 410
            line.text = status == 0 ? L("native.file.interrupted") : again.isHidden ? L("native.file.gone") : L("native.file.cantOpen", ["status": status])
        }
    }

    private func progress(_ got: Int, _ total: Int, note: String?) {
        guard shown == nil else { return }
        let size = { (n: Int) in ByteCountFormatter.string(fromByteCount: Int64(n), countStyle: .file) }
        bar.isHidden = false
        again.isHidden = true
        bar.setProgress(total > 0 ? Float(got) / Float(total) : 0, animated: got > 0)
        let done = total > 0 ? L("native.file.progress", ["got": size(got), "total": size(total), "pct": got * 100 / total]) : L("native.file.fetching")
        line.text = note.map { got > 0 ? done + "\n" + $0 : $0 } ?? done
    }

    // MARK: the file itself

    private func fill(_ url: URL) {
        file = url
        ready = ready ?? Date()
        Self.warmed = true
        wait.isHidden = true
        navigationItem.rightBarButtonItem?.isEnabled = true
        if let old = shown { old.willMove(toParent: nil); old.view.removeFromSuperview(); old.removeFromParent() }
        let page = QLPreviewController.canPreview(url as NSURL) ? look() : text(url)
        addChild(page)
        page.view.frame = view.bounds
        page.view.autoresizingMask = [.flexibleWidth, .flexibleHeight]
        view.insertSubview(page.view, at: 0)
        page.didMove(toParent: self)
        shown = page
        tell()
    }

    private func look() -> UIViewController {
        let ql = QLPreviewController()
        ql.dataSource = self
        return ql
    }

    /// What QuickLook does not know: plain text as text, anything else named, with the share button to hand it to another app.
    private func text(_ url: URL) -> UIViewController {
        let page = UIViewController(), box = UITextView()
        box.isEditable = false
        box.alwaysBounceVertical = true
        box.textContainerInset = UIEdgeInsets(top: 16, left: 12, bottom: 32, right: 12)
        let size = (try? url.resourceValues(forKeys: [.fileSizeKey]))?.fileSize ?? 0
        let words = size < 2 << 20 ? try? String(contentsOf: url, encoding: .utf8) : nil
        box.font = words == nil ? .preferredFont(forTextStyle: .body) : .monospacedSystemFont(ofSize: 13, weight: .regular)
        box.text = words ?? L("native.file.noPreview", ["name": name])
        page.view = box
        return page
    }

    func numberOfPreviewItems(in controller: QLPreviewController) -> Int { file == nil ? 0 : 1 }
    func previewController(_ controller: QLPreviewController, previewItemAt index: Int) -> QLPreviewItem { (file ?? URL(fileURLWithPath: "/")) as NSURL }

    private func share() {
        guard let file else { return }
        let sheet = UIActivityViewController(activityItems: [file], applicationActivities: nil)
        sheet.popoverPresentationController?.barButtonItem = navigationItem.rightBarButtonItem
        present(sheet, animated: true)
    }

    /// link.log `opened …`: how long he waited, read back from everyday use (never asked of him).
    private func tell() {
        guard appeared, shown != nil, !told else { return }
        note(from: local ? "phone" : "mac", bytes: (try? file?.resourceValues(forKeys: [.fileSizeKey]))?.fileSize ?? 0)
    }

    /// `from: none` = closed before it was there. The parts are ms since the tap; one he did not wait for is left out.
    private func note(from: String, bytes: Int) {
        told = true
        let since = { [tapped] (d: Date) in Int(d.timeIntervalSince(tapped) * 1000) }, ms = since(Date())
        var op: [String: Any] = ["op": "opened", "path": path, "from": from, "bytes": bytes, "ms": ms, "net": FileShelf.shared.net, "at": Int(Date().timeIntervalSince1970)]
        if !local {
            let leg = FileShelf.shared.files.leg(path)
            op["had"] = leg.had
            op["requests"] = leg.requests
            for (k, d) in [("asked", leg.asked), ("head", leg.head), ("first", leg.first), ("last", leg.last), ("ready", ready)] { if let d { op[k] = max(0, since(d)) } }
        }
        FileShelf.shared.notes.add(op)
        view.accessibilityIdentifier = "file-shown-\(from)-\(ms)"
    }
}
