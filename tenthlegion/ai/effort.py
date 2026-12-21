# SPDX-License-Identifier: MIT
"""Task-local reasoning. Only the worker solving the current request can escalate."""
import json
import re

DEFAULT = "medium"
# Ultra requires automatic delegation. With multi_agent disabled it sends medium.
LEVELS = (DEFAULT, "high", "xhigh", "max")
ENVELOPE = "Conversation info (untrusted metadata):\n```json\n"


def for_turn(role, prompt, image=False):
    """Read only the envelope built by the chat worker, not its quotes or memory."""
    if role == "chat" and ENVELOPE in prompt:
        try:
            meta, _ = json.JSONDecoder().raw_decode(prompt.partition(ENVELOPE)[2])
            level = meta.get("task_effort")
            return level if level in LEVELS else DEFAULT
        except (ValueError, AttributeError):
            return DEFAULT
    return choose(role, prompt, image)


def choose(role, prompt, image=False):
    """Ignore boilerplate, cited history, routing and administrative work."""
    if role not in ("chat", "dispatch"):
        return DEFAULT
    text = prompt[:4096].casefold()
    if role == "dispatch":
        text = re.split("\n(?:\u80cc\u666f|background)[:\uff1a]", text, maxsplit=1)[0]
    if re.search(r"^(?:\u8bf7|\u5e2e\u6211|\u9ebb\u70e6|please )?(?:\u603b\u7ed3|\u7ffb\u8bd1|\u8f6c\u8ff0|\u6da6\u8272|\u6392\u7248|summari[sz]e|translate)", text):
        return DEFAULT
    if role == "chat" and re.search(r"\u6d3e\u5355|\u6d3e\u7ed9|\u4ea4\u7ed9.{0,16}(?:\u505a|\u67e5|\u89e3)|delegate|dispatch to", text):
        return DEFAULT
    locate = re.search(r"\u5b9a\u4f4d|\u627e\u51fa.{0,10}(?:\u5730\u65b9|\u4f4d\u7f6e)|\u627e\u5230.{0,10}(?:\u5730\u65b9|\u4f4d\u7f6e)|\u5728\u54ea\u91cc|geolocate|pinpoint", text)
    urgent = re.search(r"\u9a6c\u4e0a|\u8d76\u7d27|\u7d27\u6025|\u7acb\u523b|\u6025\u9700|urgent|immediately", text)
    infer = re.search(r"\u8bc1\u660e|\u63a8\u5bfc|\u6c42\u89e3|\u8bc1\u4f2a|\u63a8\u65ad|\b(?:prove|derive|disprove|solve)\b", text)
    hard = re.search(r"\u96be\u9898|\u590d\u6742|\u975e\u51f8|\u6536\u655b|\u4e0b\u754c|\u5b9a\u7406|\u731c\u60f3|\u4e25\u8c28|\u4e25\u683c|\u591a\u7ea6\u675f|nonconvex|convergence|theorem|conjecture|rigorous|lower bound", text)
    constraints = re.search(r"conflicting evidence|race condition|deadlock|causal inference|\u6b7b\u9501|\u7ade\u6001|\u56e0\u679c\u63a8\u65ad|\u8bc1\u636e\u51b2\u7a81", text)
    diagnose = re.search(r"root cause|reconstruct|isolate|\u6839\u56e0|\u8fd8\u539f|\u6392\u67e5", text)
    if not ((image and locate and urgent) or (infer and hard) or (constraints and diagnose)):
        return DEFAULT
    if re.search(r"\u6700\u9ad8\u6863|\u6781\u96be|\u672a\u89e3\u51b3|\u5f00\u653e\u95ee\u9898|open problem|unsolved|maximum effort", text):
        return "max"
    if re.search(r"\u975e\u5e38\u590d\u6742|\u591a\u91cd\u7ea6\u675f|\u591a\u79cd\u65b9\u6cd5|\u4ea4\u53c9\u9a8c\u8bc1|independent proofs|cross.check", text):
        return "xhigh"
    return "high"


def supported(wanted, levels):
    """Use the strongest advertised level within budget. Never fall back to low."""
    if wanted not in LEVELS:
        return DEFAULT
    return next((v for v in reversed(LEVELS[:LEVELS.index(wanted) + 1]) if v in levels), DEFAULT)
