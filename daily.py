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
  python3 daily.py post-story   # cron hourly: one Story per player of the game day: all their plays
                                #  (best first, up to PLAYER_STORY_PLAYS) joined into one Story.
                                #  Players come from play_groups.py (plays/players/<folder>); plays it
                                #  could not place go together, a few per Story. Best player first,
                                #  at least STORY_GAP_MINUTES apart; leftovers go on the next days.
  python3 daily.py status       # what's in the index and what's left

Settings (ig_config.env or environment):
  DAY_STORY_MODE=players   players = one Story per player (all their plays); best = the day's 3 best plays
  PLAYER_STORY_PLAYS=4     most plays in one player Story (it stays under 60 s)
  DAY_STORY_DAYS=3         a game day's player Stories may run over this many days
  DAY_STORIES=3            (best mode) Stories per game day
  STORY_GAP_MINUTES=55     time between them
  DELETE_INPUTS=1          0 = keep the videos in inputs/ (they are still only processed once)
  MIN_RALLY=15             shortest rally to cut (seconds)
"""
import datetime as dt
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ig_reels as ig  # noqa: E402

VIDEO_EXT = (".mov", ".mp4", ".m4v", ".avi", ".mkv")
DEFAULTS = {"DAY_STORIES": "3", "STORY_GAP_MINUTES": "55", "DELETE_INPUTS": "1", "MIN_RALLY": "15",
            "DAY_STORY_MODE": "players", "PLAYER_STORY_PLAYS": "4", "DAY_STORY_DAYS": "3"}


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
    ig.logutil.prune_dir(os.path.dirname(p["log"]))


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
            log(p, f"   Story FAILED: {e}"); ig.logutil.error(os.path.dirname(p["log"]), "game-day Story", e); log(p, "      full details: logs/errors.log")
            ig.on_fail(d, e)
            sys.exit(1)
        dinfo["posted"].append(r["clip"])
        dinfo["last_story_at"] = dt.datetime.now().isoformat(timespec="seconds")
        dinfo.setdefault("story_ids", {})[r["clip"]] = sid
        save(p, idx)
        log(p, f"   posted ({sid})")
        return
    (print if preview else lambda m: log(p, m))("Story: none due (no new game day, or today's best plays are all posted).")

# ---------------------------------------------------------------- player Stories
def day_players(cfg, p, idx, day, s):
    """[(key, name, [play clip paths best first], best score)] for a game day, best player first.
    None while the day's plays are still being cut (so a player's Story has all their plays)."""
    vids = {os.path.splitext(f)[0]: v for f, v in idx["videos"].items() if v["day"] == day}
    if not vids or any(not plays_done(p, f, v["size"]) for f, v in idx["videos"].items() if v["day"] == day):
        return None
    base = os.path.join(p["out"], "plays")
    clips = {}
    for sub in ("posted", "inprogress"):
        for f in glob.glob(os.path.join(base, sub, "*_play_*.mp4")):
            n = os.path.basename(f)
            if n.split("_play_")[0] in vids:
                clips[n] = f

    def score(n):
        try:
            return float(json.load(open(clips[n][:-4] + ".json")).get("score", 0))
        except Exception:
            return 0.0

    groups, placed = [], set()
    pdir = os.path.join(base, "players")
    for g in sorted(os.listdir(pdir)) if os.path.isdir(pdir) else []:
        gd = os.path.join(pdir, g)
        if g.startswith(".") or g == "unknown" or not os.path.isdir(gd):
            continue
        mine = sorted((n for n in os.listdir(gd) if n in clips), key=lambda n: -score(n))
        if mine:
            name = "" if re.match(r"^\d{4}-\d\d-\d\d_player_\d+$", g) else g.replace("_", " ")
            groups.append((g, name, mine))
            placed.update(mine)
    rest = sorted((n for n in clips if n not in placed), key=lambda n: -score(n))
    k = int(s["PLAYER_STORY_PLAYS"])
    for i in range(0, len(rest), k):                           # plays with no clear player: a few per Story
        groups.append((f"more:{rest[i]}", "", rest[i:i + k]))
    out = [(key, name, [clips[n] for n in ns[:k]], score(ns[0])) for key, name, ns in groups]
    return sorted(out, key=lambda g: -g[3])


def build_player_story(cfg, d, key, name, plays, wd):
    """Each play as a play Story (framed on the player, label, slow replay), joined into one Story."""
    os.makedirs(wd, exist_ok=True)
    out = os.path.join(wd, "story.mp4")
    if os.path.exists(out):
        return out
    segs, total = [], 0.0
    for i, clip in enumerate(plays):
        seg = os.path.join(wd, f"seg_{i}.mp4")
        ig.build_play_story(cfg, d, clip, seg)
        if "Audio:" not in subprocess.run([cfg["FFMPEG"], "-hide_banner", "-i", seg], capture_output=True).stderr.decode(errors="ignore"):
            tmp = seg[:-4] + "_a.mp4"
            ig.ff(cfg, "-i", seg, "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-map", "0:v", "-map", "1:a",
                  "-c:v", "copy", "-c:a", "aac", "-b:a", "128k", "-shortest", tmp)
            os.replace(tmp, seg)
        sd = ig.probe(cfg, seg)[0]
        if segs and total + sd > 58:                           # Instagram Stories: 60 s at most
            break
        segs.append(seg); total += sd
    if len(segs) == 1:
        os.replace(segs[0], out); return out
    lst = os.path.join(wd, "list.txt")
    open(lst, "w").write("".join(f"file '{x}'\n" for x in segs))
    ig.ff(cfg, "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", "-movflags", "+faststart", out)
    return out


def cmd_post_player_story(cfg, preview=False, now=False):
    p, s = paths(cfg), settings(cfg)
    d = ig.dirs(cfg)
    if not preview and not (cfg["IG_USER_ID"] and cfg["IG_ACCESS_TOKEN"]):
        sys.exit(f"Set IG_USER_ID and IG_ACCESS_TOKEN in {ig.CONFIG_FILE}")
    if not preview and ig.is_paused(d):
        return
    idx = load(p)
    last = max((v.get("last_story_at", "") for v in idx["days"].values()), default="")
    if last and not (preview or now) and \
            time.time() - dt.datetime.fromisoformat(last).timestamp() < float(s["STORY_GAP_MINUTES"]) * 60:
        log(p, f"Player Story: next one later (last at {last[11:16]})"); return
    oldest = (dt.date.today() - dt.timedelta(days=int(s["DAY_STORY_DAYS"]) - 1)).isoformat()
    for day in sorted(idx["days"], reverse=True):              # newest game day first
        if day < oldest:
            break
        dinfo = idx["days"][day]
        groups = day_players(cfg, p, idx, day, s)
        if groups is None:
            log(p, f"Player Stories {day}: plays still being cut; waiting."); continue
        done = dinfo.setdefault("players_posted", [])
        left = [g for g in groups if g[0] not in done]
        if not left:
            continue
        key, name, plays, _ = left[0]
        num = len(done) + 1
        wd = os.path.join(d["work"], "_player_stories", day, re.sub(r"[^\w.-]", "_", key))
        who = name or ("player" if not key.startswith("more:") else "more plays")
        kinds = ", ".join(os.path.basename(c).rsplit("_", 1)[1][:-4] for c in plays)
        story = build_player_story(cfg, d, key, name, plays, wd)
        if preview:
            print(f"Next player Story ({num}/{len(groups)} of {day}): {key} ({who}): {kinds}\nPreview: {story}")
            return
        log(p, f"Player Story {num}/{len(groups)} of {day}: {key}: {len(plays)} play(s) ({kinds})")
        try:
            sid, _ = ig.publish_story(cfg, story)
        except Exception as e:
            log(p, f"   Story FAILED: {e}"); ig.logutil.error(os.path.dirname(p["log"]), "game-day Story", e); log(p, "      full details: logs/errors.log")
            ig.on_fail(d, e)
            sys.exit(1)
        done.append(key)
        dinfo.setdefault("story_at", {})[key] = dt.datetime.now().isoformat(timespec="seconds")
        dinfo["last_story_at"] = dt.datetime.now().isoformat(timespec="seconds")
        dinfo.setdefault("story_ids", {})[key] = sid
        save(p, idx)
        shutil.rmtree(wd, ignore_errors=True)
        log(p, f"   posted ({sid}); {len(left) - 1} player Story(s) of {day} left")
        return
    (print if preview else lambda m: log(p, m))("Player Story: none due (no new game day, or all players posted).")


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
        if settings(cfg)["DAY_STORY_MODE"] == "players":
            g = day_players(cfg, p, idx, day, settings(cfg))
            print(f"  Player Stories {day}: {len(dinfo.get('players_posted', []))} posted of "
                  + ("? (plays still being cut)" if g is None else f"{len(g)}: " + ", ".join(
                      f"{k}{' (posted)' if k in dinfo.get('players_posted', []) else ''} [{len(c)}]" for k, _, c, _ in g)))
        else:
            print(f"  Stories {day}: {len(dinfo['posted'])} posted; best rallies: "
                  + ", ".join(f"{r['clip']} ({r['play']['kind']})" for r in top[:3]))


def main():
    cfg = ig.load_config()
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "process":
        cmd_process(cfg)
    elif cmd in ("post-story", "preview-story"):
        players = settings(cfg)["DAY_STORY_MODE"] == "players"
        fn = cmd_post_player_story if players else cmd_post_story
        fn(cfg, preview=cmd == "preview-story", now="--now" in sys.argv)
    elif cmd == "status":
        cmd_status(cfg)
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
