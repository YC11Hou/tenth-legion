// SPDX-License-Identifier: MIT
// Pairing screen (design 4.2): scan the Mac's QR or paste its link, show the 4-digit code, wait for allow.
import AVFoundation
import UIKit

final class PairingController: UIViewController, AVCaptureMetadataOutputObjectsDelegate {
    var onPaired: (() -> Void)?
    var onSkip: (() -> Void)?
    var initialLink: String?
    var cameraEnabled = true
    var demo = false                    // the demo Base (App Store build): no scanning, its link is built in
    var skipTitle = L("native.pair.skip")

    private let camera = UIView()
    private let cameraNote = UILabel()
    private let field = UITextField()
    private let pairButton = UIButton(configuration: .filled())
    private let pasteButton = UIButton(configuration: .gray())
    private let skipButton = UIButton(configuration: .plain())
    private let status = UILabel()
    private let code = UILabel()
    private var session: AVCaptureSession?
    private var preview: AVCaptureVideoPreviewLayer?
    private var pairing: Task<Void, Never>?

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        let title = UILabel()
        title.text = L(demo ? "native.demo.title" : "native.pair.title")
        title.font = .systemFont(ofSize: 28, weight: .bold)
        let hint = UILabel()
        hint.text = L(demo ? "native.demo.hint" : "native.pair.hint")
        hint.numberOfLines = 0
        hint.font = .systemFont(ofSize: 15)
        hint.textColor = .secondaryLabel

        camera.backgroundColor = .secondarySystemBackground
        camera.layer.cornerRadius = 16
        camera.clipsToBounds = true
        cameraNote.numberOfLines = 0
        cameraNote.textAlignment = .center
        cameraNote.textColor = .secondaryLabel
        cameraNote.font = .systemFont(ofSize: 14)
        cameraNote.translatesAutoresizingMaskIntoConstraints = false
        camera.addSubview(cameraNote)

        field.placeholder = "tenthlegion-pair://v1?…"
        field.borderStyle = .roundedRect
        field.autocapitalizationType = .none
        field.autocorrectionType = .no
        field.clearButtonMode = .whileEditing
        field.font = .monospacedSystemFont(ofSize: 13, weight: .regular)
        pasteButton.setTitle(L("native.pair.paste"), for: .normal)
        pasteButton.addAction(UIAction { [weak self] _ in self?.field.text = UIPasteboard.general.string }, for: .touchUpInside)
        pairButton.setTitle(L("native.pair.pair"), for: .normal)
        pairButton.addAction(UIAction { [weak self] _ in self?.begin(self?.field.text ?? "") }, for: .touchUpInside)
        let row = UIStackView(arrangedSubviews: [field, pasteButton])
        row.spacing = 8
        pasteButton.setContentHuggingPriority(.required, for: .horizontal)

        code.font = .monospacedDigitSystemFont(ofSize: 64, weight: .bold)
        code.textAlignment = .center
        code.isHidden = true
        status.numberOfLines = 0
        status.textAlignment = .center
        status.font = .systemFont(ofSize: 15)
        status.textColor = .secondaryLabel

        skipButton.setTitle(skipTitle, for: .normal)
        skipButton.isHidden = onSkip == nil
        skipButton.addAction(UIAction { [weak self] _ in self?.onSkip?() }, for: .touchUpInside)

        let stack = UIStackView(arrangedSubviews: [title, hint, camera, row, pairButton, code, status, skipButton])
        stack.axis = .vertical
        stack.spacing = 14
        stack.setCustomSpacing(6, after: title)
        if demo { [camera, row].forEach { $0.isHidden = true } }
        stack.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: view.safeAreaLayoutGuide.leadingAnchor, constant: 20),
            stack.trailingAnchor.constraint(equalTo: view.safeAreaLayoutGuide.trailingAnchor, constant: -20),
            stack.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor, constant: 24),
            camera.heightAnchor.constraint(equalTo: camera.widthAnchor, multiplier: 0.75),
            cameraNote.centerXAnchor.constraint(equalTo: camera.centerXAnchor),
            cameraNote.centerYAnchor.constraint(equalTo: camera.centerYAnchor),
            cameraNote.widthAnchor.constraint(equalTo: camera.widthAnchor, multiplier: 0.8),
        ])
        if let link = initialLink { field.text = link; begin(link) }
        else if cameraEnabled { startCamera() } else { cameraNote.text = L("native.pair.aim") }
    }

    override func viewDidLayoutSubviews() {
        super.viewDidLayoutSubviews()
        preview?.frame = camera.bounds
    }

    override func viewWillDisappear(_ animated: Bool) {
        super.viewWillDisappear(animated)
        stopCamera()
        pairing?.cancel()
    }

    private func startCamera() {
        guard !demo else { return }
        guard let device = AVCaptureDevice.default(for: .video) else {
            cameraNote.text = L("native.pair.noCamera")
            return
        }
        cameraNote.text = L("native.pair.aim")
        AVCaptureDevice.requestAccess(for: .video) { [weak self] granted in
            DispatchQueue.main.async {
                guard let self else { return }
                guard granted, let input = try? AVCaptureDeviceInput(device: device) else {
                    self.cameraNote.text = L("native.pair.cameraDenied")
                    return
                }
                let session = AVCaptureSession()
                let output = AVCaptureMetadataOutput()
                guard session.canAddInput(input), session.canAddOutput(output) else { return }
                session.addInput(input)
                session.addOutput(output)
                output.setMetadataObjectsDelegate(self, queue: .main)
                output.metadataObjectTypes = [.qr]
                let layer = AVCaptureVideoPreviewLayer(session: session)
                layer.videoGravity = .resizeAspectFill
                layer.frame = self.camera.bounds
                self.camera.layer.addSublayer(layer)
                self.preview = layer
                self.session = session
                DispatchQueue.global(qos: .userInitiated).async { session.startRunning() }
            }
        }
    }

    private func stopCamera() {
        guard let session else { return }
        DispatchQueue.global(qos: .userInitiated).async { session.stopRunning() }
    }

    func metadataOutput(_ output: AVCaptureMetadataOutput, didOutput objects: [AVMetadataObject], from connection: AVCaptureConnection) {
        guard pairing == nil, let text = (objects.first as? AVMetadataMachineReadableCodeObject)?.stringValue,
              text.hasPrefix("tenthlegion-pair://") else { return }
        UIImpactFeedbackGenerator(style: .medium).impactOccurred()
        field.text = text
        begin(text)
    }

    /// What went wrong, in the interface language; LinkError's own text is for the log.
    private static func why(_ error: Error) -> String {
        guard let e = error as? LinkError else { return error.localizedDescription }
        NSLog("tenthlegion: pairing: \(e)")
        switch e {
        case .badPairURL, .badEncoding, .badKey: return L("native.pair.why.link")
        case .pairExpired, .pairRefused("code expired"): return L("native.pair.why.expired")
        case .pairRefused: return L("native.pair.why.refused")
        case .notConnected, .closed, .timeout: return L("native.pair.why.network")
        case .keychain(let status): return L("native.pair.why.keychain", ["status": status])
        default: return L("native.pair.why.check")
        }
    }

    private func begin(_ link: String) {
        guard pairing == nil else { return }
        let invite: PairInvite
        let identity: DeviceIdentity
        do {
            invite = try PairInvite(url: link)
            identity = try LinkHub.shared.identity()
        } catch {
            status.text = Self.why(error)
            status.textColor = .systemRed
            return
        }
        stopCamera()
        status.textColor = .secondaryLabel
        status.text = L("native.pair.connecting")
        pairButton.isEnabled = false
        pairing = Task { [weak self] in
            do {
                let result = try await Pairing.pair(invite: invite, identity: identity, name: UIDevice.current.name,
                                                    model: Self.model(), store: LinkHub.shared.store) { digits in
                    DispatchQueue.main.async {
                        self?.code.text = digits
                        self?.code.isHidden = self?.demo == true
                        if self?.demo != true { self?.status.text = L("native.pair.verify") }
                    }
                }
                await MainActor.run {
                    LinkHub.shared.adopt(result)
                    self?.status.text = L("native.pair.paired")
                    self?.onPaired?()
                }
            } catch {
                await MainActor.run {
                    self?.pairing = nil
                    self?.pairButton.isEnabled = true
                    self?.code.isHidden = true
                    self?.status.textColor = .systemRed
                    self?.status.text = L("native.pair.failed", ["why": Self.why(error)])
                    self?.startCamera()
                }
            }
        }
    }

    static func model() -> String {
        var info = utsname()
        uname(&info)
        return withUnsafeBytes(of: &info.machine) { String(decoding: $0.prefix(while: { $0 != 0 }), as: UTF8.self) }
    }
}

/// Small native sheet: which Mac this phone is paired with, its connection state in plain words, reconnect, unpair.
/// How the phone reaches the Mac (relay ingress or the Funnel) is ours, never a choice shown here.
final class LinkSettingsController: UITableViewController {
    var onPair: (() -> Void)?
    var onUnpair: (() -> Void)?
    var onLink: (() -> Void)?
    var usingFallback = false       // the shell reached the Mac another way: still "connected" to him

    private var rows: [(String, String)] = []
    private var actions: [(String, Bool, () -> Void)] = []
    private var legal: [(String, Bool, () -> Void)] = []        // readable in every state, from the app bundle

    init() { super.init(style: .insetGrouped) }
    required init?(coder: NSCoder) { fatalError() }

    override func viewDidLoad() {
        super.viewDidLoad()
        title = L("native.settings.title")
        navigationItem.rightBarButtonItem = UIBarButtonItem(systemItem: .done, primaryAction: UIAction { [weak self] _ in
            self?.dismiss(animated: true)
        })
        reload()
    }

    private func reload() {
        let hub = LinkHub.shared
        rows = []
        actions = []
        if let p = hub.pairing {
            rows.append((L("native.settings.state"), usingFallback ? L("native.state.online") : Self.words(hub.state)))
            if Demo.active { rows.append((L("native.demo.state"), "✓")) }
            rows.append((L("native.settings.hostId"), p.hostId))
            rows.append((L("native.settings.deviceId"), p.deviceId))
            rows.append((L("native.settings.relay"), p.relay))
            rows.append((L("native.settings.pairedAt"), DateFormatter.localizedString(from: p.pairedAt, dateStyle: .short, timeStyle: .short)))
            rows.append((L("native.settings.push"), hub.pushToken == nil ? L("native.settings.pushOff") : L("native.settings.pushOn")))
            actions.append((L("native.settings.reconnect"), false, { [weak self] in
                if self?.usingFallback == true { self?.dismiss(animated: true) { self?.onLink?() } } else { hub.client?.reconnectNow() }
            }))
            actions.append((L(Demo.active ? "native.demo.leave" : "native.settings.unpair"), true, { [weak self] in self?.confirmUnpair() }))
        } else {
            rows.append((L("native.settings.state"), L("native.settings.notPaired")))
            actions.append((L("native.settings.pairMac"), false, { [weak self] in self?.dismiss(animated: true) { self?.onPair?() } }))
        }
        legal = ["privacy", "terms"].map { page in
            (L("native.legal." + page), false, { [weak self] in if let self { LegalController.present(page, from: self) } })
        }
        tableView.reloadData()
    }

    static func words(_ state: LinkState) -> String {
        switch state {
        case .online: return L("native.state.online")
        case .connecting, .idle: return L("native.state.connecting")
        case .noNetwork: return L("native.state.noNetwork")
        case .relayDown: return L("native.state.reconnecting")
        case .hostOffline: return L("native.state.hostOffline")
        case .revoked: return L("native.state.revoked")
        }
    }

    private func confirmUnpair() {
        let alert = UIAlertController(title: L(Demo.active ? "native.demo.leaveAsk" : "native.settings.unpairAsk"),
                                      message: L(Demo.active ? "native.demo.leaveNote" : "native.settings.unpairNote"),
                                      preferredStyle: .alert)
        alert.addAction(UIAlertAction(title: L("native.common.cancel"), style: .cancel))
        alert.addAction(UIAlertAction(title: L(Demo.active ? "native.demo.leave" : "native.settings.unpair"), style: .destructive) { [weak self] _ in
            LinkHub.shared.leave {
                self?.dismiss(animated: true) { self?.onUnpair?() }
            }
        })
        present(alert, animated: true)
    }

    override func numberOfSections(in tableView: UITableView) -> Int { 3 }
    override func tableView(_ tableView: UITableView, numberOfRowsInSection section: Int) -> Int {
        [rows.count, actions.count, legal.count][section]
    }

    override func tableView(_ tableView: UITableView, cellForRowAt indexPath: IndexPath) -> UITableViewCell {
        let cell = UITableViewCell(style: .value1, reuseIdentifier: nil)
        var content = cell.defaultContentConfiguration()
        if indexPath.section == 0 {
            content.text = rows[indexPath.row].0
            content.secondaryText = rows[indexPath.row].1
            content.secondaryTextProperties.font = .monospacedSystemFont(ofSize: 13, weight: .regular)
            cell.selectionStyle = .none
        } else {
            let action = (indexPath.section == 1 ? actions : legal)[indexPath.row]
            content.text = action.0
            content.textProperties.color = action.1 ? .systemRed : .tintColor
        }
        cell.contentConfiguration = content
        return cell
    }

    override func tableView(_ tableView: UITableView, didSelectRowAt indexPath: IndexPath) {
        tableView.deselectRow(at: indexPath, animated: true)
        if indexPath.section == 2 { return legal[indexPath.row].2() }
        guard indexPath.section == 1 else { return }
        actions[indexPath.row].2()
        if indexPath.row < actions.count { reload() }
    }
}
