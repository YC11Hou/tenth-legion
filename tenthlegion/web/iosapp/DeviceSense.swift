// SPDX-License-Identifier: MIT
// The phone as a device endpoint (tenthlegion/core/endpoints.py): system permissions the page may use, starting with
// location. Each sense hands its readings to the page (`Device.native`, static/js/device.js), which posts them to the
// Mac with this device's own session; nothing is stored or sent from here. Another permission is one more sense
// with the same shape: a capability name in tenthlegionShellCaps, a page call, start / stop with the foreground.
import CoreLocation
import WebKit

final class LocationSense: NSObject, CLLocationManagerDelegate {
    static let shared = LocationSense()

    weak var web: WKWebView?
    /// Simulator test server (`-TenthLegionSimOrigin`): never show the system prompt over screenshots; use only a grant set by simctl.
    var promptAllowed = true

    private let manager = CLLocationManager()
    private let geocoder = CLGeocoder()
    private var inFront = false
    private var updating = false
    private var last: CLLocation?
    private var named: (at: CLLocation, place: [String: String])?

    private override init() {
        super.init()
        manager.delegate = self
        manager.desiredAccuracy = kCLLocationAccuracyNearestTenMeters
        manager.distanceFilter = 20          // a street-level move; standing still costs nothing
        manager.activityType = .otherNavigation
    }

    private var granted: Bool {
        [.authorizedWhenInUse, .authorizedAlways].contains(manager.authorizationStatus)
    }

    /// Updates run only while the app is in front ("While Using the App"): no background mode, no battery cost when closed.
    func foreground(_ on: Bool) {
        inFront = on
        if on, granted { start() } else { stop() }
    }

    /// The page wants a current fix (he started typing): first ask for permission if never asked, else deliver a fresh one.
    func now() {
        switch manager.authorizationStatus {
        case .notDetermined:
            if promptAllowed { manager.requestWhenInUseAuthorization() }
        case .authorizedWhenInUse, .authorizedAlways:
            if let l = last, -l.timestamp.timeIntervalSinceNow < 15 { deliver(l) } else { stop(); start() }
        default:
            tell(["status": status()])
        }
    }

    /// A page that just loaded missed the fixes sent before it: hand it the last one (standing still sends no new one).
    func pageLoaded() {
        if let l = last { deliver(l) } else if manager.authorizationStatus != .notDetermined { tell(["status": status()]) }
    }

    private func start() {
        guard inFront, !updating else { return }
        updating = true
        manager.startUpdatingLocation()
    }

    private func stop() {
        guard updating else { return }
        updating = false
        manager.stopUpdatingLocation()
    }

    private func status() -> String {
        switch manager.authorizationStatus {
        case .authorizedWhenInUse, .authorizedAlways: return manager.accuracyAuthorization == .reducedAccuracy ? "approximate" : "granted"
        case .denied: return "denied"
        case .restricted: return "restricted"
        default: return "undetermined"
        }
    }

    func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
        NSLog("tenthlegion: location permission %@", status())
        tell(["status": status()])
        if granted { start() } else { stop() }
    }

    func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        guard let l = locations.last, l.horizontalAccuracy >= 0 else { return }
        last = l
        deliver(l)
        // The place name comes from the phone's own geocoder (the Mac calls no map service): again after 100 m or 5 minutes.
        if let n = named, n.at.distance(from: l) < 100, -n.at.timestamp.timeIntervalSinceNow < 300 { return }
        geocoder.cancelGeocode()
        geocoder.reverseGeocodeLocation(l) { [weak self] marks, _ in
            guard let self = self, let m = marks?.first else { return }
            var place: [String: String] = [:]
            let street = [m.subThoroughfare, m.thoroughfare].compactMap { $0 }.joined(separator: " ")
            let parts = [m.name, street.isEmpty ? nil : street, m.subLocality, m.locality, m.administrativeArea, m.country]
            var seen = Set<String>()
            place["place"] = parts.compactMap { $0 }.filter { !$0.isEmpty && seen.insert($0).inserted }.joined(separator: ", ")
            place["street"] = street
            place["city"] = m.locality ?? ""
            place["region"] = m.administrativeArea ?? ""
            place["country"] = m.country ?? ""
            place["cc"] = m.isoCountryCode ?? ""
            self.named = (l, place)
            self.deliver(l)
        }
    }

    func locationManager(_ manager: CLLocationManager, didFailWithError error: Error) {
        let e = error as NSError
        if e.domain == kCLErrorDomain, e.code == CLError.denied.rawValue { stop(); tell(["status": "denied"]) }
        else { NSLog("tenthlegion: location error %@", e.localizedDescription) }
    }

    private func deliver(_ l: CLLocation) {
        var fix: [String: Any] = ["lat": l.coordinate.latitude, "lon": l.coordinate.longitude, "acc": l.horizontalAccuracy,
                                  "at": Int(l.timestamp.timeIntervalSince1970 * 1000), "status": status(), "source": "gps"]
        if l.verticalAccuracy >= 0 { fix["alt"] = l.altitude }
        if l.speed >= 0 { fix["speed"] = l.speed }
        if l.course >= 0 { fix["course"] = l.course }
        if let n = named, n.at.distance(from: l) < 150 { n.place.forEach { if !$0.value.isEmpty { fix[$0.key] = $0.value } } }
        tell(fix)
    }

    private func tell(_ body: [String: Any]) {
        guard let data = try? JSONSerialization.data(withJSONObject: body), let json = String(data: data, encoding: .utf8) else { return }
        DispatchQueue.main.async { [weak self] in
            self?.web?.evaluateJavaScript("typeof Device !== \"undefined\" && Device.native(\(json))")
        }
    }
}
