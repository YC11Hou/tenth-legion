# SPDX-License-Identifier: MIT
"""Daily exploration, by the local day. Called under Initiative's process lock, never on the web loop."""
from __future__ import annotations

import json
import re
from datetime import date, timedelta
from pathlib import Path

import explore
import home
import reports
from core import i18n, rich, tokens

FIRST = date(2026, 12, 19)
MORNING = (8, 30)


def words(key, **args):
    return i18n.t("prompts.initiative.daily." + key, **args)


def job_tokens(path):
    """Count each result once, falling back to distinct assistant messages for older logs."""
    messages, results = {}, []
    try:
        with path.open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                if event.get("type") == "result" and event.get("usage"):
                    results.append(event["usage"])
                msg = event.get("message")
                if isinstance(msg, dict) and msg.get("id") and msg.get("usage"):
                    messages[msg["id"]] = msg["usage"]
        counts = [tokens._count(u) for u in results or messages.values()]
        return sum(sum(c.values()) for c in counts) if counts else None
    except (OSError, AttributeError, TypeError):
        return None


def validate(folder, past):
    """Read both artifacts, including the visible lead of the PDF, before accepting a job."""
    folder = folder.resolve()
    meta = json.loads((folder / "explore.json").read_text(encoding="utf-8"))
    title, value = (str(meta.get(k) or "").strip() for k in ("direction", "value"))
    choice = {"direction": title}
    if not title or not value or explore.heavy(choice) or explore.repeat_of(choice, past):
        raise ValueError(words("topic"))
    md = (folder / meta["report"]).resolve()
    pdf = md.with_suffix(".pdf").resolve()
    if md.parent != folder or pdf.parent != folder or md.suffix != ".md":
        raise ValueError(words("files"))
    body = md.read_text(encoding="utf-8").strip()
    lead = meta["conclusion"].strip()
    flat = lambda s: re.sub(r"\s+", "", s)
    if (not lead or body.partition("\n")[0].strip() != lead or len(body.splitlines()) < 3
            or len(set(re.findall(r"https?://([^/\s)]+)", body))) < 2
            or not flat(reports._pdf(pdf)).startswith(flat(lead))):
        raise ValueError(words("files"))
    return dict(title=title, why=value, report_path=str(pdf), conclusion=lead)


def previous(room, day, project, dispatch):
    """Adopt a manually dispatched daily report only with a matching successful job and home attachment."""
    if not room:
        return None
    with room.chat.lock:
        items = [m for m in room.chat.items if m.get("role") == "tenthlegion" and m.get("ts", "")[:10] == day
                 and (m.get("job") or {}).get("project") == project and m.get("rich")]
    for m in reversed(items):
        jid = m["job"].get("id")
        if not jid or not any(a.get("url", "").endswith(".pdf") for a in m["rich"]):
            continue
        try:
            job = dispatch.read_job(jid)
        except (dispatch.DispatchError, OSError, ValueError):
            continue
        if (job.get("status") == "done" and "M0149" in job.get("prompt", "")
                and (job.get("finished") or "")[:10] == day and job.get("project") == project):
            return dict(job=jid, completed=job["finished"], delivered=m["ts"], receipt=m["id"])
    return None


def receipt(room, marker, attachment=False):
    with room.chat.lock:
        return next((m["id"] for m in reversed(room.chat.items) if m["role"] == "tenthlegion"
                     and marker in m["text"] and (not attachment or any(
                         a.get("url", "").endswith(".pdf") for a in m.get("rich", [])))), None)


def deliver(room, row, day, now):
    """Recover even if the service exited after the home append but before backlog.save."""
    ready = bool(row.get("completed"))
    key = "receipt" if ready else "notice"
    if row.get(key):
        return
    marker = words("report" if ready else "delay", day=day)
    mid = receipt(room, marker, ready)
    if not mid:
        reason = row.get("reason", "")
        if ready:
            path = Path(row["pdf"])
            reply = rich.compose(f"![PDF](<{path}>)", path.parent)
            if len(reply.media) != 1 or reply.media[0].path.suffix != ".pdf":
                raise ValueError(words("files"))
            text = f"{row['conclusion']}\n\n{marker} · {row['value']}\n{path}\n{reply.text}"
            if reason:
                text += "\n" + words("retry", reason=reason)
            from channels.web_page import Web
            media = [Web.item(reply.media[0])]
        else:
            text = marker + "\n\n" + (reason or words("running"))
            media = []
        item = room.chat.add("tenthlegion", text, rich=media)
        room.publish({"type": "chat", "item": item})
        mid = receipt(room, marker, ready)
    if not mid:
        raise RuntimeError(words("unconfirmed"))
    row[key] = mid
    if ready:
        row["delivered"] = now.isoformat(timespec="seconds")


def tick(it, b, now, q, mode, dispatch):
    today = now.date()
    stamp = now.isoformat(timespec="seconds")
    days = b.data.setdefault("daily", {})
    if not days and it.c["home_project"] == "INITIATIVE":
        # One-time handover from the manually dispatched report already read back in home.
        days[FIRST.isoformat()] = dict(job="", completed="2026-12-19T01:13:14+08:00",
                                      delivered="2026-12-19T01:13:22+08:00", receipt="6923a3deaa2b")
    start = date.fromisoformat(min(days)) if days else today
    while start <= today:
        if start.isoformat() not in days:
            key = start.isoformat()
            prior = previous(it.web.room("home") if it.web else None, key, it.c["home_project"], dispatch)
            days[key] = prior or ({} if start == today else {"reason": words("missed")})
        start += timedelta(days=1)
    tasks = {t["id"]: t for t in b.tasks if t.get("daily")}
    due = []
    for day, row in days.items():
        if row.get("delivered"):
            if row.get("job") and "usage" not in row:
                row["usage"] = {row["job"]: job_tokens(dispatch.STATE / (row["job"] + ".log"))}
            continue
        t = tasks.get(row.get("task"))
        if t and not row.get("completed"):
            if t["status"] == "starting":
                # A submit can survive the process that made it. Reattach by unique attempt id.
                job = next((j for j in dispatch.job_index() if (j.get("origin") or {}).get("daily") == t["id"]), None)
                if job:
                    dispatch.update_job(job["id"], notified=True, initiative=t["id"])
                    t.update(status="running", job=job["id"], started=job["created"], attempts=1)
                else:
                    t.update(status="failed", missing=words("interrupted"))
            if t["status"] != "running" and t.get("job"):
                row.setdefault("usage", {})[t["job"]] = job_tokens(dispatch.STATE / (t["job"] + ".log"))
            if t["status"] == "done":
                row.update(completed=t["finished"], job=t["job"], pdf=t["report_path"],
                           conclusion=t["conclusion"], value=t["why"])
                b.save()
            elif t["status"] != "running":
                row.update(reason=(t.get("missing") or t.get("result") or t["status"])[:180])
                row.pop("task")
        if not t and row.pop("task", None):
            row["reason"] = words("interrupted")
        if day < today.isoformat():
            row.setdefault("reason", words("missed"))
        if not row.get("completed") and not row.get("task") and stamp >= row.get("retry", ""):
            due.append(day)
        if day < today.isoformat() or (now.hour, now.minute) >= MORNING:
            try:
                deliver(it.web.room("home"), row, day, now)
            except Exception as exc:
                row["reason"] = words("unconfirmed") + " " + str(exc)[:130]
    if not due or b.having("running") or now.hour < 1 or (not mode and now.hour < 7):
        return
    day = today.isoformat() if today.isoformat() in due else due[0]
    row = days[day]
    if it.web:
        prior = previous(it.web.room("home"), day, it.c["home_project"], dispatch)
        if prior:
            row.update(prior)
            return
    why = explore.machine(it.c) or home.preflight(it.c, dispatch.STATE)
    if why:
        row["reason"] = why
        return
    small = (not q.get("ok") or row.get("retry") or b.data["cycle"].get("tripped")
             or (q.get("five_hour") or {}).get("remaining", 100) < it.c["min_5h_remaining_pct"]
             or (q.get("seven_day") or {}).get("remaining", 0) < it.c["min_week_remaining_pct"])
    title = words("small" if small else "full")
    topic = "explore-daily-" + day
    t = it.add(b, [explore.task_of(dict(direction=title, topic=topic), now)], now, status="starting")[0]
    t.update(topic=topic, daily=day, mode="daily", started=stamp)
    row.update(task=t["id"], retry=(now + timedelta(minutes=60)).isoformat(timespec="seconds"))
    b.save()
    try:
        it.launch(b, t, now, "daily")
    except Exception as exc:
        # Keep the intent until job_index can distinguish a lost reply from a failed submit.
        row["reason"] = str(exc)[:180]
        raise
    row["job"] = t["job"]
    b.save()
