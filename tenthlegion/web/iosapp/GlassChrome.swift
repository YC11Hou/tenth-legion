// SPDX-License-Identifier: MIT
// The controls that stand over the chat, as the system's own Liquid Glass (iOS 26+, public API only, the same in every build):
// composer, agent strip, back-to-bottom arrow, and the header's round keys. They lie over the web view and the chat scrolls
// under them. The page keeps the one state (draft, outbox, files, dictation); this view shows it and hands touches back:
// page -> here {dock: {...}} through the "tenthlegion" message handler, only what changed (static/js/glassdock.js)
// here -> page GlassDock.on(kind, value)
// AI Legion README 4.2.18.
import PhotosUI
import UIKit
import UniformTypeIdentifiers
import WebKit

@available(iOS 26.0, *)
final class GlassChrome: UIView, UITextViewDelegate, UIGestureRecognizerDelegate {
    // The numbers of web/DESIGN.md 5.1, measured off Messages and Safari of the same system; tests/38-release holds the two together.
    private enum Size {
        static let roof: CGFloat = 0, side: CGFloat = 16, key: CGFloat = 44, gap: CGFloat = 8, jump: CGFloat = 40, icon: CGFloat = 20, mark: CGFloat = 18.5
        static let row: CGFloat = 40, apart: CGFloat = 12, send: CGFloat = 28, wide: CGFloat = 38, mic: CGFloat = 42, overKeys: CGFloat = 16, rest: CGFloat = 22
        static let maxText: CGFloat = 168
    }

    private weak var web: WKWebView?
    private let topGlass = UIVisualEffectView(effect: GlassChrome.container()), lowGlass = UIVisualEffectView(effect: GlassChrome.container())
    private let menu = GlassChrome.key("line.3.horizontal", Size.icon), fresh = GlassChrome.key("square.and.pencil", Size.icon)
    private let head = UIView(), badge = UIView()
    private let name = UIVisualEffectView(effect: UIGlassEffect(style: .regular)), title = UILabel()      // a capsule, as Messages has it
    private let jump = GlassChrome.key("arrow.down"), strip = AgentStrip()
    private let plus = GlassChrome.key("plus"), send = UIButton(configuration: .filled())
    private let field = UIVisualEffectView(effect: GlassChrome.glass()), tray = FileTray(), text = ComposerText(), hint = UILabel(), pad = UIView(), mic = UIButton(configuration: .plain())
    private lazy var hintLine = hint.firstBaselineAnchor.constraint(equalTo: text.topAnchor)
    private let column = UIStackView(), tail = UIStackView(), attach = AttachMenu()
    private var textHeight: NSLayoutConstraint!, lowBottom: NSLayoutConstraint!, lowLead: NSLayoutConstraint!, lowTrail: NSLayoutConstraint!, jumpWidth: NSLayoutConstraint!
    private lazy var alone = field.leadingAnchor.constraint(equalTo: lowGlass.contentView.leadingAnchor)
    private lazy var beside = field.leadingAnchor.constraint(equalTo: plus.trailingAnchor, constant: Size.apart)
    private var back = false
    private var lifts: [NSLayoutConstraint] = [], names: [String: String] = [:], files = 0
    private var epoch = 0                       // the page's last own write to the box; typed text carries it, so an older one is dropped there
    private var ready = false, lit = false, aside = false, shown = false, topShown = false, told: CGFloat = -1, micFrom: CGFloat = 0

    private static func container() -> UIGlassContainerEffect { let e = UIGlassContainerEffect(); e.spacing = Size.gap; return e }
    private static func glass() -> UIGlassEffect { let e = UIGlassEffect(style: .regular); e.isInteractive = true; return e }

    /// SYMBOL cut to its ink, so that centring the image centres what is seen: a symbol's own box leaves uneven room (the pencil's).
    private static func icon(_ symbol: String, _ size: CGFloat = Size.mark, _ weight: UIImage.SymbolWeight = .medium) -> UIImage? {
        guard let image = UIImage(systemName: symbol, withConfiguration: UIImage.SymbolConfiguration(pointSize: size, weight: weight)) else { return nil }
        let look = UIGraphicsImageRendererFormat.preferred()
        look.preferredRange = .standard
        let zoom = look.scale, whole = UIGraphicsImageRenderer(size: image.size, format: look).image { _ in image.draw(at: .zero) }
        guard let sheet = whole.cgImage, case let (w, h) = (sheet.width, sheet.height) else { return image }
        var ink = [UInt8](repeating: 0, count: w * h)
        CGContext(data: &ink, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w, space: CGColorSpaceCreateDeviceGray(), bitmapInfo: CGImageAlphaInfo.alphaOnly.rawValue)?
            .draw(sheet, in: CGRect(x: 0, y: 0, width: w, height: h))
        let on = ink.indices.filter { ink[$0] > 127 }, xs = on.map { $0 % w }, ys = on.map { $0 / w }
        guard let x0 = xs.min(), let x1 = xs.max(), let y0 = ys.min(), let y1 = ys.max() else { return image }
        let at = CGPoint(x: 1 - CGFloat(x0) / zoom, y: 1 - CGFloat(y0) / zoom), size = CGSize(width: CGFloat(x1 - x0 + 1) / zoom + 2, height: CGFloat(y1 - y0 + 1) / zoom + 2)
        return UIGraphicsImageRenderer(size: size, format: look).image { _ in image.draw(at: at) }.withRenderingMode(.alwaysTemplate)
    }

    /// The private chat's hat and glasses (index.html i-mask, its 24-unit grid): the system has no symbol for it.
    private static let mask: UIImage = UIGraphicsImageRenderer(size: CGSize(width: 22, height: 22)).image { sheet in
        let line = UIBezierPath(), at = { (x: CGFloat, y: CGFloat) in CGPoint(x: x, y: y) }
        line.move(to: at(2.7, 11.1)); line.addLine(to: at(21.3, 11.1))
        line.move(to: at(5.4, 11.1)); line.addLine(to: at(6.9, 5.9)); line.addQuadCurve(to: at(9.2, 4.7), controlPoint: at(7.4, 4.1))
        line.addLine(to: at(12, 5.6)); line.addLine(to: at(14.8, 4.7)); line.addQuadCurve(to: at(17.1, 5.9), controlPoint: at(16.6, 4.1))
        line.addLine(to: at(18.6, 11.1))
        line.append(UIBezierPath(arcCenter: at(12, 17.76), radius: 2.2, startAngle: .pi + 0.305, endAngle: 2 * .pi - 0.305, clockwise: true))
        for x in [6.9, 17.1] { line.append(UIBezierPath(ovalIn: CGRect(x: x - 3, y: 14.1, width: 6, height: 6))) }
        sheet.cgContext.scaleBy(x: 22 / 24, y: 22 / 24)
        line.lineWidth = 1.7
        line.lineCapStyle = .round
        line.lineJoinStyle = .round
        line.stroke()
    }.withRenderingMode(.alwaysTemplate)

    private static func key(_ symbol: String, _ size: CGFloat = Size.mark) -> UIButton {
        var look = UIButton.Configuration.glass()
        look.image = icon(symbol, size)
        look.contentInsets = .zero
        look.cornerStyle = .capsule
        look.baseForegroundColor = .label
        let b = UIButton(configuration: look)
        b.isPointerInteractionEnabled = true
        return b
    }

    init(over web: WKWebView) {
        self.web = web
        super.init(frame: web.frame)
        autoresizingMask = [.flexibleWidth, .flexibleHeight]
        buildTop()
        buildLow()
        for view in [head, lowGlass] {       // the page's own swipe for its drawer, begun on a control
            let pan = UIPanGestureRecognizer(target: self, action: #selector(pulled))
            pan.delegate = self
            view.addGestureRecognizer(pan)
        }
        hideAll()
    }

    override func gestureRecognizerShouldBegin(_ g: UIGestureRecognizer) -> Bool {
        guard let pan = g as? UIPanGestureRecognizer, pan.delegate === self else { return super.gestureRecognizerShouldBegin(g) }
        let by = pan.translation(in: superview)
        return !text.isFirstResponder && by.x > 0 && by.x > abs(by.y) * 1.4
    }

    @objc private func pulled(_ g: UIPanGestureRecognizer) {
        let x = max(0, g.translation(in: superview).x), vx = g.velocity(in: superview).x / 1000
        switch g.state {
        case .began: tell("pull", ["at": "down", "x": x, "vx": vx])
        case .changed: tell("pull", ["at": "move", "x": x, "vx": vx])
        case .ended, .cancelled: tell("pull", ["at": "up", "x": x, "vx": vx])
        default: break
        }
    }

    required init?(coder: NSCoder) { fatalError("not used") }

    // Only the controls take touches: the room between them is the page's.
    override func hitTest(_ point: CGPoint, with event: UIEvent?) -> UIView? {
        guard !aside, let hit = super.hitTest(point, with: event) else { return nil }
        return [self, head, topGlass, topGlass.contentView, lowGlass, lowGlass.contentView, column, plus.superview].contains(hit) ? nil : hit
    }

    private func pin(_ view: UIView, _ width: CGFloat, _ height: CGFloat) {
        view.translatesAutoresizingMaskIntoConstraints = false
        view.widthAnchor.constraint(equalToConstant: width).isActive = true
        view.heightAnchor.constraint(equalToConstant: height).isActive = true
    }

    // MARK: header keys

    private func buildTop() {
        for v in [head, topGlass, badge, name, title] { v.translatesAutoresizingMaskIntoConstraints = false }
        for b in [menu, fresh] { pin(b, Size.key, Size.key) }
        addSubview(head)
        head.addSubview(topGlass)
        [menu, name, fresh].forEach(topGlass.contentView.addSubview)
        name.cornerConfiguration = .capsule()
        name.isUserInteractionEnabled = false
        name.contentView.addSubview(title)
        head.addSubview(badge)
        badge.backgroundColor = tenthlegionAccent
        badge.layer.cornerRadius = 4
        badge.isUserInteractionEnabled = false
        title.font = .preferredFont(forTextStyle: .headline)
        title.adjustsFontForContentSizeCategory = true
        title.maximumContentSizeCategory = .accessibilityMedium
        title.textAlignment = .center
        title.accessibilityTraits = .header
        title.accessibilityIdentifier = "glass.name"
        NSLayoutConstraint.activate([
            head.topAnchor.constraint(equalTo: safeAreaLayoutGuide.topAnchor, constant: Size.roof),
            head.leadingAnchor.constraint(equalTo: leadingAnchor, constant: Size.side),
            head.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -Size.side),
            head.heightAnchor.constraint(equalToConstant: Size.key),
            topGlass.topAnchor.constraint(equalTo: head.topAnchor), topGlass.bottomAnchor.constraint(equalTo: head.bottomAnchor),
            topGlass.leadingAnchor.constraint(equalTo: head.leadingAnchor), topGlass.trailingAnchor.constraint(equalTo: head.trailingAnchor),
            menu.leadingAnchor.constraint(equalTo: topGlass.contentView.leadingAnchor),
            menu.topAnchor.constraint(equalTo: topGlass.contentView.topAnchor),
            fresh.trailingAnchor.constraint(equalTo: topGlass.contentView.trailingAnchor),
            fresh.topAnchor.constraint(equalTo: topGlass.contentView.topAnchor),
            badge.widthAnchor.constraint(equalToConstant: 8), badge.heightAnchor.constraint(equalToConstant: 8),
            badge.centerXAnchor.constraint(equalTo: menu.trailingAnchor, constant: -7),
            badge.centerYAnchor.constraint(equalTo: menu.topAnchor, constant: 7),
            name.centerXAnchor.constraint(equalTo: centerXAnchor),
            name.centerYAnchor.constraint(equalTo: topGlass.centerYAnchor),
            name.heightAnchor.constraint(equalToConstant: Size.key),
            name.widthAnchor.constraint(lessThanOrEqualTo: widthAnchor, constant: -2 * (Size.side + Size.key + Size.gap)),
            title.leadingAnchor.constraint(equalTo: name.contentView.leadingAnchor, constant: Size.side),
            title.trailingAnchor.constraint(equalTo: name.contentView.trailingAnchor, constant: -Size.side),
            title.centerYAnchor.constraint(equalTo: name.contentView.centerYAnchor),
        ])
        tap(menu, "menu"); tap(fresh, "new")
        // Held, the key also offers the private chat; its first door is the drawer's row (phone.js).
        fresh.menu = UIMenu(children: [UIDeferredMenuElement.uncached { [weak self] give in
            give([("new", UIImage(systemName: "square.and.pencil")), ("incognito", GlassChrome.mask)].map { kind, icon in
                UIAction(title: self?.names[kind] ?? "", image: icon) { _ in self?.tell(kind, true) }
            })
        }])
    }

    private func tap(_ b: UIButton, _ kind: String) { b.addAction(UIAction { [weak self] _ in self?.tell(kind, true) }, for: .touchUpInside) }

    // MARK: composer, strip, arrow

    private func buildLow() {
        lowGlass.translatesAutoresizingMaskIntoConstraints = false
        addSubview(lowGlass)
        let row = UIView()
        for v in [plus, field] { v.translatesAutoresizingMaskIntoConstraints = false; row.addSubview(v) }
        column.axis = .vertical
        column.spacing = Size.apart
        column.translatesAutoresizingMaskIntoConstraints = false
        [strip, row].forEach(column.addArrangedSubview)
        lowGlass.contentView.addSubview(jump)
        lowGlass.contentView.addSubview(column)
        pin(plus, Size.row, Size.row)
        jump.isHidden = true
        jump.alpha = 0
        jump.translatesAutoresizingMaskIntoConstraints = false
        jumpWidth = jump.widthAnchor.constraint(equalToConstant: Size.jump)
        lowBottom = lowGlass.bottomAnchor.constraint(equalTo: bottomAnchor)
        lowLead = lowGlass.leadingAnchor.constraint(equalTo: leadingAnchor)
        lowTrail = lowGlass.trailingAnchor.constraint(equalTo: trailingAnchor)
        let box = lowGlass.contentView
        NSLayoutConstraint.activate([
            lowLead, lowTrail, lowBottom,
            column.leadingAnchor.constraint(equalTo: box.leadingAnchor), column.trailingAnchor.constraint(equalTo: box.trailingAnchor),
            column.bottomAnchor.constraint(equalTo: box.bottomAnchor),
            jump.topAnchor.constraint(equalTo: box.topAnchor), jump.centerXAnchor.constraint(equalTo: box.centerXAnchor),
            jump.heightAnchor.constraint(equalToConstant: Size.jump), jumpWidth,
            column.topAnchor.constraint(equalTo: jump.bottomAnchor, constant: Size.apart),
            plus.leadingAnchor.constraint(equalTo: row.leadingAnchor), beside,
            field.trailingAnchor.constraint(equalTo: row.trailingAnchor), field.topAnchor.constraint(equalTo: row.topAnchor), field.bottomAnchor.constraint(equalTo: row.bottomAnchor),
        ])
        buildField()
        lifts = [plus.bottomAnchor.constraint(equalTo: row.bottomAnchor), tail.bottomAnchor.constraint(equalTo: field.contentView.bottomAnchor)]
        NSLayoutConstraint.activate(lifts)
        registerForTraitChanges([UITraitPreferredContentSizeCategory.self, UITraitLegibilityWeight.self]) { (me: Self, _) in me.fit(animated: false) }
        registerForTraitChanges([UITraitUserInterfaceStyle.self]) { (me: Self, _) in me.paintSend() }
        plus.menu = attach.menu
        plus.showsMenuAsPrimaryAction = true
        attach.host = self
        attach.onStart = { [weak self] in self?.tell("pick", true) }
        attach.onFile = { [weak self] file, next in self?.tell("file", file, then: next) }
        attach.onEnd = { [weak self] in self?.tell("picked", true) }
        tap(jump, "bottom")
        strip.onTap = { [weak self] in self?.tell("agents", true) }
        strip.onRow = { [weak self] key in self?.tell("row", key) }
        send.addAction(UIAction { [weak self] _ in self?.sendNow() }, for: .touchUpInside)
    }

    private func buildField() {
        field.cornerConfiguration = .corners(radius: .fixed(Size.row / 2))
        text.delegate = self
        let body = UIFontDescriptor.preferredFontDescriptor(withTextStyle: .body)
        text.font = UIFont(descriptor: body.withSymbolicTraits(.traitTightLeading) ?? body, size: 0)       // lines as close as in Messages: 20 pt, not 22
        text.adjustsFontForContentSizeCategory = true
        text.maximumContentSizeCategory = .accessibilityLarge
        text.backgroundColor = .clear
        text.tintColor = tenthlegionAccent
        text.returnKeyType = .send
        text.textContainerInset = UIEdgeInsets(top: 0, left: 11, bottom: 0, right: 0)
        text.isScrollEnabled = false
        text.showsVerticalScrollIndicator = false
        text.onFiles = { [weak self] files in self?.tell("paste", files) }
        hint.font = text.font
        hint.adjustsFontForContentSizeCategory = true
        hint.maximumContentSizeCategory = .accessibilityLarge
        hint.textColor = .secondaryLabel         // a step darker than a plain placeholder: the chat's lines pass under it
        hint.isAccessibilityElement = false
        mic.accessibilityIdentifier = "glass.mic"
        paintMic(false)
        paintSend()
        // The send key stands inside the box at its end, as in Messages, with the same room above, below and beside it.
        let seat = UIView(), rim = (Size.row - Size.send) / 2
        seat.addSubview(send)
        pin(send, Size.wide, Size.send)
        let wide = seat.widthAnchor.constraint(equalToConstant: Size.wide + rim)
        wide.priority = .defaultHigh        // the stack takes it to nothing while the key is away
        let none = tail.widthAnchor.constraint(equalToConstant: 0)      // with every key away the stack has no width of its own: the words get it all
        none.priority = UILayoutPriority(500)
        text.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)       // a long line wraps; it never pushes the keys aside
        NSLayoutConstraint.activate([wide, none, seat.heightAnchor.constraint(equalToConstant: Size.row)])
        [mic, seat].forEach(tail.addArrangedSubview)
        seat.isHidden = true
        let box = field.contentView
        for v in [tray, text, hint, pad, tail] { v.translatesAutoresizingMaskIntoConstraints = false; box.addSubview(v) }
        textHeight = text.heightAnchor.constraint(equalToConstant: Size.row)
        pin(mic, Size.mic, Size.row)
        NSLayoutConstraint.activate([
            send.trailingAnchor.constraint(equalTo: seat.trailingAnchor, constant: -rim), send.centerYAnchor.constraint(equalTo: seat.centerYAnchor),
            tray.topAnchor.constraint(equalTo: box.topAnchor), tray.leadingAnchor.constraint(equalTo: box.leadingAnchor),
            tray.trailingAnchor.constraint(equalTo: box.trailingAnchor), tray.bottomAnchor.constraint(equalTo: text.topAnchor),
            text.leadingAnchor.constraint(equalTo: box.leadingAnchor), text.trailingAnchor.constraint(equalTo: tail.leadingAnchor),
            text.bottomAnchor.constraint(equalTo: box.bottomAnchor), textHeight,
            tail.trailingAnchor.constraint(equalTo: box.trailingAnchor),
            hint.leadingAnchor.constraint(equalTo: text.leadingAnchor, constant: 16), hint.trailingAnchor.constraint(lessThanOrEqualTo: tail.leadingAnchor),
            hintLine,
            pad.topAnchor.constraint(equalTo: text.topAnchor), pad.bottomAnchor.constraint(equalTo: text.bottomAnchor),
            pad.leadingAnchor.constraint(equalTo: text.leadingAnchor), pad.trailingAnchor.constraint(equalTo: text.trailingAnchor),
        ])
        tray.onRemove = { [weak self] key in self?.tell("drop", key) }
        // Empty and the keyboard down: a press on the box is hold to talk, a tap opens the keyboard (voice.js wirePad).
        pad.addGestureRecognizer(UITapGestureRecognizer(target: self, action: #selector(padTapped)))
        let hold = UILongPressGestureRecognizer(target: self, action: #selector(padHeld))
        hold.minimumPressDuration = 0.35
        hold.allowableMovement = 12
        pad.addGestureRecognizer(hold)
        mic.addTarget(self, action: #selector(micDown(_:_:)), for: .touchDown)
        mic.addTarget(self, action: #selector(micMoved(_:_:)), for: [.touchDragInside, .touchDragOutside])
        mic.addTarget(self, action: #selector(micUp), for: [.touchUpInside, .touchUpOutside, .touchCancel])
    }

    @objc private func padTapped() { text.becomeFirstResponder() }

    @objc private func padHeld(_ g: UILongPressGestureRecognizer) {
        let y = g.location(in: self).y
        switch g.state {
        case .began: micFrom = y; tell("hold", ["at": "down", "up": 0])
        case .changed: tell("hold", ["at": "move", "up": micFrom - y])
        case .ended: tell("hold", ["at": "up", "up": micFrom - y])
        case .cancelled, .failed: tell("hold", ["at": "cancel", "up": 0])
        default: break
        }
    }

    @objc private func micDown(_ b: UIButton, _ event: UIEvent) {
        micFrom = event.allTouches?.first?.location(in: self).y ?? 0
        tell("mic", ["at": "down", "up": 0])
    }

    @objc private func micMoved(_ b: UIButton, _ event: UIEvent) {
        guard let y = event.allTouches?.first?.location(in: self).y else { return }
        tell("mic", ["at": "move", "up": micFrom - y])
    }

    @objc private func micUp() { tell("mic", ["at": "up", "up": 0]) }

    private func sendNow() {
        text.unmarkText()           // a composition still open goes along as typed
        tell("send", true)
    }

    // Inks taken for this view's look: inside glass the system turns light and dark round, and the arrow went white on white.
    private func paintSend() {
        var look = UIButton.Configuration.filled()
        look.image = GlassChrome.icon("arrow.up", 17, .semibold)?.withTintColor((lit ? UIColor.systemBackground : .tertiaryLabel).resolvedColor(with: traitCollection), renderingMode: .alwaysOriginal)
        look.contentInsets = .zero
        look.cornerStyle = .capsule
        look.baseBackgroundColor = (lit ? UIColor.label : .tertiarySystemFill).resolvedColor(with: traitCollection)
        send.configuration = look
        send.accessibilityTraits = lit ? .button : [.button, .notEnabled]
    }

    private func paintMic(_ on: Bool) {
        var look = UIButton.Configuration.plain()
        look.image = GlassChrome.icon(on ? "mic.fill" : "mic")
        look.contentInsets = .zero
        look.baseForegroundColor = on ? tenthlegionAccent : .label
        mic.configuration = look
    }

    /// The send key is there as soon as there is something to send, grey until it can go; whole at once, from one frame to the next, as in Messages.
    private func showSend() {
        guard let seat = send.superview else { return }
        let can = ready || !text.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty, on = can || files > 0       // words can always go: the page's rule
        if can != lit { lit = can; paintSend() }
        guard on == seat.isHidden else { return }
        UIView.performWithoutAnimation {
            seat.isHidden = !on
            if window != nil { lowGlass.layoutIfNeeded() }
        }
    }

    // MARK: the box

    func textViewDidChange(_ view: UITextView) {
        typed()
        fit(animated: true)
    }

    private func typed() { tell("text", ["t": text.text ?? "", "e": epoch, "composing": text.markedTextRange != nil]) }

    func textView(_ view: UITextView, shouldChangeTextIn range: NSRange, replacementText new: String) -> Bool {
        guard new == "\n", view.markedTextRange == nil else { return true }
        sendNow()
        return false
    }

    func textViewDidBeginEditing(_ view: UITextView) { tell("focus", true); fit(animated: false) }
    func textViewDidEndEditing(_ view: UITextView) { tell("focus", false); fit(animated: false) }

    /// The first line of WORDS as the box sets it: Chinese lines stand taller than Latin ones, and a larger text size makes both taller.
    private func firstLine(_ words: String) -> (height: CGFloat, baseline: CGFloat) {
        let font = text.font ?? .preferredFont(forTextStyle: .body)
        let store = NSTextContentStorage(), laid = NSTextLayoutManager()
        laid.textContainer = NSTextContainer(size: CGSize(width: max(60, text.bounds.width - text.textContainerInset.left - text.textContainerInset.right), height: 0))
        store.addTextLayoutManager(laid)
        store.textStorage?.setAttributedString(NSAttributedString(string: words, attributes: [.font: font]))
        var line = (height: font.lineHeight, baseline: font.ascender)
        laid.enumerateTextLayoutFragments(from: laid.documentRange.location, options: [.ensuresLayout]) { part in
            if let first = part.textLineFragments.first { line = (first.typographicBounds.height, first.glyphOrigin.y) }
            return false
        }
        return line
    }

    /// Room above and below a line that stands in the middle of the row.
    private func room(_ line: CGFloat) -> CGFloat { max(6, (Size.row - line) / 2) }

    /// One line fills the row and stands in its middle; more lines grow upwards, and the keys stay on the last one.
    private func fit(animated: Bool) {
        let empty = text.text.isEmpty
        hint.isHidden = !empty
        pad.isHidden = !empty || text.isFirstResponder || mic.isHidden
        showSend()
        let line = empty ? text.font?.lineHeight ?? 20 : firstLine(String(text.text.prefix(200))).height
        let room = self.room(line)
        if empty {
            let ghost = firstLine(hint.text ?? "")
            hintLine.constant = self.room(ghost.height) + ghost.baseline
        }
        if abs(text.textContainerInset.top - room) > 0.1 { text.textContainerInset.top = room; text.textContainerInset.bottom = room }
        let want = empty ? 0 : text.sizeThatFits(CGSize(width: max(60, text.bounds.width), height: .greatestFiniteMagnitude)).height
        let row = max(Size.row, line + 2 * room), height = min(Size.maxText, max(row, want))
        text.isScrollEnabled = want > Size.maxText
        lifts.forEach { $0.constant = -(row - Size.row) / 2 }
        guard abs(height - textHeight.constant) > 0.1 else { return }
        textHeight.constant = height
        settle(animated)
    }

    private func settle(_ animated: Bool) {
        guard animated, window != nil else { return setNeedsLayout() }
        UIView.animate(springDuration: 0.3, bounce: 0.1) { self.layoutIfNeeded() }
    }

    // MARK: layout

    private var keyboard: CGFloat = 0, textWidth: CGFloat = 0

    /// KEYBOARD: how much of this view it covers. The controls stand over it as Messages' do; with it down they float, as far from both sides as from the bottom.
    func keyboardMoved(_ covered: CGFloat, _ note: Notification) {
        guard covered != keyboard else { return }
        keyboard = covered
        placeLow()
        let secs = note.userInfo?[UIResponder.keyboardAnimationDurationUserInfoKey] as? Double ?? 0.25
        UIView.animate(withDuration: secs, delay: 0, options: [.beginFromCurrentState, .init(rawValue: 7 << 16)], animations: { self.strip.fold(covered > 0); self.layoutIfNeeded() })
    }

    private var foot: CGFloat { keyboard > 0 ? Size.overKeys : safeAreaInsets.bottom > 0 ? Size.rest : Size.gap }
    private func placeLow() {
        let side = keyboard > 0 || safeAreaInsets.bottom == 0 ? Size.side : Size.rest
        lowBottom.constant = -(keyboard + foot)
        lowLead.constant = side
        lowTrail.constant = -side
    }
    override func safeAreaInsetsDidChange() { super.safeAreaInsetsDidChange(); placeLow() }

    /// The page keeps the end of the chat clear of the controls: their height with the inset under them, the arrow left out.
    override func layoutSubviews() {
        super.layoutSubviews()
        lowGlass.layoutIfNeeded()               // the column lies two views down: this pass has not reached it yet
        if text.bounds.width != textWidth { textWidth = text.bounds.width; fit(animated: false); lowGlass.layoutIfNeeded() }
        let height = column.bounds.height - strip.listHeight + foot      // the unfolded list lies over the chat, it does not push it
        guard shown, height != told else { return }
        told = height
        tell("height", height)
    }

    /// As in Safari: only the status bar has the system's edge under it, and only while the chat's own controls are up (a sheet of
    /// the page's has none, 12/18). None is tied to the controls: it blurred the lines round and between them.
    private func lightTop() { web?.scrollView.topEdgeEffect.isHidden = !topShown }

    // MARK: page -> here

    func hideAll() {
        shown = false; topShown = false; told = -1
        text.resignFirstResponder()
        [head, lowGlass].forEach { $0.isHidden = true }
        lightTop()
    }

    func apply(_ m: [String: Any]) {
        if let e = m["epoch"] as? Int, let t = m["text"] as? String {
            epoch = e
            if t != text.text { text.text = t; fit(animated: true) }
        }
        if let v = m["placeholder"] as? String { hint.text = v; text.accessibilityLabel = v; fit(animated: false) }
        if let names = m["names"] as? [String: String] { label(names) }
        if let v = m["ready"] as? Bool, v != ready { ready = v; fit(animated: true) }
        if let v = m["plus"] as? Bool, v == plus.isHidden { showPlus(v) }
        if let v = m["mic"] as? Bool { mic.isHidden = !v; fit(animated: false) }
        if let v = m["listening"] as? Bool { paintMic(v) }
        if let v = m["files"] as? [[String: Any]] { files = v.count; tray.show(v); fit(animated: true); settle(true) }
        if let v = m["agents"] as? [String: Any] { strip.show(v, room: bounds.height); settle(true) }
        if let v = m["jump"] as? [String: Any] { showJump(v) }
        if let v = m["top"] as? [String: Any] { showTop(v) }
        if let v = m["low"] as? Bool, v != shown { shown = v; told = -1; reveal([lowGlass], v); if !v { text.resignFirstResponder() } else { setNeedsLayout() } }
        if let v = m["shift"] as? [String: Any] { slide(v) }
        if let v = m["focus"] as? Bool { if v { if shown { text.becomeFirstResponder() } } else { text.resignFirstResponder() } }
    }

    private func label(_ names: [String: String]) {
        self.names = names
        for (key, view) in ["menu": menu, "new": fresh, "attach": plus, "mic": mic, "send": send, "bottom": jump] as [String: UIView] {
            if let name = names[key] { view.accessibilityLabel = name }
        }
    }

    private func reveal(_ views: [UIView], _ on: Bool) {
        if on { views.forEach { $0.isHidden = false; $0.alpha = 0 } }
        UIView.animate(withDuration: 0.18, animations: { views.forEach { $0.alpha = on ? 1 : 0 } }) { _ in
            if !on, views.first?.alpha == 0 { views.forEach { $0.isHidden = true } }
        }
    }

    private func showJump(_ v: [String: Any]) {
        let on = v["on"] as? Bool ?? false, words = v["text"] as? String ?? ""
        jump.configuration?.title = words.isEmpty ? nil : words
        jump.configuration?.imagePadding = words.isEmpty ? 0 : 6
        jump.configuration?.contentInsets = words.isEmpty ? .zero : NSDirectionalEdgeInsets(top: 0, leading: 14, bottom: 0, trailing: 14)
        jumpWidth.constant = words.isEmpty ? Size.jump : max(Size.jump, jump.intrinsicContentSize.width)
        guard on == jump.isHidden || jump.alpha != (on ? 1 : 0) else { return }
        reveal([jump], on)
    }

    /// The private chat takes no files: there the box has the whole row, on the same two edges.
    private func showPlus(_ on: Bool) {
        plus.isHidden = !on
        NSLayoutConstraint.deactivate([on ? alone : beside])
        NSLayoutConstraint.activate([on ? beside : alone])
        setNeedsLayout()
    }

    private func showTop(_ v: [String: Any]) {
        if let on = v["back"] as? Bool, on != back { back = on; menu.configuration?.image = GlassChrome.icon(on ? "chevron.left" : "line.3.horizontal", Size.icon) }
        if let s = v["title"] as? String { title.text = s }
        if let on = v["new"] as? Bool { fresh.isHidden = !on }
        let on = v["on"] as? Bool ?? topShown
        if on != topShown { topShown = on; lightTop(); reveal([head], on) }
        name.isHidden = (title.text ?? "").isEmpty
        if let on = v["badge"] as? Bool { badge.isHidden = !on }
    }

    /// The drawer pushes the page aside: the controls go with it, and touches go to the page's own scrim.
    private func slide(_ v: [String: Any]) {
        let x = v["x"] as? CGFloat ?? 0, part = v["part"] as? CGFloat ?? 0
        aside = x > 0            // a drag that began here goes on; new touches are the page's
        if x > 0 { text.resignFirstResponder() }
        let move = {
            self.transform = CGAffineTransform(translationX: x, y: 0)
            self.alpha = 1 - 0.25 * part            // under the page's scrim
        }
        guard let ms = v["ms"] as? Double, ms > 0 else { return move() }
        let curve = UICubicTimingParameters(controlPoint1: CGPoint(x: 0.2, y: 0.8), controlPoint2: CGPoint(x: 0.2, y: 1))
        let run = UIViewPropertyAnimator(duration: ms / 1000, timingParameters: curve)
        run.addAnimations(move)
        run.addCompletion { [weak self] _ in      // iOS leaves the glass of plus up to half a point aside after the ride: put back in the same frame, it stands true
            guard let self, x == 0, self.transform == .identity, !self.plus.isHidden else { return }
            UIView.performWithoutAnimation {
                self.plus.isHidden = true
                self.lowGlass.layoutIfNeeded()
                self.plus.isHidden = false
                self.lowGlass.layoutIfNeeded()
            }
        }
        run.startAnimation()
    }

    // MARK: here -> page

    private func tell(_ kind: String, _ value: Any, then: (() -> Void)? = nil) {
        guard let web, let data = try? JSONSerialization.data(withJSONObject: [kind, value]), let args = String(data: data, encoding: .utf8) else { then?(); return }
        web.evaluateJavaScript("typeof GlassDock !== 'undefined' && GlassDock.on(...\(args)), 0") { _, _ in then?() }
    }
}

/// The text box: pictures and files on the clipboard go to the page's own paste, text is pasted as ever.
@available(iOS 26.0, *)
private final class ComposerText: UITextView {
    var onFiles: (([[String: String]]) -> Void)?

    override func canPerformAction(_ action: Selector, withSender sender: Any?) -> Bool {
        if action == #selector(paste(_:)), UIPasteboard.general.hasImages { return true }
        return super.canPerformAction(action, withSender: sender)
    }

    override func paste(_ sender: Any?) {
        let board = UIPasteboard.general
        guard board.hasImages, !board.hasStrings else { return super.paste(sender) }
        let kinds = [("public.png", "image/png", "png"), ("public.jpeg", "image/jpeg", "jpg"), ("com.compuserve.gif", "image/gif", "gif"), ("public.heic", "image/heic", "heic")]
        var files: [[String: String]] = []
        for i in 0..<board.numberOfItems {
            let at = IndexSet(integer: i)
            if let (data, kind) = kinds.lazy.compactMap({ k in board.data(forPasteboardType: k.0, inItemSet: at)?.first.map { ($0, k) } }).first {
                files.append(["name": "image.\(kind.2)", "type": kind.1, "data": data.base64EncodedString()])
            }
        }
        if files.isEmpty, let png = board.image?.pngData() { files = [["name": "image.png", "type": "image/png", "data": png.base64EncodedString()]] }
        onFiles?(files)
    }
}

/// What the plus key opens: the system's menu grown out of the key, and its own pickers. The page's file box cannot do this here: WebKit
/// hangs its menu at the last touch on the page, and the touch was on the key. Files go one at a time into that same box (glassdock.js).
@available(iOS 26.0, *)
private final class AttachMenu: NSObject, PHPickerViewControllerDelegate, UIImagePickerControllerDelegate, UINavigationControllerDelegate, UIDocumentPickerDelegate {
    weak var host: UIView?
    var onStart: (() -> Void)?, onFile: (([String: Any], @escaping () -> Void) -> Void)?, onEnd: (() -> Void)?
    private static let most = 10, limit = 20 * 1024 * 1024        // the page's MAX_ATTS and MAX_FILE
    private typealias Load = (@escaping ([String: Any]?) -> Void) -> Void

    private(set) lazy var menu = UIMenu(children: [UIDeferredMenuElement.uncached { [weak self] give in
        var items = [UIAction(title: L("native.attach.photos"), image: UIImage(systemName: "photo.on.rectangle")) { _ in self?.photos() }]
        if UIImagePickerController.isSourceTypeAvailable(.camera) {
            items.append(UIAction(title: L("native.attach.camera"), image: UIImage(systemName: "camera")) { _ in self?.camera() })
        }
        items.append(UIAction(title: L("native.attach.files"), image: UIImage(systemName: "folder")) { _ in self?.files() })
        give(items)
    }])

    private func show(_ page: UIViewController) {
        guard var top = host?.window?.rootViewController else { return }
        while let over = top.presentedViewController { top = over }
        onStart?()
        top.present(page, animated: true)
    }

    private func photos() {
        var want = PHPickerConfiguration()
        want.filter = .images
        want.selectionLimit = AttachMenu.most
        want.selection = .ordered
        want.preferredAssetRepresentationMode = .compatible
        let page = PHPickerViewController(configuration: want)
        page.delegate = self
        show(page)
    }

    private func camera() {
        let page = UIImagePickerController()
        page.sourceType = .camera
        page.delegate = self
        show(page)
    }

    private func files() {
        let office = ["md", "csv", "json", "doc", "docx", "xls", "xlsx", "ppt", "pptx"].compactMap { UTType(filenameExtension: $0) }
        let page = UIDocumentPickerViewController(forOpeningContentTypes: [.image, .pdf, .text, .zip] + office, asCopy: true)
        page.allowsMultipleSelection = true
        page.delegate = self
        show(page)
    }

    func picker(_ page: PHPickerViewController, didFinishPicking results: [PHPickerResult]) {
        page.dismiss(animated: true)
        hand(results.map { one in { done in
            let from = one.itemProvider
            from.loadFileRepresentation(forTypeIdentifier: UTType.image.identifier) { url, _ in done(url.flatMap { AttachMenu.read($0, as: from.suggestedName) }) }
        } })
    }

    func imagePickerController(_ page: UIImagePickerController, didFinishPickingMediaWithInfo info: [UIImagePickerController.InfoKey: Any]) {
        page.dismiss(animated: true)
        guard let photo = info[.originalImage] as? UIImage else { return }
        hand([{ done in
            DispatchQueue.global(qos: .userInitiated).async {
                done(photo.jpegData(compressionQuality: 0.9).map { ["name": "photo.jpg", "type": "image/jpeg", "data": $0.base64EncodedString()] })
            }
        }])
    }

    func documentPicker(_ page: UIDocumentPickerViewController, didPickDocumentsAt urls: [URL]) {
        hand(urls.map { url in { done in DispatchQueue.global(qos: .userInitiated).async { done(AttachMenu.read(url, as: nil)) } } })
    }

    /// A file past the page's limit goes as its name alone: the page says so, and its bytes are never read.
    private static func read(_ url: URL, as name: String?) -> [String: Any]? {
        let end = url.pathExtension, kind = UTType(filenameExtension: end)?.preferredMIMEType ?? "application/octet-stream"
        let called = name.map { end.isEmpty || $0.lowercased().hasSuffix("." + end.lowercased()) ? $0 : "\($0).\(end)" } ?? url.lastPathComponent
        guard let size = try? url.resourceValues(forKeys: [.fileSizeKey]).fileSize else { return nil }
        if size > limit { return ["name": called, "big": true] }
        return (try? Data(contentsOf: url)).map { ["name": called, "type": kind, "data": $0.base64EncodedString()] }
    }

    private func hand(_ loads: [Load]) {
        guard let load = loads.first else { onEnd?(); return }
        load { file in
            DispatchQueue.main.async {
                let next = { self.hand(Array(loads.dropFirst())) }
                if let file, let give = self.onFile { give(file, next) } else { next() }
            }
        }
    }
}

/// The agents' line over the composer, and the list that grows up out of it: one piece of glass. Words and rows are the page's own
/// (jobs.js); a tap on the line unfolds, a tap on a row opens what the page's row opens.
@available(iOS 26.0, *)
private final class AgentStrip: UIView {
    var onTap: (() -> Void)?, onRow: ((String) -> Void)?
    private static let line: CGFloat = 40
    private let glass = UIVisualEffectView(effect: AgentStrip.look(true)), bar = UIControl(), list = UIScrollView(), rows = UIStackView()
    private let dot = UIView(), words = UILabel(), arrow = UIImageView(image: UIImage(systemName: "chevron.up", withConfiguration: UIImage.SymbolConfiguration(pointSize: 13, weight: .semibold)))
    private var parts: [String] = [], asks = "", on = false, open = false, folded = false, room: CGFloat = 0, height: NSLayoutConstraint!

    /// What the list adds to the line's own height.
    var listHeight: CGFloat { isHidden ? 0 : max(0, bounds.height - AgentStrip.line) }

    // Only the bare line gives way under a finger: a whole list doing so would swim while it is scrolled.
    private static func look(_ gives: Bool) -> UIGlassEffect { let e = UIGlassEffect(style: .regular); e.isInteractive = gives; return e }

    init() {
        super.init(frame: .zero)
        isHidden = true
        glass.cornerConfiguration = .corners(radius: .fixed(AgentStrip.line / 2))
        glass.frame = bounds
        glass.autoresizingMask = [.flexibleWidth, .flexibleHeight]
        addSubview(glass)
        dot.backgroundColor = .systemGreen
        dot.layer.cornerRadius = 4
        arrow.tintColor = .secondaryLabel
        words.font = .preferredFont(forTextStyle: .subheadline)
        words.adjustsFontForContentSizeCategory = true
        words.maximumContentSizeCategory = .extraExtraLarge
        rows.axis = .vertical
        list.alwaysBounceVertical = false
        list.addSubview(rows)
        let row = UIStackView(arrangedSubviews: [dot, words, arrow])
        row.alignment = .center
        row.spacing = 8
        row.isUserInteractionEnabled = false
        bar.addSubview(row)
        for v in [row, bar, list, rows] { v.translatesAutoresizingMaskIntoConstraints = false }
        let box = glass.contentView
        box.clipsToBounds = true
        [list, bar].forEach(box.addSubview)
        words.setContentHuggingPriority(.defaultLow, for: .horizontal)
        words.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
        height = heightAnchor.constraint(equalToConstant: AgentStrip.line)
        NSLayoutConstraint.activate([
            height, dot.widthAnchor.constraint(equalToConstant: 8), dot.heightAnchor.constraint(equalToConstant: 8),
            bar.leadingAnchor.constraint(equalTo: box.leadingAnchor), bar.trailingAnchor.constraint(equalTo: box.trailingAnchor),
            bar.bottomAnchor.constraint(equalTo: box.bottomAnchor), bar.heightAnchor.constraint(equalToConstant: AgentStrip.line),
            row.leadingAnchor.constraint(equalTo: bar.leadingAnchor, constant: 16), row.trailingAnchor.constraint(equalTo: bar.trailingAnchor, constant: -16),
            row.centerYAnchor.constraint(equalTo: bar.centerYAnchor),
            list.topAnchor.constraint(equalTo: box.topAnchor), list.bottomAnchor.constraint(equalTo: bar.topAnchor),
            list.leadingAnchor.constraint(equalTo: box.leadingAnchor), list.trailingAnchor.constraint(equalTo: box.trailingAnchor),
            rows.topAnchor.constraint(equalTo: list.contentLayoutGuide.topAnchor, constant: 8), rows.bottomAnchor.constraint(equalTo: list.contentLayoutGuide.bottomAnchor),
            rows.leadingAnchor.constraint(equalTo: list.contentLayoutGuide.leadingAnchor), rows.trailingAnchor.constraint(equalTo: list.contentLayoutGuide.trailingAnchor),
            rows.widthAnchor.constraint(equalTo: list.frameLayoutGuide.widthAnchor),
        ])
        bar.addAction(UIAction { [weak self] _ in self?.onTap?() }, for: .touchUpInside)
        bar.isAccessibilityElement = true
        bar.accessibilityTraits = .button
    }

    required init?(coder: NSCoder) { fatalError("not used") }

    func show(_ v: [String: Any], room: CGFloat) {
        self.room = room
        on = v["on"] as? Bool ?? false
        stand()
        dot.isHidden = !(v["running"] as? Bool ?? false)
        parts = v["parts"] as? [String] ?? []
        asks = v["asks"] as? String ?? ""
        bar.accessibilityLabel = ([asks] + parts).filter { !$0.isEmpty }.joined(separator: ", ")
        if let said = v["rows"] as? [[String: String]], !said.isEmpty { fill(said) }       // folding, the rows stay until the glass is down
        open = v["open"] as? Bool ?? false
        write()
        fit()
    }

    /// Over the keyboard only the input row stands, as in Messages: between two rows of glass the chat's lines showed through cut
    /// in half. The strip comes back with the keyboard gone, its list as it was.
    func fold(_ keys: Bool) { folded = keys; stand(); fit() }

    private func stand() {
        let gone = !on || folded
        if isHidden != gone { isHidden = gone }      // a stack view counts repeated hides
        alpha = gone ? 0 : 1
    }

    private func fit() {
        let up = open && !folded && !isHidden
        height.constant = AgentStrip.line + (up ? whole(min(room * 0.42, 340)) : 0)
        if (glass.effect as? UIGlassEffect)?.isInteractive == up { glass.effect = AgentStrip.look(!up) }
        list.accessibilityElementsHidden = !up
        if up { UIView.performWithoutAnimation { list.layoutIfNeeded() } }     // rows at full size before the glass grows, or their first layout is squeezed along with it
        UIView.animate(withDuration: 0.25) {
            self.arrow.transform = up ? CGAffineTransform(rotationAngle: .pi) : .identity
        }
        // The words wait until the glass has made room: before that the last row lies under the line.
        UIView.animate(withDuration: up ? 0.18 : 0.1, delay: up ? 0.14 : 0, options: .beginFromCurrentState) { self.list.alpha = up ? 1 : 0 }
    }

    // The list ends on a whole row: one that the ceiling would cut waits below the edge.
    private func whole(_ ceiling: CGFloat) -> CGFloat {
        let size = CGSize(width: max(bounds.width, 200), height: UIView.layoutFittingCompressedSize.height)
        var sum: CGFloat = 8
        for v in rows.arrangedSubviews {
            let next = sum + v.systemLayoutSizeFitting(size, withHorizontalFittingPriority: .required, verticalFittingPriority: .fittingSizeLevel).height
            if next > ceiling { break }
            sum = next
        }
        return sum.rounded(.up)
    }

    private func fill(_ said: [[String: String]]) {
        let old = rows.arrangedSubviews.compactMap { $0 as? AgentRow }
        if old.count == said.count, zip(old, said).allSatisfy({ $0.key == $1["key"] && $0.heads == ($1["head"] != nil) }) {
            zip(old, said).forEach { $0.say($1) }        // the same rows: only their words change, a finger on one stays on it
            return
        }
        old.forEach { $0.removeFromSuperview() }
        for one in said {
            let row = AgentRow(one)
            row.addAction(UIAction { [weak self, weak row] _ in if let key = row?.key, !key.isEmpty { self?.onRow?(key) } }, for: .touchUpInside)
            rows.addArrangedSubview(row)
        }
    }

    // Whole items only: one that does not fit is left out, never cut in the middle.
    private func write() {
        let font = words.font!, room = bounds.width - 32 - 8 - 14 - (dot.isHidden ? 0 : 16)
        var said = NSMutableAttributedString(string: asks, attributes: [.foregroundColor: tenthlegionAccent])
        for (i, part) in parts.enumerated() {
            let next = NSMutableAttributedString(attributedString: said)
            next.append(NSAttributedString(string: (said.length > 0 ? " · " : "") + part))
            let width = next.boundingRect(with: CGSize(width: CGFloat.greatestFiniteMagnitude, height: 40), options: [], context: nil).width
            next.addAttribute(.font, value: font, range: NSRange(location: 0, length: next.length))
            if room > 0, i > 0 || !asks.isEmpty, max(width, next.size().width) > room { break }
            said = next
        }
        words.attributedText = said
    }

    private var laid: CGFloat = 0
    override func layoutSubviews() {
        super.layoutSubviews()
        if bounds.width != laid { laid = bounds.width; write(); fit() }
    }
}

/// One row of the agents' list: who and how it stands, its task, what it is doing now; or a section's heading.
@available(iOS 26.0, *)
private final class AgentRow: UIControl {
    let key: String, heads: Bool
    private let dot = UIView(), name = UILabel(), side = UILabel(), task = UILabel(), now = UILabel(), left = UILabel()

    init(_ v: [String: String]) {
        key = v["key"] ?? ""
        heads = v["head"] != nil
        super.init(frame: .zero)
        for (l, style, ink) in [(name, .subheadline, .label), (side, .caption1, .secondaryLabel), (task, .footnote, .label), (now, .footnote, .secondaryLabel), (left, .caption1, .secondaryLabel)] as [(UILabel, UIFont.TextStyle, UIColor)] {
            l.font = .preferredFont(forTextStyle: style)
            l.adjustsFontForContentSizeCategory = true
            l.maximumContentSizeCategory = .extraExtraLarge
            l.textColor = ink
        }
        if heads { name.font = .preferredFont(forTextStyle: .caption1); name.textColor = .secondaryLabel }
        else { name.font = UIFontMetrics(forTextStyle: .subheadline).scaledFont(for: .systemFont(ofSize: 15, weight: .semibold), maximumPointSize: 22) }
        dot.layer.cornerRadius = 3.5
        for l in [side, left] { l.setContentCompressionResistancePriority(.required, for: .horizontal); l.setContentHuggingPriority(.required, for: .horizontal) }
        let top = UIStackView(arrangedSubviews: [name, side]), low = UIStackView(arrangedSubviews: [now, left])
        let all = UIStackView(arrangedSubviews: [top, task, low])
        for h in [top, low] { h.spacing = 8; h.alignment = .firstBaseline }
        all.axis = .vertical
        all.spacing = 2
        all.isUserInteractionEnabled = false
        for v in [all, dot] { v.translatesAutoresizingMaskIntoConstraints = false; addSubview(v) }
        NSLayoutConstraint.activate([
            all.leadingAnchor.constraint(equalTo: leadingAnchor, constant: heads ? 16 : 32), all.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -16),
            all.topAnchor.constraint(equalTo: topAnchor, constant: 7), all.bottomAnchor.constraint(equalTo: bottomAnchor, constant: -7),
            dot.widthAnchor.constraint(equalToConstant: 7), dot.heightAnchor.constraint(equalToConstant: 7),
            dot.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 16), dot.centerYAnchor.constraint(equalTo: name.centerYAnchor),
        ])
        isAccessibilityElement = true
        accessibilityTraits = heads ? .header : key.isEmpty ? .staticText : .button
        say(v)
    }

    required init?(coder: NSCoder) { fatalError("not used") }
    override var isHighlighted: Bool { didSet { backgroundColor = isHighlighted && !key.isEmpty ? .tertiarySystemFill : .clear } }

    func say(_ v: [String: String]) {
        for (l, k) in [(name, heads ? "head" : "name"), (side, "side"), (task, "task"), (now, "now"), (left, "left")] {
            l.text = v[k]
            l.isHidden = (v[k] ?? "").isEmpty
        }
        now.superview?.isHidden = now.isHidden && left.isHidden
        dot.isHidden = heads || (v["tone"] ?? "").isEmpty
        dot.backgroundColor = ["run": .systemGreen, "warn": .systemOrange, "bad": .systemRed][v["tone"] ?? ""] ?? .tertiaryLabel
        accessibilityLabel = ["head", "name", "side", "task", "now", "left"].compactMap { v[$0] }.filter { !$0.isEmpty }.joined(separator: ", ")
    }
}

/// The files waiting to go with the message: a picture or a name, how far it got, a key to take it out.
@available(iOS 26.0, *)
private final class FileTray: UIScrollView {
    var onRemove: ((String) -> Void)?
    private let row = UIStackView()
    private var height: NSLayoutConstraint!, pictures: [String: UIImage] = [:]

    init() {
        super.init(frame: .zero)
        showsHorizontalScrollIndicator = false
        row.spacing = 8
        row.translatesAutoresizingMaskIntoConstraints = false
        addSubview(row)
        height = heightAnchor.constraint(equalToConstant: 0)
        NSLayoutConstraint.activate([
            height, row.topAnchor.constraint(equalTo: contentLayoutGuide.topAnchor, constant: 10),
            row.leadingAnchor.constraint(equalTo: contentLayoutGuide.leadingAnchor, constant: 10),
            row.trailingAnchor.constraint(equalTo: contentLayoutGuide.trailingAnchor, constant: -10),
        ])
    }

    required init?(coder: NSCoder) { fatalError("not used") }

    func show(_ files: [[String: Any]]) {
        row.arrangedSubviews.forEach { $0.removeFromSuperview() }
        let keys = Set(files.compactMap { $0["key"] as? String })
        pictures = pictures.filter { keys.contains($0.key) }
        for f in files {
            guard let key = f["key"] as? String else { continue }
            if let b64 = f["picture"] as? String, let data = Data(base64Encoded: b64) { pictures[key] = UIImage(data: data) }
            row.addArrangedSubview(cell(f, key))
        }
        height.constant = files.isEmpty ? 0 : 66
    }

    private func cell(_ f: [String: Any], _ key: String) -> UIView {
        let name = f["name"] as? String ?? "", state = f["state"] as? String ?? "", box = UIView()
        box.backgroundColor = .tertiarySystemFill
        box.layer.cornerRadius = 12
        box.clipsToBounds = true
        box.translatesAutoresizingMaskIntoConstraints = false
        let picture = UIImageView(image: pictures[key]), words = UILabel(), off = UIButton(type: .custom)
        picture.contentMode = .scaleAspectFill
        words.font = .preferredFont(forTextStyle: .caption1)
        words.lineBreakMode = .byTruncatingMiddle
        words.textAlignment = .center
        words.text = state == "up" ? "\(f["pct"] as? Int ?? 0)%" : pictures[key] == nil ? name : nil
        words.textColor = state == "err" ? .systemRed : pictures[key] == nil ? .label : .white
        picture.alpha = state == "up" ? 0.6 : 1
        off.accessibilityLabel = f["remove"] as? String
        off.setImage(UIImage(systemName: "xmark.circle.fill", withConfiguration: UIImage.SymbolConfiguration(paletteColors: [.white, .black.withAlphaComponent(0.6)]).applying(UIImage.SymbolConfiguration(pointSize: 18, weight: .semibold))), for: .normal)
        off.addAction(UIAction { [weak self] _ in self?.onRemove?(key) }, for: .touchUpInside)
        for v in [picture, words, off] { v.translatesAutoresizingMaskIntoConstraints = false; box.addSubview(v) }
        NSLayoutConstraint.activate([
            box.heightAnchor.constraint(equalToConstant: 56), box.widthAnchor.constraint(equalToConstant: pictures[key] == nil ? 132 : 56),
            picture.topAnchor.constraint(equalTo: box.topAnchor), picture.bottomAnchor.constraint(equalTo: box.bottomAnchor),
            picture.leadingAnchor.constraint(equalTo: box.leadingAnchor), picture.trailingAnchor.constraint(equalTo: box.trailingAnchor),
            words.leadingAnchor.constraint(equalTo: box.leadingAnchor, constant: 8), words.centerYAnchor.constraint(equalTo: box.centerYAnchor),
            words.trailingAnchor.constraint(equalTo: box.trailingAnchor, constant: pictures[key] == nil ? -28 : -8),
            off.topAnchor.constraint(equalTo: box.topAnchor, constant: 3), off.trailingAnchor.constraint(equalTo: box.trailingAnchor, constant: -3),
            off.widthAnchor.constraint(equalToConstant: 20), off.heightAnchor.constraint(equalToConstant: 20),
        ])
        return box
    }
}
