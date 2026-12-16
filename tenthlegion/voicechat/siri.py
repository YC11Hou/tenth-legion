# SPDX-License-Identifier: MIT
"""The iPhone's ear: "Hey Siri, Tenth Legion" runs an iOS Shortcut that dictates, posts the words to /api/voice/say and has
Siri say the brief that comes back. This module owns the one secret that Shortcut carries and builds the Shortcut file.

The token only opens /api/voice/say (web/server.py guard), never the rest of the API, so a Shortcut copied off the phone
cannot read the chat, Timeline or files. `python3 voicechat/siri.py token|rotate|shortcut` (./tenthlegionctl voice siri...).
Python 3.9, stdlib only.
"""
import hmac
import json
import os
import plistlib
import secrets
import subprocess
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))     # core.* also when run as a script
from core import home as jvhome  # noqa: E402 (the data root)
from core import i18n  # noqa: E402 spoken lines in the interface language

HERE = Path(__file__).resolve().parent
TENTHLEGION = HERE.parent
HEADER = "X-Tenth Legion-Voice"
PATH = "/api/voice/say"
NEXT_PATH = "/api/voice/next"     # the Shortcut's loop: each call returns the next line of the same turn
NAME = "Tenth Legion"                  # the Shortcut's name is what Siri listens for: "Hey Siri, Tenth Legion"
WAIT_S = 60                      # the Shortcut's URL timeout; the server answers within siri_first_s / siri_next_s
ACK = i18n.t("server.voice.siri.ack")                    # said the moment the Shortcut starts, so a Vocal Shortcut (the wake phrase) answers like Siri
ROUNDS = 100                     # rounds (he speaks, Tenth Legion answers) per wake; ending is his dismissal, this is a backstop
LOOPS = 30                       # follow-up polls per turn (each waits up to voice.siri_next_s): ~10 min at most


def state_dir():
    return jvhome.state()


def token_path(base=None):
    return Path(base or state_dir()) / "voicechat" / "siri.token"


def token(base=None, rotate=False) -> str:
    p = token_path(base)
    if p.exists() and not rotate:
        return p.read_text().strip()
    p.parent.mkdir(parents=True, exist_ok=True)
    t = secrets.token_urlsafe(32)
    p.write_text(t + "\n")
    os.chmod(p, 0o600)
    return t


def token_ok(given, base=None) -> bool:
    p = token_path(base)
    if not given or not p.exists():
        return False
    return hmac.compare_digest(given.strip(), p.read_text().strip())


def origin():
    cfg = json.loads(jvhome.own_config().read_text(encoding="utf-8")).get("web") or {}
    if cfg.get("origin"):
        return cfg["origin"]
    host = cfg.get("host") or json.loads(subprocess.check_output(["tailscale", "status", "--json"]))["Self"]["DNSName"].rstrip(".")
    return "https://" + host


def _var(uuid_, name):
    """A text field that holds one earlier action's output."""
    return {"Value": {"string": "￼", "attachmentsByRange": {"{0, 1}": {"OutputUUID": uuid_, "OutputName": name,
                                                                            "Type": "ActionOutput"}}},
            "WFSerializationType": "WFTextTokenString"}


def _text(s):
    return {"Value": {"string": s, "attachmentsByRange": {}}, "WFSerializationType": "WFTextTokenString"}


def _dict(items):
    return {"Value": {"WFDictionaryFieldValueItems": [{"WFItemType": 0, "WFKey": _text(k), "WFValue": v} for k, v in items]},
            "WFSerializationType": "WFDictionaryFieldValue"}


def _out(uuid_, name):
    return {"Value": {"OutputUUID": uuid_, "OutputName": name, "Type": "ActionOutput"}, "WFSerializationType": "WFTextTokenAttachment"}


def _post(url, secret, uid, body):
    return {"WFWorkflowActionIdentifier": "is.workflow.actions.downloadurl",
            "WFWorkflowActionParameters": {"UUID": uid, "WFURL": url, "WFHTTPMethod": "POST", "WFHTTPBodyType": "JSON",
                                           "ShowHeaders": True, "WFTimeout": WAIT_S,
                                           "WFHTTPHeaders": _dict([(HEADER, _text(secret))]), "WFJSONValues": _dict(body)}}


def _get(src, key, uid):
    return {"WFWorkflowActionIdentifier": "is.workflow.actions.getvalueforkey",
            "WFWorkflowActionParameters": {"UUID": uid, "WFDictionaryKey": key, "WFGetDictionaryValueType": "Value",
                                           "WFInput": _out(src, "Contents of URL")}}


def _speak(text):
    return {"WFWorkflowActionIdentifier": "is.workflow.actions.speaktext",
            "WFWorkflowActionParameters": {"WFText": text, "WFSpeakTextLanguage": "zh-CN", "WFSpeakTextWait": True}}


def _named(name):
    """A text field that holds the named variable NAME (Set Variable)."""
    return {"Value": {"string": "\ufffc", "attachmentsByRange": {"{0, 1}": {"Type": "Variable", "VariableName": name}}},
            "WFSerializationType": "WFTextTokenString"}


def _set(name, src):
    return {"WFWorkflowActionIdentifier": "is.workflow.actions.setvariable",
            "WFWorkflowActionParameters": {"WFVariableName": name, "WFInput": _out(src, "Dictionary Value")}}


def _if(name, value, body, stop=False):
    """If variable NAME is VALUE: BODY (or stop the Shortcut when STOP)."""
    g = str(uuid.uuid4()).upper()
    inner = [{"WFWorkflowActionIdentifier": "is.workflow.actions.exit", "WFWorkflowActionParameters": {}}] if stop else body
    return [{"WFWorkflowActionIdentifier": "is.workflow.actions.conditional",
             "WFWorkflowActionParameters": {"GroupingIdentifier": g, "WFControlFlowMode": 0, "WFCondition": 4,
                                            "WFConditionalActionString": value,
                                            "WFInput": {"Type": "Variable", "Variable": {
                                                "Value": {"Type": "Variable", "VariableName": name},
                                                "WFSerializationType": "WFTextTokenAttachment"}}}},
            *inner,
            {"WFWorkflowActionIdentifier": "is.workflow.actions.conditional",
             "WFWorkflowActionParameters": {"GroupingIdentifier": g, "WFControlFlowMode": 2}}]


def _repeat(count, body):
    g = str(uuid.uuid4()).upper()
    return [{"WFWorkflowActionIdentifier": "is.workflow.actions.repeat.count",
             "WFWorkflowActionParameters": {"GroupingIdentifier": g, "WFControlFlowMode": 0, "WFRepeatCount": count}},
            *body,
            {"WFWorkflowActionIdentifier": "is.workflow.actions.repeat.count",
             "WFWorkflowActionParameters": {"GroupingIdentifier": g, "WFControlFlowMode": 2}}]


KEYBOARD_PROMPT = i18n.t("server.voice.siri.keyboard_prompt")


def workflow(url, secret, next_url=None, dictate=False, loops=LOOPS, name=NAME, rounds=ROUNDS):
    """The Shortcut, one conversation per wake: say the ack, then round after round:
 Dictate (Mandarin, stops after a pause) -> POST {"text"} to say -> speak "speak" -> while "mode" is "more" POST
 {"id"} to next and speak each line -> "listen" dictates again, "bye" (he dismissed Tenth Legion, or went quiet for
 convo.EMPTY_LIMIT rounds) stops. The ear is a text box: he taps the keyboard's microphone and
 talks as long as they like (iOS keyboard dictation, no cut at the first pause), fixes a word if needed, taps Done.
 DICTATE=True uses the Shortcut's own Dictate Text instead, which ends at the first pause.)"""
    next_url = next_url or url.rsplit("/", 1)[0] + "/next"
    said, got, line, tid, mode, nxt, line2, mode2 = (str(uuid.uuid4()).upper() for _ in range(8))
    ear = ({"WFWorkflowActionIdentifier": "is.workflow.actions.dictatetext",
            "WFWorkflowActionParameters": {"UUID": said, "WFSpeechLanguage": "zh-CN", "WFDictateTextStopListening": "After Pause"}}
           if dictate else
           {"WFWorkflowActionIdentifier": "is.workflow.actions.ask",
            "WFWorkflowActionParameters": {"UUID": said, "WFAskActionPrompt": KEYBOARD_PROMPT, "WFInputType": "Text",
                                           "WFAllowsMultilineText": True}})
    poll = [_post(next_url, secret, nxt, [("id", _var(tid, "Dictionary Value"))]),
            _get(nxt, "speak", line2), _speak(_var(line2, "Dictionary Value")),
            _get(nxt, "mode", mode2), _set("mode", mode2)]
    one_round = [ear,
                 _post(url, secret, got, [("text", _var(said, "Dictated Text" if dictate else "Provided Input"))]),
                 _get(got, "speak", line), _speak(_var(line, "Dictionary Value")),
                 _get(got, "id", tid), _get(got, "mode", mode), _set("mode", mode),
                 *_if("mode", "bye", [], stop=True),
                 *_repeat(loops, _if("mode", "more", poll)),
                 *_if("mode", "bye", [], stop=True)]
    actions = [_speak(_text(ACK)), *_repeat(rounds, one_round)]
    return {"WFWorkflowMinimumClientVersion": 900, "WFWorkflowMinimumClientVersionString": "900",
            "WFWorkflowClientVersion": "2605.0.5", "WFWorkflowName": name, "WFWorkflowActions": actions,
            "WFWorkflowIcon": {"WFWorkflowIconStartColor": 463140863, "WFWorkflowIconGlyphNumber": 59511},
            "WFWorkflowImportQuestions": [], "WFWorkflowInputContentItemClasses": [], "WFWorkflowTypes": ["WatchKit"],
            "WFWorkflowOutputContentItemClasses": [], "WFWorkflowHasShortcutInputVariables": False}


CALL_PAGE = "/#call"


def call_workflow(page, name=NAME):
    """The call Shortcut, the default ("Hey Siri, Tenth Legion" goes straight into the app's
 long voice conversation, not one question per run): open the Tenth Legion page in call mode (static/js/call.js); the
 call says "I'm here", listens round after round and hangs up when the user dismisses Tenth Legion (convo.dismissed)."""
    u = str(uuid.uuid4()).upper()
    actions = [{"WFWorkflowActionIdentifier": "is.workflow.actions.url",
                "WFWorkflowActionParameters": {"UUID": u, "WFURLActionURL": page}},
               {"WFWorkflowActionIdentifier": "is.workflow.actions.openurl",
                "WFWorkflowActionParameters": {"WFInput": _out(u, "URL")}}]
    w = workflow(page, "", name=name)
    return {**w, "WFWorkflowActions": actions}


def build(out_dir, url=None, secret=None, sign=True, name=NAME, dictate=False, call=False):
    """Write <out_dir>/TenthLegion.shortcut (signed, ready to open on the iPhone or the Mac); returns its path. CALL: the
 call Shortcut (just opens /#call) instead of the conversation loop."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    raw = out_dir / f"{name}-unsigned.shortcut"
    flow = call_workflow((url or origin()) + CALL_PAGE, name) if call else \
        workflow(url or origin() + PATH, secret or token(), dictate=dictate, name=name)
    raw.write_bytes(plistlib.dumps(flow, fmt=plistlib.FMT_BINARY))
    os.chmod(raw, 0o600)
    if not sign:
        return raw
    dst = out_dir / f"{name}.shortcut"
    subprocess.run(["shortcuts", "sign", "--mode", "anyone", "--input", str(raw), "--output", str(dst)], check=True,
                   capture_output=True, timeout=120)
    os.chmod(dst, 0o600)
    raw.unlink()
    return dst


def main(argv):
    cmd = argv[0] if argv else "token"
    if cmd in ("token", "rotate"):
        token(rotate=cmd == "rotate")
        print(f"token in {token_path()} (0600); a rotated token needs the Shortcut rebuilt: siri.py shortcut")
        return 0
    if cmd == "shortcut":           # default: the call; "keyboard" / "dictate" the Shortcut-loop builds
        kind = argv[1] if len(argv) > 1 else "call"
        path = build(state_dir() / "voicechat", call=kind == "call", dictate=kind == "dictate")
        print(path)
        return 0
    print("usage: siri.py token | rotate | shortcut [call|keyboard|dictate]")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
