#!/usr/bin/env python3
"""
yt_posts.py - post your volleyball videos to YouTube (next to the Instagram script).

  inputs/      full game videos   -> regular YouTube videos (uploaded untouched)
  inprogress/  rally clips        -> YouTube Shorts (a vertical copy is made, since
                                     YouTube only counts square/vertical videos as Shorts)

Nothing is moved or deleted: the Instagram script still owns inprogress -> posted.
What has gone to YouTube is remembered in outputs/.yt_work/history.json, so nothing
is uploaded twice. Clips already moved to posted/ are still eligible for Shorts.

Commands
  python3 yt_posts.py auth                 one-time Google sign-in (opens your browser)
  python3 yt_posts.py preview-short        make the vertical Short for the next clip (no upload)
  python3 yt_posts.py post-short           upload the next rally clip as a Short
  python3 yt_posts.py post-video           upload the next full video from inputs
  python3 yt_posts.py auth-link / auth-code '<url>'   sign in from any browser (no SSH tunnel)
  python3 yt_posts.py check-token          daily: warn in errors.log before the 7-day expiry
  python3 yt_posts.py status               what is queued / already on YouTube
  python3 yt_posts.py install-schedule     daily schedule (macOS launchd, or prints a cron line on Linux)
  python3 yt_posts.py remove-schedule

Settings: yt_config.env next to this script. Only Python 3 standard library + ffmpeg.
"""
import datetime as dt, json, os, random, re, subprocess, sys, time
import urllib.parse, urllib.request, urllib.error, http.server, threading, webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ig_reels as ig  # shared helpers: ffmpeg/probe, action finder, titles, SSL

CONFIG_FILE = os.path.join(ig.CONF_DIR, "yt_config.env")
TOKEN_FILE = os.path.join(ig.CONF_DIR, "yt_token.json")
SCOPES = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"
PLIST = os.path.expanduser("~/Library/LaunchAgents/com.volley.ytposts.plist")

DEFAULTS = {
    "YT_CLIENT_SECRET": os.path.join(ig.CONF_DIR, "client_secret.json"),
    "OUTPUTS_DIR": "",                 # empty = same as the Instagram script
    "INPUTS_DIR": "",                  # empty = <OUTPUTS_DIR>/../inputs
    "YT_PRIVACY": "public",            # public | unlisted | private
    "YT_CATEGORY": "17",               # 17 = Sports
    "YT_SHORTS_PER_DAY": "10",
    "YT_VIDEOS_PER_DAY": "10",
    "YT_SHORT_TIMES": "8,9,11,12,14,15,17,18,20,21",      # hours for the schedule
    "YT_VIDEO_TIMES": "7,9,11,12,13,15,17,18,20,22",
    "YT_CHANNEL_TAGS": "volleyball,beach volleyball,sand volleyball,volleyball rally,volleyball highlights",
    "YT_INCLUDE_HIGHLIGHT_REELS": "0",
    "YT_MAX_SHORT_SECONDS": "180",
    "YT_TOKEN_DAYS": "7",              # 7 while the Google OAuth app is in Testing; set 0 after "Publish app"
    "YT_THUMBNAIL": "1",               # custom thumbnail for full videos (channel must be phone-verified)
}

SHORT_TITLES = ["This rally would not end", "Nobody let it drop", "Wait for the last touch",
                "Longest point of the night", "Beach volleyball, no giving up", "Dig. Set. Repeat.",
                "That dive though", "Point of the night"]
SHORT_DESCS = ["Long rally from our beach volleyball night.", "Every ball got a touch.",
               "Night games under the lights.", "Who wins this one?"]


# ---------------------------------------------------------------- config / dirs
def load_cfg():
    icfg = ig.load_config()
    cfg = dict(DEFAULTS)
    if os.path.exists(CONFIG_FILE):
        for line in open(CONFIG_FILE):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                cfg[k.strip()] = v.strip().strip('"').strip("'")
    for k in DEFAULTS:
        if os.environ.get(k):
            cfg[k] = os.environ[k]
    cfg["FFMPEG"] = icfg["FFMPEG"]
    cfg["OUTPUTS_DIR"] = cfg["OUTPUTS_DIR"] or os.environ.get("OUTPUTS_DIR") or icfg["OUTPUTS_DIR"]
    cfg["INPUTS_DIR"] = cfg["INPUTS_DIR"] or os.path.join(os.path.dirname(cfg["OUTPUTS_DIR"].rstrip("/")), "inputs")
    cfg["_ig"] = icfg
    return cfg


def dirs(cfg):
    out = cfg["OUTPUTS_DIR"]
    d = {"inprogress": os.path.join(out, "inprogress"), "posted": os.path.join(out, "posted"),
         "inputs": cfg["INPUTS_DIR"], "work": os.path.join(out, ".yt_work"), "logs": os.path.join(out, "logs")}
    for k in ("work", "logs"):
        os.makedirs(d[k], exist_ok=True)
    return d


def log(d, msg):
    line = f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}  {msg}"
    print(line, flush=True)
    with open(os.path.join(d["logs"], "youtube.log"), "a") as f:
        f.write(line + "\n")
    ig.logutil.prune_dir(d["logs"])


def history(d):
    p = os.path.join(d["work"], "history.json")
    try:
        return json.load(open(p))
    except Exception:
        return {"shorts": {}, "videos": {}}


def save_history(d, h):
    """Add h to what is on disk: a Short may have posted while a long video upload was running."""
    def merge(cur):
        for k, v in h.items():
            cur[k] = dict(cur.get(k) or {}, **v) if isinstance(v, dict) else v
    ig.locks.update_json(os.path.join(d["work"], "history.json"), merge, {"shorts": {}, "videos": {}}, indent=2)


def today_count(h, kind):
    today = dt.date.today().isoformat()
    return sum(1 for v in h[kind].values() if v.get("posted_at", "").startswith(today))


# ---------------------------------------------------------------- OAuth (installed app)
def client(cfg):
    p = cfg["YT_CLIENT_SECRET"] if os.path.isabs(cfg["YT_CLIENT_SECRET"]) else os.path.join(ig.CONF_DIR, cfg["YT_CLIENT_SECRET"])
    if not os.path.exists(p):
        sys.exit(f"Missing {p}\nDownload your OAuth 'Desktop app' client JSON from Google Cloud and save it there.")
    j = json.load(open(p))
    return j.get("installed") or j.get("web")


def _post_form(url, data):
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode(), method="POST")
    try:
        with urllib.request.urlopen(req, context=ig.SSL_CTX, timeout=60) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Google sign-in error {e.code}: {e.read().decode(errors='ignore')}")


def cmd_auth(cfg):
    c = client(cfg)
    got = {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            got.update({k: v[0] for k, v in q.items()})
            self.send_response(200); self.send_header("Content-Type", "text/html"); self.end_headers()
            self.wfile.write(b"<h2>Signed in. You can close this tab and go back to the terminal.</h2>")

        def log_message(self, *a):
            pass

    # Docker: listen on 0.0.0.0 inside the container (YT_AUTH_BIND), Google still redirects to 127.0.0.1
    srv = http.server.HTTPServer((os.environ.get("YT_AUTH_BIND", "127.0.0.1"), int(os.environ.get("YT_AUTH_PORT", "0"))), H)
    redirect = f"http://127.0.0.1:{srv.server_port}"
    url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode({
        "client_id": c["client_id"], "redirect_uri": redirect, "response_type": "code",
        "scope": SCOPES, "access_type": "offline", "prompt": "consent"})
    print("Opening your browser to sign in to the Google account that owns the YouTube channel.")
    print("If it doesn't open, paste this link into a browser:\n" + url)
    print("On a server without a browser: from your laptop run  ssh -L 8765:127.0.0.1:8765 <server>,\n"
          "then on the server run  YT_AUTH_PORT=8765 python3 yt_posts.py auth  and open the link on your laptop.")
    try:
        webbrowser.open(url)
    except Exception:
        pass
    th = threading.Thread(target=srv.handle_request); th.start(); th.join(timeout=600)
    srv.server_close()
    if "code" not in got:
        sys.exit(f"Sign-in did not finish: {got.get('error', 'timed out')}")
    names = finish_auth(cfg, redirect + "/?code=" + urllib.parse.quote(got["code"]))
    print(f"Signed in. Channel: {', '.join(names) or '(no channel found on this account)'}")


class SignInError(RuntimeError):
    pass


TOKEN_DAYS = 7          # Google limit while the OAuth app is in "Testing"; 0 once it is "In production"


def _token_days(cfg):
    try:
        return int(cfg.get("YT_TOKEN_DAYS", TOKEN_DAYS))
    except ValueError:
        return TOKEN_DAYS


def _refresh(cfg, tok):
    c = client(cfg)
    try:
        new = _post_form(c["token_uri"], {"refresh_token": tok["refresh_token"], "client_id": c["client_id"],
                                           "client_secret": c["client_secret"], "grant_type": "refresh_token"})
    except RuntimeError as e:
        if "invalid_grant" in str(e):
            raise SignInError(f"Google sign-in expired (signed in {tok.get('signed_in_at', 'unknown')}). "
                              "Sign in again: phone page > Controls > YouTube sign-in, or ./dock yt-auth. "
                              "Google reply: " + str(e))
        raise
    tok.update(new); tok["expires_at"] = time.time() + new.get("expires_in", 3600) - 60
    tok["refreshed_at"] = f"{dt.datetime.now():%Y-%m-%d %H:%M}"
    json.dump(tok, open(TOKEN_FILE, "w"))
    return tok


def access_token(cfg):
    if not os.path.exists(TOKEN_FILE):
        raise SignInError("Not signed in to YouTube yet. Phone page > Controls > YouTube sign-in, or ./dock yt-auth")
    tok = json.load(open(TOKEN_FILE))
    if time.time() < tok.get("expires_at", 0):
        return tok["access_token"]
    return _refresh(cfg, tok)["access_token"]


def sign_in_state(cfg, check=True):
    """{"ok": bool, "text": short status, "note": details, "days_left": float|None}"""
    if not os.path.exists(TOKEN_FILE):
        return {"ok": False, "text": "not signed in", "note": "Controls > YouTube sign-in", "days_left": None}
    tok = json.load(open(TOKEN_FILE))
    since = tok.get("signed_in_at") or dt.datetime.fromtimestamp(os.path.getmtime(TOKEN_FILE)).strftime("%Y-%m-%d %H:%M")
    days, left = _token_days(cfg), None
    if days:
        try:
            left = days - (time.time() - dt.datetime.strptime(since, "%Y-%m-%d %H:%M").timestamp()) / 86400
        except ValueError:
            pass
    if check:
        try:
            if time.time() >= tok.get("expires_at", 0):
                _refresh(cfg, tok)
        except SignInError as e:
            return {"ok": False, "text": "EXPIRED", "note": str(e), "days_left": 0}
        except Exception as e:
            return {"ok": False, "text": "error", "note": f"could not reach Google: {e}", "days_left": left}
    if check and left is not None and left <= 0:     # still refreshing past 7 days = app is In production
        left = None
        since += " (still working after 7 days, so no weekly expiry)"
    note = f"signed in {since}"
    if left is not None:
        note += (f", Google ends it in about {left:.1f} days (app in Testing mode)" if left > 0
                 else ", past Google's 7-day limit, sign in again")
    return {"ok": left is None or left > 0, "text": "ok" if (left is None or left > 1) else "expires soon",
            "note": note, "days_left": left}


def auth_link(cfg, port=8765):
    c = client(cfg)
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode({
        "client_id": c["client_id"], "redirect_uri": f"http://127.0.0.1:{port}", "response_type": "code",
        "scope": SCOPES, "access_type": "offline", "prompt": "consent"})


def finish_auth(cfg, pasted, port=8765):
    """pasted = the whole address Google sent the browser to (http://127.0.0.1:8765/?code=...) or the code."""
    pasted = pasted.strip().strip('"\u201c\u201d\'')
    err = re.search(r"[?&]error=([^&\s\"\u201d]+)", pasted)
    if err:
        raise SignInError("Google said: " + urllib.parse.unquote(err[1]))
    m = re.search(r"[?&]code=([^&\s\"\u201d]+)", pasted)
    code = urllib.parse.unquote(m[1]) if m else pasted
    m = re.search(r"127\.0\.0\.1:(\d+)", pasted)
    redirect = f"http://127.0.0.1:{m[1] if m else port}"
    c = client(cfg)
    tok = _post_form(c["token_uri"], {"code": code, "client_id": c["client_id"], "client_secret": c["client_secret"],
                                       "redirect_uri": redirect, "grant_type": "authorization_code"})
    if "refresh_token" not in tok:
        raise SignInError("Google did not return a refresh token. Remove the app at myaccount.google.com/permissions "
                          "and sign in again.")
    tok["expires_at"] = time.time() + tok.get("expires_in", 3600) - 60
    tok["signed_in_at"] = f"{dt.datetime.now():%Y-%m-%d %H:%M}"
    json.dump(tok, open(TOKEN_FILE, "w"))
    try:
        os.chmod(TOKEN_FILE, 0o600)
    except OSError:
        pass
    ch = api(cfg, "GET", "channels", {"part": "snippet", "mine": "true"})
    return [i["snippet"]["title"] for i in ch.get("items", [])]


def api(cfg, method, path, params=None, body=None):
    url = f"https://www.googleapis.com/youtube/v3/{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": f"Bearer {access_token(cfg)}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, context=ig.SSL_CTX, timeout=60) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"YouTube API error {e.code}: {e.read().decode(errors='ignore')}")


# ---------------------------------------------------------------- resumable upload
def upload(cfg, path, meta, d, label):
    size = os.path.getsize(path)
    init = urllib.request.Request(
        "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status",
        data=json.dumps(meta).encode(), method="POST",
        headers={"Authorization": f"Bearer {access_token(cfg)}", "Content-Type": "application/json; charset=UTF-8",
                 "X-Upload-Content-Length": str(size), "X-Upload-Content-Type": "video/*"})
    try:
        with urllib.request.urlopen(init, context=ig.SSL_CTX, timeout=60) as r:
            loc = r.headers["Location"]
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"YouTube upload start failed {e.code}: {e.read().decode(errors='ignore')}")
    chunk = 16 * 1024 * 1024
    pos, tries = 0, 0
    with open(path, "rb") as f:
        while True:
            f.seek(pos)
            buf = f.read(chunk)
            end = pos + len(buf) - 1
            req = urllib.request.Request(loc, data=buf, method="PUT", headers={
                "Authorization": f"Bearer {access_token(cfg)}", "Content-Length": str(len(buf)),
                "Content-Range": f"bytes {pos}-{end}/{size}"})
            try:
                with urllib.request.urlopen(req, context=ig.SSL_CTX, timeout=300) as r:
                    return json.loads(r.read())           # 200/201 = done
            except urllib.error.HTTPError as e:
                if e.code == 308:                          # chunk stored; ask where to continue
                    rng = e.headers.get("Range")
                    pos = int(rng.split("-")[1]) + 1 if rng else 0
                    print(f"   {label}: {pos * 100 // size}% uploaded", flush=True)
                    tries = 0
                    continue
                if e.code in (500, 502, 503, 504) and tries < 5:
                    tries += 1; time.sleep(5 * tries)
                    pos = _resume_pos(cfg, loc, size)
                    continue
                raise RuntimeError(f"YouTube upload failed {e.code}: {e.read().decode(errors='ignore')}")
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                if tries >= 5:
                    raise RuntimeError(f"YouTube upload failed: {e}")
                tries += 1; time.sleep(5 * tries)
                pos = _resume_pos(cfg, loc, size)


def _resume_pos(cfg, loc, size):
    req = urllib.request.Request(loc, data=b"", method="PUT", headers={
        "Authorization": f"Bearer {access_token(cfg)}", "Content-Range": f"bytes */{size}", "Content-Length": "0"})
    try:
        urllib.request.urlopen(req, context=ig.SSL_CTX, timeout=60)
    except urllib.error.HTTPError as e:
        if e.code == 308:
            rng = e.headers.get("Range")
            return int(rng.split("-")[1]) + 1 if rng else 0
    return 0


def set_thumbnail(cfg, vid, jpg):
    data = open(jpg, "rb").read()
    req = urllib.request.Request(
        f"https://www.googleapis.com/upload/youtube/v3/thumbnails/set?videoId={vid}", data=data, method="POST",
        headers={"Authorization": f"Bearer {access_token(cfg)}", "Content-Type": "image/jpeg"})
    with urllib.request.urlopen(req, context=ig.SSL_CTX, timeout=120) as r:
        r.read()


# ---------------------------------------------------------------- media prep
def short_clip(cfg, d, path):
    """Rally under MIN_REEL_SECONDS (ig_config.env, default 15): no Short. Lengths are cached."""
    lim = float(cfg["_ig"].get("MIN_REEL_SECONDS") or 0)
    if lim <= 0:
        return False
    cp = os.path.join(d["work"], "durations.json")
    try:
        cache = json.load(open(cp))
    except Exception:
        cache = {}
    key = f"{os.path.basename(path)}:{os.path.getsize(path)}"
    if key not in cache:
        cache[key] = ig.probe(cfg["_ig"], path)[0]
        with open(cp, "w") as f:
            json.dump(cache, f)
    return 0 < cache[key] < lim


def clip_queue(cfg, d, h):
    out = []
    for folder in (d["inprogress"], d["posted"]):
        if not os.path.isdir(folder):
            continue
        for n in os.listdir(folder):
            if n.startswith(".") or not n.lower().endswith((".mp4", ".mov")):
                continue
            if "highlight_reel" in n and cfg["YT_INCLUDE_HIGHLIGHT_REELS"] != "1":
                continue
            if "_rally_" not in n and "highlight_reel" not in n:
                continue
            if n in h["shorts"]:
                continue
            if "_rally_" in n and short_clip(cfg, d, os.path.join(folder, n)):
                continue
            out.append(os.path.join(folder, n))
    out.sort(key=lambda p: (os.path.getmtime(p), p))
    return out


def video_queue(cfg, d, h):
    if not os.path.isdir(d["inputs"]):
        return []
    vids = [os.path.join(d["inputs"], n) for n in os.listdir(d["inputs"])
            if not n.startswith(".") and n.lower().endswith((".mov", ".mp4", ".m4v")) and n not in h["videos"]]
    vids.sort(key=lambda p: (os.path.getmtime(p), p))
    return vids


def color_tags(cfg, path):
    r = subprocess.run([cfg["FFMPEG"], "-hide_banner", "-i", path], capture_output=True)
    m = re.search(r"yuv420p(?:10le)?\((?:tv|pc), (\w+)/(\w+)/([\w-]+)", r.stderr.decode(errors="ignore"))
    if not m:
        return []
    return ["-colorspace", m[1], "-color_primaries", m[2], "-color_trc", m[3], "-color_range", "tv"]


def make_vertical(cfg, clip, out):
    """1080x1920 Short: the full landscape picture in the middle (nothing cropped off the play),
    soft blurred copy above and below. High quality, camera colors kept."""
    if os.path.exists(out):
        return out
    fc = ("[0:v]split[a][b];"
          "[a]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,gblur=sigma=28,"
          "eq=brightness=-0.12[bg];[b]scale=1080:-2:flags=lanczos[fg];"
          "[bg][fg]overlay=0:(H-h)/2,format=yuv420p[v]")
    ig.ff(cfg, "-i", clip, "-filter_complex", fc, "-map", "[v]", "-map", "0:a:0?",
          "-c:v", "libx264", "-preset", "slow", "-crf", "17", "-pix_fmt", "yuv420p",
          *color_tags(cfg, clip), "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out)
    return out


def make_thumbnail(cfg, video, out):
    """1280x720 thumbnail at the biggest action moment, with a bold title."""
    # Use the best action moment from one of this game's rally clips (fast), else 30% in.
    stem = os.path.splitext(os.path.basename(video))[0]
    out_dir = cfg["OUTPUTS_DIR"]
    best = None                                    # game day uploads before rallies are cut: use its best play
    pdir = os.path.join(out_dir, "plays", "inprogress")
    for n in os.listdir(pdir) if os.path.isdir(pdir) else []:
        if n.startswith(stem + "_play_") and n.endswith(".json"):
            m = ig.locks.read_json(os.path.join(pdir, n))
            if "t" in m and (best is None or m.get("score", 0) > best.get("score", 0)):
                best = m
    clips = sorted(os.path.join(f, n) for f in (os.path.join(out_dir, "inprogress"), os.path.join(out_dir, "posted"))
                   if os.path.isdir(f) for n in os.listdir(f) if n.startswith(stem + "_rally_"))
    src, t = video, ig.probe(cfg, video)[0] * 0.3
    if best:
        t = float(best["t"])
    elif clips:
        try:
            src = clips[0]
            t = ig.best_action_frame(cfg, src, ig.probe(cfg, src)[0])[0]
        except Exception:
            pass
    video = src
    ttl = os.path.join(ig.TITLE_DIR, f"title_{ig.slug(random.choice(ig.TITLES))}.png")
    if os.path.exists(ttl):
        ig.ff(cfg, "-ss", f"{t:.2f}", "-i", video, "-i", ttl, "-filter_complex",
              "[0:v]scale=1280:720:flags=lanczos[b];[1:v]scale=1000:-1[t];[b][t]overlay=(W-w)/2:40[o]",
              "-map", "[o]", "-frames:v", "1", "-q:v", "2", out)
    else:
        ig.ff(cfg, "-ss", f"{t:.2f}", "-i", video, "-frames:v", "1", "-vf", "scale=1280:720", "-q:v", "2", out)
    return out


def tags(cfg):
    return [t.strip() for t in cfg["YT_CHANNEL_TAGS"].split(",") if t.strip()]


# ---------------------------------------------------------------- commands
def cmd_preview_short(cfg, d):
    h = history(d)
    q = clip_queue(cfg, d, h)
    if not q:
        print("No new rally clips for Shorts."); return
    clip = q[0]
    out = make_vertical(cfg, clip, os.path.join(d["work"], os.path.splitext(os.path.basename(clip))[0] + "_short.mp4"))
    print(f"Short ready: {out}")


def _need_sign_in(cfg, d):
    try:
        access_token(cfg)
    except Exception as e:
        log(d, f"YouTube SKIPPED, sign-in problem: {e}")
        ig.logutil.error(d["logs"], "youtube sign-in", e)
        sys.exit(1)


def cmd_post_short(cfg, d):
    _need_sign_in(cfg, d)
    h = history(d)
    lim = int(cfg["YT_SHORTS_PER_DAY"])
    if today_count(h, "shorts") >= lim:
        log(d, f"Shorts: daily limit of {lim} reached."); return
    q = [c for c in clip_queue(cfg, d, h) if ig.probe(cfg, c)[0] <= float(cfg["YT_MAX_SHORT_SECONDS"])]
    if not q:
        log(d, "Shorts: no new rally clips."); return
    clip = q[0]
    name = os.path.basename(clip)
    dur = ig.probe(cfg, clip)[0]
    short = make_vertical(cfg, clip, os.path.join(d["work"], os.path.splitext(name)[0] + "_short.mp4"))
    title = f"{random.choice(SHORT_TITLES)} | {int(round(dur))} second rally #Shorts"
    desc = f"{random.choice(SHORT_DESCS)}\n\n#volleyball #beachvolleyball #shorts"
    meta = {"snippet": {"title": title[:100], "description": desc, "tags": tags(cfg),
                        "categoryId": cfg["YT_CATEGORY"]},
            "status": {"privacyStatus": cfg["YT_PRIVACY"], "selfDeclaredMadeForKids": False}}
    log(d, f"Uploading Short: {name}")
    try:
        res = upload(cfg, short, meta, d, "Short")
    except Exception as e:
        log(d, f"   FAILED: {e}"); ig.logutil.error(d["logs"], "youtube", e); sys.exit(1)
    vid = res["id"]
    h["shorts"][name] = {"video_id": vid, "url": f"https://youtube.com/shorts/{vid}", "title": title,
                         "posted_at": dt.datetime.now().isoformat(timespec="seconds")}
    save_history(d, h)
    os.remove(short)
    log(d, f"   Posted: https://youtube.com/shorts/{vid}")


def cmd_post_video(cfg, d):
    try:                                            # game day and the button never upload the same video twice
        with ig.locks.hold("ytvideo", "Uploading a full video to YouTube"):
            _post_video(cfg, d)
    except ig.locks.Busy as e:
        log(d, f"Videos: {e} is still running; not starting a second upload.")
        sys.exit(ig.locks.BUSY)


def _post_video(cfg, d):
    _need_sign_in(cfg, d)
    h = history(d)
    lim = int(cfg["YT_VIDEOS_PER_DAY"])
    if today_count(h, "videos") >= lim:
        log(d, f"Videos: daily limit of {lim} reached."); return
    q = video_queue(cfg, d, h)
    if not q:
        log(d, f"Videos: nothing new in {d['inputs']}"); return
    v = q[0]
    name = os.path.basename(v)
    dur = ig.probe(cfg, v)[0]
    day = dt.datetime.fromtimestamp(os.path.getmtime(v))
    mins = int(dur // 60)
    title = f"Beach Volleyball Night - {day:%b %d, %Y}" + (f" ({mins} min)" if mins else "")
    txt = os.path.splitext(v)[0] + ".txt"           # optional: first line = title, rest = description
    desc = ("Full game from our beach volleyball night under the lights.\n"
            "Shorts with the best rallies are on the channel.\n\n#volleyball #beachvolleyball")
    if os.path.exists(txt):
        lines = open(txt).read().strip().splitlines()
        if lines:
            title, desc = lines[0], "\n".join(lines[1:]).strip() or desc
    meta = {"snippet": {"title": title[:100], "description": desc, "tags": tags(cfg),
                        "categoryId": cfg["YT_CATEGORY"]},
            "status": {"privacyStatus": cfg["YT_PRIVACY"], "selfDeclaredMadeForKids": False}}
    log(d, f"Uploading video: {name} ({os.path.getsize(v) / 1e9:.2f} GB, untouched original)")
    try:
        res = upload(cfg, v, meta, d, "Video")
    except Exception as e:
        log(d, f"   FAILED: {e}"); ig.logutil.error(d["logs"], "youtube", e); sys.exit(1)
    vid = res["id"]
    h["videos"][name] = {"video_id": vid, "url": f"https://youtu.be/{vid}", "title": title,
                         "posted_at": dt.datetime.now().isoformat(timespec="seconds")}
    save_history(d, h)
    log(d, f"   Posted: https://youtu.be/{vid}")
    if cfg["YT_THUMBNAIL"] == "1":
        try:
            jpg = make_thumbnail(cfg, v, os.path.join(d["work"], "thumb.jpg"))
            set_thumbnail(cfg, vid, jpg)
            log(d, "   Custom thumbnail set")
        except Exception as e:
            log(d, f"   (thumbnail skipped: {e}. Custom thumbnails need a phone-verified channel.)")


def _last(h, kind):
    v = sorted(h[kind].items(), key=lambda kv: kv[1].get("posted_at", ""))
    if not v:
        return "none yet"
    k, x = v[-1]
    url = x.get("url") or ""
    return f"{os.path.basename(k)}  at {x.get('posted_at', '?')}  {url}"


def cmd_status(cfg, d):
    h = history(d)
    st = sign_in_state(cfg)
    print(f"Sign-in:         {st['text']}  ({st['note']})")
    print(f"Privacy:         {cfg['YT_PRIVACY']}")
    print(f"Inputs folder:   {d['inputs']}")
    sq, vq = clip_queue(cfg, d, h), video_queue(cfg, d, h)
    print(f"Shorts queued:   {len(sq)}   posted: {len(h['shorts'])}   today: "
          f"{today_count(h, 'shorts')}/{cfg['YT_SHORTS_PER_DAY']}")
    print(f"  next Short:    {os.path.basename(sq[0]) if sq else '-'}")
    print(f"  last Short:    {_last(h, 'shorts')}")
    print(f"Videos queued:   {len(vq)}   posted: {len(h['videos'])}   today: "
          f"{today_count(h, 'videos')}/{cfg['YT_VIDEOS_PER_DAY']}")
    print(f"  next video:    {os.path.basename(vq[0]) if vq else '-'}")
    print(f"  last video:    {_last(h, 'videos')}")
    lf = os.path.join(d["logs"], "youtube.log")
    if os.path.exists(lf):
        lines = open(lf, errors="ignore").read().splitlines()
        bad = [l for l in lines if "FAILED" in l or "expired" in l.lower() or "error" in l.lower()]
        print(f"Last problem:    {bad[-1] if bad else 'none'}")
        print("Recent log:")
        for l in lines[-8:]:
            print("   " + l)


def cmd_check_token(cfg, d):
    st = sign_in_state(cfg)
    log(d, f"YouTube sign-in: {st['text']} ({st['note']})")
    if not st["ok"] or st["text"] == "expires soon":
        ig.logutil.error(d["logs"], "youtube sign-in", st["note"])


def cmd_auth_link(cfg, d):
    print("1. Open this link and sign in with the Google account that owns the channel:\n")
    print(auth_link(cfg))
    print("\n2. After you press Allow, the browser shows 'can't connect' on 127.0.0.1. That's expected.")
    print("   Copy the whole address from the address bar, then run:")
    print("   python3 yt_posts.py auth-code '<pasted address>'   (or paste it on the phone page)")


def cmd_auth_code(cfg, d):
    if len(sys.argv) < 3:
        sys.exit("usage: yt_posts.py auth-code '<address Google sent you to>'")
    names = finish_auth(cfg, sys.argv[2])
    log(d, f"YouTube signed in. Channel: {', '.join(names) or '(none found)'}")


def cmd_install(cfg):
    py, me = sys.executable, os.path.abspath(__file__)
    shorts = [int(x) for x in cfg["YT_SHORT_TIMES"].split(",") if x.strip()]
    videos = [int(x) for x in cfg["YT_VIDEO_TIMES"].split(",") if x.strip()]
    if sys.platform == "darwin":
        # one launchd job; it decides what to post based on the hour
        items = "".join(f"<dict><key>Hour</key><integer>{hh}</integer><key>Minute</key><integer>5</integer></dict>"
                        for hh in sorted(set(shorts + videos)))
        plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>com.volley.ytposts</string>
<key>ProgramArguments</key><array><string>{py}</string><string>{me}</string><string>scheduled</string></array>
<key>StartCalendarInterval</key><array>{items}</array>
<key>StandardOutPath</key><string>{os.path.join(cfg['OUTPUTS_DIR'], 'logs', 'youtube_launchd.log')}</string>
<key>StandardErrorPath</key><string>{os.path.join(cfg['OUTPUTS_DIR'], 'logs', 'youtube_launchd.log')}</string>
</dict></plist>
"""
        os.makedirs(os.path.dirname(PLIST), exist_ok=True)
        open(PLIST, "w").write(plist)
        subprocess.run(["launchctl", "unload", PLIST], stderr=subprocess.DEVNULL)
        subprocess.run(["launchctl", "load", PLIST], check=True)
        print(f"Scheduled: Shorts at {shorts}, videos at {videos} (Mac must be awake).")
    else:
        lf = os.path.join(cfg['OUTPUTS_DIR'], 'logs', 'youtube_schedule.log')
        os.makedirs(os.path.dirname(lf), exist_ok=True)
        lines = [f"5 {hh} * * * {py} {me} post-short >> {lf} 2>&1" for hh in shorts]
        lines += [f"35 {hh} * * * {py} {me} post-video >> {lf} 2>&1" for hh in videos]
        ig._cron_set("# volley-ytposts", lines)
        print(f"Scheduled with cron: Shorts at {shorts}, videos at {videos} (server time). Check: crontab -l")


def cmd_scheduled(cfg, d):
    hr = dt.datetime.now().hour
    if hr in [int(x) for x in cfg["YT_SHORT_TIMES"].split(",") if x.strip()]:
        cmd_post_short(cfg, d)
    if hr in [int(x) for x in cfg["YT_VIDEO_TIMES"].split(",") if x.strip()]:
        cmd_post_video(cfg, d)


def cmd_remove():
    if sys.platform == "darwin":
        subprocess.run(["launchctl", "unload", PLIST], stderr=subprocess.DEVNULL)
        if os.path.exists(PLIST):
            os.remove(PLIST)
        print("Schedule removed.")
    else:
        ig._cron_set("# volley-ytposts", [])
        print("Schedule removed from crontab.")


def main():
    ig.ensure_titles()
    cfg = load_cfg()
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "auth":
        return cmd_auth(cfg)
    if cmd == "install-schedule":
        return cmd_install(cfg)
    if cmd == "remove-schedule":
        return cmd_remove()
    d = dirs(cfg)
    {"post-short": cmd_post_short, "post-video": cmd_post_video, "preview-short": cmd_preview_short,
     "status": cmd_status, "scheduled": cmd_scheduled, "check-token": cmd_check_token,
     "auth-link": cmd_auth_link, "auth-code": cmd_auth_code}.get(cmd, lambda c, d: print(__doc__))(cfg, d)


if __name__ == "__main__":
    main()
