# SPDX-License-Identifier: MIT
"""Device endpoints: every device the user talks to Tenth Legion from, what it may sense, and where the user's phone last was.

Design and failure modes: dev/plan/2026-12-11-device-endpoints.md.

1. An endpoint is one device in one form: iPhone App (`ios-app`), phone web (`phone-web`), Mac App (`mac-app`), desktop web
 (`desktop-web`). Identity comes from the web session (a paired device's own session is labelled `link:<device id>` by
 the Base, link/base.py) and the form the page declares (static/js/device.js); only phone forms carry him around.
2. A capability (`CAPS`) is one system permission a device can hand over, with its own validator and freshness; location
 is the first. A new permission (motion, battery, focus...) is one more entry, read and written through `report`.
3. Location is only ever taken from a phone form: a fix reported by a Mac or desktop page is refused, so the Mac's own
 position is never taken for his.
4. Everything stays in state/endpoints/ on this Mac (git-ignored): no geocoding or map service is called from here (the
 iPhone names the place with its own system geocoder); coordinates go only into Tenth Legion's own prompt and into the map
 links he taps.

CLI (read back what a real device sent): `python3 tenthlegion/core/endpoints.py list | where | history [N]`.
"""
import fcntl
import hashlib
import json
import math
import os
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

TENTHLEGION = Path(__file__).resolve().parent.parent
if str(TENTHLEGION) not in sys.path:
    sys.path.insert(0, str(TENTHLEGION))

from core import home as jvhome  # noqa: E402 (the data root)
from core import i18n, localtz  # noqa: E402
from core import veil  # noqa: E402 

KINDS = {   # kind -> (label he would use, carries him around)
    "ios-app": ("iPhone App", True),
    "phone-web": ("server.endpoints.kind_phone_web", True),
    "mac-app": ("Mac App", False),
    "desktop-web": ("server.endpoints.kind_desktop_web", False),
}
CHANNEL_KINDS = i18n.Words({"discord": "Discord", "voice": "server.endpoints.kind_voice", "telegram": "Telegram"})
FRESH_S = 10 * 60          # a fix this young is where he is now
RECENT_S = 60 * 60         # up to this old: where he was a little while ago, said as such
KEEP_HISTORY = 30          # last fixes per endpoint, for reading a real device back (never sent anywhere)
STATUSES = ("granted", "approximate", "denied", "restricted", "undetermined", "unavailable")


def state_dir() -> Path:
    root = os.environ.get("TENTHLEGION_ENDPOINTS_DIR")
    if root:
        return Path(root)
    return jvhome.state("endpoints")


class Rejected(ValueError):
    """A report that is not taken (bad values, or a location from a device that does not travel with him)."""


# ------------------------------------------------------------------ capabilities

def _num(v, lo, hi, name):
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise Rejected(f"{name} missing")
    if not math.isfinite(x) or not lo <= x <= hi:
        raise Rejected(f"{name} out of range")
    return x


def _text(v, n):
    return " ".join(str(v or "").split())[:n]


def clean_location(p: dict, now: float) -> dict:
    """One fix from a phone: WGS-84 lat / lon, horizontal accuracy (m), the device's own fix time (ms), the place its
 system geocoder named, and how the permission stands."""
    status = str(p.get("status") or "granted")
    if status not in STATUSES:
        raise Rejected("bad status")
    if p.get("lat") is None:            # a permission change with no fix (denied, turned off)
        return {"status": status, "at": int(now * 1000)}
    at = _num(p.get("at") or now * 1000, (now - 7 * 86400) * 1000, (now + 120) * 1000, "at")
    out = {"lat": round(_num(p.get("lat"), -90, 90, "lat"), 6), "lon": round(_num(p.get("lon"), -180, 180, "lon"), 6),
           "acc": round(_num(p.get("acc"), 0.1, 100000, "acc"), 1), "at": int(at), "status": status,
           "source": _text(p.get("source") or "gps", 20)}
    for k, lo, hi in (("alt", -500, 10000), ("speed", 0, 400), ("course", 0, 360)):
        if p.get(k) is not None:
            try:
                out[k] = round(_num(p[k], lo, hi, k), 1)
            except Rejected:
                pass
    for k, n in (("place", 160), ("street", 80), ("city", 60), ("region", 60), ("country", 60)):
        if p.get(k):
            out[k] = _text(p[k], n)
    if p.get("cc"):
        out["cc"] = _text(p["cc"], 2).upper()
    return out


class Capability:
    def __init__(self, name, clean, mobile_only=False):
        self.name, self.clean, self.mobile_only = name, clean, mobile_only


CAPS = {"location": Capability("location", clean_location, mobile_only=True)}


# ------------------------------------------------------------------ store

def for_page(page_dir: Path) -> "Endpoints":
    """The store a web page server uses: the live page (`<state>/web`) keeps `<state>/endpoints`, the one the chat
 worker reads; any other page dir (a test harness) keeps its own, never the live store."""
    page_dir = Path(page_dir)
    return Endpoints(page_dir.parent / "endpoints" if page_dir.name == "web" else page_dir / "endpoints")


class Endpoints:
    def __init__(self, root: Path = None):
        self.root = Path(root or state_dir())
        self.path = self.root / "endpoints.json"
        self.mutex = threading.Lock()

    def _read(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        data.setdefault("endpoints", {})
        for ep in data["endpoints"].values():
            slot = (ep.get("caps") or {}).get("location") or {}
            for k, empty in (("value", None), ("history", [])):
                if veil.sealed(slot.get(k)):
                    try:
                        slot[k] = veil.unseal(slot[k], "endpoint-location")
                    except Exception:
                        slot[k] = empty      # no key here: no position rather than a wrong one
                    if slot[k] is None:
                        slot.pop(k)
        return data

    @staticmethod
    def _sealed(data: dict) -> dict:
        """A copy for disk with each location value and history sealed (core/veil.py); plain when the veil is off."""
        if not veil.enabled():
            return data
        out = json.loads(json.dumps(data))
        for ep in out["endpoints"].values():
            slot = (ep.get("caps") or {}).get("location") or {}
            for k in ("value", "history"):
                if k in slot and not veil.sealed(slot[k]):
                    slot[k] = veil.seal(slot[k], "endpoint-location")
        return out

    def read(self) -> dict:
        return self._read()

    @contextmanager
    def edit(self):
        self.root.mkdir(parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        with self.mutex, open(self.root / ".lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            data = self._read()
            yield data
            tmp = self.path.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self._sealed(data), f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)

    # -------------------------------------------------------------- identity

    @staticmethod
    def kind_of(client: dict, label: str = "") -> str:
        shell, form = str(client.get("shell") or ""), str(client.get("form") or "")
        if shell == "ios" or (not client and label.startswith("link:")):
            return "ios-app"
        if shell == "mac":
            return "mac-app"
        return "phone-web" if form == "phone" else "desktop-web"

    def identify(self, session_key: str, label: str, client: dict, link_device: dict = None, now=None) -> dict:
        """The endpoint behind one web request: SESSION_KEY (a digest of its session, never the token), the session's
 LABEL, the form the page declares (CLIENT) and, for a paired device, its Base record. Kept and returned."""
        now = int(now or time.time())
        client = client if isinstance(client, dict) else {}
        kind = self.kind_of(client, label)
        tag = label[5:] if label.startswith("link:") else hashlib.sha256(session_key.encode()).hexdigest()[:10]
        eid = f"{kind}:{tag}"
        link_device = link_device or {}
        name = _text(link_device.get("name") or client.get("name") or i18n.t(KINDS[kind][0]), 60)
        with self.edit() as data:
            ep = data["endpoints"].setdefault(eid, {"id": eid, "kind": kind, "first": now, "caps": {}})
            ep.update({"form": i18n.t(KINDS[kind][0]), "mobile": KINDS[kind][1], "name": name, "last": now,
                       "model": _text(link_device.get("model") or client.get("model") or "", 60),
                       "via": "link" if label.startswith("link:") else (label.split(":")[0] or "session")})
            if client.get("caps"):
                ep["shell_caps"] = [_text(c, 20) for c in client["caps"]][:12]
            return dict(ep)

    # -------------------------------------------------------------- reports

    def report(self, eid: str, cap: str, payload: dict, now=None) -> dict:
        now = float(now or time.time())
        spec = CAPS.get(cap)
        if not spec:
            raise Rejected(f"unknown capability {cap}")
        if not isinstance(payload, dict):
            raise Rejected("bad payload")
        with self.edit() as data:
            ep = data["endpoints"].get(eid)
            if not ep:
                raise Rejected("unknown endpoint")
            if spec.mobile_only and not ep.get("mobile"):
                raise Rejected(f"{cap} is only taken from a phone (the Mac's position is not his)")
            val = spec.clean(payload, now)
            slot = ep["caps"].setdefault(cap, {})
            slot["status"], slot["status_at"] = val["status"], int(now)
            if "lat" in val:
                prev = slot.get("value")
                if prev and prev.get("at", 0) > val["at"]:      # an older queued fix never replaces a newer one
                    return dict(val)
                slot["value"] = val
                if val.get("cc") == "CN":     # his own street / district names join the codebook
                    try:
                        skip = {val.get("city"), val.get("region"), val.get("country")}
                        parts = str(val.get("place") or "").split(", ")[:-1]     # the last part is the country
                        veil.learn([val.get("street")] + [c for c in parts if c not in skip])
                    except Exception:
                        pass
                hist = slot.setdefault("history", [])
                hist.append({k: val[k] for k in ("lat", "lon", "acc", "at") if k in val} | ({"place": val["place"]} if val.get("place") else {}))
                del hist[:-KEEP_HISTORY]
            return dict(val)

    # -------------------------------------------------------------- reading

    def whereabouts(self, now=None) -> dict:
        """His position = the newest fix from any phone endpoint, with how fresh it is; never a Mac's. When no phone has a
 fix, says why (no permission, never reported)."""
        now = float(now or time.time())
        best, phones = None, []
        for ep in self._read()["endpoints"].values():
            if not ep.get("mobile"):
                continue
            phones.append(ep)
            v = ((ep.get("caps") or {}).get("location") or {}).get("value")
            if v and (not best or v["at"] > best[1]["at"]):
                best = (ep, v)
        if not best:
            status = [((ep.get("caps") or {}).get("location") or {}).get("status") for ep in phones]
            why = (i18n.t("server.endpoints.loc_denied") if any(s in ("denied", "restricted") for s in status)
                   else i18n.t("server.endpoints.loc_never"))
            return {"state": "none", "why": why}
        return view(*best, now=now)


def view(ep: dict, v: dict, now: float) -> dict:
    """One fix of one endpoint as of NOW: its age and whether it still counts as where he is."""
    age = max(0, now - v["at"] / 1000)
    state = "fresh" if age <= FRESH_S else "recent" if age <= RECENT_S else "stale"
    status = ((ep.get("caps") or {}).get("location") or {}).get("status")
    out = {"state": state, "age_s": int(age), "device": ep["name"], "form": ep["form"], "endpoint": ep["id"], **v}
    if status in ("denied", "restricted") and v.get("status") not in ("denied", "restricted"):
        out["state"], out["why"] = "stale", i18n.t("server.endpoints.loc_turned_off")
    return out


def ago(seconds: int) -> str:
    if seconds < 60:
        return i18n.t("server.endpoints.just_now")
    if seconds < 3600:
        return i18n.t("server.endpoints.mins_ago", v0=seconds // 60)
    if seconds < 86400:
        return i18n.t("server.endpoints.hours_ago", v0=seconds // 3600, v2=seconds % 3600 // 60)
    return i18n.t("server.endpoints.days_ago", v0=seconds // 86400)


def map_links(lat: float, lon: float, cc: str = "") -> dict:
    """Links the user taps on the phone: where the user is, and directions templates with a <destination> to fill (walking by default)."""
    at = f"{lat:.6f},{lon:.6f}"
    me, dest = quote(i18n.t("server.endpoints.my_location")), i18n.t("server.endpoints.dest")
    out = {"here": f"https://maps.apple.com/?ll={at}&q={me}",
           "apple_directions": f"https://maps.apple.com/?saddr={at}&daddr={dest}&dirflg=w",
           "google_directions": f"https://www.google.com/maps/dir/?api=1&origin={at}&destination={dest}&travelmode=walking"}
    prefer = localtz.setting("maps", "apple")   # first-run setup's map provider: listed first, Amap added on request
    if cc in ("CN", "HK", "MO") or prefer == "amap":   # mainland maps use GCJ-02; Amap converts WGS-84 itself
        out["amap_directions"] = (f"https://uri.amap.com/navigation?from={lon:.6f},{lat:.6f},{me}"
                                  f"&to={i18n.t('server.endpoints.amap_dest')}&mode=walk&coordinate=wgs84&callnative=1")
    out["preferred"] = f"{prefer}_directions" if f"{prefer}_directions" in out else "apple_directions"
    return out


def location_meta(w: dict) -> dict:
    """The location block Tenth Legion sees in each message's metadata (core/chat.py envelope)."""
    if w.get("state") == "none":
        return {"state": "none", "why": w["why"],
                "rule": i18n.t("prompts.endpoints.rule_none")}
    ts = datetime.fromtimestamp(w["at"] / 1000, localtz.zone())
    out = {"state": w["state"], "source": i18n.t("server.endpoints.source", form=w['form'], device=w['device']), "lat": w["lat"], "lon": w["lon"],
           "accuracy_m": w["acc"], "fixed_at": ts.strftime("%m-%d %H:%M ") + localtz.abbr(ts), "age": ago(w["age_s"])}
    if w.get("place"):
        out["place"] = w["place"]
    if w.get("status") == "approximate":
        out["note"] = i18n.t("server.endpoints.approximate")
    if w.get("why"):
        out["note"] = w["why"]
    if w["state"] != "fresh":
        out["rule"] = i18n.t("prompts.endpoints.rule_stale", ago=ago(w['age_s']))
    out["maps"] = map_links(w["lat"], w["lon"], w.get("cc", ""))
    out["maps_hint"] = i18n.t("prompts.endpoints.maps_hint")
    return out


def device_meta(ep: dict) -> dict:
    return {k: ep[k] for k in ("id", "form", "name", "model") if ep.get(k)}


def channel_device(channel: str) -> dict:
    return {"form": CHANNEL_KINDS.get(channel, channel)}


# ------------------------------------------------------------------ CLI

def main(argv):
    eps = Endpoints()
    cmd = argv[0] if argv else "list"
    if cmd == "list":
        for ep in eps.read()["endpoints"].values():
            loc = (ep.get("caps") or {}).get("location") or {}
            last = datetime.fromtimestamp(ep["last"], localtz.zone()).strftime("%m-%d %H:%M")
            print(f"{ep['id']:<28} {ep['form']:<8} {ep['name']:<20} last {last}  location={loc.get('status', '-')}"
                  f"  fixes={len(loc.get('history') or [])}")
    elif cmd == "where":
        print(json.dumps(location_meta(eps.whereabouts()), ensure_ascii=False, indent=1))
    elif cmd == "history":
        n = int(argv[1]) if len(argv) > 1 else 10
        for ep in eps.read()["endpoints"].values():
            for h in (((ep.get("caps") or {}).get("location") or {}).get("history") or [])[-n:]:
                ts = datetime.fromtimestamp(h["at"] / 1000, localtz.zone()).strftime("%m-%d %H:%M:%S")
                print(f"{ep['id']:<28} {ts}  {h['lat']:.5f},{h['lon']:.5f} ±{h['acc']:.0f}m  {h.get('place', '')}")
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
