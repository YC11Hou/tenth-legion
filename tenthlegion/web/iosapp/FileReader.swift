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
    /// First pages ready to draw, of the newest cards: 6 MB each.
    private let drawn = NSCache<NSURL, UIImage>()
    private static let drawnMost = 4
    private var newest: [String] = []

    private init() {
        drawn.countLimit = Self.drawnMost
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
            if case .ready(let url) = state, let of = ShelfStore.file(ofPicture: path), self?.newest.contains(of) == true { self?.draw(url) }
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

    /// Decoded before the tap, off the main thread.
    private func draw(_ url: URL) {
        guard drawn.object(forKey: url as NSURL) == nil else { return }
        Task.detached(priority: .utility) {
            guard let image = UIImage(contentsOfFile: url.path)?.preparingForDisplay() else { return }
            await MainActor.run { FileShelf.shared.drawn.setObject(image, forKey: url as NSURL) }
        }
    }

    func image(_ url: URL) -> UIImage? {
        drawn.object(forKey: url as NSURL) ?? UIImage(contentsOfFile: url.path)?.preparingForDisplay()
    }

    /// Unpaired: nothing of that Mac stays on the phone.
    nonisolated static func clear() {
        Task { @MainActor in
            shared.files.reset()
            shared.files.store.clear()
            shared.drawn.removeAllObjects()
            shared.notes.clear()
        }
    }

    /// From the page (rich.js, convs.js): `file` = open this one; `files` = cards on screen, a deleted conversation, or those left.
    func heard(_ body: [String: Any], from host: UIViewController) {
        if let f = body["file"] as? [String: Any], let at = Self.path(f["url"]) {
            FileReader.show(at, name: f["name"] as? String ?? "", conv: f["conv"] as? String ?? "", from: host)
        }
        guard let m = body["files"] as? [String: Any] else { return }
        if let list = m["pictures"] as? [Any] {
            let paths = list.compactMap(Self.path)
            files.pictures(paths, conv: m["conv"] as? String ?? "")
            newest = Array((paths + newest).prefix(Self.drawnMost))
            newest.compactMap(files.picture).forEach(draw)
            FileReader.prepare(under: host)
        }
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

/// The reader: the system's bar and QuickLook, up at the tap; while the file is on its way the picture of its first page stands
/// there, with the progress below it (no picture yet: the progress alone). Closing it never stops the download.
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
    private let page = FirstPage(), pill = UIButton(configuration: .gray()), thin = UIProgressView(progressViewStyle: .bar)
    private var pageAt: Date?, pageFrom: String?, turning = false, drawn = false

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

    /// Of no file: only its bar and its parts.
    private convenience init() { self.init("", name: "", conv: "") }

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
        buildPage()
        guard !path.isEmpty else { return say("0 %", key: nil) }
        NotificationCenter.default.addObserver(self, selector: #selector(moved), name: Self.changed, object: nil)
        start()
    }

    private func start() {
        let state = FileShelf.shared.files.open(path, name: name, conv: conv)
        if case .ready = state {} else { local = false }
        // Also over a file that is here: QuickLook takes a moment to draw, more on its first time.
        if let url = FileShelf.shared.files.picture(path) { show(page: url, from: "phone") }
        apply(state)
    }

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        guard !path.isEmpty else { return }
        appeared = true
        if page.image != nil { pageAt = pageAt ?? Date() }
        tell()
        // After the first page is on the screen: it holds the main thread.
        if shown == nil { DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) { Self.warm() } }
    }

    private static var prepared = false

    /// The first reader of a launch takes most of a second to lay out in the simulator: spent once under the chat, not at the tap.
    static func prepare(under host: UIViewController) {
        guard !prepared, let scene = host.view.window?.windowScene else { return }
        prepared = true
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) {
            let under = UIWindow(windowScene: scene)
            under.windowLevel = .normal - 1
            under.isUserInteractionEnabled = false
            under.accessibilityElementsHidden = true
            under.rootViewController = UINavigationController(rootViewController: FileReader())
            under.isHidden = false
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) {
                under.isHidden = true
                under.rootViewController = nil
            }
        }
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
        if !path.isEmpty, !told, navigationController?.isBeingDismissed != false { note(from: "none", bytes: FileShelf.shared.files.store.partial(path)) }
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
        guard let of = n.object as? String, let s = n.userInfo?["state"] as? FileFetcher.State else { return }
        if of == path { return apply(s) }
        if case .ready(let url) = s, ShelfStore.file(ofPicture: of) == path { show(page: url, from: "mac") }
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
            thin.isHidden = true
            say(line.text ?? "", key: again.isHidden ? nil : L("native.file.retry"))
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
        thin.isHidden = page.image == nil
        thin.setProgress(bar.progress, animated: got > 0)
        say(note ?? done, key: nil)
    }

    // MARK: the file itself

    private func fill(_ url: URL) {
        file = url
        ready = ready ?? Date()
        Self.warmed = true
        wait.isHidden = true
        navigationItem.rightBarButtonItem?.isEnabled = true
        if let old = shown { old.willMove(toParent: nil); old.view.removeFromSuperview(); old.removeFromParent() }
        let whole = QLPreviewController.canPreview(url as NSURL) ? look() : text(url)
        addChild(whole)
        whole.view.frame = view.bounds
        whole.view.autoresizingMask = [.flexibleWidth, .flexibleHeight]
        view.insertSubview(whole.view, at: 0)
        whole.didMove(toParent: self)
        shown = whole
        if page.image != nil {
            thin.setProgress(1, animated: true)
            look(whole.view, until: Date() + 6)
        }
        tell()
    }

    // MARK: the first page, before the file

    /// QuickLook draws in a process of its own and does not say when: a small copy of what it shows is no longer one flat colour then.
    private func look(_ whole: UIView, until end: Date) {
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.1) { [weak self, weak whole] in
            guard let self, let whole, whole.superview != nil else { return }
            guard Self.isDrawn(whole) || Date() > end else { return self.look(whole, until: end) }
            self.drawn = true
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.1) { [weak self] in self?.turn() }
        }
    }

    private static func isDrawn(_ whole: UIView) -> Bool {
        let w = 60, h = 60
        var grey = [UInt8](repeating: 0, count: w * h)
        let form = UIGraphicsImageRendererFormat()
        form.scale = 1
        // The upper half below the bar: a short first page has its lines there.
        let k = CGFloat(w) / whole.bounds.width, up = whole.safeAreaInsets.top
        let small = UIGraphicsImageRenderer(size: CGSize(width: w, height: h), format: form).image { _ in
            whole.drawHierarchy(in: CGRect(x: 0, y: -up * k, width: CGFloat(w), height: whole.bounds.height * k), afterScreenUpdates: false)
        }
        guard let image = small.cgImage, let c = CGContext(data: &grey, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w,
                                                           space: CGColorSpaceCreateDeviceGray(), bitmapInfo: 0) else { return true }
        c.draw(image, in: CGRect(x: 0, y: 0, width: w, height: h))
        // The page's own edge against the grey round it is under 16 levels.
        return Int(grey.max()!) - Int(grey.min()!) > 24
    }

    private func buildPage() {
        page.isHidden = true
        page.frame = view.bounds
        page.autoresizingMask = [.flexibleWidth, .flexibleHeight]
        page.settled = { [weak self] in self?.turn() }
        view.addSubview(page)
        pill.configuration?.cornerStyle = .capsule
        pill.configuration?.baseForegroundColor = .label
        pill.configuration?.background.backgroundColor = .secondarySystemBackground
        pill.configuration?.background.strokeColor = .separator
        pill.configuration?.background.strokeWidth = 0.5
        pill.configuration?.titleTextAttributesTransformer = .init { a in
            var a = a
            a.font = .monospacedDigitSystemFont(ofSize: UIFont.preferredFont(forTextStyle: .footnote).pointSize, weight: .medium)
            return a
        }
        pill.accessibilityIdentifier = "file-pill"
        pill.addAction(UIAction { [weak self] _ in
            guard let self else { return }
            if self.shown == nil { self.start() } else { self.turn(asked: true) }
        }, for: .touchUpInside)
        for v in [pill, thin] {
            v.isHidden = true
            v.translatesAutoresizingMaskIntoConstraints = false
            view.addSubview(v)
        }
        NSLayoutConstraint.activate([
            pill.centerXAnchor.constraint(equalTo: view.centerXAnchor),
            pill.bottomAnchor.constraint(equalTo: view.safeAreaLayoutGuide.bottomAnchor, constant: -16),
            pill.widthAnchor.constraint(lessThanOrEqualTo: view.widthAnchor, multiplier: 0.9),
            thin.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor),
            thin.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            thin.trailingAnchor.constraint(equalTo: view.trailingAnchor),
        ])
    }

    /// KEY: what a tap on it does; nil = it only tells.
    private func say(_ text: String, key: String?) {
        guard page.image != nil || path.isEmpty else { return }
        pill.isHidden = false
        pill.isUserInteractionEnabled = key != nil
        pill.configuration?.title = key.map { $0 == text ? text : text + " · " + $0 } ?? text
    }

    private func show(page url: URL, from: String) {
        guard shown == nil, let picture = FileShelf.shared.image(url) else { return }
        page.image = picture            // the sharp one takes the quick one's place, size and zoom unchanged
        guard page.isHidden else { return }
        page.isHidden = false
        wait.isHidden = true
        view.backgroundColor = FirstPage.around
        pageFrom = from
        if appeared { pageAt = Date() }
        view.accessibilityIdentifier = "file-page-\(from)"
        if let s = FileShelf.shared.files.state(path) { apply(s) }
    }

    /// The whole file in the picture's place: not under his fingers, and not while he reads a part of it enlarged.
    private func turn(asked: Bool = false) {
        guard drawn, !page.isHidden, !turning, !page.isTouched else { return }
        if page.isEnlarged && !asked { return say(L("native.file.turn"), key: L("native.file.turn")) }
        turning = true
        UIView.animate(withDuration: 0.2, delay: 0, options: .allowUserInteraction) {
            for v in [self.page, self.pill, self.thin] as [UIView] { v.alpha = 0 }
        } completion: { _ in
            for v in [self.page, self.pill, self.thin] as [UIView] { v.removeFromSuperview() }
            self.page.image = nil
            self.view.backgroundColor = .systemBackground
        }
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
        // His eyes had the first page then: the picture's, else the file's own.
        if let pageAt { op["page"] = max(0, since(pageAt)); op["pic"] = pageFrom ?? "" } else if from != "none" { op["page"] = ms }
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

/// The picture of the first page, laid out as QuickLook lays out a PDF's, so the file can take its place unseen.
final class FirstPage: UIScrollView, UIScrollViewDelegate {
    static let around = UIColor { $0.userInterfaceStyle == .dark ? .secondarySystemBackground : UIColor(white: 0.96, alpha: 1) }
    private let sheet = UIImageView()
    var settled: (() -> Void)?

    var image: UIImage? {
        get { sheet.image }
        set { sheet.image = newValue; setNeedsLayout() }
    }
    var isEnlarged: Bool { zoomScale > 1.01 }
    var isTouched: Bool { isTracking || isDragging || isDecelerating || isZooming || isZoomBouncing }

    init() {
        super.init(frame: .zero)
        delegate = self
        maximumZoomScale = 5
        alwaysBounceVertical = true
        backgroundColor = Self.around
        sheet.backgroundColor = .white
        sheet.isAccessibilityElement = true
        addSubview(sheet)
        let twice = UITapGestureRecognizer(target: self, action: #selector(enlarge))
        twice.numberOfTapsRequired = 2
        addGestureRecognizer(twice)
    }

    required init?(coder: NSCoder) { fatalError() }

    override func layoutSubviews() {
        super.layoutSubviews()
        guard let s = sheet.image?.size, s.width > 0, bounds.width > 0, !isEnlarged else { return }
        // 4 points of an A4 page's 595 on every side, measured on QuickLook's own (phone_first.py).
        let edge = bounds.width * 4 / 603, width = bounds.width - 2 * edge
        let size = CGSize(width: width, height: width * s.height / s.width)
        if sheet.bounds.size != size {
            sheet.frame = CGRect(origin: CGPoint(x: edge, y: edge), size: size)
            contentSize = CGSize(width: bounds.width, height: size.height + 2 * edge)
        }
    }

    func viewForZooming(in scrollView: UIScrollView) -> UIView? { sheet }
    func scrollViewDidEndZooming(_ scrollView: UIScrollView, with view: UIView?, atScale scale: CGFloat) { settled?() }
    func scrollViewDidEndDecelerating(_ scrollView: UIScrollView) { settled?() }
    func scrollViewDidEndDragging(_ scrollView: UIScrollView, willDecelerate: Bool) { if !willDecelerate { settled?() } }

    @objc private func enlarge(_ g: UITapGestureRecognizer) {
        if isEnlarged { return setZoomScale(1, animated: true) }
        let at = g.location(in: sheet), size = CGSize(width: bounds.width / 2.5, height: bounds.height / 2.5)
        zoom(to: CGRect(x: at.x - size.width / 2, y: at.y - size.height / 2, width: size.width, height: size.height), animated: true)
    }
}
