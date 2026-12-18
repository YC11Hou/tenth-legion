// SPDX-License-Identifier: MIT
// BaseMenu.swift: the Base manager in the menu bar (design 7.2): link status, add a device by QR + 4-digit code,
// the device list with removal, and opening the chat window. All socket I/O runs on a background queue.
import Cocoa
import WebKit

final class BaseMenu: NSObject, NSMenuDelegate {
    let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    let menu = NSMenu()
    let openMain: () -> Void
    let io = DispatchQueue(label: "tenthlegion.link.io")
    var state = LinkState()
    var menuOpen = false
    var busy = false
    var shown = ""                 // signature of the menu as built, so an open menu is only rebuilt on a real change
    var slow: Timer?
    var fast: Timer?
    lazy var pair = PairWindow(owner: self)
    var eraseOff: String? = L("native.base.eraseOwn")      // why "Delete All Tenth Legion Data" is unavailable; nil = available

    init(openMain: @escaping () -> Void) {
        self.openMain = openMain
        super.init()
        let img = NSImage(systemSymbolName: "circle.hexagongrid", accessibilityDescription: "Tenth Legion Base")
        img?.isTemplate = true
        item.button?.image = img
        item.button?.imagePosition = .imageLeading
        menu.delegate = self
        menu.autoenablesItems = false
        item.menu = menu
        rebuild()
        refresh()
        checkErase()
        slow = every(15) { [weak self] in self?.refresh() }
        if let dir = ProcessInfo.processInfo.environment["TENTHLEGION_BASE_SNAPSHOT"], !dir.isEmpty { snapshot(to: dir) }
    }

    private func every(_ s: TimeInterval, _ f: @escaping () -> Void) -> Timer {
        let t = Timer(timeInterval: s, repeats: true) { _ in f() }
        RunLoop.main.add(t, forMode: .common)   //.common: keeps firing while the menu is tracking
        return t
    }

    // Fast polling (2.5 s) only while the menu or the add-device window is open.
    func updatePolling() {
        let want = menuOpen || pair.window.isVisible
        if want && fast == nil { fast = every(2.5) { [weak self] in self?.refresh() } }
        if !want { fast?.invalidate(); fast = nil }
    }

    func refresh(then: (() -> Void)? = nil) {
        guard !busy else { return }
        busy = true
        let wantPair = pair.window.isVisible
        io.async {
            let s = LinkClient.fetch(wantPair: wantPair)
            DispatchQueue.main.async {
                self.busy = false
                self.state = s
                self.rebuild()
                self.pair.render(s)
                then?()
            }
        }
    }

    func menuWillOpen(_ m: NSMenu) { guard m === menu else { return }; menuOpen = true; updatePolling(); refresh() }
    func menuDidClose(_ m: NSMenu) { guard m === menu else { return }; menuOpen = false; updatePolling() }

    var statusLine: String {
        guard state.up else { return L("native.base.down") }
        if let e = state.error { return L("native.base.error", ["error": e]) }
        return L("native.base.status", ["relay": state.relayText, "n": state.online.count])
    }

    func rebuild() {
        let sig = "\(statusLine)|\(eraseOff ?? "")|\(state.pending.map { $0.sid })|" + state.devices.map {
            "\($0.dev),\($0.name),\($0.online),\($0.lastSeen ?? 0),\($0.push),\($0.app ?? "")"
        }.joined(separator: ";")
        guard sig != shown else { return }
        shown = sig
        menu.removeAllItems()
        let head = NSMenuItem(title: statusLine, action: nil, keyEquivalent: "")
        head.isEnabled = false
        if !state.up || state.error != nil {
            head.attributedTitle = NSAttributedString(string: statusLine, attributes: [.font: NSFont.menuFont(ofSize: 0), .foregroundColor: NSColor.systemOrange])
        }
        menu.addItem(head)
        if state.up, !state.pending.isEmpty {
            menu.addItem(action(L("native.base.pendingPair", ["n": state.pending.count]), #selector(showPair)))
        }
        menu.addItem(.separator())
        let add = action(L("native.base.addDevice"), #selector(showPair))
        add.isEnabled = state.up && state.error == nil
        menu.addItem(add)
        let devs = NSMenuItem(title: L("native.base.devices"), action: nil, keyEquivalent: "")
        devs.submenu = deviceMenu()
        devs.isEnabled = state.up
        menu.addItem(devs)
        menu.addItem(.separator())
        menu.addItem(action(L("native.base.openChat"), #selector(openChat)))
        menu.addItem(.separator())
        let erase = action(L("native.base.erase"), #selector(eraseAll))
        erase.isEnabled = eraseOff == nil
        menu.addItem(erase)
        if let why = eraseOff {
            let row = NSMenuItem(title: L("native.base.eraseOff", ["why": why]), action: nil, keyEquivalent: "")
            row.attributedTitle = NSAttributedString(string: row.title, attributes: [.font: NSFont.menuFont(ofSize: 11), .foregroundColor: NSColor.tertiaryLabelColor])
            row.isEnabled = false
            menu.addItem(row)
        }
        item.button?.appearsDisabled = !state.up
        item.button?.title = state.pending.isEmpty ? "" : " \(state.pending.count)"
    }

    private func action(_ title: String, _ sel: Selector) -> NSMenuItem {
        let m = NSMenuItem(title: title, action: sel, keyEquivalent: "")
        m.target = self
        return m
    }

    private func deviceMenu() -> NSMenu {
        let sub = NSMenu()
        sub.autoenablesItems = false
        if state.devices.isEmpty {
            let none = NSMenuItem(title: L("native.base.noDevices"), action: nil, keyEquivalent: "")
            none.isEnabled = false
            sub.addItem(none)
        }
        for d in state.devices {
            let row = NSMenuItem(title: d.name, action: nil, keyEquivalent: "")
            let t = NSMutableAttributedString(string: "● ", attributes: [.foregroundColor: d.online ? NSColor.systemGreen : NSColor.tertiaryLabelColor])
            t.append(NSAttributedString(string: d.name, attributes: [.font: NSFont.menuFont(ofSize: 0), .foregroundColor: NSColor.labelColor]))
            t.append(NSAttributedString(string: "  \(d.model)", attributes: [.font: NSFont.menuFont(ofSize: 12), .foregroundColor: NSColor.secondaryLabelColor]))
            row.attributedTitle = t
            let m = NSMenu()
            m.autoenablesItems = false
            for line in [
                L("native.base.model", ["model": d.model.isEmpty ? L("native.base.unknown") : d.model]),
                d.online ? L("native.base.onlineNow") : (d.lastSeen.map { L("native.base.lastSeen", ["at": LocalClock.stamp($0)]) } ?? L("native.base.neverSeen")),
                L("native.base.appPush", ["app": d.app ?? L("native.base.unknown"), "push": d.push ? L("native.base.pushOn") : L("native.base.pushOff")]),
                L("native.base.pairedAt", ["at": LocalClock.stamp(d.paired)]),
            ] {
                let i = NSMenuItem(title: line, action: nil, keyEquivalent: "")
                i.isEnabled = false
                m.addItem(i)
            }
            m.addItem(.separator())
            let rm = action(L("native.base.removeEllipsis"), #selector(revoke(_:)))
            rm.representedObject = d.dev
            m.addItem(rm)
            row.submenu = m
            sub.addItem(row)
        }
        return sub
    }

    @objc func showPair() {
        pair.show()
        updatePolling()
        refresh()
    }

    /// The interface language changed while running: what was built with the old words is built again.
    func relabel() {
        let open = pair.window.isVisible
        pair.window.close()
        pair = PairWindow(owner: self)
        rebuild()
        checkErase()
        if open { showPair() } else { refresh() }
    }

    @objc func openChat() { openMain() }

    @objc func revoke(_ sender: NSMenuItem) {
        guard let dev = sender.representedObject as? String, let d = state.devices.first(where: { $0.dev == dev }) else { return }
        let a = NSAlert()
        a.messageText = L("native.base.removeAsk", ["name": d.name])
        a.informativeText = L("native.base.removeNote")
        a.addButton(withTitle: L("native.base.remove")).hasDestructiveAction = true
        a.addButton(withTitle: L("native.common.cancel"))
        NSApp.activate(ignoringOtherApps: true)
        guard a.runModal() == .alertFirstButtonReturn else { return }
        io.async {
            let err = LinkClient.act(["cmd": "revoke", "dev": dev])
            DispatchQueue.main.async {
                if let err = err {
                    let e = NSAlert()
                    e.messageText = L("native.base.removeFailed", ["name": d.name])
                    e.informativeText = err
                    e.runModal()
                }
                self.refresh()
            }
        }
    }

    // core/erase.py decides and deletes; this only asks. An app built without TENTHLEGION_HOME never gets past checkErase.
    private static func runErase(_ args: [String]) -> (code: Int32, out: String) {
        let p = Process(), pipe = Pipe()
        p.executableURL = URL(fileURLWithPath: "/Library/Developer/CommandLineTools/usr/bin/python3")
        p.arguments = [tenthlegionHome + "/tenthlegion/core/erase.py"] + args
        p.environment = ProcessInfo.processInfo.environment.merging(["TENTHLEGION_HOME": tenthlegionData, "LANG": "en_US.UTF-8"]) { $1 }
        p.standardOutput = pipe
        p.standardError = pipe
        do { try p.run() } catch { return (-1, error.localizedDescription) }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        p.waitUntilExit()
        return (p.terminationStatus, String(decoding: data, as: UTF8.self))
    }

    func checkErase() {
        guard info["TenthLegionData"] is String else { return }
        io.async {
            let (_, out) = Self.runErase(["--check"])
            let said = (try? JSONSerialization.jsonObject(with: Data(out.utf8))) as? [String: Any]
            let why = said?["ok"] as? Bool == true ? nil : (said?["why"] as? String ?? L("native.base.unknown"))
            DispatchQueue.main.async { self.eraseOff = why; self.rebuild() }
        }
    }

    @objc func eraseAll() {
        guard eraseOff == nil else { return }
        let a = NSAlert(), field = NSTextField(frame: NSRect(x: 0, y: 0, width: 240, height: 24))
        a.alertStyle = .critical
        a.messageText = L("native.base.eraseAsk")
        a.informativeText = L("native.base.eraseNote", ["path": tenthlegionData, "phrase": "DELETE"])
        a.accessoryView = field
        a.addButton(withTitle: L("native.common.cancel"))
        a.addButton(withTitle: L("native.base.eraseGo")).hasDestructiveAction = true
        a.window.initialFirstResponder = field
        NSApp.activate(ignoringOtherApps: true)
        guard a.runModal() == .alertSecondButtonReturn else { return }
        let typed = field.stringValue
        io.async {
            let (code, out) = Self.runErase(["--confirm", typed])
            DispatchQueue.main.async {
                let done = NSAlert()
                done.messageText = L(code == 0 ? "native.base.eraseDone" : "native.base.eraseFailed")
                done.informativeText = out
                done.runModal()
                guard code == 0 else { return self.refresh() }
                WKWebsiteDataStore.default().removeData(ofTypes: WKWebsiteDataStore.allWebsiteDataTypes(), modifiedSince: .distantPast) {
                    NSApp.terminate(nil)
                }
            }
        }
    }

    func decide(_ p: PendingPair, allow: Bool) {
        io.async {
            let err = LinkClient.act(["cmd": allow ? "approve" : "deny", "sid": p.sid])
            DispatchQueue.main.async {
                self.pair.note(err.map { L("native.base.failed", ["error": $0]) } ?? (allow ? L("native.base.allowed", ["name": p.name]) : L("native.base.denied", ["name": p.name])))
                self.refresh()
            }
        }
    }

    // Debug (TENTHLEGION_BASE_SNAPSHOT=<dir>): open the add-device window, then write pair.png and menu.png
    // drawn by the app itself (works with the lid closed, no Screen Recording permission) and quit.
    func snapshot(to dir: String) {
        DispatchQueue.main.asyncAfter(deadline: .now() + 1) { self.showPair() }
        DispatchQueue.main.asyncAfter(deadline: .now() + 5) {
            self.shown = ""
            self.rebuild()
            try? FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
            if let frame = self.pair.window.contentView?.superview ?? self.pair.window.contentView {
                writePNG(frame, dir + "/pair.png")
            }
            writePNG(MenuPicture(menu: self.menu, icon: self.item.button?.image), dir + "/menu.png")
            NSApp.terminate(nil)
        }
    }
}

func writePNG(_ v: NSView, _ path: String) {
    v.layoutSubtreeIfNeeded()
    guard let rep = v.bitmapImageRepForCachingDisplay(in: v.bounds) else { return }
    v.cacheDisplay(in: v.bounds, to: rep)
    try? rep.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: path))
}

final class PairWindow: NSObject, NSWindowDelegate {
    unowned let owner: BaseMenu
    let window: NSWindow
    let hint = NSTextField(labelWithString: L("native.base.scanHint"))
    let qr = NSImageView()
    let expiry = NSTextField(labelWithString: "")
    let pendingBox = NSStackView()
    let who = NSTextField(labelWithString: "")
    let code = NSTextField(labelWithString: "")
    let more = NSTextField(labelWithString: "")
    let msg = NSTextField(labelWithString: "")
    let line = NSBox()
    var current: PendingPair?
    var qrText = ""
    var expires: Double?
    var tick: Timer?
    static let side: CGFloat = 240

    init(owner: BaseMenu) {
        self.owner = owner
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 340, height: 560), styleMask: [.titled, .closable],
                          backing: .buffered, defer: false)
        super.init()
        window.title = L("native.base.addDeviceTitle")
        window.isReleasedWhenClosed = false
        window.delegate = self
        hint.font = .systemFont(ofSize: 13)
        hint.textColor = .secondaryLabelColor
        qr.imageScaling = .scaleNone
        qr.wantsLayer = true
        qr.layer?.backgroundColor = NSColor.white.cgColor
        qr.layer?.cornerRadius = 10
        qr.widthAnchor.constraint(equalToConstant: Self.side + 24).isActive = true
        qr.heightAnchor.constraint(equalToConstant: Self.side + 24).isActive = true
        expiry.font = .monospacedDigitSystemFont(ofSize: 12, weight: .regular)
        expiry.textColor = .secondaryLabelColor
        who.font = .systemFont(ofSize: 14, weight: .semibold)
        who.alignment = .center
        code.font = .monospacedDigitSystemFont(ofSize: 44, weight: .semibold)
        code.textColor = .labelColor
        let check = NSTextField(wrappingLabelWithString: L("native.base.checkCode"))
        check.font = .systemFont(ofSize: 12)
        check.textColor = .secondaryLabelColor
        check.alignment = .center
        more.font = .systemFont(ofSize: 11)
        more.textColor = .tertiaryLabelColor
        let deny = NSButton(title: L("native.base.deny"), target: self, action: #selector(denyIt))
        let allow = NSButton(title: L("native.base.allow"), target: self, action: #selector(allowIt))
        allow.keyEquivalent = "\r"
        deny.controlSize = .large
        allow.controlSize = .large
        let buttons = NSStackView(views: [deny, allow])
        buttons.spacing = 12
        pendingBox.orientation = .vertical
        pendingBox.alignment = .centerX
        pendingBox.spacing = 6
        for v in [who, code, check, buttons, more] as [NSView] { pendingBox.addArrangedSubview(v) }
        pendingBox.setCustomSpacing(14, after: check)
        check.preferredMaxLayoutWidth = 280
        msg.font = .systemFont(ofSize: 12)
        msg.textColor = .secondaryLabelColor
        line.boxType = .separator
        let stack = NSStackView(views: [hint, qr, expiry, line, pendingBox, msg])
        stack.orientation = .vertical
        stack.alignment = .centerX
        stack.spacing = 10
        stack.edgeInsets = NSEdgeInsets(top: 18, left: 20, bottom: 18, right: 20)
        line.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -40).isActive = true
        window.contentView = stack
        render(LinkState())
    }

    func show() {
        if !window.isVisible { window.center() }
        NSApp.activate(ignoringOtherApps: true)
        window.makeKeyAndOrderFront(nil)
        tick?.invalidate()
        let t = Timer(timeInterval: 1, repeats: true) { [weak self] _ in self?.countdown() }
        RunLoop.main.add(t, forMode: .common)
        tick = t
    }

    func windowWillClose(_ n: Notification) {
        tick?.invalidate(); tick = nil
        DispatchQueue.main.async { self.owner.updatePolling() }
    }

    func note(_ s: String) { msg.stringValue = s }

    func render(_ s: LinkState) {
        if !s.up || s.error != nil {
            hint.stringValue = s.up ? L("native.base.error", ["error": s.error ?? ""]) : L("native.base.downNoAdd")
            hint.alignment = .center
            qr.image = nil
            qr.isHidden = true
            qrText = ""
            expires = nil
            expiry.isHidden = true
            line.isHidden = true
            pendingBox.isHidden = true
            fit()
            return
        }
        hint.stringValue = L("native.base.scanHint")
        qr.isHidden = false
        expiry.isHidden = false
        line.isHidden = false
        if let u = s.pairURL, u != qrText {
            qrText = u
            qr.image = QRCode.image(u, side: Self.side)
        }
        expires = s.pairExpires
        countdown()
        current = s.pending.first
        pendingBox.isHidden = current == nil
        if let p = current {
            who.stringValue = L("native.base.wantsPair", ["name": p.name]) + (p.model.isEmpty ? "" : L("native.base.modelParen", ["model": p.model]))
            code.stringValue = p.code.map(String.init).joined(separator: " ")
            more.stringValue = s.pending.count > 1 ? L("native.base.moreQueued", ["n": s.pending.count - 1]) : ""
            more.isHidden = more.stringValue.isEmpty
        }
        fit()
    }

    // Window height follows the content (with or without a pending request), top edge kept in place.
    private func fit() {
        guard let v = window.contentView else { return }
        v.layoutSubtreeIfNeeded()
        let h = v.fittingSize.height
        var f = window.frame
        let nh = window.frameRect(forContentRect: NSRect(x: 0, y: 0, width: 340, height: h)).height
        guard abs(nh - f.height) > 0.5 else { return }
        f.origin.y += f.height - nh
        f.size.height = nh
        window.setFrame(f, display: true)
    }

    private func countdown() {
        guard let e = expires else { expiry.stringValue = qrText.isEmpty ? L("native.base.gettingCode") : ""; return }
        let left = Int(e - Date().timeIntervalSince1970)
        if current != nil {
            expiry.stringValue = L("native.base.codeHeld")
        } else if left > 0 {
            expiry.stringValue = L("native.base.expires", ["left": String(format: "%d:%02d", left / 60, left % 60)])
        } else {
            expiry.stringValue = L("native.base.newCode")
            owner.refresh()
        }
    }

    @objc func allowIt() { if let p = current { owner.decide(p, allow: true) } }
    @objc func denyIt() { if let p = current { owner.decide(p, allow: false) } }
}

// The menu drawn as a picture with the Devices path opened, for TENTHLEGION_BASE_SNAPSHOT (an NSMenu cannot be drawn offscreen).
final class MenuPicture: NSView {
    static let w: CGFloat = 250, rowH: CGFloat = 22, sepH: CGFloat = 11, bar: CGFloat = 26
    init(menu: NSMenu, icon: NSImage?) {
        var cols: [(NSMenu, Int?)] = []
        var m: NSMenu? = menu
        while let cur = m {
            let open = cur.items.firstIndex { $0.submenu != nil && $0.isEnabled }
            cols.append((cur, open))
            m = open.map { cur.items[$0].submenu! }
        }
        let heights = cols.map { c in c.0.items.reduce(CGFloat(12)) { $0 + ($1.isSeparatorItem ? Self.sepH : Self.rowH) } }
        // Each submenu starts level with its parent's highlighted row, as on screen.
        var drop: [CGFloat] = [0]
        for (i, c) in cols.enumerated().dropLast() {
            let above = c.0.items.prefix(c.1 ?? 0).reduce(CGFloat(0)) { $0 + ($1.isSeparatorItem ? Self.sepH : Self.rowH) }
            drop.append(drop[i] + above)
        }
        let H = Self.bar + 6 + zip(drop, heights).map { $0 + $1 }.max()! + 12
        super.init(frame: NSRect(x: 0, y: 0, width: CGFloat(cols.count) * (Self.w + 4) + 24, height: H))
        let strip = NSBox(frame: NSRect(x: 0, y: H - Self.bar, width: frame.width, height: Self.bar))
        strip.boxType = .custom; strip.borderWidth = 0; strip.fillColor = .windowBackgroundColor
        addSubview(strip)
        let iv = NSImageView(frame: NSRect(x: 18, y: H - Self.bar + 4, width: 18, height: 18))
        iv.image = icon
        iv.contentTintColor = .labelColor
        addSubview(iv)
        var x: CGFloat = 12
        for (k, (cur, open)) in cols.enumerated() {
            let h = heights[k], top = H - Self.bar - 6 - drop[k]
            let box = NSBox(frame: NSRect(x: x, y: top - h, width: Self.w, height: h))
            box.boxType = .custom; box.cornerRadius = 8; box.borderWidth = 1
            box.borderColor = .separatorColor; box.fillColor = .controlBackgroundColor
            addSubview(box)
            var y = top - 6
            for (i, it) in cur.items.enumerated() {
                if it.isSeparatorItem {
                    let s = NSBox(frame: NSRect(x: x + 10, y: y - Self.sepH / 2, width: Self.w - 20, height: 1))
                    s.boxType = .custom; s.borderWidth = 0; s.fillColor = .separatorColor
                    addSubview(s); y -= Self.sepH; continue
                }
                let hi = i == open
                if hi {
                    let sel = NSBox(frame: NSRect(x: x + 5, y: y - Self.rowH, width: Self.w - 10, height: Self.rowH))
                    sel.boxType = .custom; sel.borderWidth = 0; sel.cornerRadius = 4; sel.fillColor = .controlAccentColor
                    addSubview(sel)
                }
                let t = NSMutableAttributedString(attributedString: it.attributedTitle ?? NSAttributedString(string: it.title,
                    attributes: [.font: NSFont.menuFont(ofSize: 0), .foregroundColor: it.isEnabled ? NSColor.labelColor : NSColor.disabledControlTextColor]))
                if hi { t.addAttribute(.foregroundColor, value: NSColor.white, range: NSRange(location: 0, length: t.length)) }
                let l = NSTextField(labelWithAttributedString: t)
                l.frame = NSRect(x: x + 16, y: y - Self.rowH + 3, width: Self.w - 40, height: Self.rowH - 4)
                addSubview(l)
                if it.submenu != nil {
                    let a = NSTextField(labelWithString: "›")
                    a.textColor = hi ? .white : .secondaryLabelColor
                    a.frame = NSRect(x: x + Self.w - 22, y: y - Self.rowH + 3, width: 12, height: Self.rowH - 4)
                    addSubview(a)
                }
                y -= Self.rowH
            }
            x += Self.w + 4
        }
    }
    required init?(coder: NSCoder) { nil }
    override func draw(_ r: NSRect) { NSColor.windowBackgroundColor.blended(withFraction: 0.3, of: .gray)?.setFill(); r.fill() }
}
