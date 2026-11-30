#!/usr/bin/env python3
"""Mirrors the channel's PUBLIC t.me/s pages into channel.json (served on GitHub Pages).
No token, no login. Raw fields only: nothing is paraphrased. The app parses them the
same way it parses the live t.me preview."""
import json, os, re, sys, time, urllib.request

USER = "MshkatALalm11"
OUT = "channel.json"
PAGES = 60           # ~20 posts per page, newest first
KEEP = 2000

UA = {"User-Agent": "Mozilla/5.0 (Linux; Android 13) mishkat-feed"}
post_re = re.compile(r'data-post="([A-Za-z0-9_]+)/(\d+)"')
video_re = re.compile(r'src="(https://[^"]+\.mp4[^"]*)"')
photo_re = re.compile(r"tgme_widget_message_photo_wrap[\s\S]{0,500}?background-image:url\('([^']+)'\)")
text_re = re.compile(r'<div class="tgme_widget_message_text[^>]*>(.*?)</div>', re.S)
time_re = re.compile(r'datetime="([^"]+)"')
views_re = re.compile(r'tgme_widget_message_views">([^<]+)<')
dur_re = re.compile(r'message_video_duration[^>]*>([^<]+)<')
thumb_re = re.compile(r'tgme_widget_message_video_thumb"[^>]*background-image:url\(\'([^\']+)\'\)')


def get(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=25) as r:
        return r.read().decode("utf-8", "replace")


def parse(html):
    ms = list(post_re.finditer(html))
    out = []
    for i, m in enumerate(ms):
        end = ms[i + 1].start() if i + 1 < len(ms) else len(html)
        block = html[m.start():end]
        mid = int(m.group(2))
        v = video_re.search(block)
        video = v.group(1) if v else ""
        photo = ""
        if not video:
            p = photo_re.search(block)
            photo = p.group(1) if p else ""
        if not video and not photo:
            continue  # text-only posts are not archived (same rule as the app)
        t = text_re.search(block)
        d = time_re.search(block)
        vw = views_re.search(block)
        du = dur_re.search(block)
        th = thumb_re.search(block) if video else None
        out.append({
            "id": mid, "date": d.group(1) if d else "",
            "text_html": t.group(1) if t else "",
            "video": video, "photo": photo,
            "views": vw.group(1) if vw else "", "dur": du.group(1) if du else "",
            "thumb": th.group(1) if th else "",
        })
    return out


def main():
    old = {}
    if os.path.exists(OUT):
        try:
            for p in json.load(open(OUT, encoding="utf-8"))["posts"]:
                old[p["id"]] = p
        except Exception:
            pass
    got, before = {}, None
    for _ in range(PAGES):
        url = "https://t.me/s/" + USER + ("?before=%d" % before if before else "")
        try:
            html = get(url)
        except Exception as e:
            print("fetch failed:", type(e).__name__)
            break
        ids = [int(x.group(2)) for x in post_re.finditer(html)]
        if not ids:
            break
        for p in parse(html):
            got[p["id"]] = p
        nb = min(ids)
        if before is not None and nb >= before:
            break
        before = nb
        time.sleep(1)
    if not got and not old:
        print("nothing fetched, leaving file untouched"); sys.exit(0)
    old.update(got)  # fresh links (tokens expire) win over stored ones
    posts = sorted(old.values(), key=lambda p: p["id"], reverse=True)[:KEEP]
    json.dump({"v": 1, "user": USER, "updated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
               "posts": posts}, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print("posts=%d fetched=%d" % (len(posts), len(got)))


if __name__ == "__main__":
    main()
