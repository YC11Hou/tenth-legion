# SPDX-License-Identifier: MIT
"""Rich replies: images, rendered pages and files in a Tenth Legion reply, turned into channel-neutral media parts.

The model writes plain markdown: `![caption](source)` shows an image / page / file (source = http(s) URL or local
path), a ```artifact <title> fence holds a self-contained HTML page, and a ```card fence is an entity card (poster /
cover + title + facts + link chips, like the knowledge panels of Grok / ChatGPT; its image may come from Wikipedia).
compose stores every item under
state/media/<record date>/rich-<hash>.<ext> and leaves a `![caption](rich:N)` placeholder where it stood; each channel
then renders the parts its own way (Channel.send_rich). A reply without any of them is passed through untouched.
"""

import base64
import hashlib
import mimetypes
import re
import shutil
import json
import sys
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import CONFIG_FILE, MEDIA_DIR, log, read_json
from . import i18n
from . import secretgate  # a known secret never goes out in a send
from . import localtz  # record clock (config record_timezone)

MAX_BYTES = 20 * 1024 * 1024        # same cap as web uploads
MAX_ITEMS = 10                      # Discord's per-message attachment limit
FETCH_TIMEOUT_S = 15
TZ = localtz.STORE     # media folders are record-clock dates, like web uploads and Discord attachments
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15"

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".heic", ".avif"}
PAGE_EXT = {".html", ".htm"}
VIDEO_EXT = {".mp4", ".mov", ".webm", ".m4v"}
AUDIO_EXT = {".mp3", ".m4a", ".wav", ".aac", ".ogg", ".flac"}

ARTIFACT_RE = re.compile(r"^```artifact[ \t]*([^\n]*)\n([\s\S]*?)^```[ \t]*$", re.M)
CARD_RE = re.compile(r"^```card[ \t]*\n([\s\S]*?)^```[ \t]*$", re.M)
FENCE_RE = re.compile(r"^```[\s\S]*?^```[ \t]*$", re.M)
IMAGE_RE = re.compile(r"!\[([^\]\n]*)\]\(\s*(?:<([^>\n]+)>|([^)\s]+))(?:\s+\"[^\"\n]*\")?\s*\)")
PLACEHOLDER_RE = re.compile(r"!\[([^\]\n]*)\]\(rich:(\d+)\)")
REMOTE = r"(?:https?:)?//[^\"'\s)>]+"
SCRIPT_RE = re.compile(rf"<script\b[^>]*\bsrc=[\"']({REMOTE})[\"'][^>]*>\s*</script>", re.I)
STYLE_LINK_RE = re.compile(rf"<link\b(?=[^>]*\brel=[\"']?stylesheet)[^>]*\bhref=[\"']({REMOTE})[\"'][^>]*>", re.I)
MEDIA_SRC_RE = re.compile(rf"(<(?:img|source)\b[^>]*?\bsrc=[\"'])({REMOTE})([\"'])", re.I)
CSS_URL_RE = re.compile(rf"url\(\s*[\"']?({REMOTE})[\"']?\s*\)", re.I)
STYLE_BLOCK_RE = re.compile(r"<style\b[^>]*>.*?</style>|\bstyle=\"[^\"]*\"", re.I | re.S)
PAGE_BUDGET = 8 * 1024 * 1024       # bytes localize may pull into one page
# Whatever could not be pulled in stays unloaded: the page must only ever talk to Tenth Legion.
PAGE_CSP = ("<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'unsafe-inline' 'unsafe-eval' data: blob:\">")

CARD_LINKS = 6
CARD_GALLERY = 4                    # images in a card's strip besides the poster
# Wikimedia User-Agent policy: tool name/version, contact, purpose, library. Without a contact upload.wikimedia.org
# answers 429 after ~2 uncached thumbnails; the contact is `wikimedia_contact` in config.local.json.
WIKI_UA = (f"TenthLegionAssistant/1.1 ({{contact}}personal assistant bot; low-volume image fetches for chat replies) "
           f"Python-urllib/{sys.version_info.major}.{sys.version_info.minor}")
WIKI_HOST_RE = re.compile(r"https?://[^/]*\.(?:wikimedia|wikipedia)\.org/", re.I)
WIKI_THUMB_PX = 960                 # one of Wikimedia's standard thumbnail steps; arbitrary widths answer 400
WIKI_FILE_RE = re.compile(r"^/wikipedia/([^/]+)/(?:thumb/)?([0-9a-f])/([0-9a-f]{2})/([^/]+?)(?:/[^/]*px-[^/]+)?$")
WIKI_THUMBABLE = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg"}
RETRY_WAIT_S = 2.0                  # pause before the one retry of a failed image fetch (Retry-After wins, capped)
RETRY_WAIT_MAX_S = 12.0             # Wikimedia answers 429 with Retry-After: 10 for a burst of uncached thumbnails
_held_until = {}                    # host -> monotonic time its Retry-After ends; later fetches there wait it out
WIKI_TITLE_RE = re.compile(r"^(?:([a-z]{2,3}(?:-[a-z]+)?):)?(.{1,200})$")   # [lang:]title; lang only ever picks a subdomain

# Reports the page height to the web page so the sandboxed frame fits its content (see static/js/rich.js).
RESIZE_JS = ("<script>(function(){function r(){parent.postMessage({tenthlegionRich:'height',h:"
             "document.documentElement.scrollHeight},'*')}addEventListener('load',r);"
             "new ResizeObserver(r).observe(document.documentElement)})();</script>")
PAGE_SHELL = ("<!doctype html><html lang=\"zh\"><head><meta charset=\"utf-8\">"
              "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\"><title>{title}</title>"
              "<style>:root{{color-scheme:light}}body{{margin:0;padding:12px;color:#1d1a17;background:#fffdf8;"
              "font:15px/1.5 -apple-system,BlinkMacSystemFont,'PingFang SC',sans-serif}}img{{max-width:100%}}</style>"
              "</head><body>{body}</body></html>")    # always light: model-written HTML assumes it, dark text stays legible

PROMPT = (
    i18n.t("prompts.rich.guide"))


@dataclass
class Media:
    kind: str           # image | page | video | audio | file
    path: Path          # stored copy under MEDIA_DIR
    caption: str
    card: dict = None   # kind "card": {title, subtitle, text, links: [{label, url}]}; PATH is its image, or None

    @property
    def ref(self):
        return f"{self.path.parent.name}/{self.path.name}"


@dataclass
class Reply:
    text: str                                   # markdown; each media item is a `![caption](rich:N)` placeholder
    media: list = field(default_factory=list)   # [Media], indexed by N
    source: str = ""                            # the reply as the model wrote it
    missed: list = field(default_factory=list)  # images that did not go out: [{caption, src, reason}], marked in TEXT

    def plain(self, refs=False):
        """The text with each placeholder reduced to its caption (channels that attach the media separately);
 REFS also names the stored file, for channels that cannot attach anything."""
        def sub(m):
            n = int(m.group(2))
            item = self.media[n] if n < len(self.media) else None
            if item and item.kind == "card":
                return card_text(item.card)
            ref = i18n.t("server.rich.ref", path=item.path) if refs and item and item.path else ""
            return m.group(1) + ref
        out = PLACEHOLDER_RE.sub(sub, self.text)
        return re.sub(r"\n{3,}", "\n\n", out).strip()


def kind_of(name):
    ext = Path(name).suffix.lower()
    return ("image" if ext in IMAGE_EXT else "page" if ext in PAGE_EXT else "video" if ext in VIDEO_EXT
            else "audio" if ext in AUDIO_EXT else "file")


def _store(data, ext, day_dir):
    day_dir.mkdir(parents=True, exist_ok=True)
    dest = day_dir / f"rich-{hashlib.sha1(data).hexdigest()[:12]}{ext.lower()}"
    if not dest.exists():
        dest.write_bytes(data)
    return dest


def page_html(body, title):
    """A complete HTML document for an artifact body, with the height reporter injected."""
    if not re.search(r"<html[\s>]", body, re.I):
        body = PAGE_SHELL.format(title=title.replace("<", "&lt;"), body=body)
    if re.search(r"</body>", body, re.I):
        return re.sub(r"</body>", lambda _: RESIZE_JS + "</body>", body, count=1, flags=re.I)
    return body + RESIZE_JS


def wiki_ua():
    """WIKI_UA with the operator's contact (config `wikimedia_contact`: an e-mail or URL) when one is set."""
    contact = str(read_json(CONFIG_FILE, {}).get("wikimedia_contact") or "").strip()
    return WIKI_UA.format(contact=f"{contact}; " if re.fullmatch(r"[^\s();]{3,200}", contact) else "")


class Missed(Exception):
    """An image that could not be fetched; str is the short reason shown to the user."""


def _open(url, accept):
    """(bytes, content type) of URL through this Mac's network; raises on any failure, Missed when over MAX_BYTES."""
    req = urllib.request.Request(url, headers={"User-Agent": wiki_ua() if WIKI_HOST_RE.match(url) else UA, "Accept": accept})
    with urllib.request.build_opener().open(req, timeout=FETCH_TIMEOUT_S) as r:
        ctype = (r.headers.get_content_type() or "").lower()
        data = r.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise Missed(i18n.t("server.rich.over_size"))
    return data, ctype


def _download(url, accept):
    """(bytes, content type) of URL, through this Mac's network; None when the fetch fails or it exceeds MAX_BYTES."""
    try:
        return _open(url, accept)
    except Exception as e:
        log.warning("rich: fetch %s failed: %s", url[:200], e)
        return None


def wiki_thumb(url):
    """The standard-width thumbnail URL of a Wikimedia upload (original or other-width thumb), or None."""
    parts = urllib.parse.urlsplit(url)
    if (parts.hostname or "").lower() not in ("upload.wikimedia.org", "thumb.wikimedia.org"):
        return None
    m = WIKI_FILE_RE.match(parts.path)
    ext = Path(urllib.parse.unquote(m.group(4))).suffix.lower() if m else ""
    if not m or ext not in WIKI_THUMBABLE:
        return None
    proj, a, ab, name = m.groups()
    tail = f"{WIKI_THUMB_PX}px-{name}" + (".png" if ext == ".svg" else "")
    return f"https://upload.wikimedia.org/wikipedia/{proj}/thumb/{a}/{ab}/{name}/{tail}"


def _why(e):
    """Short Chinese reason for a failed fetch."""
    if isinstance(e, Missed):
        return str(e)
    code = getattr(e, "code", None)
    if isinstance(code, int):
        return f"HTTP {code}" + (i18n.t("server.rich.rate_limited") if code == 429 else "")
    text = str(getattr(e, "reason", "") or e)
    return i18n.t("server.rich.timeout") if "timed out" in text.lower() or isinstance(e, TimeoutError) else (text[:60] or type(e).__name__)


def _transient(e):
    code = getattr(e, "code", None)
    return not isinstance(e, Missed) and (not isinstance(code, int) or code == 429 or code >= 500)


def _wait(e):
    try:
        after = float((getattr(e, "headers", None) or {}).get("Retry-After") or RETRY_WAIT_S)
    except (TypeError, ValueError):
        after = RETRY_WAIT_S
    return min(max(after, 0), RETRY_WAIT_MAX_S)


def _hold(url, wait=None):
    """Record a Retry-After of WAIT seconds for URL's host, or sleep until the one recorded has passed."""
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if wait is not None:
        _held_until[host] = time.monotonic() + wait
        return
    left = _held_until.get(host, 0) - time.monotonic()
    if left > 0:
        time.sleep(min(left, RETRY_WAIT_MAX_S))


def _image_bytes(url):
    """(bytes, content type) of an image URL: a Wikimedia upload is taken as its standard-width thumbnail (the
 original only when the thumbnail is refused, e.g. 400 / 404), and a transient failure (429, 5xx, network) is
 retried once after its Retry-After (other images on that host wait it out too). Raises Missed(reason) when it
 still fails."""
    thumb = wiki_thumb(url)
    tries = [thumb] + [url.split("?")[0]] * (url.split("?")[0] != thumb) if thumb else [url]
    last = None
    for i, u in enumerate(tries):
        for attempt in (0, 1):
            _hold(u)
            try:
                return _open(u, "image/*,*/*;q=0.5")
            except Exception as e:
                last = e
                log.warning("rich: fetch %s failed (try %d): %s", u[:200], attempt + 1, e)
                if not _transient(e) or attempt:
                    break
                _hold(u, _wait(e))
        if last is not None and _transient(last):
            break                               # still throttled / down: the original would only fare worse
    raise Missed(_why(last))


def localize(html):
    """Fetch here what a page would load from the internet and put it inside the page, so the viewer loads nothing from elsewhere."""
    budget = [PAGE_BUDGET]

    def get(url):
        got = _download("https:" + url if url.startswith("//") else url, "*/*") if budget[0] > 0 else None
        if got:
            budget[0] -= len(got[0])
        return got

    def data_uri(url):
        got = get(url)
        return got and f"data:{got[1]};base64,{base64.b64encode(got[0]).decode()}"

    def css(text):
        return CSS_URL_RE.sub(lambda m: f"url({data_uri(m.group(1)) or m.group(0)[4:-1]})", text)

    def script(m):
        got = get(m.group(1))
        if not got:
            return m.group(0)
        return "<script>" + got[0].decode("utf-8", "replace").replace("</script", "<\\/script") + "</script>"

    def style(m):
        got = get(m.group(1))
        return f"<style>{css(got[0].decode('utf-8', 'replace'))}</style>" if got else m.group(0)

    def media(m):
        return m.group(1) + (data_uri(m.group(2)) or m.group(2)) + m.group(3)

    html = MEDIA_SRC_RE.sub(media, STYLE_LINK_RE.sub(style, html))
    html = STYLE_BLOCK_RE.sub(lambda m: css(m.group(0)), html)
    html = SCRIPT_RE.sub(script, html)      # last: pulled-in library code is never scanned as markup
    head = re.search(r"<head\b[^>]*>", html, re.I) or re.search(r"<html\b[^>]*>", html, re.I)
    at = head.end() if head else 0
    return html[:at] + PAGE_CSP + html[at:]


def _fetch(url):
    """Download a remote image; None when it is not an image (a web page stays a plain link), Missed when the fetch
 fails."""
    got = _image_bytes(url)
    if not got[1].startswith("image/"):
        return None
    data, ctype = got
    ext = mimetypes.guess_extension(ctype) or Path(url.split("?")[0]).suffix or ".img"
    return data, {".jpe": ".jpg"}.get(ext, ext)


def _local(src, workspace):
    p = Path(src[7:] if src.startswith("file://") else src).expanduser()
    p = p if p.is_absolute() else Path(workspace) / p
    try:
        return p if p.is_file() and p.stat().st_size <= MAX_BYTES else None
    except OSError:
        return None


def card_text(card):
    """A card as plain markdown, for channels that show its image as a separate attachment."""
    head = f"**{card['title']}**" + (i18n.t("server.rich.card_subtitle", subtitle=card['subtitle']) if card.get("subtitle") else "")
    lines = [head] + ([card["text"]] if card.get("text") else [])
    return "\n".join(lines + [i18n.t("server.rich.card_link", label=x['label'], url=x['url']) for x in card.get("links", [])])


def _wiki(ref):
    """Wikipedia's summary of REF ([lang:]title): {title, description, image, page}, or None. A title that does not
 resolve is searched once; disambiguation pages count as not found."""
    m = WIKI_TITLE_RE.match(ref.strip())
    if not m:
        return None
    lang, title = (m.group(1) or "en"), m.group(2).strip()
    base = f"https://{lang}.wikipedia.org"

    def get(url):
        req = urllib.request.Request(url, headers={"User-Agent": wiki_ua(), "Accept": "application/json"})
        try:
            with urllib.request.build_opener().open(req, timeout=FETCH_TIMEOUT_S) as r:
                return json.loads(r.read(2 * 1024 * 1024).decode("utf-8"))
        except Exception as e:
            log.info("rich: wikipedia %s: %s", url[:200], e)
            return None

    def summary(t):
        d = get(f"{base}/api/rest_v1/page/summary/{urllib.parse.quote(t.replace(' ', '_'), safe='')}")
        return d if d and d.get("type") == "standard" else None

    d = summary(title)
    if not d:
        hit = get(f"{base}/w/rest.php/v1/search/title?q={urllib.parse.quote(title)}&limit=1")
        key = ((hit or {}).get("pages") or [{}])[0].get("key")
        d = summary(key) if key else None
    if not d:
        return None
    return {"title": d.get("title", title), "description": d.get("description", ""),
            "image": (d.get("originalimage") or d.get("thumbnail") or {}).get("source", ""),
            "page": _safe_url(((d.get("content_urls") or {}).get("desktop") or {}).get("page", ""))}


def _safe_url(url):
    """URL when it is a plain http(s) address (nothing a link could turn into script), else ""."""
    return url if re.match(r"https?://[^\s<>\"'`]+$", url, re.I) else ""


def _image(src, workspace, day_dir):
    """Stored copy of an image given as a URL, `wiki:Title` (that article's lead image) or local path; raises
 Missed(reason) when there is none."""
    if src.lower().startswith("wiki:"):
        src = (_wiki(src[5:]) or {}).get("image", "")
        if not src:
            raise Missed(i18n.t("server.rich.wiki_missing"))
    if re.match(r"https?://", src, re.I):
        got = _fetch(src)
        if not got:
            raise Missed(i18n.t("server.rich.not_image"))
        return _store(got[0], got[1], day_dir)
    p = _local(src, workspace)
    if not p or kind_of(p.name) != "image":
        raise Missed(i18n.t("server.rich.local_missing"))
    return _store(p.read_bytes(), p.suffix, day_dir)


def miss_line(label, src, reason):
    """The line a reply carries in place of an image that did not go out."""
    shown = f"[{label}]({src})" if re.match(r"https?://", src, re.I) else (i18n.t("server.rich.miss_shown", label=label, src=src) if label else src)
    return i18n.t("server.rich.miss_line", shown=shown, reason=reason)


def make_card(body, workspace, day_dir, missed=None):
    """Media("card") from a ```card block, or None when it has nothing to show (the block then stays as text). The
 first image is the poster (by default the Wikipedia lead image); further `image:` lines form the strip under it.
 Images that could not be fetched are appended to MISSED as {caption, src, reason}."""
    missed = [] if missed is None else missed
    f, links, images = {}, [], []
    for line in body.splitlines():
        k, sep, v = line.partition(":")
        k, v = k.strip().lower(), v.strip()
        if not sep or not v:
            continue
        if k == "link":
            label, bar, url = v.rpartition("|")
            label, url = (label.strip() if bar else ""), _safe_url((url if bar else v).strip())
            if url and len(links) < CARD_LINKS:
                links.append({"label": (label or urllib.parse.urlsplit(url).hostname or url)[:40], "url": url})
        elif k == "image":
            cap, bar, src = v.rpartition("|")
            images.append(((src if bar else v).strip(), cap.strip() if bar else ""))
        elif k in ("wiki", "title", "subtitle", "text"):
            f[k] = v
    wiki = _wiki(f["wiki"]) if f.get("wiki") else None
    title = f.get("title") or (wiki and wiki["title"]) or ""
    if not title:
        return None
    if wiki and wiki["image"] and not images:
        images.append((wiki["image"], ""))
    path, gallery = None, []
    for i, (src, cap) in enumerate(images[:1 + CARD_GALLERY]):
        try:
            stored = _image(src, workspace, day_dir)
        except Missed as e:
            missed.append({"caption": cap or (i18n.t("server.rich.poster") if i == 0 else ""), "src": src, "reason": str(e)})
            continue
        if stored and i == 0:
            path = stored
        elif stored and stored != path:
            gallery.append({"ref": f"{stored.parent.name}/{stored.name}", "caption": cap[:80]})
    if wiki and wiki["page"] and not any(x["url"] == wiki["page"] for x in links) and len(links) < CARD_LINKS:
        links.append({"label": "Wikipedia", "url": wiki["page"]})
    card = {"title": title[:120], "subtitle": (f.get("subtitle") or (wiki and wiki["description"]) or "")[:160],
            "text": f.get("text", "")[:600], "links": links, "gallery": gallery}
    return Media("card", path, title[:120], card)


def compose(text, workspace, now=None):
    """Split TEXT into placeholder text + stored media; anything unusable stays as text."""
    if "```artifact" not in text and "```card" not in text and "![" not in text:
        return Reply(text, source=text)
    day_dir = MEDIA_DIR / (now or datetime.now(TZ)).strftime("%Y-%m-%d")
    media, missed = [], []

    def miss(caption, src, reason):
        missed.append({"caption": caption, "src": src, "reason": reason})
        log.warning("rich: image not sent: %s %s: %s", caption, src[:200], reason)
        return miss_line(caption, src, reason)

    def add(item):                              # an internal marker the model cannot forge; numbered at the end
        media.append(item)
        return f"\x00{len(media) - 1}\x00"

    def artifact(m):
        if len(media) >= MAX_ITEMS:
            return m.group(0)
        title = m.group(1).strip() or i18n.t("server.rich.page")
        try:
            path = _store(localize(page_html(m.group(2), title)).encode("utf-8"), ".html", day_dir)
        except OSError as e:
            log.warning("rich: cannot store artifact: %s", e)
            return m.group(0)
        return add(Media("page", path, title))

    def image(m):
        caption, src = m.group(1).strip(), (m.group(2) or m.group(3)).strip()
        if src.startswith("rich:"):
            return caption
        if len(media) >= MAX_ITEMS:
            return m.group(0)
        if src.lower().startswith("wiki:"):
            try:
                return add(Media("image", _image(src, workspace, day_dir), caption))
            except Missed as e:
                return miss(caption, src, str(e))
            except OSError as e:
                return miss(caption, src, i18n.t("server.rich.store_failed", e=e)[:80])
        if re.match(r"https?://", src, re.I):
            try:
                got = _fetch(src)
            except Missed as e:
                return miss(caption, src, str(e))
            if not got:
                return f"[{caption or src}]({src})"
            try:
                return add(Media("image", _store(got[0], got[1], day_dir), caption))
            except OSError:
                return f"[{caption or src}]({src})"
        p = _local(src, workspace)
        if not p:
            return i18n.t("server.rich.file_missing_captioned", caption=caption, src=src) if caption else i18n.t("server.rich.file_missing", src=src)
        try:
            data = p.read_bytes()
            if kind_of(p.name) == "page":
                data = localize(data.decode("utf-8", "replace")).encode("utf-8")
            stored = _store(data, p.suffix or ".bin", day_dir)
        except OSError as e:
            log.warning("rich: cannot copy %s: %s", p, e)
            return m.group(0)
        return add(Media(kind_of(p.name), stored, caption or (p.name if kind_of(p.name) != "image" else "")))

    def card(m):
        if len(media) >= MAX_ITEMS:
            return m.group(0)
        lost = []
        try:
            item = make_card(m.group(1), workspace, day_dir, lost)
        except OSError as e:
            log.warning("rich: cannot store card image: %s", e)
            item = None
        if not item:
            return m.group(0)
        return add(item) + "".join("\n" + miss(x["caption"], x["src"], x["reason"]) for x in lost)

    source, text = text, CARD_RE.sub(card, ARTIFACT_RE.sub(artifact, text))
    out, pos = [], 0
    for f in FENCE_RE.finditer(text):           # images inside ordinary code fences are code, not media
        out.append(IMAGE_RE.sub(image, text[pos:f.start()]))
        out.append(f.group(0))
        pos = f.end()
    out.append(IMAGE_RE.sub(image, text[pos:]))
    order = []                                  # number media in the order they appear in the text

    def number(m):
        item = media[int(m.group(1))]
        order.append(item)
        return f"![{item.caption}](rich:{len(order) - 1})"
    return Reply(re.sub(r"\x00(\d+)\x00", number, "".join(out)), order, source, missed)


def missed_note(reply):
    """A runtime note telling the session which images of its last reply did not reach the user, or ""."""
    if not reply or not reply.missed:
        return ""
    items = "; ".join(i18n.t("prompts.rich.missed_item", v1=x['caption'] or '(no caption)', v3=x['src'][:200], reason=x['reason']) for x in reply.missed)
    return (i18n.t("prompts.rich.missed_note", len=len(reply.missed), items=items))


def deliver(ch, chat_id, text, workspace):
    """Send a reply on CH: unchanged text goes through ch.send, anything with media through ch.send_rich. Returns the
 composed Reply, whose `missed` lists images that did not go out (marked in the text sent)."""
    text = secretgate.outbound(text, "send")
    try:
        reply = compose(text, workspace)
    except Exception:
        log.exception("rich: compose failed, sending the reply as text")
        reply = Reply(text, source=text)
    if not reply.media:
        ch.send(chat_id, reply.text)
    else:
        ch.send_rich(chat_id, reply)
    return reply
