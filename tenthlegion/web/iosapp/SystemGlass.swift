// SPDX-License-Identifier: MIT
// The system's Liquid Glass for page elements (iOS 26+): WebKit draws `-apple-visual-effect: -apple-system-glass-material` only for
// a web view that uses the system appearance, a switch WebKit has but does not publish. The App Store build is compiled
// without it (JV_PUBLIC, App Review 2.5.1); there and on older systems css/phone.css falls back to its frosted material.
import WebKit

enum SystemGlass {
    static func open(to config: WKWebViewConfiguration) {
        #if !JV_PUBLIC
        guard #available(iOS 26.0, *), config.preferences.responds(to: NSSelectorFromString("_setUseSystemAppearance:")) else { return }
        config.preferences.setValue(true, forKey: "useSystemAppearance")
        #endif
    }
}
