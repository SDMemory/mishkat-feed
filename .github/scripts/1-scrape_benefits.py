#!/usr/bin/env python3
# Daily benefits collector for Mishkat (his 8:58 voice note: «الفوائد اليوميه...
# انا ارسلت لك روابط تاخذ الفوائد منها»). Reads the PUBLIC preview pages
# (t.me/s/<channel>) of the channels he listed - no bot token, no login, no
# server; the output benefits.json is served from GitHub Pages like feed.json.
# Text is stored verbatim from the channel post: no paraphrasing, no honorific
# guessing, no authorship inference. Only link-only lines and pure-promo lines
# (t.me joins) are dropped.
import json, os, re, sys, time, urllib.request
from html.parser import HTMLParser

CHANNELS = [
    "DRR_5_5", "moktatvat", "DRR_12_12", "DRR_9_9", "DRR_11_11", "alashab211",
    "ak_asalaf", "elamarbelmaaroufwnahyeanelmonkar", "BOT_9_9_1", "hhhhuhhhhu",
    "DRR_66_66", "alhbsi_alymeny_aslfi",
]
OUT = "benefits.json"
MIN_LEN = 100          # benefits are substantial text, not one-line promos
MAX_KEEP = 2000        # total cap, newest first
PER_CHANNEL_CAP = 400  # one noisy channel must not crowd out the rest

AR = re.compile(r"[؀-ۿݐ-ݿﭐ-﻿]")
URL_ONLY = re.compile(r"^\s*(https?://\S+|t\.me/\S+)\s*$")
PROMO = re.compile(r"^(قناتنا|رابط القناة|للانضمام|انضم|تابعنا|تابعونا)\b")


def has_arabic(t):
    return bool(AR.search(t or ""))


class MsgParser(HTMLParser):
    """Collects posts out of a t.me/s page: id, datetime, plain text."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.posts = []
        self._cur = None          # {"id": int, "date": str, "parts": [str]}
        self._in_text = 0
        self._in_time = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = a.get("class", "")
        if tag == "div" and "tgme_widget_message" in cls and "js-widget_message" in cls:
            dp = a.get("data-post", "")
            if "/" in dp:
                self._cur = {"id": int(dp.split("/")[-1]), "date": "", "parts": []}
        elif self._cur is not None:
            if tag == "div" and "js-message_text" in cls:
                self._in_text += 1
            elif tag == "br" and self._in_text:
                self._cur["parts"].append("\n")
            elif tag == "time" and a.get("datetime"):
                self._cur["date"] = a["datetime"]

    def handle_endtag(self, tag):
        if self._cur is not None:
            if tag == "div" and self._in_text:
                self._in_text -= 1
            elif tag == "div" and not self._in_text and self._cur is not None:
                # closing the message container: a bit fuzzy, handle via data-post
                pass

    def handle_startendtag(self, tag, attrs):
        if self._cur is not None and tag == "br" and self._in_text:
            self._cur["parts"].append("\n")

    def handle_data(self, data):
        if self._cur is not None and self._in_text:
            self._cur["parts"].append(data)

    def handle_end_of_message(self):
        pass

    def close(self):
        super().close()
        # finalize the last open message (containers nest, so flush on next open too)
        self._flush()

    def _flush(self):
        if self._cur is not None and self._cur["parts"]:
            self._cur["text"] = "".join(self._cur["parts"])
            self.posts.append(self._cur)
        self._cur = None

    def handle_starttag_flush(self):
        self._flush()


# simpler robust approach: split the raw HTML on message containers instead of
# relying on tag balance (Telegram nests divs deeply)
POST_RE = re.compile(
    r'<div class="tgme_widget_message[^"]*js-widget_message[^"]*"[^>]*data-post="([^"]+)"(.*?)(?=<div class="tgme_widget_message[^"]*js-widget_message|$)',
    re.S,
)
TEXT_RE = re.compile(r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>\s*(?:<div|$)', re.S)
TIME_RE = re.compile(r'<time datetime="([^"]+)"')
TAG_RE = re.compile(r"<[^>]+>")


def parse_posts(html):
    out = []
    for m in POST_RE.finditer(html):
        dp, body = m.group(1), m.group(2)
        if "/" not in dp:
            continue
        mid = int(dp.split("/")[-1])
        tm = TEXT_RE.search(body)
        if not tm:
            continue  # media-only or service post
        txt = tm.group(1)
        txt = txt.replace("<br/>", "\n").replace("<br />", "\n").replace("<br>", "\n")
        txt = TAG_RE.sub("", txt)
        txt = (txt.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
                  .replace("&quot;", '"').replace("&#39;", "'").replace("&nbsp;", " "))
        date = ""
        t = TIME_RE.search(body)
        if t:
            date = t.group(1)
        out.append({"id": mid, "date": date, "text": txt})
    return out


def clean(text):
    """Verbatim minus link-only and pure-promo lines; collapse blank runs."""
    lines = []
    for ln in (text or "").split("\n"):
        s = ln.strip()
        if not s:
            if lines and lines[-1] != "":
                lines.append("")
            continue
        if URL_ONLY.match(s) or PROMO.match(s):
            continue
        lines.append(ln.rstrip())
    return "\n".join(lines).strip()


def fetch(channel):
    url = "https://t.me/s/" + channel
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64)"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read().decode("utf-8", "replace")


# Whole-post exclusions (nothing is edited; a post is kept verbatim or dropped).
FATWA_CHANNELS = {"BOT_9_9_1"}   # Q&A fatwas live in fatwa.json, not here
PROMO_MARKERS = ("اضغط أحد", "انضمام", "قائمة \"", "قائمة «", "تُنشر :", "تنشر :",
                 "للاشتراك", "t.me/+", "joinchat", "رابط القناة", "قناتنا", "تابعونا", "تابعنا")
JOKE_MARKERS = ("ابتسامة", "نكتة", "طرفة", "طرائف", "فكاهة", "مزحة", "😂", "🤣")
QA_MARKERS = ("يقول السائل", "السؤال:", "السؤال :", "س:", "هل يجوز", "ما حكم")


def keep_post(ch, txt):
    if ch in FATWA_CHANNELS:
        return False
    head = txt[:400]
    if any(m in txt for m in PROMO_MARKERS):
        return False
    if any(m in head for m in JOKE_MARKERS):
        return False
    if any(m in head for m in QA_MARKERS):
        return False
    return True


def main():
    store = {"v": 1, "updated": "", "channels": CHANNELS, "benefits": []}
    if os.path.exists(OUT):
        try:
            store = json.load(open(OUT, encoding="utf-8"))
        except Exception:
            pass
    store["channels"] = CHANNELS
    # re-apply the filter to what is already stored (drops old promos/fatwas)
    store["benefits"] = [b for b in store["benefits"] if keep_post(b["src"], b["text"])]
    seen = {(b["src"], b["id"]) for b in store["benefits"]}
    added = 0
    for ch in CHANNELS:
        try:
            html = fetch(ch)
        except Exception as e:
            print("%s: fetch failed: %s" % (ch, type(e).__name__))
            continue
        kept = 0
        for p in parse_posts(html):
            if (ch, p["id"]) in seen:
                continue
            txt = clean(p["text"])
            if len(txt) < MIN_LEN or not has_arabic(txt) or not keep_post(ch, txt):
                continue
            store["benefits"].append({
                "src": ch, "id": p["id"], "date": p["date"],
                "url": "https://t.me/%s/%d" % (ch, p["id"]),
                "text": txt,
            })
            seen.add((ch, p["id"]))
            added += 1
            kept += 1
        print("%s: +%d" % (ch, kept))
        time.sleep(2)  # be gentle with the public pages

    # balance per channel, then global cap, newest first
    by_ch = {}
    for b in store["benefits"]:
        by_ch.setdefault(b["src"], []).append(b)
    balanced = []
    for ch, items in by_ch.items():
        items.sort(key=lambda b: b["id"], reverse=True)
        balanced.extend(items[:PER_CHANNEL_CAP])
    balanced.sort(key=lambda b: (b["date"], b["id"]), reverse=True)
    store["benefits"] = balanced[:MAX_KEEP]
    store["updated"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    json.dump(store, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print("added=%d total=%d" % (added, len(store["benefits"])))


if __name__ == "__main__":
    main()
