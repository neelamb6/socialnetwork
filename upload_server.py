#!/usr/bin/env python3
"""
upload_server.py - a small web page to send game videos from your phone to the server's
inputs/ folder, and to download what is in there. Python standard library only.

  python3 upload_server.py            # http://<server-ip>:8088  (same Wi-Fi as the phone)
  make upload-server                  # same; cron @reboot keeps it running (crontab.server)

Password (in ig_config.env):   UPLOAD_PASSWORD=something-long
Without it the page is open, but only to devices on your own network (private IPs such as
192.168.x.x / 10.x / 172.16-31.x, and Tailscale 100.64-127.x). Anyone on that Wi-Fi can use it.
Optional:  UPLOAD_PORT=8088

Uploads stream straight to disk as inputs/.<name>.part and get their real name only
when complete, so half-uploaded files are never processed. Large videos (several GB) are fine.
Downloads support resume (HTTP Range); "Download all" streams one .zip (no compression).

Controls tab: run any step by hand (status, previews, cut rallies/plays, post a Reel, Story,
carousel, Short or full video) and watch its output live. Previews show the built video/photos
right on the page and post nothing. Jobs use the same locks as the schedule, so a button never
runs on top of the scheduler doing the same thing. Logs tab: every log, last 3 days, nothing cut (errors.log has full error details).
"""
import datetime as dt
import hmac
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ig_reels as ig  # noqa: E402

VIDEO_EXT = (".mov", ".mp4", ".m4v", ".avi", ".mkv")
CFG = ig.load_config()


def conf(key, default=""):
    v = os.environ.get(key)
    if v:
        return v
    if os.path.exists(ig.CONFIG_FILE):
        for line in open(ig.CONFIG_FILE):
            line = line.strip()
            if line.startswith("export "):
                line = line[7:].strip()
            k, _, v = line.partition("=")
            if k.strip() == key and not line.startswith("#"):
                return v.strip().strip('"\'')
    return default


OUT = CFG["OUTPUTS_DIR"]
INPUTS = os.environ.get("INPUT_DIR") or os.path.join(os.path.dirname(OUT.rstrip("/")), "inputs")
PASSWORD = conf("UPLOAD_PASSWORD")
PORT = int(conf("UPLOAD_PORT", "8088"))


def safe_name(n):
    n = os.path.basename(urllib.parse.unquote(n or "")).strip()
    n = re.sub(r"[^A-Za-z0-9._ -]", "_", n)
    return n if n and not n.startswith(".") else ""


def human(b):
    for u in ("B", "KB", "MB", "GB"):
        if b < 1024 or u == "GB":
            return f"{b:.1f} {u}" if u != "B" else f"{b} B"
        b /= 1024


def status_of(name):
    """rallies / plays / youtube marks from daily.py's index (if it has run)."""
    try:
        v = json.load(open(os.path.join(OUT, ".daily", "index.json")))["videos"].get(name, {})
    except Exception:
        v = {}
    return " ".join(k for k in ("rallies", "plays", "youtube") if v.get(k)) or "waiting"

# ---------------------------------------------------------------- controls (buttons)
PY = sys.executable


def _sh(*a):
    return [PY, os.path.join(HERE, a[0])] + list(a[1:])


# id: (group, label, what it does, command, lock or None, posts something?)
ACTIONS = {
    "anim-status":      ("Check", "Animated videos", "token, plays to use, made today, waiting to post", _sh("animate.py", "status"), None, False),
    "token-check":      ("Check", "Instagram token", "is it valid, when does it expire (renews it if it can)", _sh("ig_reels.py", "check-token"), None, False),
    "ig-status":        ("Check", "Instagram status", "queue, posts today, token check", _sh("ig_reels.py", "status"), None, False),
    "yt-status":        ("Check", "YouTube status", "Shorts/videos waiting, uploads today, sign-in", _sh("yt_posts.py", "status"), None, False),
    "day-status":       ("Check", "Game day status", "each input video: rallies / plays / YouTube done, today's Stories", _sh("daily.py", "status"), None, False),
    "check":            ("Check", "Tools and config", "ffmpeg, cloudflared, detector, config files, folders", ["make", "-s", "-C", HERE, "check", f"OUTPUTS={OUT}", f"INPUTS={INPUTS}"], None, False),
    "preview-reel":     ("Preview (posts nothing)", "Next Reel", "builds the next Reel + cover + caption", _sh("ig_reels.py", "preview", "1"), None, False),
    "preview-freeze":   ("Preview (posts nothing)", "Today's freeze Reels", "picks the 2 best plays and builds them with the math / science card (first time 10+ min)", _sh("ig_reels.py", "preview-freeze"), None, False),
    "preview-story":    ("Preview (posts nothing)", "Game-day Stories", "lists today's Stories (9 at most) and builds the first one", _sh("daily.py", "preview-story"), None, False),
    "preview-status":   ("Preview (posts nothing)", "Next Reel Story", "Story of the next Reel that has no Story yet", _sh("ig_reels.py", "preview-status"), None, False),
    "preview-carousel": ("Preview (posts nothing)", "Photo carousel", "picks the dive/smash photos (delete ones you don't like)", _sh("ig_reels.py", "preview-carousel"), None, False),
    "preview-short":    ("Preview (posts nothing)", "Next YouTube Short", "builds the vertical Short", _sh("yt_posts.py", "preview-short"), "yt", False),
    "day":              ("Process", "Run game day now", "new inputs: best plays, all Stories, YouTube video, then rallies; deletes finished inputs", _sh("daily.py", "process"), "detect", True),
    "preview-anim":     ("Process", "Make an animated video", "free AI model animates your best smash / block / dive (about 1 a day)", _sh("animate.py", "make", "1"), "anim", False),
    "detect":           ("Process", "Cut rallies only", "new videos in inputs -> rally clips in inprogress", ["/bin/bash", os.path.join(HERE, "run_volley_highlights.sh")], "detect", False),
    "plays":            ("Process", "Cut best plays only", "smash / block / dive clips from new inputs", _sh("best_plays.py"), "detect", False),
    "post-reel":        ("Post now", "Post a Reel", "next rally in the queue (counts toward 10/day)", _sh("ig_reels.py", "post-next"), None, True),
    "post-freeze":      ("Post now", "Post a freeze Reel", "the best play waiting, with the math / science card, ahead of the queue (2 a day at most)", _sh("ig_reels.py", "post-freeze"), None, True),
    "post-status":      ("Post now", "Post a Reel Story", "best play of the next Reel that has no Story yet", _sh("ig_reels.py", "post-status"), None, True),
    "post-story":       ("Post now", "Post all game-day Stories", "every Story still waiting, one right after the other (9 at most per game day)", _sh("daily.py", "post-story", "--now"), None, True),
    "post-animated":    ("Post now", "Post an animated Reel", "next AI video from animated/inprogress", _sh("ig_reels.py", "post-animated"), None, True),
    "post-carousel":    ("Post now", "Post the carousel", "dive/smash photo post now (ignores the every-3-days rule)", _sh("ig_reels.py", "post-carousel"), None, True),
    "post-short":       ("Post now", "Post a YouTube Short", "next rally as a Short (counts toward 10/day)", _sh("yt_posts.py", "post-short"), "yt", True),
    "post-video":       ("Post now", "Upload a full video", "next full game video from inputs to YouTube", _sh("yt_posts.py", "post-video"), "yt", True),
    "ig-resume":        ("Fix", "Resume Instagram", "clear the pause after a token / limit error", None, None, False),
}
LOGS = ["errors.log", "daily.log", "instagram.log", "youtube.log", "daily_cron.log", "ig_reels.log", "animate.log", "upload.log"]
MEDIA = (".mp4", ".mov", ".jpg", ".jpeg", ".png")
JOBS, JLOCK = {}, threading.Lock()


def _resume():
    w = os.path.join(OUT, ".ig_work")
    for f in (".paused", ".backoff"):
        p = os.path.join(w, f)
        os.path.exists(p) and os.remove(p)
    return "Instagram posting resumed (pause cleared).\n"


def start_job(aid):
    group, label, _, cmd, lock, _ = ACTIONS[aid]
    with JLOCK:
        for j in JOBS.values():
            if j["action"] == aid and j["rc"] is None:
                return j["id"]                                  # already running: show that one
        jid = f"{time.strftime('%Y%m%d-%H%M%S')}-{aid}"
        logdir = os.path.join(OUT, "logs", "ui")
        os.makedirs(logdir, exist_ok=True)
        j = {"id": jid, "action": aid, "label": label, "start": time.time(), "end": None, "rc": None,
             "log": os.path.join(logdir, jid + ".log")}
        JOBS[jid] = j
        for old in sorted(JOBS)[:-30]:
            JOBS.pop(old, None)
    threading.Thread(target=_run, args=(j, cmd, lock), daemon=True).start()
    return jid


def _run(j, cmd, lock):
    with open(j["log"], "w") as lf:
        if cmd is None:
            lf.write(_resume()); j["rc"], j["end"] = 0, time.time(); return
        if lock:                                    # Instagram jobs lock themselves (see locks.py)
            cmd = _sh("locks.py", "run", lock, "--wait", "0" if lock == "detect" else "1800",
                      "--what", j["label"], "--") + cmd
        lf.write(f"$ {' '.join(cmd)}\n"); lf.flush()
        env = dict(os.environ, PYTHONUNBUFFERED="1")
        try:
            rc = subprocess.call(cmd, stdout=lf, stderr=subprocess.STDOUT, cwd=HERE, env=env)
        except Exception as e:
            lf.write(f"could not start: {e}\n"); rc = 1
        if rc == 75:
            lf.write("\nNothing is wrong and no restart is needed: the job named above is still working. " + (
                "The game-day run does every step for new videos by itself, so there is nothing to press.\n"
                if lock == "detect" else "Try again when it is done.\n"))
        j["rc"], j["end"] = rc, time.time()


SHOW = re.compile(r"(/reel\.mp4|/cover\.jpg|/story_\d+\.mp4|_short\.mp4|play_story_preview\.mp4|"
                  r"/_carousel/photo_\d+\.jpg|/thumb\.jpg|/animated/inprogress/[^/]+_ai\.mp4)$")


def job_files(j, text):
    """What a preview/post built: the Reel + cover, Story, Short, thumbnail or carousel photos."""
    if not j["action"].startswith(("preview", "post")) or j["rc"] != 0:
        return []
    found = []
    for m in re.findall(r"(/[^\s'\"]+)", text):              # paths the command printed
        m = m.rstrip(".,:;)")
        if os.path.isdir(m) and m.endswith("_carousel"):
            found += [os.path.join(m, f) for f in sorted(os.listdir(m))]
        elif os.path.isfile(m):
            found.append(m)
    found = [f for f in found if SHOW.search(f)]
    for r in () if found else (os.path.join(OUT, ".ig_work"), os.path.join(OUT, ".yt_work")):  # else: built during the run
        for dp, _, fs in os.walk(r):
            for f in sorted(fs):
                fp = os.path.join(dp, f)
                if os.path.getmtime(fp) >= j["start"] - 1:
                    found.append(fp)
    seen, out = set(), []
    for f in found:
        if f not in seen and SHOW.search(f) and os.path.isfile(f) and f.startswith(OUT):
            seen.add(f); out.append(os.path.relpath(f, OUT))
    return out[:30]


def job_info(j, full=True):
    text = ""
    if full and os.path.exists(j["log"]):
        with open(j["log"], errors="replace") as f:
            text = f.read()[-20000:]
    st = "running" if j["rc"] is None else ("done" if j["rc"] == 0 else ("busy" if j["rc"] == 75 else f"failed ({j['rc']})"))
    d = {"id": j["id"], "action": j["action"], "label": j["label"], "status": st,
         "started": time.strftime("%H:%M:%S", time.localtime(j["start"])),
         "seconds": int((j["end"] or time.time()) - j["start"])}
    if full:
        d["output"] = text
        d["files"] = job_files(j, text) if j["rc"] is not None else []
    return d


def tail(path, n=None):
    """The whole log (logs keep the last 3 days; nothing is cut by line count)."""
    if not os.path.exists(path):
        return "(no log yet)"
    with open(path, "rb") as f:
        data = f.read()
    if n:
        data = b"\n".join(data.splitlines()[-n:])
    return data.decode(errors="replace") or "(empty: nothing logged in the last 3 days)"


# ---------------------------------------------------------------- schedule (Schedule tab)
JOB_NAMES = [   # (text in the cron command, label, what it does)
    ("daily.py process", "Game day", "new videos in inputs: best plays, all game-day Stories, full video to YouTube, then rally clips (Reels/Shorts); then deletes the video"),
    ("daily.py post-story", "Game-day Stories", "posts any that are ready but not up yet, all at once (9 at most per game day)"),
    ("ig_reels.py post-status", "Reel Story", "2 h before each Reel: that Reel's best play (no play = no Story)"),
    ("check-token", "Instagram token check", "renews the token if it can, warns 10 days before it expires"),
    ("ig_reels.py plan-freeze", "Pick freeze Reels", "the 2 best plays of the day get the math / science card before they post"),
    ("ig_reels.py post-next", "Instagram Reel", "next rally in the queue"),
    ("animate.py make", "Make animated video", "free AI model animates a best play (1 a day; later runs retry if the free time ran out)"),
    ("post-animated", "Animated Reel", "next AI video from animated/inprogress"),
    ("post-carousel", "Photo carousel", "dives + smashes, posts once every 3 days"),
    ("yt_posts.py post-short", "YouTube Short", "next rally as a vertical Short"),
    ("yt_posts.py post-video", "YouTube video", "next full game video"),
    ("upload_server.py", "This page", "restarted if it stops"),
]


def _cron_file():
    for f in (os.path.join(HERE, "docker", "crontab"), os.path.join(HERE, "crontab.server")):
        if os.path.exists(f) and (f.endswith("docker/crontab") == os.path.exists("/.dockerenv")):
            return f
    return os.path.join(HERE, "crontab.server")


def _field(spec, lo, hi):
    vals = set()
    for part in spec.split(","):
        rng, _, step = part.partition("/")
        step = int(step or 1)
        a, b = (lo, hi) if rng == "*" else (int(rng.split("-")[0]), int(rng.split("-")[-1]))
        vals.update(range(a, b + 1, step))
    return vals


def _next_runs(fields, n=1, start=None):
    m, h, dom, mon, dow = fields
    M, Hh, D, Mo = _field(m, 0, 59), _field(h, 0, 23), _field(dom, 1, 31), _field(mon, 1, 12)
    W = {x % 7 for x in _field(dow, 0, 7)}
    t = (start or dt.datetime.now()).replace(second=0, microsecond=0) + dt.timedelta(minutes=1)
    out, end = [], t + dt.timedelta(days=8)
    while t < end and len(out) < n:
        if t.month in Mo and t.day in D and (t.isoweekday() % 7) in W and t.hour in Hh:
            if t.minute in M:
                out.append(t)
            t += dt.timedelta(minutes=1)
        else:
            t = t.replace(minute=0) + dt.timedelta(hours=1)
    return out


def schedule():
    f = _cron_file()
    jobs = {}
    for line in open(f) if os.path.exists(f) else []:
        line = line.strip()
        if not line or line.startswith("#") or re.match(r"^[A-Za-z_]+=", line):
            continue
        if line.startswith("@reboot"):
            continue
        parts = line.split(None, 5)
        if len(parts) < 6:
            continue
        name = next(((lab, what) for key, lab, what in JOB_NAMES if key in parts[5]), None)
        if not name:
            continue
        j = jobs.setdefault(name[0], {"name": name[0], "what": name[1], "lines": [], "times": [], "next": None})
        j["lines"].append(" ".join(parts[:5]))
        today = dt.datetime.now().replace(hour=0, minute=0) - dt.timedelta(minutes=1)
        j["times"] += [t for t in _next_runs(parts[:5], 300, today) if t.date() == dt.date.today()]
        nx = _next_runs(parts[:5])
        if nx and (j["next"] is None or nx[0] < j["next"]):
            j["next"] = nx[0]
    now = dt.datetime.now()
    res = []
    for j in jobs.values():
        ts = sorted(j["times"])
        every = None
        gaps = {int((b - a).total_seconds() // 60) for a, b in zip(ts, ts[1:])}
        if len(ts) > 6 and len(gaps) == 1:                 # evenly spaced checks: say it short
            g = gaps.pop()
            step = ("every hour" if g == 60 else f"every {g} min" if g < 60 else
                    f"every {g // 60} h" + (f" {g % 60} min" if g % 60 else ""))
            every = f"{step}, all day" if len(ts) * g >= 1380 else \
                f"{step}, {ts[0].strftime('%-I:%M %p')} - {ts[-1].strftime('%-I:%M %p')}"
        res.append({"name": j["name"], "what": j["what"],
                    "today": every or ", ".join(t.strftime("%-I:%M %p") for t in ts) or "not today",
                    "runs_today": len(ts), "left_today": sum(1 for t in ts if t > now),
                    "next": j["next"].strftime("%a %-I:%M %p") if j["next"] else "-",
                    "in": _ago(j["next"] - now) if j["next"] else ""})
    return {"file": os.path.relpath(f, HERE), "tz": time.strftime("%Z"), "now": now.strftime("%a %b %-d, %-I:%M %p"),
            "jobs": res, "progress": progress()}


def _ago(td):
    m = int(td.total_seconds() // 60)
    return f"in {m} min" if m < 60 else f"in {m // 60} h {m % 60:02d} min"


def progress():
    """Posted today vs daily limits, queues, carousel due date, pauses."""
    out = []
    try:
        cfg = ig.load_config(); d = ig.dirs(cfg)
        n, nm = ig.posted_today(d, "schedule"), ig.posted_today(d, "manual")
        q = len([f for f in os.listdir(d["inprogress"]) if cfg["CLIP_PATTERN"] in f and f.lower().endswith(VIDEO_EXT)])
        out.append({"name": "Reels today", "value": f"{n} / {cfg['POSTS_PER_DAY']}", "note": f"scheduled; {nm} more by hand (not counted). {q} rally clips waiting"})
        if cfg["REEL_FREEZE"] == "1":
            w = ig.locks.read_json(ig._freeze_file(d)).get("picks", {})
            w = [v["kind"] for n, v in w.items() if os.path.exists(os.path.join(d["inprogress"], n))]
            out.append({"name": "Freeze Reels today", "value": f"{ig.freeze_done(d)} / {cfg['REEL_FREEZE_PER_DAY']}",
                        "note": f"picked and waiting: {', '.join(w)}" if w else
                        "all posted" if ig.freeze_done(d) >= int(cfg["REEL_FREEZE_PER_DAY"]) else "none picked yet (Controls > Today's freeze Reels)"})
        else:
            out.append({"name": "Freeze Reels today", "value": "off", "note": "REEL_FREEZE=0 in ig_config.env"})
        out.append({"name": "Reel Stories today", "value": str(ig.reel_stories_today(d)),
                    "note": "one per Reel with a smash, block, dive or dig"})
        try:
            last = json.load(open(os.path.join(d["work"], "history.json"))).get("last_carousel", "")
        except Exception:
            last = ""
        every = int(cfg.get("CAROUSEL_EVERY_DAYS", "3"))
        if last:
            due = dt.date.fromisoformat(last[:10]) + dt.timedelta(days=every)
            out.append({"name": "Carousel", "value": "due today" if due <= dt.date.today() else f"next {due:%a %b %-d}",
                        "note": f"last {last[:10]}"})
        else:
            out.append({"name": "Carousel", "value": "due today", "note": "none posted yet"})
        e = cfg.get("IG_TOKEN_EXPIRES", "")
        if e and e != "never":
            left = (dt.datetime.fromisoformat(e) - dt.datetime.now()).total_seconds() / 86400
            out.append({"name": "Instagram token", "value": "EXPIRED" if left <= 0 else f"{left:.0f} days left",
                        "note": f"expires {dt.datetime.fromisoformat(e):%a %b %-d}; new one: ./dock make ig-token",
                        "warn": left < 10})
        elif e == "never":
            out.append({"name": "Instagram token", "value": "OK", "note": "Page token, does not expire"})
        ad = os.path.join(OUT, "animated", "inprogress")
        nw = len([f for f in os.listdir(ad) if f.lower().endswith(VIDEO_EXT)]) if os.path.isdir(ad) else 0
        out.append({"name": "Animated videos", "value": str(nw), "note": "waiting to post (by hand: Controls > Post an animated Reel)"})
        for f, why in ((".paused", "PAUSED after a Meta access error (Controls > Resume Instagram)"),
                       (".backoff", "waiting out an Instagram rate limit (about 1 hour)")):
            if os.path.exists(os.path.join(d["work"], f)):
                out.append({"name": "Instagram", "value": "paused", "note": why, "warn": True})
    except Exception as e:
        out.append({"name": "Instagram", "value": "?", "note": str(e)[:120]})
    try:
        idx = json.load(open(os.path.join(OUT, ".daily", "index.json")))
        today = dt.date.today().isoformat()
        posted = sum(1 for dd in idx.get("days", {}).values() for at in (dd.get("story_at") or {}).values()
                     if at[:10] == today)
        out.append({"name": "Player Stories today", "value": str(posted),
                    "note": "game day: 9 at most, all posted together"})
        waiting = [f for f, v in idx.get("videos", {}).items() if not v.get("deleted")]
        out.append({"name": "Game videos", "value": str(len(waiting)), "note": "in inputs, not finished yet"})
    except Exception:
        out.append({"name": "Player Stories today", "value": "0", "note": "no game day yet"})
    try:
        import yt_posts as yt
        ycfg = yt.load_cfg(); yd = yt.dirs(ycfg); h = yt.history(yd)
        out.append({"name": "Shorts today", "value": f"{yt.today_count(h, 'shorts')} / {ycfg['YT_SHORTS_PER_DAY']}",
                    "note": "YouTube"})
        out.append({"name": "YouTube videos today", "value": str(yt.today_count(h, "videos")), "note": "full games"})
        st = yt.sign_in_state(ycfg)
        out.insert(len(out) - 2, {"name": "YouTube sign-in", "value": st["text"], "note": st["note"],
                                  "warn": not st["ok"] or st["text"] != "ok"})
    except BaseException as e:          # yt_posts may sys.exit (missing client_secret.json)
        out.append({"name": "YouTube", "value": "?", "note": str(e), "warn": True})
    return out


PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Volleyball</title>
<style>
 body{font:16px -apple-system,system-ui,sans-serif;margin:0;background:#f4f5f7;color:#1d1f23}
 header{background:#12355b;color:#fff;padding:16px 18px;font-weight:600;font-size:18px}
 main{max-width:640px;margin:auto;padding:14px}
 .card{background:#fff;border-radius:12px;padding:16px;margin:12px 0;box-shadow:0 1px 3px #0001}
 h2{font-size:15px;margin:0 0 10px;color:#12355b;text-transform:uppercase;letter-spacing:.04em}
 input[type=password]{width:100%;padding:12px;font-size:16px;border:1px solid #ccd;border-radius:8px;box-sizing:border-box}
 .btn{display:block;width:100%;padding:14px;font-size:17px;font-weight:600;border:0;border-radius:10px;
      background:#1f6feb;color:#fff;margin-top:10px;text-align:center;text-decoration:none;box-sizing:border-box}
 .btn.alt{background:#e8eef7;color:#12355b}
 .pick{display:block;border:2px dashed #9ab;border-radius:10px;padding:22px;text-align:center;color:#456}
 .row{display:flex;justify-content:space-between;align-items:center;padding:10px 0;border-top:1px solid #eee;gap:8px}
 .row:first-child{border-top:0}
 .name{font-weight:600;word-break:break-all}.meta{color:#667;font-size:13px}
 .bar{height:8px;background:#e3e7ee;border-radius:4px;overflow:hidden;margin-top:6px}
 .bar i{display:block;height:100%;width:0;background:#1f6feb}
 .ok{color:#137333}.err{color:#b3261e}
 a.dl{color:#1f6feb;font-weight:600;text-decoration:none;white-space:nowrap}
 nav{display:flex;background:#0d2846;position:sticky;top:0;z-index:2}
 nav button{flex:1;text-align:center;color:#b9c7da;padding:12px 0;font:600 16px -apple-system,system-ui,sans-serif;
   background:none;border:0;cursor:pointer;-webkit-appearance:none}
 nav button.on{color:#fff;box-shadow:inset 0 -3px #4c9aff}
 .acts{display:grid;grid-template-columns:1fr 1fr;gap:8px}
 .act{background:#e8eef7;color:#12355b;border:0;border-radius:10px;padding:12px 10px;text-align:left;font-size:15px;font-weight:600}
 .act small{display:block;font-weight:400;color:#556;font-size:12px;margin-top:3px}
 .act.post{background:#fff1e6;color:#8a3b00}.act.post small{color:#8a5a3a}
 .act:disabled{opacity:.55}
 pre{background:#0f1720;color:#d7e0ea;padding:12px;border-radius:8px;font-size:12px;white-space:pre-wrap;
     word-break:break-word;max-height:55vh;overflow:auto;margin:8px 0 0}
 .pill{display:inline-block;padding:2px 8px;border-radius:10px;font-size:12px;font-weight:600;background:#e3e7ee}
 .pill.running{background:#fff4ce;color:#7a5b00}.pill.done{background:#dcf5e3;color:#137333}
 .pill.failed,.pill.busy{background:#fde2e0;color:#b3261e}
 .media{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:8px}
 .media div{position:relative}.media img,.media video{width:100%;border-radius:8px;background:#000}
 .media .x{position:absolute;top:4px;right:4px;background:#b3261e;color:#fff;border:0;border-radius:12px;padding:3px 8px;font-size:12px}
 .big{font-size:18px;font-weight:700;color:#12355b;white-space:nowrap}
 .warn .big,.warn .name{color:#b3261e}
 .times{color:#445;font-size:13px;margin-top:4px;line-height:1.5}
 .nx{text-align:right;white-space:nowrap}.nx b{display:block;color:#12355b}
 select{width:100%;padding:10px;font-size:16px;border-radius:8px;border:1px solid #ccd}
</style></head><body>
<header>Volleyball</header>
<nav id="nav" style="display:none"><button type="button" id="t-up" class="on" data-tab="up">Upload</button>
 <button type="button" id="t-ctl" data-tab="ctl">Controls</button><button type="button" id="t-sch" data-tab="sch">Schedule</button><button type="button" id="t-log" data-tab="log">Logs</button></nav>
<div id="err" style="display:none;background:#fde2e0;color:#b3261e;padding:10px 14px;font-size:14px"></div><main>
<div class="card" id="login" style="display:none"><h2>Password</h2>
 <input type="password" id="pw" placeholder="Upload password" autocomplete="current-password">
 <button class="btn" onclick="savePw()">Continue</button></div>
<div id="ctl" style="display:none">
 <div id="groups"></div>
 <div class="card"><h2>YouTube sign-in</h2>
  <div class="meta">Google ends the sign-in every 7 days while the app is in Testing. Sign in again here, no SSH needed.</div>
  <button class="btn alt" onclick="ytLink()">1. Open Google sign-in</button>
  <div class="meta" style="margin-top:8px">2. Press Allow. The page then shows "can't connect" on 127.0.0.1, which is expected.
   Copy the whole address from the address bar and paste it here:</div>
  <input id="ytcode" placeholder="http://127.0.0.1:8765/?code=..." style="width:100%;padding:12px;font-size:15px;border:1px solid #ccd;border-radius:8px;box-sizing:border-box;margin-top:6px">
  <button class="btn" onclick="ytCode()">3. Finish sign-in</button><div class="meta" id="ytmsg" style="margin-top:6px"></div></div>
 <div class="card" id="jobcard" style="display:none"><h2 id="jobtitle">Output</h2>
  <div><span class="pill" id="jobst"></span> <span class="meta" id="jobmeta"></span></div>
  <pre id="jobout"></pre><div class="media" id="jobmedia"></div></div>
 <div class="card"><h2>Recent runs</h2><div id="jobs" class="meta">None yet.</div></div>
</div>
<div id="sch" style="display:none">
 <div class="card"><h2>Today</h2><div id="prog" class="meta">Loading...</div></div>
 <div class="card"><h2>Schedule</h2><div class="meta" id="schnow"></div><div id="schjobs"></div></div>
</div>
<div id="logs" style="display:none"><div class="card"><h2>Logs</h2>
 <select id="logname" onchange="loadLog()"></select>
 <button class="btn alt" onclick="loadLog()">Refresh</button><pre id="logout">...</pre></div></div>
<div id="app" style="display:none">
 <div class="card"><h2>Send videos to the server</h2>
  <label class="pick" id="pick">Tap to choose game videos<br><span class="meta">pick several at once, tap again to add more
   (or drag files here)</span>
   <input type="file" id="files" accept="video/*" multiple style="display:none" onchange="queueFiles(this.files)"></label>
  <div class="meta" id="upsum" style="margin-top:8px"></div>
  <div id="up"></div>
  <button class="btn" id="go" onclick="startUpload()" style="display:none">Upload</button></div>
 <div class="card"><h2>In inputs on the server</h2><div id="list" class="meta">Loading...</div>
  <a class="btn alt" id="all" href="#">Download all (.zip)</a></div>
 <p class="meta" style="text-align:center">Keep this page open until uploads finish.
  <a href="#" onclick="localStorage.removeItem('pw');location.reload()">Sign out</a></p>
</div></main>
<script>
let pw=localStorage.getItem('pw')||'';
const $=id=>document.getElementById(id);

let curTab='up', jobTimer=null, ACTS=null;
const HASH={up:'',ctl:'#controls',sch:'#schedule',log:'#logs'}, TABS=['up','ctl','sch','log'];
function oops(m){ $('err').style.display=''; $('err').textContent='Page error: '+m; }
window.addEventListener('error', e=>oops(e.message+' (line '+e.lineno+')'));
window.addEventListener('unhandledrejection', e=>oops(String(e.reason)));
function showTab(t){ curTab=t; TABS.forEach(x=>$('t-'+x).className=x==t?'on':'');
  $('app').style.display=t=='up'?'':'none'; $('ctl').style.display=t=='ctl'?'':'none';
  $('logs').style.display=t=='log'?'':'none'; $('sch').style.display=t=='sch'?'':'none';
  if(t=='sch')loadSch().catch(e=>oops(e));
  if(t=='ctl')loadActs().catch(e=>oops(e)); if(t=='log')loadLog().catch(e=>oops(e)); }
function tabFromHash(){ return {'#controls':'ctl','#schedule':'sch','#logs':'log'}[location.hash]||'up'; }
let schTimer=null;
async function loadSch(){
  clearTimeout(schTimer);
  const r=await fetch('/api/schedule',H()); if(!r.ok){oops(await r.text());return}
  const j=await r.json();
  $('prog').innerHTML=j.progress.map(p=>`<div class="row${p.warn?' warn':''}"><div><div class="name">${p.name}</div>
    <div class="meta">${p.note}</div></div><div class="big">${p.value}</div></div>`).join('');
  $('schnow').textContent='Now: '+j.now+' ('+j.tz+') · from '+j.file;
  $('schjobs').innerHTML=j.jobs.map(x=>`<div class="row"><div style="flex:1"><div class="name">${x.name}</div>
    <div class="meta">${x.what}</div><div class="times">Today: ${x.today}${x.runs_today>1&&x.runs_today<=12?` (${x.left_today} left)`:''}</div></div>
    <div class="nx"><span class="meta">next</span><b>${x.next}</b><span class="meta">${x.in}</span></div></div>`).join('')||'No jobs found.';
  if(curTab=='sch') schTimer=setTimeout(()=>loadSch().catch(()=>{}),30000);
}
document.querySelectorAll('nav button').forEach(b=>b.addEventListener('click',ev=>{
  ev.preventDefault(); const t=b.dataset.tab;
  if(history.replaceState) history.replaceState(null,'',location.pathname+location.search+HASH[t]);
  showTab(t); }));
window.addEventListener('hashchange',()=>showTab(tabFromHash()));
const H=()=>({headers:{'X-Password':pw}}), Q=()=>'pw='+encodeURIComponent(pw);
async function loadActs(){
  if(!ACTS){ const j=await (await fetch('/api/actions',H())).json(); ACTS=j;
    $('logname').innerHTML=j.logs.map(n=>`<option>${n}</option>`).join('');
    const g={}; j.actions.forEach(a=>(g[a.group]=g[a.group]||[]).push(a));
    $('groups').innerHTML=Object.keys(g).map(k=>`<div class="card"><h2>${k}</h2><div class="acts">`+
      g[k].map(a=>`<button class="act${a.posts?' post':''}" id="a-${a.id}" onclick="run('${a.id}',${a.posts})">${a.label}<small>${a.desc}</small></button>`).join('')+
      `</div></div>`).join(''); }
  loadJobs();
}
async function loadJobs(){
  const j=await (await fetch('/api/jobs',H())).json();
  $('jobs').innerHTML=j.jobs.length?j.jobs.map(x=>`<div class="row"><div><div class="name">${x.label}</div>
    <div class="meta">${x.started} · ${x.seconds}s</div></div><span class="pill ${x.status.split(' ')[0]}">${x.status}</span>
    <a class="dl" href="#" onclick="watch('${x.id}');return false">Open</a></div>`).join(''):'None yet.';
}
async function run(id,posts){
  const a=ACTS.actions.find(x=>x.id==id);
  if(posts && !confirm(a.label+'?\\n\\n'+a.desc+'\\n\\nThis posts for real.')) return;
  const r=await fetch('/api/run?action='+id,{method:'POST',headers:{'X-Password':pw}});
  if(!r.ok){alert(await r.text());return}
  watch((await r.json()).id);
}
async function watch(id){
  clearTimeout(jobTimer); $('jobcard').style.display=''; $('jobcard').scrollIntoView({behavior:'smooth'});
  const r=await fetch('/api/job?id='+encodeURIComponent(id),H()); if(!r.ok)return;
  const j=await r.json(), o=$('jobout'), atEnd=o.scrollTop+o.clientHeight>=o.scrollHeight-20;
  $('jobtitle').textContent=j.label; $('jobst').textContent=j.status; $('jobst').className='pill '+j.status.split(' ')[0];
  $('jobmeta').textContent='started '+j.started+' · '+j.seconds+'s'; o.textContent=j.output||'...';
  if(atEnd)o.scrollTop=o.scrollHeight;
  $('jobmedia').innerHTML=(j.files||[]).map(f=>{ const u='/out/'+f.split('/').map(encodeURIComponent).join('/')+'?'+Q();
    const del=f.includes('_carousel/')?`<button class="x" onclick="delPhoto('${f}',this)">remove</button>`:'';
    return /\\.(mp4|mov)$/i.test(f)?`<div><video src="${u}" controls playsinline preload="metadata"></video><div class="meta">${f.split('/').pop()}</div></div>`
      :`<div><a href="${u}" target="_blank"><img src="${u}" loading="lazy"></a>${del}</div>`; }).join('');
  if(j.status=='running') jobTimer=setTimeout(()=>watch(id),2000); else loadJobs();
}
async function ytLink(){ const r=await fetch('/api/yt-link',H()); if(!r.ok){alert(await r.text());return}
  window.open((await r.json()).url,'_blank'); }
async function ytCode(){ const v=$('ytcode').value.trim(); if(!v){alert('Paste the address first');return}
  $('ytmsg').textContent='Signing in...';
  const r=await fetch('/api/yt-code',{method:'POST',headers:{'X-Password':pw},body:v});
  $('ytmsg').textContent=await r.text(); $('ytmsg').className='meta '+(r.ok?'ok':'err'); if(r.ok)$('ytcode').value=''; }
async function delPhoto(f,b){ if(!confirm('Remove this photo from the carousel?'))return;
  const r=await fetch('/api/delete?path='+encodeURIComponent(f),{method:'POST',headers:{'X-Password':pw}});
  if(r.ok)b.parentNode.remove(); else alert(await r.text()); }
async function loadLog(){ const n=$('logname').value||'daily.log';
  if(!ACTS) await loadActs();
  const t=await (await fetch('/api/log?name='+encodeURIComponent($('logname').value||n),H())).text();
  $('logout').textContent=t; $('logout').scrollTop=1e9; }
function show(){ $('nav').style.display='flex';$('login').style.display='none';showTab(tabFromHash());load(); }
function needPw(){ ['app','ctl','sch','logs','nav'].forEach(x=>$(x).style.display='none'); $('login').style.display=''; }
function savePw(){ pw=$('pw').value; localStorage.setItem('pw',pw); show(); }
function size(b){ return b>1e9?(b/1e9).toFixed(2)+' GB':(b/1e6).toFixed(0)+' MB'; }
async function load(){
  const r=await fetch('/api/list',{headers:{'X-Password':pw}});
  if(r.status==401){localStorage.removeItem('pw');pw='';needPw();return}
  const j=await r.json();
  $('all').href='/download-all?pw='+encodeURIComponent(pw);
  $('list').innerHTML=j.files.length?j.files.map(f=>`<div class="row"><div><div class="name">${f.name}</div>
   <div class="meta">${size(f.size)} · ${f.time} · ${f.status}</div></div>
   <a class="dl" href="/files/${encodeURIComponent(f.name)}?pw=${encodeURIComponent(pw)}" download>Download</a></div>`).join('')
   :'No videos in inputs right now.';
}
const PAR=3;                       // files uploading at the same time
let items=[], busy=0, running=false;
function queueFiles(list){
  for(const f of list){
    if(items.some(it=>it.f.name==f.name && it.f.size==f.size && it.st!='err')) continue;   // same file twice
    const i=items.length; items.push({f,i,st:'ready'});
    $('up').insertAdjacentHTML('beforeend',`<div class="row" id="r${i}"><div style="flex:1"><div class="name">${f.name}</div>
     <div class="meta" id="m${i}">${size(f.size)} · ready</div><div class="bar"><i id="b${i}"></i></div></div></div>`);
  }
  $('files').value='';                                     // so the same picker can add more
  sum(); if(running) pump();
}
function sum(){
  const c=k=>items.filter(x=>x.st==k).length, ready=c('ready'), err=c('err');
  $('go').style.display=(ready||err)&&!running?'':'none';
  $('go').textContent=err&&!ready?`Retry ${err} failed`:`Upload ${ready+err} video${ready+err==1?'':'s'}`;
  $('upsum').textContent=items.length?`${c('ok')} of ${items.length} uploaded`+(c('up')?` · ${c('up')} uploading now`:'')+(err?` · ${err} failed`:''):'';
}
function sendOne(it){ return new Promise(res=>{
  const {f,i}=it, x=new XMLHttpRequest(); it.st='up'; sum();
  x.open('PUT','/upload?name='+encodeURIComponent(f.name)); x.setRequestHeader('X-Password',pw);
  x.upload.onprogress=e=>{ if(e.lengthComputable){ const p=e.loaded/e.total*100; $('b'+i).style.width=p+'%';
     $('m'+i).textContent=size(f.size)+' · '+p.toFixed(0)+'%'; } };
  x.onload=()=>{ const ok=x.status==200; it.st=ok?'ok':'err';
    $('m'+i).innerHTML=size(f.size)+' · '+(ok?'<span class=ok>'+(x.responseText=='ok'?'uploaded':x.responseText)+'</span>':'<span class=err>failed: '+x.responseText+'</span>'); res(ok); };
  x.onerror=()=>{ it.st='err'; $('m'+i).innerHTML='<span class=err>connection lost, will retry if you tap Retry</span>'; res(false); };
  x.send(f); }); }
function pump(){
  while(busy<PAR){
    const it=items.find(x=>x.st=='ready'); if(!it) break;
    busy++; sendOne(it).then(()=>{ busy--; sum(); load(); pump(); });
  }
  if(!busy){ running=false; sum(); }
}
function startUpload(){ items.forEach(x=>{ if(x.st=='err'){ x.st='ready'; $('b'+x.i).style.width='0'; } });
  running=true; sum(); pump(); }
window.addEventListener('beforeunload',e=>{ if(busy){ e.preventDefault(); e.returnValue=''; } });
(()=>{ const z=$('pick');                                   // drag and drop (computer)
  ['dragenter','dragover'].forEach(t=>z.addEventListener(t,e=>{e.preventDefault(); z.style.background='#eef4ff';}));
  ['dragleave','drop'].forEach(t=>z.addEventListener(t,e=>{e.preventDefault(); z.style.background='';}));
  z.addEventListener('drop',e=>queueFiles([...e.dataTransfer.files].filter(f=>/\\.(mov|mp4|m4v|avi|mkv)$/i.test(f.name))));
})();
show();
</script></body></html>"""


class H(BaseHTTPRequestHandler):
    server_version = "VolleyUpload/1"

    def log_message(self, fmt, *a):
        sys.stderr.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}  {self.client_address[0]}  {fmt % a}\n")

    def _authed(self):
        if not PASSWORD:                               # open mode: home network only
            import ipaddress
            try:
                ip = ipaddress.ip_address(self.client_address[0])
                ip = ip.ipv4_mapped or ip if ip.version == 6 else ip
                return ip.is_private or ip.is_loopback or ip in ipaddress.ip_network("100.64.0.0/10")
            except ValueError:
                return False
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        given = self.headers.get("X-Password") or (q.get("pw") or [""])[0]
        return bool(PASSWORD) and hmac.compare_digest(given.encode(), PASSWORD.encode())

    def _send(self, code, body, ctype="text/plain; charset=utf-8"):
        b = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/":
            return self._send(200, PAGE, "text/html; charset=utf-8")
        if not self._authed():
            return self._send(401, "wrong password")
        if path == "/api/list":
            files = []
            for n in sorted(os.listdir(INPUTS)):
                fp = os.path.join(INPUTS, n)
                if n.lower().endswith(VIDEO_EXT) and not n.startswith(".") and os.path.isfile(fp):
                    st = os.stat(fp)
                    files.append({"name": n, "size": st.st_size, "status": status_of(n),
                                  "time": dt.datetime.fromtimestamp(st.st_mtime).strftime("%b %d %H:%M")})
            return self._send(200, json.dumps({"files": files}), "application/json")
        if path.startswith("/files/"):
            n = safe_name(path[7:])
            return self._file(os.path.join(INPUTS, n), n)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()}
        if path == "/api/actions":
            return self._json({"actions": [{"id": k, "group": a[0], "label": a[1], "desc": a[2], "posts": a[5]}
                                           for k, a in ACTIONS.items()], "logs": LOGS})
        if path == "/api/schedule":
            return self._json(schedule())
        if path == "/api/jobs":
            return self._json({"jobs": [job_info(j, False) for j in sorted(JOBS.values(), key=lambda j: -j["start"])]})
        if path == "/api/job":
            j = JOBS.get(q.get("id", ""))
            return self._json(job_info(j)) if j else self._send(404, "no such job")
        if path == "/api/log":
            n = q.get("name", "")
            if n not in LOGS:
                return self._send(404, "unknown log")
            return self._send(200, tail(os.path.join(OUT, "logs", n)))
        if path.startswith("/out/"):
            fp = self._outpath(path[5:])
            return self._file(fp, os.path.basename(fp), inline=True) if fp else self._send(404, "not found")
        if path == "/api/yt-link":
            import yt_posts as yt
            try:
                return self._json({"url": yt.auth_link(yt.load_cfg())})
            except BaseException as e:
                return self._send(500, f"YouTube sign-in link failed: {e}")
        if path == "/download-all":
            return self._zip()
        self._send(404, "not found")

    def _json(self, d):
        return self._send(200, json.dumps(d), "application/json")

    def _outpath(self, rel):
        fp = os.path.realpath(os.path.join(OUT, urllib.parse.unquote(rel)))
        ok = fp.startswith(os.path.realpath(OUT) + os.sep) and os.path.isfile(fp) and fp.lower().endswith(MEDIA)
        return fp if ok else None

    def do_POST(self):
        if not self._authed():
            return self._send(401, "wrong password")
        path = urllib.parse.urlparse(self.path).path
        q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()}
        if path == "/api/run":
            if q.get("action") not in ACTIONS:
                return self._send(400, "unknown action")
            self.log_message("button: %s", q["action"])
            return self._json({"id": start_job(q["action"])})
        if path == "/api/yt-code":
            import yt_posts as yt
            pasted = self.rfile.read(int(self.headers.get("Content-Length", 0) or 0)).decode(errors="ignore")
            try:
                ycfg = yt.load_cfg()
                names = yt.finish_auth(ycfg, pasted)
                yt.log(yt.dirs(ycfg), f"YouTube signed in from the phone page. Channel: {', '.join(names) or '(none)'}")
                return self._send(200, "Signed in. Channel: " + (", ".join(names) or "(no channel found on this account)"))
            except BaseException as e:
                return self._send(400, f"Sign-in failed: {e}")
        if path == "/api/delete":                      # only carousel photos you don't want posted
            fp = self._outpath(q.get("path", ""))
            if not fp or os.sep + "_carousel" + os.sep not in fp:
                return self._send(400, "only carousel photos can be removed")
            os.remove(fp)
            return self._send(200, "removed")
        self._send(404, "not found")

    def _file(self, fp, name, inline=False):
        if not name or not os.path.isfile(fp):
            return self._send(404, "not found")
        size = os.path.getsize(fp)
        start, end = 0, size - 1
        m = re.match(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
        if m and (m[1] or m[2]):
            start = int(m[1]) if m[1] else max(0, size - int(m[2]))
            end = min(int(m[2]), size - 1) if (m[1] and m[2]) else size - 1
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        ext = os.path.splitext(name)[1].lower()
        ctype = {".mp4": "video/mp4", ".mov": "video/quicktime", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                 ".png": "image/png"}.get(ext, "application/octet-stream") if inline else "application/octet-stream"
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Disposition", f'{"inline" if inline else "attachment"}; filename="{name}"')
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        with open(fp, "rb") as f:
            f.seek(start)
            left = end - start + 1
            try:
                while left > 0:
                    b = f.read(min(1 << 20, left))
                    if not b:
                        break
                    self.wfile.write(b); left -= len(b)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _zip(self):
        class W:                                     # zipfile writes into the socket as it goes
            def __init__(s, w): s.w, s.n = w, 0
            def write(s, b): s.w.write(b); s.n += len(b); return len(b)
            def tell(s): return s.n
            def flush(s): pass
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Disposition", f'attachment; filename="inputs_{dt.date.today()}.zip"')
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            with zipfile.ZipFile(W(self.wfile), "w", zipfile.ZIP_STORED, allowZip64=True) as z:
                for n in sorted(os.listdir(INPUTS)):
                    fp = os.path.join(INPUTS, n)
                    if n.lower().endswith(VIDEO_EXT) and not n.startswith(".") and os.path.isfile(fp):
                        with open(fp, "rb") as src, z.open(zipfile.ZipInfo.from_file(fp, n), "w", force_zip64=True) as dst:
                            while True:
                                b = src.read(1 << 20)
                                if not b:
                                    break
                                dst.write(b)
        except (BrokenPipeError, ConnectionResetError):
            pass
        self.close_connection = True

    def do_PUT(self):
        if not self._authed():
            return self._send(401, "wrong password")
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        name = safe_name((q.get("name") or [""])[0])
        if not name or not name.lower().endswith(VIDEO_EXT):
            return self._send(400, "only video files (.mov .mp4 .m4v)")
        try:
            left = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            left = 0
        if left <= 0:
            return self._send(411, "no data")
        os.makedirs(INPUTS, exist_ok=True)
        final = os.path.join(INPUTS, name)
        if os.path.exists(final) and os.path.getsize(final) == left:
            self._drain(left)
            return self._send(200, "already on the server")
        if os.path.exists(final):                     # same name, different video: keep both
            base, ext = os.path.splitext(name)
            name = f"{base}_{dt.datetime.now():%H%M%S}{ext}"
            final = os.path.join(INPUTS, name)
        part = os.path.join(INPUTS, f".{name}.part")
        try:
            with open(part, "wb") as f:
                while left > 0:
                    b = self.rfile.read(min(1 << 20, left))
                    if not b:
                        break
                    f.write(b); left -= len(b)
        except (ConnectionResetError, BrokenPipeError):
            pass
        if left:
            os.path.exists(part) and os.remove(part)
            return self._send(400, "upload interrupted")
        os.replace(part, final)
        self.log_message("saved %s", final)
        self._send(200, "ok")

    def _drain(self, n):
        while n > 0:
            b = self.rfile.read(min(1 << 20, n))
            if not b:
                break
            n -= len(b)


def main():
    if not PASSWORD:
        print("No UPLOAD_PASSWORD set: page is open to devices on your home network only "
              "(add UPLOAD_PASSWORD=... to ig_config.env to require one).", flush=True)
    os.makedirs(INPUTS, exist_ok=True)
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), H)
    print(f"Upload page: http://<this-server-ip>:{PORT}   (inputs: {INPUTS})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
