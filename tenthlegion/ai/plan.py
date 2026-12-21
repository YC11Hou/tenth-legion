# SPDX-License-Identifier: MIT
"""Read-only subscription telemetry. Never send a prompt or spend reset credits."""
from __future__ import annotations

import hashlib
import os
import tempfile
from datetime import datetime


def decode(data, now):
    """Accept only the Codex pool and windows the Initiative budget understands."""
    pools = data.get("rateLimitsByLimitId")
    pool = pools.get("codex") if pools else data.get("rateLimits")
    if not pool or pool.get("limitId") not in (None, "codex"):
        raise ValueError("unknown pool")
    result = {"five_hour": None, "seven_day": None, "other": {}, "cost_usd": 0, "at": now.isoformat()}
    for key in ("primary", "secondary"):
        row = pool.get(key)
        if row is None:
            continue
        name = {300: "five_hour", 10080: "seven_day"}.get(row.get("windowDurationMins"))
        used, reset = row.get("usedPercent"), row.get("resetsAt")
        if not name or result[name] or type(used) is not int or not 0 <= used <= 100 or type(reset) is not int:
            raise ValueError("unrecognized window")
        if not now.timestamp() < reset <= now.timestamp() + row["windowDurationMins"] * 60 + 60:
            raise ValueError("stale or implausible reset")
        result[name] = {"used": used, "remaining": 100 - used,
                        "resets": datetime.fromtimestamp(reset, now.tzinfo).isoformat()}
    account = data.get("accountId")
    if not isinstance(account, str) or not account.strip() or not result["seven_day"]:
        raise ValueError("missing account or week")
    result["account"] = "codex-" + hashlib.sha256(account.encode()).hexdigest()[:16]
    result["ok"] = data.get("ordinaryUsageAllowed") is True
    if data.get("ordinaryUsageAllowed") is False:
        result["stop_idle"] = True
    if not result["ok"]:
        result["error"] = "Codex did not confirm included usage"
    return result


def read(route, now):
    from . import codex
    failure = {"ok": False, "at": now.isoformat(), "error": "Codex subscription limits unavailable"}
    if route.key or not route.bin or route.provider != "codex" or "usage" not in route.caps:
        return failure
    app = None
    try:
        env = {k: v for k, v in os.environ.items() if k not in ("OPENAI_API_KEY", "CODEX_API_KEY", codex.KEY_ENV)}
        app = codex.AppServer(route.bin, codex.base_flags("read-only"), tempfile.gettempdir(), codex.local_env(env))
        app.hello()
        account = app.ask("account/read", timeout=15).get("account") or {}
        if account.get("type") != "chatgpt":
            return failure
        data = app.ask("account/rateLimits/read", {"excludeResetCreditDetails": True}, timeout=15)
        return decode(data, now)
    except (OSError, ValueError, TypeError, AttributeError, OverflowError, codex.RpcError):
        return failure
    finally:
        if app is not None:
            app.stop()


def summary(q, translate):
    lines = [translate("ai.plan." + key, used=q[key]["used"], remaining=q[key]["remaining"])
             for key in ("five_hour", "seven_day") if q.get(key)]
    if not q.get("ok"):
        lines.append(translate("ai.plan.blocked"))
    return " ".join(lines)
