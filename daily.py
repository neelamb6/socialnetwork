#!/usr/bin/env python3
"""
daily.py - the whole day, start to finish, for the videos you upload to inputs/.

Any video in inputs/ is "today's" video: the day it first shows up there is its game day.
An index (outputs/.daily/index.json) remembers every video and what has been done with it.

  python3 daily.py process      # cron every 30 min (only one runs at a time)
      1. new videos in inputs/ (finished uploading) -> added to the index with today's date
      2. rallies cut       (run_volley_highlights.sh -> outputs/inprogress/)
      3. best plays cut    (best_plays.py -> outputs/plays/inprogress/)
      4. today's rallies checked for real plays (smash/block with ball contact, saved dive/dig)
         and ranked, so the 3 best become today's Stories
      5. full game video uploaded to YouTube (yt_posts.py post-video)
      6. video deleted from inputs/ once 2 + 3 + 5 are all done
  python3 daily.py post-story   # cron hourly: posts the next of today's 3 best plays as a Story
                                #  (at least STORY_GAP_MINUTES apart, at most DAY_STORIES a day)
  python3 daily.py status       # what's in the index and what's left

Settings (ig_config.env or environment):
  DAY_STORIES=3            Stories per game day
  STORY_GAP_MINUTES=90     time between them
  DELETE_INPUTS=1          0 = keep the videos in inputs/ (they are still only processed once)
  MIN_RALLY=15             shortest rally to cut (seconds)
"""
import datetime as dt
import glob
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ig_reels as ig  # noqa: E402

VIDEO_EXT = (".mov", ".mp4", ".m4v", ".avi", ".mkv")
DEFAULTS = {"DAY_STORIES": "3", "STORY_GAP_MINUTES": "90", "DELETE_INPUTS": "1", "MIN_RALLY": "15"}


def settings(cfg):
    s = dict(DEFAULTS)
    if os.path.exists(ig.CONFIG_FILE):
        for line in open(ig.CONFIG_FILE):
            line = line.strip()
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                if k.strip() in s:
                    s[k.strip()] = v.strip().strip('"\'')
    for k in s:
        if os.environ.get(k):
            s[k] = os.environ[k]
    return s


def paths(cfg):
    out = cfg["OUTPUTS_DIR"]
    inputs = os.environ.get("INPUT_DIR") or os.path.join(os.path.dirname(out.rstrip("/")), "inputs")
    p = {"out": out, "inputs": inputs, "dir": os.path.join(out, ".daily"),
         "log": os.path.join(out, "logs", "daily.log")}
    os.makedirs(p["dir"], exist_ok=True); os.makedirs(os.path.dirname(p["log"]), exist_ok=True)
    p["index"] = os.path.join(p["dir"], "index.json")
    return p


def log(p, msg):
    line = f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}  {msg}"
    print(line, flush=True)
    with open(p["log"], "a") as f:
        f.write(line + "\n")


def load(p):
    try:
        return json.load(open(p["index"]))
    except Exception:
        return {"videos": {}, "days": {}}


def save(p, idx):
    tmp = p["index"] + ".tmp"
    json.dump(idx, open(tmp, "w"), indent=1)
    os.replace(tmp, p["index"])


def today():
    return dt.date.today().isoformat()


# ---------------------------------------------------------------- what is done
def rallies_done(p, name):
    try:
        return name in open(os.path.join(p["out"], ".processed.txt")).read().split()
    except OSError:
        return False


def plays_done(p, fname, size):
    import best_plays
    try:
        sc = json.load(open(os.path.join(p["out"], "plays", ".scanned.json")))
    except Exception:
        return False
    v = sc.get(f"{fname}:{size}")
    return isinstance(v, dict) and v.get("v") == best_plays.RULES


def youtube_done(p, fname):
    try:
        return fname in json.load(open(os.path.join(p["out"], ".yt_work", "history.json"))).get("videos", {})
    except Exception:
        return False


def rally_clips(p, name):
    """this video's rally clips (still waiting or already posted as Reels)."""
    out = []
    for sub in ("inprogress", "posted"):
        out += glob.glob(os.path.join(p["out"], sub, f"{name}_rally_*.mp4"))
    return sorted(out)


def run(p, args, what):
    log(p, f"-> {what}")
    r = subprocess.run(args, cwd=HERE)
    if r.returncode:
        log(p, f"   {what}: exit code {r.returncode} (will try again next run)")
    return r.returncode == 0


# ---------------------------------------------------------------- process
def cmd_process(cfg):
    p, s = paths(cfg), settings(cfg)
    idx = load(p)
    if not os.path.isdir(p["inputs"]):
        log(p, f"No inputs folder {p['inputs']}"); return
    files = sorted(f for f in os.listdir(p["inputs"])
                   if f.lower().endswith(VIDEO_EXT) and not f.startswith("."))
    # 1. new videos: only once the upload has finished (file not growing for 3 min)
    busy = [f for f in files if time.time() - os.path.getmtime(os.path.join(p["inputs"], f)) < 180]
    if busy:
        log(p, f"Still uploading: {', '.join(busy)}; waiting for the next run."); return
    for f in files:
        size = os.path.getsize(os.path.join(p["inputs"], f))
        v = idx["videos"].get(f)
        if v is None or v.get("size") != size or v.get("deleted"):
            idx["videos"][f] = {"day": today(), "size": size, "added": dt.datetime.now().isoformat(timespec="seconds")}
            log(p, f"New video for {today()}: {f} ({size / 1e9:.2f} GB)")
    save(p, idx)
    todo = [f for f in files if not idx["videos"][f].get("deleted")]
    if not todo:
        log(p, "Nothing in inputs."); return

    # 2. rallies, 3. plays (both skip videos they already did)
    py = sys.executable
    if any(not rallies_done(p, os.path.splitext(f)[0]) for f in todo):
        run(p, ["/bin/bash", os.path.join(HERE, "run_volley_highlights.sh"), "--min-rally", s["MIN_RALLY"]],
            "cutting rallies")
    if any(not plays_done(p, f, idx["videos"][f]["size"]) for f in todo):
        run(p, [py, os.path.join(HERE, "best_plays.py")], "cutting best plays")

    # 4. rank today's rallies for the Stories (results are cached and reused for Reels)
    rank_day_rallies(cfg, p, idx, s)

    # 5. full videos to YouTube (one call = one upload; daily limit is in yt_posts.py)
    def pending():
        return [f for f in todo if os.path.exists(os.path.join(p["inputs"], f)) and not youtube_done(p, f)]
    for _ in range(len(pending())):
        n = len(pending())
        if not n or not run(p, [py, os.path.join(HERE, "yt_posts.py"), "post-video"], "YouTube upload"):
            break
        if len(pending()) >= n:
            break                                   # daily limit reached: the rest go next run

    # 6. delete videos that are fully done
    idx = load(p)
    for f in todo:
        fp = os.path.join(p["inputs"], f)
        v = idx["videos"][f]
        name = os.path.splitext(f)[0]
        v["rallies"] = rallies_done(p, name)
        v["plays"] = plays_done(p, f, v["size"])
        v["youtube"] = youtube_done(p, f)
        if v["rallies"] and v["plays"] and v["youtube"] and os.path.exists(fp):
            if s["DELETE_INPUTS"] == "1":
                os.remove(fp)
                v["deleted"] = dt.datetime.now().isoformat(timespec="seconds")
                log(p, f"Done with {f}: rallies, plays and YouTube finished -> deleted from inputs")
            else:
                v["deleted"] = "kept"
                log(p, f"Done with {f} (DELETE_INPUTS=0: kept in inputs)")
    save(p, idx)


def rank_day_rallies(cfg, p, idx, s):
    """For each game day still within its Stories window: best play of every rally, ranked."""
    d = ig.dirs(cfg)
    for day in sorted({v["day"] for v in idx["videos"].values()}):
        if day < (dt.date.today() - dt.timedelta(days=1)).isoformat():
            continue                                # older days: their Stories are over
        dinfo = idx["days"].setdefault(day, {"ranked": [], "posted": []})
        names = [os.path.splitext(f)[0] for f, v in idx["videos"].items() if v["day"] == day]
        have = {r["clip"] for r in dinfo["ranked"]}
        clips = [c for n in names for c in rally_clips(p, n) if os.path.basename(c) not in have]
        if not clips:
            continue
        log(p, f"Checking {len(clips)} rally clip(s) of {day} for real plays (for today's Stories)")
        for c in clips:
            plays = ig.clip_plays(cfg, d, c)
            if plays is None:
                log(p, "   pose detector missing: python3 -m pip install --user ultralytics"); return
            dinfo["ranked"].append({"clip": os.path.basename(c), "play": plays[0] if plays else None})
            save(p, idx)
        dinfo["ranked"].sort(key=lambda r: -(r["play"]["score"] if r["play"] else -1))
        top = [r for r in dinfo["ranked"] if r["play"]][:int(s["DAY_STORIES"])]
        log(p, f"   best of {day}: " + (", ".join(f"{r['clip']} ({r['play']['kind']})" for r in top) or "no real plays"))
        save(p, idx)


# ---------------------------------------------------------------- Stories
def find_clip(p, clip):
    for sub in ("inprogress", "posted"):
        fp = os.path.join(p["out"], sub, clip)
        if os.path.exists(fp):
            return fp
    return None


def cmd_post_story(cfg, preview=False, now=False):
    """preview: build the next Story only (no posting).  now: ignore STORY_GAP_MINUTES."""
    p, s = paths(cfg), settings(cfg)
    d = ig.dirs(cfg)
    if not preview and not (cfg["IG_USER_ID"] and cfg["IG_ACCESS_TOKEN"]):
        sys.exit(f"Set IG_USER_ID and IG_ACCESS_TOKEN in {ig.CONFIG_FILE}")
    if not preview and ig.is_paused(d):
        return
    idx = load(p)
    n = int(s["DAY_STORIES"])
    # the newest game day that still has Stories to go (today, or yesterday's late upload)
    for day in sorted(idx["days"], reverse=True):
        if day < (dt.date.today() - dt.timedelta(days=1)).isoformat():
            break
        dinfo = idx["days"][day]
        top = [r for r in dinfo["ranked"] if r["play"]][:n]
        left = [r for r in top if r["clip"] not in dinfo["posted"]]
        if not left:
            continue
        last = dinfo.get("last_story_at")
        if last and not (preview or now) and time.time() - dt.datetime.fromisoformat(last).timestamp() < float(s["STORY_GAP_MINUTES"]) * 60:
            log(p, f"Story: next one later (last at {last[11:16]})"); return
        r = left[0]
        clip = find_clip(p, r["clip"])
        if not clip:
            dinfo["posted"].append(r["clip"]); save(p, idx); continue
        wd = os.path.join(d["work"], "_day_stories", os.path.splitext(r["clip"])[0])
        os.makedirs(wd, exist_ok=True)
        meta = {"reel": os.path.join(wd, "reel.mp4")}
        play = r["play"]
        if preview:
            out = ig.build_rally_story(cfg, d, clip, meta, play, 0)
            print(f"Next Story ({len(dinfo['posted']) + 1}/{len(top)} of {day}): {play['kind']} in {r['clip']} "
                  f"at {play['t']:.1f}s\nPreview: {out}")
            return
        log(p, f"Story {len(dinfo['posted']) + 1}/{len(top)} of {day}: {play['kind']} in {r['clip']} at {play['t']:.1f}s")
        try:
            sid, _ = ig.publish_story(cfg, ig.build_rally_story(cfg, d, clip, meta, play, 0))
        except Exception as e:
            log(p, f"   Story FAILED: {e}")
            ig.on_fail(d, e)
            sys.exit(1)
        dinfo["posted"].append(r["clip"])
        dinfo["last_story_at"] = dt.datetime.now().isoformat(timespec="seconds")
        dinfo.setdefault("story_ids", {})[r["clip"]] = sid
        save(p, idx)
        log(p, f"   posted ({sid})")
        return
    (print if preview else lambda m: log(p, m))("Story: none due (no new game day, or today's best plays are all posted).")


# ---------------------------------------------------------------- status
def cmd_status(cfg):
    p = paths(cfg)
    idx = load(p)
    print(f"Inputs: {p['inputs']}")
    for f, v in sorted(idx["videos"].items(), key=lambda kv: kv[1].get("added", "")):
        name = os.path.splitext(f)[0]
        here = os.path.exists(os.path.join(p["inputs"], f))
        marks = (f"rallies {'yes' if rallies_done(p, name) else 'no '}  plays {'yes' if plays_done(p, f, v['size']) else 'no '}  "
                 f"youtube {'yes' if youtube_done(p, f) else 'no '}")
        print(f"  {v['day']}  {f:22s} {marks}  {'in inputs' if here else 'deleted'}")
    for day, dinfo in sorted(idx["days"].items())[-5:]:
        top = [r for r in dinfo["ranked"] if r["play"]]
        print(f"  Stories {day}: {len(dinfo['posted'])} posted; best rallies: "
              + ", ".join(f"{r['clip']} ({r['play']['kind']})" for r in top[:3]))


def main():
    cfg = ig.load_config()
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "process":
        cmd_process(cfg)
    elif cmd == "post-story":
        cmd_post_story(cfg, now="--now" in sys.argv)
    elif cmd == "preview-story":
        cmd_post_story(cfg, preview=True)
    elif cmd == "status":
        cmd_status(cfg)
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
