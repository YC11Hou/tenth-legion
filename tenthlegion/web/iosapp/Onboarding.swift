// SPDX-License-Identifier: MIT
// First open of the App Store build (design 5.2): three welcome pages, the AI data notice (5.3), then scan / demo.
// A paired phone never gets here; the dev build (Front.on == false) goes straight to PairingView as before.
import UIKit

final class OnboardingController: UIViewController {
    enum Step: Equatable { case welcome(Int), consent, connect, reask(String) }

    static let seenKey = "tenthlegion.welcome.seen"
    var onScan: ((String?) -> Void)?            // open PairingView, with a link the Camera app already read
    var onDemo: (() -> Void)?
    var onAnswer: ((Bool) -> Void)?             //.reask only
    var link: String?                           // tenthlegion-pair:// that opened the app before he had agreed

    private var step: Step
    private let symbol = UIImageView()
    private let heading = OnboardingController.label("", .title1, bold: true)
    private let body = OnboardingController.label("", .body)
    private let note = OnboardingController.label("", .subheadline)
    private let dots = UIPageControl()
    private let back = UIButton(configuration: .plain())
    private let buttons = UIStackView()

    /// Where a phone with no Mac starts: the welcome once, then whatever is still missing.
    static func start() -> Step {
        if !UserDefaults.standard.bool(forKey: seenKey) { return .welcome(0) }
        return Consent.service == nil ? .consent : .connect
    }

    init(_ step: Step) {
        self.step = step
        super.init(nibName: nil, bundle: nil)
        modalPresentationStyle = .fullScreen
    }

    required init?(coder: NSCoder) { fatalError() }

    static func label(_ text: String, _ style: UIFont.TextStyle, bold: Bool = false) -> UILabel {
        let l = UILabel()
        l.text = text
        l.numberOfLines = 0
        l.textAlignment = .center
        l.adjustsFontForContentSizeCategory = true
        let font = UIFont.preferredFont(forTextStyle: style)
        l.font = bold ? UIFont(descriptor: font.fontDescriptor.withSymbolicTraits(.traitBold) ?? font.fontDescriptor, size: 0) : font
        return l
    }

    static func button(_ title: String, _ config: UIButton.Configuration, _ action: @escaping () -> Void) -> UIButton {
        var config = config
        config.title = title
        config.buttonSize = .large
        config.cornerStyle = .large
        let b = UIButton(configuration: config, primaryAction: UIAction { _ in action() })
        b.tintColor = tenthlegionAccent
        return b
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = tenthlegionPaper
        symbol.contentMode = .center
        symbol.tintColor = tenthlegionAccent
        symbol.preferredSymbolConfiguration = UIImage.SymbolConfiguration(pointSize: 72, weight: .regular)
        heading.accessibilityTraits = .header
        body.textColor = tenthlegionSoft
        note.textColor = tenthlegionSoft
        dots.numberOfPages = 3
        dots.isUserInteractionEnabled = false
        dots.currentPageIndicatorTintColor = tenthlegionAccent
        dots.pageIndicatorTintColor = .tertiaryLabel
        back.configuration?.image = UIImage(systemName: "chevron.left")
        back.accessibilityIdentifier = "onboard.back"
        back.accessibilityLabel = L("native.welcome.back")
        back.tintColor = tenthlegionAccent
        back.addAction(UIAction { [weak self] _ in self?.goBack() }, for: .touchUpInside)
        buttons.axis = .vertical
        buttons.spacing = 10

        let text = UIStackView(arrangedSubviews: [symbol, heading, body, note])
        text.axis = .vertical
        text.spacing = 14
        text.setCustomSpacing(28, after: symbol)
        let scroll = UIScrollView()
        scroll.alwaysBounceVertical = false
        scroll.addSubview(text)
        let legal = UIStackView(arrangedSubviews: ["privacy", "terms"].map { page in
            var config = UIButton.Configuration.plain()
            config.title = L("native.legal." + page)
            config.buttonSize = .small
            let b = UIButton(configuration: config, primaryAction: UIAction { [weak self] _ in
                if let self { LegalController.present(page, from: self) }
            })
            b.tintColor = tenthlegionSoft
            b.accessibilityIdentifier = "legal." + page
            return b
        })
        legal.distribution = .equalCentering
        legal.spacing = 8
        let legalRow = UIView()
        legalRow.addSubview(legal)
        let foot = UIStackView(arrangedSubviews: [dots, buttons, legalRow])
        foot.axis = .vertical
        foot.spacing = 12
        for v in [scroll, text, foot, back, legal] { v.translatesAutoresizingMaskIntoConstraints = false }
        for v in [scroll, foot, back] { view.addSubview(v) }
        let safe = view.safeAreaLayoutGuide, frame = scroll.frameLayoutGuide, content = scroll.contentLayoutGuide
        let gap = UILayoutGuide()           // symbol and heading sit at the same height on every page
        scroll.addLayoutGuide(gap)
        let low = gap.heightAnchor.constraint(equalTo: frame.heightAnchor, multiplier: 0.16)
        low.priority = .defaultHigh
        let fill = content.heightAnchor.constraint(equalTo: frame.heightAnchor)
        fill.priority = .defaultLow
        NSLayoutConstraint.activate([
            back.leadingAnchor.constraint(equalTo: safe.leadingAnchor, constant: 4),
            back.topAnchor.constraint(equalTo: safe.topAnchor, constant: 4),
            back.widthAnchor.constraint(greaterThanOrEqualToConstant: 44),
            back.heightAnchor.constraint(greaterThanOrEqualToConstant: 44),
            scroll.leadingAnchor.constraint(equalTo: safe.leadingAnchor),
            scroll.trailingAnchor.constraint(equalTo: safe.trailingAnchor),
            scroll.topAnchor.constraint(equalTo: back.bottomAnchor),
            scroll.bottomAnchor.constraint(equalTo: foot.topAnchor, constant: -12),
            content.widthAnchor.constraint(equalTo: frame.widthAnchor),
            content.heightAnchor.constraint(greaterThanOrEqualTo: frame.heightAnchor),
            fill, low,
            gap.topAnchor.constraint(equalTo: content.topAnchor),
            text.topAnchor.constraint(equalTo: gap.bottomAnchor),
            symbol.heightAnchor.constraint(equalToConstant: 88),
            text.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 28),
            text.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -28),
            text.bottomAnchor.constraint(lessThanOrEqualTo: content.bottomAnchor, constant: -12),
            foot.leadingAnchor.constraint(equalTo: safe.leadingAnchor, constant: 24),
            foot.trailingAnchor.constraint(equalTo: safe.trailingAnchor, constant: -24),
            foot.bottomAnchor.constraint(equalTo: safe.bottomAnchor, constant: -8),
            legal.topAnchor.constraint(equalTo: legalRow.topAnchor),
            legal.bottomAnchor.constraint(equalTo: legalRow.bottomAnchor),
            legal.centerXAnchor.constraint(equalTo: legalRow.centerXAnchor),
        ])
        for (side, move) in [(UISwipeGestureRecognizer.Direction.left, #selector(swipedOn)), (.right, #selector(swipedBack))] {
            let swipe = UISwipeGestureRecognizer(target: self, action: move)
            swipe.direction = side
            view.addGestureRecognizer(swipe)
        }
        paint()
    }

    @objc private func swipedOn() { if case .welcome(let n) = step { go(n < 2 ? .welcome(n + 1) : .consent) } }
    @objc private func swipedBack() { if !back.isHidden { goBack() } }

    private func go(_ next: Step) {
        if next == .consent { UserDefaults.standard.set(true, forKey: Self.seenKey) }
        step = next
        UIView.transition(with: view, duration: UIAccessibility.isReduceMotionEnabled ? 0 : 0.2, options: .transitionCrossDissolve) { self.paint() }
        UIAccessibility.post(notification: .screenChanged, argument: heading)
    }

    private func goBack() {
        switch step {
        case .welcome(let n): go(.welcome(max(0, n - 1)))
        case .consent: go(.welcome(2))
        case .connect: go(.consent)
        case .reask: break
        }
    }

    private func paint() {
        var actions: [UIButton] = []
        note.text = nil
        dots.isHidden = true
        back.isHidden = false
        func show(_ icon: String, _ key: String, _ vars: [String: Any] = [:]) {
            symbol.image = UIImage(systemName: icon)
            heading.text = L("native.\(key).title")
            body.text = L("native.\(key).body", vars)
        }
        switch step {
        case .welcome(let n):
            show(["macbook.and.iphone", "checklist", "lock.shield"][n], "welcome.\(n + 1)")
            dots.isHidden = false
            dots.currentPage = n
            back.isHidden = n == 0
            actions = [Self.button(L("native.welcome.next"), .tenthlegion) { [weak self] in self?.swipedOn() }]
        case .consent:
            show("sparkles", "consent", ["service": Consent.usual])
            actions = [Self.button(L("native.consent.agree"), .tenthlegion) { [weak self] in
                Consent.agree(Consent.usual)
                self?.go(.connect)
                if let link = self?.link { self?.link = nil; self?.onScan?(link) }
            }, Self.button(L("native.consent.disagree"), .gray()) { [weak self] in
                Consent.clear()
                self?.go(.connect)
            }]
        case .connect:
            show("qrcode.viewfinder", "connect")
            if Consent.service != nil {
                actions = [Self.button(L("native.connect.scan"), .tenthlegion) { [weak self] in self?.onScan?(nil) }]
            } else {
                note.text = L("native.connect.needConsent")
                actions = [Self.button(L("native.connect.review"), .tenthlegion) { [weak self] in self?.go(.consent) }]
            }
            if Demo.invite != nil { actions.append(Self.button(L("native.connect.demo"), .gray()) { [weak self] in self?.onDemo?() }) }
        case .reask(let service):
            show("sparkles", "reask", ["service": service])
            note.text = L("native.reask.note")
            back.isHidden = true
            actions = [Self.button(L("native.consent.agree"), .tenthlegion) { [weak self] in self?.onAnswer?(true) },
                       Self.button(L("native.reask.disagree"), .gray()) { [weak self] in self?.onAnswer?(false) }]
        }
        // Only on a change, outside the cross-dissolve: a stack view counts repeated isHidden sets made in an animation.
        UIView.performWithoutAnimation { if note.isHidden != (note.text == nil) { note.isHidden = note.text == nil } }
        buttons.arrangedSubviews.forEach { $0.removeFromSuperview() }
        for (i, b) in actions.enumerated() {
            b.accessibilityIdentifier = ["onboard.primary", "onboard.second"][i]      // tests/33-native/public.py
            buttons.addArrangedSubview(b)
        }
    }
}

extension UIButton.Configuration {
    /// The accent button; dark text on the lighter accent of the dark look, where white is hard to read.
    static var tenthlegion: UIButton.Configuration {
        var config = filled()
        config.baseForegroundColor = UIColor { $0.userInterfaceStyle == .dark ? tenthlegionPaper.resolvedColor(with: $0) : .white }
        return config
    }
}
