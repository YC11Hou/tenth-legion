# SPDX-License-Identifier: MIT
"""App Store Connect API helper for the TestFlight path (tenthlegion/web/release/README.md).

Config: tenthlegion/config.local.json → "apple": {team_id, bundle_prefix, asc_key_id, asc_issuer_id, asc_key_path,
tester_email}. The.p8 keys stay outside the repo (state/apple/ by default). Commands:
 check what is configured / missing (no network)
 jwt print a fresh API token (20 min)
 bundle-ids [--apply] list the bundle ids the app needs and whether they exist; --apply registers missing ones
 with their capabilities (push on the app)
 app the App Store Connect app record for the main bundle id (must be created on the web once)
 builds recent builds of the app and their processing state
 testers [--apply] internal beta group "Tenth Legion beta" with tester_email in it; --apply creates / adds
"""
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

TENTHLEGION = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(TENTHLEGION))
from link import crypto  # noqa: E402 (also puts tenthlegion/vendor on sys.path)
from core import home as jvhome  # noqa: E402 (the data root)
from core import i18n  # noqa: E402

API = "https://api.appstoreconnect.apple.com"
GROUP = i18n.t("server.asc.beta_group")


def load_apple() -> dict:
    try:
        cfg = json.loads(jvhome.own_config().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    a = dict(cfg.get("apple") or {})
    a.setdefault("asc_key_path", str(jvhome.own_state("apple") / f"AuthKey_{a.get('asc_key_id', '')}.p8"))
    return a


def plan(a: dict) -> list:
    """Every identifier the release needs (design 7, README 2): main app, notification extension, groups."""
    p = a.get("bundle_prefix") or "<bundle_prefix>"
    return [{"id": f"{p}.tenthlegion", "name": "Tenth Legion", "platform": "IOS", "caps": ["PUSH_NOTIFICATIONS"]},
            {"id": f"{p}.tenthlegion.notify", "name": "Tenth Legion Notify", "platform": "IOS", "caps": []},
            {"id": f"{p}.tenthlegion.mac", "name": "Tenth Legion Mac", "platform": "MAC_OS", "caps": ["PUSH_NOTIFICATIONS"]}]


def missing(a: dict) -> list:
    out = [k for k in ("team_id", "bundle_prefix", "asc_key_id", "asc_issuer_id") if not a.get(k)]
    if not Path(a["asc_key_path"]).expanduser().is_file():
        out.append("asc_key_path file")
    return out


def token(a: dict, now=None) -> str:
    from cryptography.hazmat.primitives import serialization
    now = int(now or time.time())
    key = serialization.load_pem_private_key(Path(a["asc_key_path"]).expanduser().read_bytes(), password=None)
    head = {"alg": "ES256", "kid": a["asc_key_id"], "typ": "JWT"}
    body = {"iss": a["asc_issuer_id"], "iat": now, "exp": now + 19 * 60, "aud": "appstoreconnect-v1"}
    enc = lambda o: crypto.b64u(json.dumps(o, separators=(",", ":")).encode())
    signing = f"{enc(head)}.{enc(body)}"
    return f"{signing}.{crypto.b64u(crypto.sign(key, signing.encode()))}"


def call(a: dict, method: str, path: str, body=None):
    req = urllib.request.Request(API + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {token(a)}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            return r.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except ValueError:
            return e.code, {}


def bundle_ids(a: dict, apply=False) -> int:
    rc = 0
    for want in plan(a):
        st, got = call(a, "GET", f"/v1/bundleIds?filter[identifier]={want['id']}&include=bundleIdCapabilities")
        rows = [r for r in got.get("data", []) if r["attributes"]["identifier"] == want["id"]]
        if rows:
            caps = {c["attributes"]["capabilityType"] for c in got.get("included", []) if c["type"] == "bundleIdCapabilities"}
            print(f"exists  {want['id']}  caps={sorted(caps)}")
            todo = [c for c in want["caps"] if c not in caps]
            bid = rows[0]["id"]
        else:
            print(f"missing {want['id']}")
            if not apply:
                rc = 1
                continue
            st, got = call(a, "POST", "/v1/bundleIds", {"data": {"type": "bundleIds", "attributes": {
                "identifier": want["id"], "name": want["name"], "platform": want["platform"]}}})
            if st != 201:
                print(f"  register failed {st}: {got}")
                rc = 1
                continue
            bid, todo = got["data"]["id"], want["caps"]
            print(f"  registered {bid}")
        for cap in todo if apply else ():
            st, got = call(a, "POST", "/v1/bundleIdCapabilities", {"data": {"type": "bundleIdCapabilities",
                           "attributes": {"capabilityType": cap},
                           "relationships": {"bundleId": {"data": {"type": "bundleIds", "id": bid}}}}})
            print(f"  capability {cap}: {st}")
            rc |= st not in (200, 201)
    return rc


def app_record(a: dict):
    st, got = call(a, "GET", f"/v1/apps?filter[bundleId]={plan(a)[0]['id']}")
    rows = got.get("data", [])
    return rows[0] if rows else None


def main(argv) -> int:
    a = load_apple()
    cmd = argv[0] if argv else "check"
    if cmd == "check":
        miss = missing(a)
        print(json.dumps({"missing": miss, "plan": plan(a)}, ensure_ascii=False, indent=1))
        return 1 if miss else 0
    if missing(a):
        print("not configured: " + ", ".join(missing(a)))
        return 2
    if cmd == "jwt":
        print(token(a))
        return 0
    if cmd == "bundle-ids":
        return bundle_ids(a, "--apply" in argv)
    app = app_record(a)
    if cmd == "app":
        print(json.dumps(app, ensure_ascii=False, indent=1) if app else
              f"no app record for {plan(a)[0]['id']}: create it once on appstoreconnect.apple.com (My Apps → + → New App)")
        return 0 if app else 1
    if not app:
        print("no app record yet")
        return 1
    if cmd == "builds":
        st, got = call(a, "GET", f"/v1/builds?filter[app]={app['id']}&sort=-uploadedDate&limit=5")
        for b in got.get("data", []):
            at = b["attributes"]
            print(at["version"], at["processingState"], at.get("uploadedDate"), at.get("expirationDate"))
        return 0
    if cmd == "testers":
        st, got = call(a, "GET", f"/v1/apps/{app['id']}/betaGroups")
        group = next((g for g in got.get("data", []) if g["attributes"]["name"] == GROUP), None)
        if not group and "--apply" in argv:
            st, got = call(a, "POST", "/v1/betaGroups", {"data": {"type": "betaGroups", "attributes": {
                "name": GROUP, "isInternalGroup": True, "hasAccessToAllBuilds": True},
                "relationships": {"app": {"data": {"type": "apps", "id": app["id"]}}}}})
            group = got.get("data")
            print(f"group created: {st}")
        if not group:
            print("no internal group")
            return 1
        email = a.get("tester_email")
        st, got = call(a, "GET", f"/v1/betaGroups/{group['id']}/betaTesters")
        have = {t["attributes"].get("email") for t in got.get("data", [])}
        print(f"group {GROUP}: testers {sorted(x for x in have if x)}")
        if email and email not in have and "--apply" in argv:
            st, users = call(a, "GET", f"/v1/users?filter[username]={email}")
            if not users.get("data"):
                print(f"{email} is not an App Store Connect user of this team (internal testers must be)")
                return 1
            st, got = call(a, "POST", "/v1/betaTesters", {"data": {"type": "betaTesters", "attributes": {"email": email},
                           "relationships": {"betaGroups": {"data": [{"type": "betaGroups", "id": group["id"]}]}}}})
            print(f"tester added: {st} {got.get('errors', '')}")
            return 0 if st in (200, 201) else 1
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
