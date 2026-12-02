#!/usr/bin/env python3
"""Mirrors the channel's PUBLIC t.me/s pages into channel.json (served on GitHub Pages).
No token, no login. Raw fields only: nothing is paraphrased.

Also mirrors the MEDIA (videos, photos, video thumbs) into files/ because his line
cannot reach Telegram's CDN. Video ladder per post:
  original <= 19MB  -> files/v<id>.mp4 as-is
  else compress (640px, x264 CRF27, 64k audio); if <= 19MB -> files/v<id>.mp4
  else audio-only -> files/a<id>.m4a
Photos -> files/p<id>.jpg, video posters -> files/t<id>.jpg (as-is).

Multi-repo: files live across repos mishkat-feed, mishkat-feed-2, ... each capped
at ~700MB (jsDelivr/raw serve any public repo; Pages/Netlify only carry the main
one). media-index.json maps each files/ path to its repo; mirror-state.json tracks
the current write repo and per-repo bytes. The full catalog is kept - nothing is
pruned (his Dec 2 approval: mirror the whole back catalog).

Edit detection: each post carries "th" (hash of its text). When a re-scrape finds
the same post id with a different hash, the post is marked "edited": true (sticky).
"""
import hashlib, json, os, re, subprocess, sys, time, urllib.request

USER = "MshkatALalm11"
OUT = "channel.json"
FILES = "files"
INDEX = "media-index.json"
STATE = "mirror-state.json"
PAGES = 60           # ~20 posts per page, newest first
KEEP = 2000
MAX_DL_PER_RUN = 15          # new videos mirrored per run (runner time budget)
MIRROR_DEADLINE = 45 * 60    # stop starting new mirrors after this many seconds
MAX_FILE = 19 * 1024 * 1024  # jsDelivr ceiling is 20MB; keep margin
REPO_BUDGET = 700 * 1024 * 1024
MAIN_REPO = "mishkat-feed"
PAT = os.environ.get("MIRROR_PAT", "")

UA = {"User-Agent": "Mozilla/5.0 (Linux; Android 13) mishkat-feed"}
post_re = re.compile(r'data-post="([A-Za-z0-9_]+)/(\d+)"')
video_re = re.compile(r'src="(https://[^"]+\.mp4[^"]*)"')
photo_re = re.compile(r"tgme_widget_message_photo_wrap[\s\S]{0,500}?background-image:url\('([^']+)'\)")
text_re = re.compile(r'<div class="tgme_widget_message_text[^>]*>(.*?)</div>', re.S)
time_re = re.compile(r'datetime="([^"]+)"')
views_re = re.compile(r'tgme_widget_message_views">([^<]+)<')
dur_re = re.compile(r'message_video_duration[^>]*>([^<]+)<')
thumb_re = re.compile(r'tgme_widget_message_video_thumb"[^>]*background-image:url\(\'([^\']+)\'\)')
file_re = re.compile(r"^([vapt])(\d+)\.(mp4|m4a|jpg)$")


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


def thash(text_html):
    return hashlib.md5(text_html.encode("utf-8")).hexdigest()[:12]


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
        text_html = t.group(1) if t else ""
        out.append({
            "id": mid, "date": d.group(1) if d else "",
            "text_html": text_html,
            "video": video, "photo": photo,
            "views": vw.group(1) if vw else "", "dur": du.group(1) if du else "",
            "thumb": th.group(1) if th else "", "audio": "",
            "th": thash(text_html),
        })
    return out


def load_json(path, default):
    try:
        return json.load(open(path, encoding="utf-8"))
    except Exception:
        return default


def save_json(path, obj):
    json.dump(obj, open(path, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))


def gh_api(method, url, token, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": "token " + token, "Accept": "application/vnd.github+json",
        "User-Agent": "mishkat-feed"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode() or "{}")


def ensure_repo(name):
    """Create the public repo if missing (needs PAT). Returns True when usable."""
    try:
        gh_api("GET", "https://api.github.com/repos/SDMemory/" + name, PAT)
        return True
    except Exception:
        pass
    try:
        gh_api("POST", "https://api.github.com/user/repos", PAT,
               {"name": name, "private": False, "auto_init": True,
                "description": "mishkat media mirror"})
        print("created repo", name)
        time.sleep(3)
        return True
    except Exception as e:
        print("repo create failed", name, type(e).__name__)
        return False


class RepoAssigner:
    """Picks which repo a new mirrored file goes to; pushes non-main repos itself."""
    def __init__(self):
        st = load_json(STATE, {})
        self.bytes = st.get("bytes", {MAIN_REPO: 0})
        self.current = st.get("current_repo", MAIN_REPO)
        self.index = load_json(INDEX, {})
        self.foreign = {}  # repo -> list of (src_path, rel_path) to push
        # count existing local files toward the main repo if state is fresh
        if MAIN_REPO not in self.bytes and os.path.isdir(FILES):
            self.bytes[MAIN_REPO] = sum(
                os.path.getsize(os.path.join(FILES, f)) for f in os.listdir(FILES)
                if file_re.match(f))

    def assign(self, src_path, rel):
        size = os.path.getsize(src_path)
        if self.current != MAIN_REPO and self.bytes.get(self.current, 0) + size > REPO_BUDGET:
            nxt = MAIN_REPO + "-" + str(int(self.current.rsplit("-", 1)[1]) + 1)
            self.current = nxt
        if self.current == MAIN_REPO and self.bytes.get(MAIN_REPO, 0) + size > REPO_BUDGET:
            self.current = MAIN_REPO + "-2"
        if self.current != MAIN_REPO and not ensure_repo(self.current):
            print("no usable repo for", rel, "- leaving in main")
            self.current = MAIN_REPO
        if self.current == MAIN_REPO:
            os.replace(src_path, rel)
        else:
            dst = os.path.join(".mirror-staging", self.current, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            os.replace(src_path, dst)
            self.foreign.setdefault(self.current, []).append(rel)
        self.index[rel] = self.current
        self.bytes[self.current] = self.bytes.get(self.current, 0) + size
        return self.current

    def push_foreign(self):
        import shutil
        for repo, rels in self.foreign.items():
            work = os.path.join(".mirror-push", repo)
            try:
                if not os.path.isdir(os.path.join(work, ".git")):
                    if os.path.isdir(work):
                        shutil.rmtree(work)
                    subprocess.run(["git", "clone", "--depth", "1",
                                    "https://x-access-token:%s@github.com/SDMemory/%s" % (PAT, repo),
                                    work], check=True, capture_output=True, timeout=600)
                for rel in rels:
                    src = os.path.join(".mirror-staging", repo, rel)
                    dst = os.path.join(work, rel)
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    shutil.move(src, dst)
                subprocess.run(["git", "-C", work, "config", "user.name", "mishkat-feed-bot"], check=True)
                subprocess.run(["git", "-C", work, "config", "user.email", "actions@users.noreply.github.com"], check=True)
                subprocess.run(["git", "-C", work, "add", "-A", FILES], check=True)
                subprocess.run(["git", "-C", work, "commit", "-m", "mirror media"], check=True, capture_output=True)
                subprocess.run(["git", "-C", work, "push"], check=True, capture_output=True, timeout=900)
                print("pushed", len(paths), "files to", repo)
            except Exception as e:
                print("foreign push failed", repo, type(e).__name__)

    def save(self):
        save_json(INDEX, self.index)
        save_json(STATE, {"current_repo": self.current, "bytes": self.bytes})


def mirror_video(pid, video_url):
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
        return "v", _keep(tmp, vrel)
    cmp_out = os.path.join(FILES, "c-%d.mp4" % pid)
    try:
        subprocess.run(["ffmpeg", "-y", "-i", tmp, "-vf", "scale='min(640,iw)':-2",
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "27",
                        "-c:a", "aac", "-b:a", "64k", "-movflags", "+faststart", cmp_out],
                       check=True, capture_output=True, timeout=1500)
        if os.path.getsize(cmp_out) <= MAX_FILE:
            os.remove(tmp)
            return "v", _keep(cmp_out, vrel)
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


def _keep(tmp, rel):
    """Hands the finished file to the caller as-is; assignment happens outside."""
    if tmp != rel:
        os.replace(tmp, rel)
    return rel


def mirror_image(url, rel):
    os.makedirs(FILES, exist_ok=True)
    tmp = rel + ".dl"
    try:
        download(url, tmp)
        if os.path.getsize(tmp) > MAX_FILE:
            os.remove(tmp); return ""
        os.replace(tmp, rel)
        return rel
    except Exception:
        if os.path.exists(tmp):
            os.remove(tmp)
        return ""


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

    # edit detection: same id, different text hash -> edited (sticky)
    for pid, p in got.items():
        o = old.get(pid)
        if o:
            if p.get("th") and o.get("th") and p["th"] != o["th"]:
                p["edited"] = True
                print("edited detected:", pid)
            elif o.get("edited"):
                p["edited"] = True
    old.update(got)  # fresh links (tokens expire) win over stored ones
    posts = sorted(old.values(), key=lambda p: p["id"], reverse=True)[:KEEP]

    assigner = RepoAssigner()
    have = {int(rel.split("/")[-1][1:].split(".")[0]): rel for rel in assigner.index}

    # mirror queue: genuinely new posts first (videos, then their thumbs, then photos)
    cands = [p for p in posts if str(p.get("video", "")).startswith("http") and p["id"] not in have]
    queue = [p for p in cands if p["id"] > old_max][:MAX_DL_PER_RUN]
    mirrored = 0
    for p in queue:
        if time.time() - started > MIRROR_DEADLINE:
            print("mirror deadline reached")
            break
        kind, rel = mirror_video(p["id"], p["video"])
        if kind:
            repo = assigner.assign(rel, rel)
            p["_mkind"], p["_mrel"] = kind, rel
            mirrored += 1
            print("mirrored", p["id"], kind, rel, "->", repo)
        time.sleep(1)

    # photos + thumbs for the posts we just mirrored (cheap, same run)
    for p in queue:
        if time.time() - started > MIRROR_DEADLINE:
            break
        if p.get("thumb", "").startswith("http") and p.get("_mkind") == "v":
            rel = mirror_image(p["thumb"], "%s/t%d.jpg" % (FILES, p["id"]))
            if rel:
                assigner.assign(rel, rel); p["_trel"] = rel
        if p.get("photo", "").startswith("http"):
            rel = mirror_image(p["photo"], "%s/p%d.jpg" % (FILES, p["id"]))
            if rel:
                assigner.assign(rel, rel); p["_prel"] = rel

    # apply mirrored paths; unmirrored posts keep their fresh absolute URL
    for p in posts:
        vrel = "%s/v%d.mp4" % (FILES, p["id"])
        arel = "%s/a%d.m4a" % (FILES, p["id"])
        trel = "%s/t%d.jpg" % (FILES, p["id"])
        prel = "%s/p%d.jpg" % (FILES, p["id"])
        idx = assigner.index
        if vrel in idx:
            p["video"], p["audio"] = vrel, ""
        elif arel in idx:
            p["video"], p["audio"] = "", arel
        else:
            p["audio"] = ""
            if str(p.get("video", "")).startswith("files/"):
                p["video"] = ""  # not in the index: leave text/photo only
        if trel in idx:
            p["thumb"] = trel
        elif str(p.get("thumb", "")).startswith("files/"):
            p["thumb"] = ""
        if prel in idx:
            p["photo"] = prel
        elif str(p.get("photo", "")).startswith("files/"):
            p["photo"] = ""
        for k in ("_mkind", "_mrel", "_trel", "_prel"):
            p.pop(k, None)

    assigner.push_foreign()
    assigner.save()

    # stage everything the workflow's commit should carry (it runs `git add channel.json`;
    # the rest is staged here)
    for path in (FILES, INDEX, STATE):
        if os.path.exists(path):
            subprocess.run(["git", "add", "-A", path], check=False)
    subprocess.run(["git", "add", "-A", "."], check=False)  # root test-file deletions etc.

    save_json(OUT, {"v": 1, "user": USER, "updated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "posts": posts})
    print("posts=%d fetched=%d mirrored_now=%d indexed=%d"
          % (len(posts), len(got), mirrored, len(assigner.index)))


if __name__ == "__main__":
    main()
