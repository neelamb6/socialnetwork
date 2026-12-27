#!/usr/bin/env python3
"""
daily.py - the whole day, start to finish, for the videos you upload to inputs/.

Any video in inputs/ is "today's" video: the day it first shows up there is its game day.
An index (outputs/.daily/index.json) remembers every video and what has been done with it.

  python3 daily.py process      # cron every 30 min (only one runs at a time)
      1. new videos in inputs/ (finished uploading) -> added to the index with today's date
      2. best plays cut    (best_plays.py -> outputs/plays/inprogress/)
                           videos that arrive meanwhile are cut too, before any Story goes up
      3. game-day Stories  all of them, one right after the other (see post-story)
      4. full game video uploaded to YouTube (yt_posts.py post-video)
      5. rallies cut       (run_volley_highlights.sh -> outputs/inprogress/) for the Reels and Shorts
      6. video deleted from inputs/ once 2 + 4 + 5 are all done
      A step that fails doesn't stop the next ones; it is tried again on the next run.
  python3 daily.py post-story   # post every game-day Story that is still waiting (cron retries)
                                #  One Story per player, all their plays joined, best player first,
                                #  never more than DAY_STORY_MAX per game day: players who look alike are
                                #  joined, and the best leftover plays share the last Story.
                                #  All Stories are built first; Instagram is only locked while each one
                                #  is published, so Reels and buttons keep working.
  python3 daily.py status       # what's in the index and what's left

Settings (ig_config.env or environment):
  DAY_STORY_MAX=9          most Stories per game day
  PLAYER_STORY_PLAYS=5     most plays in one Story (it stays under 60 s)
  DAY_STORY_HOURS=0-24     post right away at any hour; 7-23 = Stories ready at night wait until 7
  DAY_STORY_DAYS=3         keep retrying a game day's Stories for this many days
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
import locks  # noqa: E402

VIDEO_EXT = (".mov", ".mp4", ".m4v", ".avi", ".mkv")
DEFAULTS = {"DAY_STORY_MAX": "9", "PLAYER_STORY_PLAYS": "5", "DAY_STORY_HOURS": "0-24", "DAY_STORY_DAYS": "3",
            "DELETE_INPUTS": "1", "MIN_RALLY": "15"}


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
    return locks.read_json(p["index"], {"videos": {}, "days": {}})


def update(p, fn):
    """Change the index under a lock: Stories and cutting write it at the same time."""
    return locks.update_json(p["index"], fn, {"videos": {}, "days": {}}, indent=1)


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
    locks.note("detect", what)                          # shown to anyone waiting for this job
    r = subprocess.run(args, cwd=HERE)
    if r.returncode == locks.BUSY:
        return False
    if r.returncode:
        log(p, f"   {what}: exit code {r.returncode} (will try again next run)")
    return r.returncode == 0


# ---------------------------------------------------------------- process
def _inputs(p):
    """(finished videos {name: size}, names still being uploaded)"""
    done, busy = {}, []
    for f in sorted(os.listdir(p["inputs"])):
        part = f.startswith(".") and f.endswith(".part")          # written by the upload page
        if not part and (f.startswith(".") or not f.lower().endswith(VIDEO_EXT)):
            continue
        try:
            st = os.stat(os.path.join(p["inputs"], f))
        except OSError:
            continue
        if time.time() - st.st_mtime < SETTLE:                    # still growing
            busy.append(f[1:-5] if part else f)
        elif not part:
            done[f] = st.st_size
    return done, busy


SETTLE = 180
UPLOAD_WAIT = 2 * 3600      # longest wait for uploads that started while plays were being cut


def cmd_process(cfg):
    p, s = paths(cfg), settings(cfg)
    try:
        os.nice(10)                                     # cutting takes hours: let posting have the CPU first
    except OSError:
        pass
    if not os.path.isdir(p["inputs"]):
        log(p, f"No inputs folder {p['inputs']}"); return
    # 1. new videos: only once every upload has finished (file not growing for 3 min)
    sizes, busy = _inputs(p)
    if busy:
        log(p, f"Still uploading: {', '.join(busy)}; waiting for the next run."); return
    day = today()

    def add_new(idx):
        new = []
        for f, size in sizes.items():
            v = idx["videos"].get(f)
            if v is None or v.get("size") != size or v.get("deleted") not in (None, "kept"):
                idx["videos"][f] = {"day": day, "size": size, "added": dt.datetime.now().isoformat(timespec="seconds")}
                new.append(f)
            idx["days"].setdefault(idx["videos"][f]["day"], {})
        return new

    def register():
        for f in update(p, add_new):
            log(p, f"New video for {day}: {f} ({sizes[f] / 1e9:.2f} GB)")
        videos = load(p)["videos"]
        return [f for f in sizes if not videos[f].get("deleted")]

    def cutting(on):
        def fn(idx):
            for x in idx["days"].values():
                x.pop("cutting", None)
            if on:
                for f in todo:
                    idx["days"][idx["videos"][f]["day"]]["cutting"] = True
        update(p, fn)
    todo = register()
    cutting(False)                                      # left over from a run that was stopped
    if not todo:
        log(p, "Nothing in inputs.")
        import best_plays
        if best_plays.old_cuts(os.path.join(p["out"], "plays")):      # the upright cut was improved: redo older clips
            run(p, [sys.executable, os.path.join(HERE, "best_plays.py")], "making older best-play clips again")
        check_rallies(cfg, p); return

    # 2. best plays (skips videos already done)
    py = sys.executable
    # Videos that arrive meanwhile are cut too, so the day's Stories are picked from all of them.
    tried, t0 = set(), time.time()
    while True:
        cut = [f for f in todo if f not in tried and not plays_done(p, f, sizes[f])]
        if cut:
            cutting(True)
            tried.update(cut)
            run(p, [py, os.path.join(HERE, "best_plays.py")], "cutting best plays")

            def count(idx):
                for f in cut:
                    if not plays_done(p, f, sizes[f]):
                        v = idx["videos"][f]
                        v["play_fails"] = v.get("play_fails", 0) + 1
                        log(p, f"   {f}: best plays could not be cut (try {v['play_fails']}); see logs/errors.log")
            update(p, count)
        now_in, busy = _inputs(p)
        if busy and tried and time.time() - t0 < UPLOAD_WAIT:
            log(p, f"Game-day Stories wait for this upload: {', '.join(busy)}")
            locks.note("detect", "waiting for an upload to finish")
            cutting(True)
            time.sleep(60); continue
        fresh = {f: n for f, n in now_in.items() if sizes.get(f) != n} if tried else {}
        if not fresh:
            break
        sizes.update(fresh)
        todo = register()
        tried -= set(fresh)
    cutting(False)

    # 3. all game-day Stories, right away
    run(p, [py, os.path.join(HERE, "daily.py"), "post-story"], "game-day Stories")

    # 4. full videos to YouTube (one call = one upload; daily limit is in yt_posts.py)
    def pending():
        return [f for f in todo if os.path.exists(os.path.join(p["inputs"], f)) and not youtube_done(p, f)]
    for _ in range(len(pending())):
        n = len(pending())
        if not n or not run(p, [py, os.path.join(HERE, "yt_posts.py"), "post-video"], "YouTube upload"):
            break
        if len(pending()) >= n:
            break                                       # daily limit reached: the rest go next run

    # 5. rallies for the Reels and Shorts
    if any(not rallies_done(p, os.path.splitext(f)[0]) for f in todo):
        run(p, ["/bin/bash", os.path.join(HERE, "run_volley_highlights.sh"), "--min-rally", s["MIN_RALLY"]],
            "cutting rallies")

    # 6. delete videos that are fully done
    def finish(idx):
        for f in todo:
            fp, v = os.path.join(p["inputs"], f), idx["videos"][f]
            v["plays"] = plays_done(p, f, v["size"])
            v["youtube"] = youtube_done(p, f)
            v["rallies"] = rallies_done(p, os.path.splitext(f)[0])
            if v["rallies"] and v["plays"] and v["youtube"] and os.path.exists(fp):
                if s["DELETE_INPUTS"] == "1":
                    os.remove(fp)
                    v["deleted"] = dt.datetime.now().isoformat(timespec="seconds")
                    log(p, f"Done with {f}: plays, YouTube and rallies finished -> deleted from inputs")
                else:
                    v["deleted"] = "kept"
                    log(p, f"Done with {f} (DELETE_INPUTS=0: kept in inputs)")
    update(p, finish)
    check_rallies(cfg, p)


def check_rallies(cfg, p):
    """Find the real plays in new rally clips now, so posting a Reel later is quick (cached per clip)."""
    d, idx = ig.dirs(cfg), load(p)
    since = (dt.date.today() - dt.timedelta(days=1)).isoformat()
    names = [os.path.splitext(f)[0] for f, v in idx["videos"].items() if v["day"] >= since]
    done = locks.read_json(os.path.join(d["work"], "clip_plays.json"))
    import best_plays
    clips = [c for n in names for c in rally_clips(p, n) if os.path.dirname(c).endswith("inprogress")
             and f"{os.path.basename(c)}:{os.path.getsize(c)}#r{best_plays.RULES}" not in done]
    if not clips:
        return
    log(p, f"Checking {len(clips)} new rally clip(s) for real plays (for their Reel Stories and covers)")
    locks.note("detect", "checking rallies for plays")
    for c in clips:
        if os.path.exists(c) and ig.clip_plays(cfg, d, c) is None:
            log(p, "   pose detector missing: python3 -m pip install --user ultralytics"); return


# ---------------------------------------------------------------- game-day Stories
def _score(meta):
    return float(meta.get("score", 0))


def day_clips(p, idx, day):
    """{clip name: (path, details)} of a game day's best plays. None while they are still being cut."""
    vids = {f: v for f, v in idx["videos"].items() if v["day"] == day}
    if idx["days"].get(day, {}).get("cutting"):         # cmd_process is still collecting the day's videos
        return None
    if not vids or any(not v.get("deleted") and v.get("play_fails", 0) < 2 and not plays_done(p, f, v["size"])
                       for f, v in vids.items()):       # (a broken video doesn't hold the others back)
        return None
    stems, out = {os.path.splitext(f)[0] for f in vids}, {}
    for sub in ("posted", "inprogress"):
        for f in glob.glob(os.path.join(p["out"], "plays", sub, "*_play_*.mp4")):
            n = os.path.basename(f)
            m = locks.read_json(f[:-4] + ".json")
            if n.split("_play_")[0] in stems and not m.get("need_ball"):      # need_ball = old "standing hit"
                out[n] = (f, m)
    return out


def plan_stories(p, clips, room, k):
    """Split plays into at most `room` Stories of at most `k` plays: [{key, name, plays}], best first.
    1. one Story per player folder (play_groups.py)
    2. too many? join folders that are probably the same person (look most alike)
    3. still too many? the best ones keep their own Story; the best plays of the rest share the last"""
    if room <= 0 or not clips:
        return []
    import play_groups
    sc = lambda n: _score(clips[n][1])
    base, groups, placed = os.path.join(p["out"], "plays", "players"), [], set()
    sigs = {n: v.get("sig") for n, v in locks.read_json(os.path.join(base, ".signatures.json")).items()}
    for g in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        gd = os.path.join(base, g)
        if g.startswith(".") or g == "unknown" or not os.path.isdir(gd):
            continue
        mine = [n for n in os.listdir(gd) if n in clips and n not in placed]
        if mine:
            auto = bool(play_groups.AUTO.match(g))
            groups.append({"key": g, "name": "" if auto else g.replace("_", " "), "plays": mine})
            placed.update(mine)
    rest = [n for n in clips if n not in placed]

    def total():
        return len(groups) + (1 if rest else 0)

    def far(a, b):
        ds = [play_groups.dist(sigs[x], sigs[y]) for x in a["plays"] for y in b["plays"] if sigs.get(x) and sigs.get(y)]
        return sum(ds) / len(ds) if ds else 1.0
    while total() > room:                               # folders you named yourself are never joined
        pairs = [(far(a, b), i, j) for i, a in enumerate(groups) for j, b in enumerate(groups)
                 if i < j and not a["name"] and not b["name"]]
        dist, i, j = min(pairs, default=(1.0, 0, 0))
        if dist > 0.24:                                 # clearly different people: not in one Story
            break
        groups[i]["plays"] += groups.pop(j)["plays"]
    for g in groups:
        g["plays"].sort(key=lambda n: -sc(n))
    groups.sort(key=lambda g: -sc(g["plays"][0]))
    if total() > room:
        rest += [n for g in groups[room - 1:] for n in g["plays"]]
        groups = groups[:room - 1]
    if rest:
        rest.sort(key=lambda n: -sc(n))
        groups.append({"key": "more", "name": "", "plays": rest})
    for g in groups:
        g["plays"] = g["plays"][:k]
        g["score"] = round(sc(g["plays"][0]), 2)
    return groups


def day_stories(p, day, s, save=True):
    """The game day's Stories: posted ones and the ones to go. Planned once; planned again only when
    plays were added (another video the same day), and never more than DAY_STORY_MAX in total."""
    clips = day_clips(p, load(p), day)
    if clips is None:
        return None

    def plan(idx):
        di = idx["days"].setdefault(day, {})
        old = di.get("stories")
        if old is None:                                 # game day started before this version
            old, seen = [], []
            pdir = os.path.join(p["out"], "plays", "players")
            for key in di.get("players_posted", []):
                plays = [key[5:]] if key.startswith("more:") else \
                    [n for n in (os.listdir(os.path.join(pdir, key)) if os.path.isdir(os.path.join(pdir, key)) else [])
                     if n.endswith(".mp4")]
                old.append({"key": key, "name": "", "plays": plays, "score": 0,
                            "id": di.get("story_ids", {}).get(key), "at": di.get("story_at", {}).get(key, day)})
                seen += plays
            di["seen"] = seen
        elif set(clips) <= set(di.get("seen", [])):
            return old
        done = [g for g in old if g.get("at")]
        again = {n for g in old if not g.get("at") for n in g["plays"]}
        pool = {n: c for n, c in clips.items() if n in again or n not in di.get("seen", [])}
        if not done:
            pool = clips
        new = plan_stories(p, pool, int(s["DAY_STORY_MAX"]) - len(done), int(s["PLAYER_STORY_PLAYS"]))
        keys = {g["key"] for g in done}
        for g in new:
            while g["key"] in keys:
                g["key"] += "_b"
            keys.add(g["key"])
        di["seen"], di["stories"] = sorted(set(di.get("seen", [])) | set(clips)), done + new
        return di["stories"]
    return update(p, plan) if save else plan(load(p))


def build_player_story(cfg, d, plays, wd):
    """Each play as a play Story (framed on the player, label, slow replay), joined into one Story."""
    out = os.path.join(wd, "story_0.mp4")
    mark = os.path.join(wd, "plays.json")
    want = [f"{os.path.basename(c)}:{os.path.getsize(c)}" for c in plays]
    if os.path.exists(out) and locks.read_json(mark, []) == want:
        return out                                      # built before (a retry, or the preview)
    shutil.rmtree(wd, ignore_errors=True); os.makedirs(wd)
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
        if segs and total + sd > 58:                    # Instagram Stories: 60 s at most
            break
        segs.append(seg); total += sd
    tmp = os.path.join(wd, "joined.mp4")
    if len(segs) == 1:
        os.replace(segs[0], tmp)
    else:
        lst = os.path.join(wd, "list.txt")
        open(lst, "w").write("".join(f"file '{x}'\n" for x in segs))
        ig.ff(cfg, "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", "-movflags", "+faststart", tmp)
    os.replace(tmp, out)
    json.dump(want, open(mark, "w"))
    for x in segs:
        os.path.exists(x) and os.remove(x)
    return out


def recent_days(idx, s):
    oldest = (dt.date.today() - dt.timedelta(days=int(s["DAY_STORY_DAYS"]) - 1)).isoformat()
    days = {v["day"] for v in idx["videos"].values()} | set(idx["days"])
    return sorted((x for x in days if x >= oldest), reverse=True)


def _kinds(g):
    return ", ".join(n.rsplit("_", 1)[1][:-4] for n in g["plays"])


def cmd_post_stories(cfg, preview=False, now=False):
    p, s = paths(cfg), settings(cfg)
    d = ig.dirs(cfg)
    if not preview and not (cfg["IG_USER_ID"] and cfg["IG_ACCESS_TOKEN"]):
        sys.exit(f"Set IG_USER_ID and IG_ACCESS_TOKEN in {ig.CONFIG_FILE}")
    if not preview and ig.is_paused(d):
        return
    wait = 3600 if preview or now else 0
    try:
        with locks.hold("story", "Game-day Stories", wait, lambda m: log(p, m)):
            ok = _post_stories(cfg, p, s, d, preview, now)
    except locks.Busy as e:
        log(p, f"Game-day Stories: {e} is already on it.")
        sys.exit(locks.BUSY)
    if not ok:
        sys.exit(1)


def _post_stories(cfg, p, s, d, preview, now):
    root = os.path.join(d["work"], "_player_stories")
    path = lambda day, g: os.path.join(root, day, re.sub(r"[^\w.-]", "_", g["key"]))
    ok, any_due = True, False
    for day in recent_days(load(p), s):                 # newest game day first
        stories = day_stories(p, day, s)
        if stories is None:
            log(p, f"Game-day Stories {day}: best plays are still being cut; they post right after."); continue
        todo = [g for g in stories if not g.get("at") and g.get("fails", 0) < 3]
        if not todo:
            continue
        any_due = True
        names = {n: c[0] for n, c in day_clips(p, load(p), day).items()}
        if preview:
            g = todo[0]
            out = build_player_story(cfg, d, [names[n] for n in g["plays"] if n in names], path(day, g))
            print(f"{len(stories)} Stories for {day}, {len(todo)} still to post, all at once:")
            for i, x in enumerate(stories, 1):
                print(f"  {i}. {x['name'] or x['key']}: {_kinds(x)}{'  (posted)' if x.get('at') else ''}")
            print(f"First one, {g['name'] or g['key']}: {out}")
            return True

        # build everything first: this is the slow part and Instagram stays free for Reels
        log(p, f"Game-day Stories {day}: building {len(todo)} (of {len(stories)}), then posting them together")
        ready = []
        for g in todo:
            try:
                plays = [names[n] for n in g["plays"] if n in names]
                if not plays:
                    raise RuntimeError("its clips were deleted")
                ready.append((g, build_player_story(cfg, d, plays, path(day, g))))
            except Exception as e:
                ok = False
                _story_failed(p, day, g, "build", e)
        lo, hi = (int(x) for x in s["DAY_STORY_HOURS"].split("-"))
        if not now and not lo <= dt.datetime.now().hour < hi:
            log(p, f"   {len(ready)} Stories are ready; they go up at {lo}:00 (DAY_STORY_HOURS={s['DAY_STORY_HOURS']})")
            return ok
        for i, (g, story) in enumerate(ready):
            if ig.is_paused(d):
                return False
            try:
                with locks.hold("ig", "Posting a game-day Story", ig.LOCK_WAIT, lambda m: log(p, m)):
                    sid, _ = ig.publish_story(cfg, story)
            except locks.Busy as e:
                log(p, f"   gave up waiting for {e}; the rest try again in a few minutes"); return False
            except Exception as e:
                ok = False
                _story_failed(p, day, g, "post", e)
                ig.on_fail(d, e)
                continue

            def mark(idx):
                di, at = idx["days"][day], dt.datetime.now().isoformat(timespec="seconds")
                for x in di["stories"]:
                    if x["key"] == g["key"]:
                        x.update(at=at, id=sid)
                di.setdefault("story_at", {})[g["key"]] = at
            update(p, mark)
            shutil.rmtree(os.path.dirname(story), ignore_errors=True)
            log(p, f"   {i + 1}/{len(ready)} posted: {g['name'] or g['key']} ({_kinds(g)})  id {sid}")
            if i < len(ready) - 1:
                time.sleep(STORY_PAUSE)                 # a Reel that is waiting gets its turn here
    if not any_due and ok:
        (print if preview else lambda m: log(p, m))("Game-day Stories: nothing waiting.")
    for x in os.listdir(root) if os.path.isdir(root) else []:
        if x not in recent_days(load(p), s):
            shutil.rmtree(os.path.join(root, x), ignore_errors=True)
    return ok


STORY_PAUSE = 8


def _story_failed(p, day, g, what, e):
    log(p, f"   {g['name'] or g['key']}: {what} FAILED: {e}")
    ig.logutil.error(os.path.dirname(p["log"]), "game-day Story", e, {"day": day, "story": g["key"], "plays": _kinds(g)})
    log(p, "      full details: logs/errors.log")
    if what == "post" and not ig._media_error(e):       # access / rate limit problems are not this Story's fault
        return

    def count(idx):
        for x in idx["days"][day]["stories"]:
            if x["key"] == g["key"]:
                x["fails"] = x.get("fails", 0) + 1
    update(p, count)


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
    for day in sorted(recent_days(idx, settings(cfg))):
        st = day_stories(p, day, settings(cfg), save=False)
        if st is None:
            print(f"  Stories {day}: best plays still being cut"); continue
        print(f"  Stories {day}: {sum(1 for g in st if g.get('at'))} posted of {len(st)}")
        for i, g in enumerate(st, 1):
            print(f"     {i}. {g['name'] or g['key']}: {_kinds(g)}  " + (
                f"(posted {g['at'][11:16]})" if g.get("at") else "(gave up after 3 tries)" if g.get("fails", 0) >= 3 else "(waiting)"))
    for name in ("detect", "story", "ig", "carousel", "yt", "ytvideo"):
        try:
            locks.acquire(name, "status").close(); os.remove(locks.path(name) + ".who")
        except locks.Busy as e:
            print(f"  Running now: {e}")
        except OSError:
            pass


def main():
    cfg = ig.load_config()
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "process":
        cmd_process(cfg)
    elif cmd in ("post-story", "preview-story"):
        cmd_post_stories(cfg, preview=cmd == "preview-story", now="--now" in sys.argv)
    elif cmd == "status":
        cmd_status(cfg)
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
