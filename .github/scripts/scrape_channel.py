#!/usr/bin/env python3
"""Mirrors the channel's PUBLIC t.me/s pages into channel.json (served on GitHub Pages).
No token, no login. Raw fields only: nothing is paraphrased.

Also mirrors the VIDEOS themselves into files/ (his line cannot reach Telegram's
CDN, but jsDelivr/raw serve repo files fine). Ladder per video:
  original <= 19MB  -> files/v<id>.mp4 as-is
  else compress (640px, x264 CRF27, 64k audio); if <= 19MB -> files/v<id>.mp4
  else audio-only -> files/a<id>.m4a
Repo budget: newest mirrored files kept within ~600MB, oldest pruned; a pruned
post keeps its fresh telesco.pe URL for networks that can reach it."""
import json, os, re, subprocess, sys, time, urllib.request

USER = "MshkatALalm11"
OUT = "channel.json"
FILES = "files"
PAGES = 60           # ~20 posts per page, newest first
KEEP = 2000
BACKLOG = 30                 # also mirror the newest N video posts for backlog
MAX_DL_PER_RUN = 15          # new videos mirrored per run (runner time budget)
MIRROR_DEADLINE = 45 * 60    # stop starting new mirrors after this many seconds
MAX_FILE = 19 * 1024 * 1024  # jsDelivr ceiling is 20MB; keep margin
REPO_BUDGET = 600 * 1024 * 1024

UA = {"User-Agent": "Mozilla/5.0 (Linux; Android 13) mishkat-feed"}
post_re = re.compile(r'data-post="([A-Za-z0-9_]+)/(\d+)"')
video_re = re.compile(r'src="(https://[^"]+\.mp4[^"]*)"')
photo_re = re.compile(r"tgme_widget_message_photo_wrap[\s\S]{0,500}?background-image:url\('([^']+)'\)")
text_re = re.compile(r'<div class="tgme_widget_message_text[^>]*>(.*?)</div>', re.S)
time_re = re.compile(r'datetime="([^"]+)"')
views_re = re.compile(r'tgme_widget_message_views">([^<]+)<')
dur_re = re.compile(r'message_video_duration[^>]*>([^<]+)<')
thumb_re = re.compile(r'tgme_widget_message_video_thumb"[^>]*background-image:url\(\'([^\']+)\'\)')
file_re = re.compile(r"^([va])(\d+)\.(mp4|m4a)$")


def get(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=25) as r:
        return r.read().decode("utf-8", "replace")


def download(url, dest):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=60) as r, open(dest, "wb") as f:
        while True:
            b = r.read(65536)
            if not b:
                break
            f.write(b)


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
            "thumb": th.group(1) if th else "", "audio": "",
        })
    return out


def mirror_one(pid, video_url):
    """Download + ladder. Returns (kind, rel_path) with kind 'v' or 'a', or (None, '')."""
    os.makedirs(FILES, exist_ok=True)
    tmp = os.path.join(FILES, "dl-%d.mp4" % pid)
    try:
        download(video_url, tmp)
    except Exception as e:
        print("download failed", pid, type(e).__name__)
        if os.path.exists(tmp):
            os.remove(tmp)
        return None, ""
    size = os.path.getsize(tmp)
    vrel = "%s/v%d.mp4" % (FILES, pid)
    arel = "%s/a%d.m4a" % (FILES, pid)
    if size <= MAX_FILE:
        os.replace(tmp, vrel)
        return "v", vrel
    cmp_out = os.path.join(FILES, "c-%d.mp4" % pid)
    try:
        subprocess.run(["ffmpeg", "-y", "-i", tmp, "-vf", "scale='min(640,iw)':-2",
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "27",
                        "-c:a", "aac", "-b:a", "64k", "-movflags", "+faststart", cmp_out],
                       check=True, capture_output=True, timeout=1500)
        if os.path.getsize(cmp_out) <= MAX_FILE:
            os.replace(cmp_out, vrel)
            os.remove(tmp)
            return "v", vrel
        print("compressed still too big", pid)
    except Exception as e:
        print("compress failed", pid, type(e).__name__)
    if os.path.exists(cmp_out):
        os.remove(cmp_out)
    try:
        subprocess.run(["ffmpeg", "-y", "-i", tmp, "-vn", "-c:a", "aac", "-b:a", "32k",
                        "-movflags", "+faststart", arel],
                       check=True, capture_output=True, timeout=900)
        os.remove(tmp)
        return "a", arel
    except Exception as e:
        print("audio failed", pid, type(e).__name__)
        if os.path.exists(tmp):
            os.remove(tmp)
        return None, ""


def prune(have):
    """Keep the newest mirrored files within REPO_BUDGET; delete the rest from disk+map."""
    items = sorted(have.items(), key=lambda kv: kv[0], reverse=True)  # newest id first
    total = 0
    for pid, (kind, rel) in items:
        sz = os.path.getsize(rel) if os.path.exists(rel) else 0
        if total + sz > REPO_BUDGET and os.path.exists(rel):
            os.remove(rel)
            del have[pid]
            print("pruned", rel)
        else:
            total += sz
    return total


def main():
    started = time.time()
    old = {}
    old_max = 0
    if os.path.exists(OUT):
        try:
            for p in json.load(open(OUT, encoding="utf-8"))["posts"]:
                old[p["id"]] = p
            old_max = max(old) if old else 0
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

    # mirrored files already in the repo
    have = {}
    if os.path.isdir(FILES):
        for fn in os.listdir(FILES):
            m = file_re.match(fn)
            if m:
                have[int(m.group(2))] = (m.group(1), "%s/%s" % (FILES, fn))

    # mirror queue: genuinely new posts first, then the newest BACKLOG as catch-up
    cands = [p for p in posts if p["video"].startswith("http") and p["id"] not in have]
    queue = [p for p in cands if p["id"] > old_max][:MAX_DL_PER_RUN]
    if len(queue) < MAX_DL_PER_RUN:
        for p in cands[:BACKLOG]:
            if len(queue) >= MAX_DL_PER_RUN:
                break
            if all(q["id"] != p["id"] for q in queue):
                queue.append(p)
    mirrored = 0
    for p in queue:
        if time.time() - started > MIRROR_DEADLINE:
            print("mirror deadline reached")
            break
        kind, rel = mirror_one(p["id"], p["video"])
        if kind:
            have[p["id"]] = (kind, rel)
            mirrored += 1
            print("mirrored", p["id"], kind, rel)
        time.sleep(1)

    total = prune(have)

    # apply mirrored paths; unmirrored posts keep their fresh absolute URL
    for p in posts:
        h = have.get(p["id"])
        if h:
            if h[0] == "v":
                p["video"], p["audio"] = h[1], ""
            else:
                p["video"], p["audio"] = "", h[1]
        else:
            p["audio"] = ""
            if p.get("video", "").startswith("files/"):
                p["video"] = ""  # file was pruned; leave the post text/photo only

    # stage mirrored files so the workflow's own commit step picks them up
    # (channel.yml stays unchanged: its `git add channel.json` + commit covers
    # everything already staged)
    if os.path.isdir(FILES):
        subprocess.run(["git", "add", "-A", FILES], check=False)

    json.dump({"v": 1, "user": USER, "updated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
               "posts": posts}, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print("posts=%d fetched=%d mirrored_now=%d mirrored_total=%d files_bytes=%d"
          % (len(posts), len(got), mirrored, len(have), total))


if __name__ == "__main__":
    main()
