# SPDX-License-Identifier: MIT
"""Link crypto (PROTOCOL.md 2): P-256 identities, raw r||s signatures, sealed boxes, certificates, pairing proof.

Pure functions over bytes, no I/O, so the Swift (CryptoKit) and relay (WebCrypto) sides can be checked against
vectors.json byte for byte. Runs on the service interpreter (CLT Python 3.9) with tenthlegion/vendor on sys.path.
"""
import base64
import hashlib
import hmac
import json
import os
import sys
from pathlib import Path

VENDOR = Path(__file__).resolve().parent.parent / "vendor"
if VENDOR.is_dir() and str(VENDOR) not in sys.path:
    sys.path.append(str(VENDOR))

from cryptography.exceptions import InvalidSignature, InvalidTag  # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature, encode_dss_signature  # noqa: E402
from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: E402
from cryptography.hazmat.primitives.kdf.hkdf import HKDF  # noqa: E402

VERSION = 1
SEAL_INFO = b"tenthlegion-link-v1 seal"
SEAL_AAD = b"tenthlegion-link-v1"
PAIR_TAG = "tenthlegion-pair-v1"
RELAY_TAG = "tenthlegion-relay-v1"


class LinkError(Exception):
    pass


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


# ------------------------------------------------------------ keys and ids

def new_key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP256R1())


def key_from_scalar(d: bytes) -> ec.EllipticCurvePrivateKey:
    return ec.derive_private_key(int.from_bytes(d, "big"), ec.SECP256R1())


def scalar(key) -> bytes:
    return key.private_numbers().private_value.to_bytes(32, "big")


def pub_raw(key) -> bytes:
    """65-byte uncompressed X9.63 point (CryptoKit x963Representation, WebCrypto 'raw')."""
    pub = key.public_key() if hasattr(key, "public_key") else key
    return pub.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def pub_from_raw(raw: bytes) -> ec.EllipticCurvePublicKey:
    if len(raw) != 65 or raw[0] != 4:
        raise LinkError("bad public key")
    try:
        return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw)
    except ValueError as e:
        raise LinkError("bad public key") from e


def key_id(raw_pub: bytes) -> str:
    """Host / device id: first 10 bytes of SHA-256(pub) in lower-case base32 (16 chars)."""
    return base64.b32encode(hashlib.sha256(raw_pub).digest()[:10]).decode().lower()


def save_key(key, path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(pem)
    os.replace(tmp, path)


def load_key(path: Path):
    return serialization.load_pem_private_key(path.read_bytes(), password=None)


# ------------------------------------------------------------ signatures (raw r||s, 64 bytes)

def sign(key, msg: bytes) -> bytes:
    r, s = decode_dss_signature(key.sign(msg, ec.ECDSA(hashes.SHA256())))
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def verify(raw_pub: bytes, msg: bytes, sig: bytes) -> bool:
    if len(sig) != 64:
        return False
    der = encode_dss_signature(int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big"))
    try:
        pub_from_raw(raw_pub).verify(der, msg, ec.ECDSA(hashes.SHA256()))
        return True
    except (InvalidSignature, LinkError):
        return False


def relay_challenge_msg(role: str, host_id: str, nonce: str) -> bytes:
    return f"{RELAY_TAG}|{role}|{host_id}|{nonce}".encode()


# ------------------------------------------------------------ sealed box (sender-authenticated, PROTOCOL.md 2.3)

def _seal_key(eph_pub: bytes, s_pub: bytes, r_pub: bytes, z1: bytes, z2: bytes) -> bytes:
    salt = hashlib.sha256(eph_pub + s_pub + r_pub).digest()
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=SEAL_INFO).derive(z1 + z2)


def seal(sender_key, recipient_pub: bytes, plaintext: bytes, eph=None, nonce=None) -> bytes:
    """ver(1) || eph_pub(65) || nonce(12) || AES-256-GCM(ct || tag16). eph / nonce only fixed for test vectors."""
    eph = eph or new_key()
    nonce = nonce or os.urandom(12)
    r = pub_from_raw(recipient_pub)
    e_pub, s_pub = pub_raw(eph), pub_raw(sender_key)
    z1 = eph.exchange(ec.ECDH(), r)
    z2 = sender_key.exchange(ec.ECDH(), r)
    key = _seal_key(e_pub, s_pub, recipient_pub, z1, z2)
    ct = AESGCM(key).encrypt(nonce, plaintext, SEAL_AAD + s_pub + recipient_pub)
    return bytes([VERSION]) + e_pub + nonce + ct


def open_box(recipient_key, sender_pub: bytes, box: bytes) -> bytes:
    if len(box) < 1 + 65 + 12 + 16 or box[0] != VERSION:
        raise LinkError("bad box")
    e_pub, nonce, ct = box[1:66], box[66:78], box[78:]
    r_pub = pub_raw(recipient_key)
    z1 = recipient_key.exchange(ec.ECDH(), pub_from_raw(e_pub))
    z2 = recipient_key.exchange(ec.ECDH(), pub_from_raw(sender_pub))
    key = _seal_key(e_pub, sender_pub, r_pub, z1, z2)
    try:
        return AESGCM(key).decrypt(nonce, ct, SEAL_AAD + sender_pub + r_pub)
    except InvalidTag as e:
        raise LinkError("box does not open") from e


def seal_json(sender_key, recipient_pub: bytes, obj: dict) -> str:
    return b64u(seal(sender_key, recipient_pub, json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()))


def raw_piece(rid: int, piece: bytes) -> bytes:
    """A body piece as plain bytes (PROTOCOL.md 5.3): 0x00 (no JSON starts so), the request's id in 4 bytes, the piece."""
    return b"\0" + int(rid).to_bytes(4, "big") + piece


def open_json(recipient_key, sender_pub: bytes, box_b64: str) -> dict:
    try:
        plain = open_box(recipient_key, sender_pub, unb64u(box_b64))
        if plain[:1] == b"\0" and len(plain) >= 5:
            return {"op": "chunk", "id": int.from_bytes(plain[1:5], "big"), "bytes": plain[5:]}
        obj = json.loads(plain.decode())
    except (ValueError, UnicodeDecodeError) as e:
        raise LinkError("bad payload") from e
    if not isinstance(obj, dict):
        raise LinkError("bad payload")
    return obj


# ------------------------------------------------------------ signed documents (certificate, revocation list)

def signed_doc(key, body: dict) -> dict:
    """{"c": b64u(json bytes), "s": b64u(sig over those bytes)}: verifiers never re-serialise."""
    raw = json.dumps(body, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()
    return {"c": b64u(raw), "s": b64u(sign(key, raw))}


def read_doc(signer_pub: bytes, doc: dict) -> dict:
    try:
        raw, sig = unb64u(doc["c"]), unb64u(doc["s"])
    except (KeyError, TypeError, ValueError) as e:
        raise LinkError("bad document") from e
    if not verify(signer_pub, raw, sig):
        raise LinkError("bad signature")
    return json.loads(raw.decode())


def make_cert(host_key, spub: bytes, kpub: bytes, name: str, model: str, role="owner", iat=0) -> dict:
    host_pub = pub_raw(host_key)
    return signed_doc(host_key, {"v": VERSION, "host": key_id(host_pub), "dev": key_id(spub), "spub": b64u(spub),
                                 "kpub": b64u(kpub), "name": name[:60], "model": model[:60], "role": role, "iat": int(iat)})


# ------------------------------------------------------------ pairing (PROTOCOL.md 4)

def pair_proof(token: bytes, host_id: str, spub: bytes, kpub: bytes) -> bytes:
    msg = f"{PAIR_TAG}|{host_id}|{b64u(spub)}|{b64u(kpub)}".encode()
    return hmac.new(token, msg, hashlib.sha256).digest()


def pair_code(token: bytes, host_pub: bytes, spub: bytes, kpub: bytes) -> str:
    """4-digit confirmation code both screens show; equal only if both sides saw the same keys and token."""
    h = hashlib.sha256(token + host_pub + spub + kpub).digest()
    return "%04d" % (int.from_bytes(h[:4], "big") % 10000)


def pair_url(relay: str, host_pub: bytes, token: bytes, expires: int) -> str:
    from urllib.parse import quote
    return (f"tenthlegion-pair://v1?r={quote(relay, safe='')}&h={key_id(host_pub)}&k={b64u(host_pub)}"
            f"&t={b64u(token)}&e={int(expires)}")


# ------------------------------------------------------------ vectors for the Swift and relay tests

def vectors() -> dict:
    """Deterministic inputs and outputs; signatures are randomised in ECDSA, so they are given for verify-only."""
    d = lambda tag: hashlib.sha256(tag.encode()).digest()
    host, dev_s, dev_k, eph = (key_from_scalar(d(t)) for t in ("host", "dev-sign", "dev-agree", "eph"))
    host_pub, spub, kpub = pub_raw(host), pub_raw(dev_s), pub_raw(dev_k)
    nonce, token = d("nonce")[:12], d("token")[:16]
    msg = '{"op":"req","id":1,"method":"GET","path":"/api/chat"}'.encode()
    box_h2d = seal(host, kpub, msg, eph=eph, nonce=nonce)
    box_d2h = seal(dev_k, host_pub, msg, eph=eph, nonce=nonce)
    cert = make_cert(host, spub, kpub, "iPhone", "iPhone17,1", iat=1765170000)
    chal = relay_challenge_msg("device", key_id(host_pub), "bm9uY2U")
    return {
        "note": "Scalars are SHA-256 of the tag. Seals use the fixed eph/nonce; signatures are verify-only.",
        "host": {"d": b64u(scalar(host)), "pub": b64u(host_pub), "id": key_id(host_pub)},
        "dev_sign": {"d": b64u(scalar(dev_s)), "pub": b64u(spub), "id": key_id(spub)},
        "dev_agree": {"d": b64u(scalar(dev_k)), "pub": b64u(kpub)},
        "eph": {"d": b64u(scalar(eph)), "pub": b64u(pub_raw(eph))},
        "nonce": b64u(nonce), "token": b64u(token), "plaintext": msg.decode(),
        "seal_host_to_device": b64u(box_h2d), "seal_device_to_host": b64u(box_d2h),
        "cert": cert,
        "challenge": {"msg": chal.decode(), "sig": b64u(sign(dev_s, chal))},
        "pair": {"proof": b64u(pair_proof(token, key_id(host_pub), spub, kpub)), "code": pair_code(token, host_pub, spub, kpub),
                 "url": pair_url("wss://relay.example.workers.dev", host_pub, token, 1765170300)},
    }


if __name__ == "__main__":
    if sys.argv[1:] == ["vectors"]:
        out = Path(__file__).with_name("vectors.json")
        out.write_text(json.dumps(vectors(), indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print(out)
    else:
        print("usage: crypto.py vectors")
