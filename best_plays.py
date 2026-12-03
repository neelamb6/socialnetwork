#!/usr/bin/env python3
"""
best_plays.py - find the best single plays (smash, block, dive, saved dig) in the full
game videos in inputs/ and cut each one into a short clip for Instagram Stories.

  inputs/IMG_1234.MOV  ->  outputs/plays/inprogress/IMG_1234_play_03_smash.mp4  (+ .jpg preview)

Then post them with:   python3 ig_reels.py post-play       (one Story per run)
Delete any clip (and its .jpg) in plays/inprogress you don't like before it posts.

How it finds plays (all local, free):
  1. Fast motion scan of the whole video (small grayscale frames) -> busiest moments.
  2. Body-pose model (YOLO11-pose, same one the carousel uses) on those moments only:
       smash  : hitting arm high above the head, off the ground, at the net
       block  : both hands up above the head, off the ground, at the net
       dive   : body laid out with the hips down on the sand
       dig    : very low stance, arms together in front (forearm pass)
     "At the net" = 2+ players behind the hitter, so SERVES (back line, nobody behind) and
     people standing next to the camera are never picked. Standing sets/free balls are ignored.
  3. Dives and digs only count when a teammate plays the ball next (ball saved, rally goes on).
  4. Best plays first, at least PLAY_GAP seconds apart; weak or tiny far-away players skipped.

Usage
  python3 best_plays.py                 # all new videos in inputs/
  python3 best_plays.py IMG_1234.MOV    # one video (path or name in inputs/)
  python3 best_plays.py --list          # only print what it would cut
  python3 best_plays.py --force         # redo videos already scanned
Settings (env or ig_config.env): PLAYS_PER_VIDEO=8  PLAY_MIN_SCORE=1.6  PLAY_PRE=3.0  PLAY_POST=2.5
  PLAY_NEED_SAVE=0   keep dives/digs even when the ball wasn't saved
"""
import json, os, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ig_reels as ig

SET = {"PLAYS_PER_VIDEO": "8", "PLAY_MIN_SCORE": "1.6", "PLAY_PRE": "3.0", "PLAY_POST": "2.5",
       "PLAY_GAP": "6", "PLAY_CANDIDATES": "60", "PLAY_NEED_SAVE": "1", "INPUTS_DIR": ""}
RULES = 2          # bump when the play rules change: old videos are re-scored from the pose cache
VIDEO_EXT = (".mov", ".mp4", ".m4v", ".mkv", ".avi")


def settings(cfg):
    s = dict(SET)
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
    out = cfg["OUTPUTS_DIR"]
    s["INPUTS_DIR"] = s["INPUTS_DIR"] or os.environ.get("INPUT_DIR") or \
        os.path.join(os.path.dirname(out.rstrip("/")), "inputs")
    return s


def say(msg):
    print(f"{time.strftime('%H:%M:%S')}  {msg}", flush=True)


# ------------------------------------------------------------ pass 1: motion scan
def motion_candidates(cfg, video, dur, n, gap):
    """Busiest local-movement moments (jumps, dives, sprints). Camera shake is ignored."""
    import numpy as np
    W, H, fps = 192, 108, 5
    p = subprocess.Popen([cfg["FFMPEG"], "-v", "error", "-i", video, "-an", "-vf",
                          f"fps={fps},scale={W}:{H},format=gray", "-f", "rawvideo", "-"],
                         stdout=subprocess.PIPE)
    prev, sc = None, []
    gy, gx = 6, 8
    while True:
        b = p.stdout.read(W * H)
        if len(b) < W * H:
            break
        f = np.frombuffer(b, np.uint8).astype(np.float32)
        f = f.reshape(H, W)
        if prev is None:
            sc.append(0.0)
        else:
            dlt = np.abs(f - prev)[H // 4:]                      # skip the sky / far background
            cells = dlt[: (dlt.shape[0] // gy) * gy, : (W // gx) * gx]
            cells = cells.reshape(gy, cells.shape[0] // gy, gx, W // gx).mean(axis=(1, 3))
            med = float(np.median(cells))
            sc.append(0.0 if med > 6 else float(cells.max() - med))   # med>6 = whole picture moving
        prev = f
    p.wait()
    s = np.array(sc)
    if len(s) < 10:
        return []
    k = np.ones(3) / 3
    s = np.convolve(s, k, mode="same")
    order = np.argsort(-s)
    picks = []
    for i in order:
        t = i / fps
        if s[i] <= 0 or t < 2 or t > dur - 2:
            continue
        if all(abs(t - u) >= gap * 0.6 for u in picks):
            picks.append(t)
        if len(picks) >= n:
            break
    return sorted(picks)


# ------------------------------------------------------------ pass 2: body pose
def _people(r, H):
    """Per detected player: box, key body measurements."""
    import numpy as np
    out = []
    if r.keypoints is None or r.boxes is None:
        return out
    for k, b in zip(r.keypoints.data.cpu().numpy(), r.boxes.xyxy.cpu().numpy()):
        c, x, y = k[:, 2], k[:, 0], k[:, 1]
        if min(c[5], c[6], c[11], c[12]) < 0.4:
            continue
        sh = np.array([(x[5] + x[6]) / 2, (y[5] + y[6]) / 2])
        hp = np.array([(x[11] + x[12]) / 2, (y[11] + y[12]) / 2])
        torso = float(np.linalg.norm(sh - hp)) + 1e-6
        wr = [(x[i], y[i]) for i in (9, 10) if c[i] > 0.4]
        an = [y[i] for i in (15, 16) if c[i] > 0.4]
        kn = [y[i] for i in (13, 14) if c[i] > 0.4]
        out.append({k_: (float(v_) if not isinstance(v_, list) else v_) for k_, v_ in {
            "box": [float(v) for v in b], "torso": torso,
            "arm": max(0.0, (sh[1] - min(w[1] for w in wr)) / torso) if wr else 0.0,
            "ang": float(np.degrees(np.arctan2(abs(sh[0] - hp[0]), abs(hp[1] - sh[1]) + 1e-6))),
            "hip_feet": (max(an) - hp[1]) / torso if an else 2.0,
            "hip_knee": (max(kn) - hp[1]) / torso if kn else 1.0,
            "wr_gap": (abs(wr[0][0] - wr[1][0]) + abs(wr[0][1] - wr[1][1])) / torso if len(wr) == 2 else 9.0,
            "wr_y": (sum(w[1] for w in wr) / len(wr) - sh[1]) / torso if wr else 0.0,
            "feet": float(b[3]), "cx": float((b[0] + b[2]) / 2), "h": float(b[3] - b[1]),
        }.items()})
    return out


def _same(p, q):
    """Same player in a nearby frame: close position and similar size."""
    return abs(p["cx"] - q["cx"]) < 0.5 * max(p["h"], q["h"]) and 0.75 < q["h"] / p["h"] < 1.33


def _match(p, ppl):
    """Closest detection of the same player in another frame (or None)."""
    best = None
    for q in ppl:
        if _same(p, q):
            d = abs(p["cx"] - q["cx"]) + abs(p["feet"] - q["feet"])
            if best is None or d < best[0]:
                best = (d, q)
    return best[1] if best else None


def score_window(frames, W, H):
    """frames: [(t, [people])]. Returns the best play in this window or None.

    Only four kinds count:
      smash : hitting arm high above the head, off the ground, AT THE NET
      block : both hands up together above the head, off the ground, AT THE NET
      dive  : body laid out with the hips down on the sand (feet visible)
      dig   : very low stance, forearms together (must be followed by a team touch - checked later)
    "At the net" = at least 2 players behind the hitter (closer to the camera). A server stands
    at the back line with nobody behind, so serves - and players standing next to the camera -
    never count. Standing overhead touches (sets, free balls, catching the ball) are ignored.
    """
    best = None
    for i, (t, ppl) in enumerate(frames):
        for p in ppl:
            if p["h"] < 0.15 * H:                           # far-away dot of a player
                continue
            if p["feet"] > 0.96 * H or p["box"][0] < 2 or p["box"][2] > W - 2:
                continue                                    # cut off by the frame edge: can't judge
            size = min(1.0, p["h"] / (0.30 * H)) ** 0.7     # near-side players count most
            kind, s = None, 0.0
            bw = p["box"][2] - p["box"][0]
            legs = p["hip_feet"] < 1.99                     # ankles were found
            if legs and p["hip_feet"] < 0.7 and (p["ang"] > 55 or (bw > 1.0 * p["h"] and p["ang"] > 35)):
                kind, s = "dive", 3.0                       # hips at ankle height = down on the sand
                size = min(1.0, bw / (0.30 * H)) ** 0.7     # laid-out body: judge size by its length
            elif p["arm"] >= 1.0:
                # airborne: feet higher now than 0.3-0.8 s before/after
                lift = 0.0
                for j in range(max(0, i - 5), min(len(frames), i + 6)):
                    if j != i:
                        q = _match(p, frames[j][1])
                        if q:
                            lift = max(lift, (q["feet"] - p["feet"]) / p["h"])
                behind = sum(1 for q in ppl if q is not p and q["h"] >= 0.10 * H
                             and q["feet"] > p["feet"] + 0.03 * H)
                at_net = behind >= 2 and p["h"] <= 0.5 * H
                if lift > 0.10 and at_net:
                    both_up = p["wr_gap"] < 1.0 and p["wr_y"] < -0.7
                    kind = "block" if both_up else "smash"
                    s = min(p["arm"], 2.2) * (1.0 + 4.0 * min(lift, 0.35))
            elif legs and p["hip_knee"] < 0.55 and p["hip_feet"] < 1.15 and p["wr_gap"] < 0.6 and p["wr_y"] > 0.6:
                low = max(0.0, 1.15 - p["hip_feet"])
                kind, s = "dig", 2.0 + 2.0 * low            # deep low forearm pass = great receive
            if kind and s * size > (best["score"] if best else 0):
                best = {"t": round(t, 2), "kind": kind, "score": round(float(s * size), 3),
                        "box": [float(v) for v in (p["box"][0] / W, p["box"][1] / H, p["box"][2] / W, p["box"][3] / H)]}
    return best


def team_touch_after(cfg, video, play, W=1280, H=720, fps=6):
    """After a dig/dive: did someone else play the ball next (set, pass or hit) within ~2 s?
    That means the ball was saved and the rally went on."""
    import numpy as np
    m = ig.pose_model()
    st = play["t"] + 0.3
    p = subprocess.Popen([cfg["FFMPEG"], "-v", "error", "-ss", f"{st:.2f}", "-t", "2.2", "-i", video, "-an",
                          "-vf", f"fps={fps},scale={W}:{H}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    bx = play["box"]
    me_x, me_h = (bx[0] + bx[2]) / 2 * W, (bx[3] - bx[1]) * H
    found = False
    while not found:
        b = p.stdout.read(W * H * 3)
        if len(b) < W * H * 3:
            break
        r = m(np.frombuffer(b, np.uint8).reshape(H, W, 3), verbose=False, imgsz=1280)[0]
        for q in _people(r, H):
            if q["h"] < 0.12 * H or abs(q["cx"] - me_x) < 0.6 * max(me_h, q["h"]):
                continue                                    # too far away, or the same player
            overhead = q["arm"] >= 0.8                      # set / attack
            forearm = q["wr_gap"] < 0.6 and q["wr_y"] > 0.4 and q["hip_knee"] < 0.75
            if overhead or forearm:
                found = True
                break
    p.stdout.close(); p.wait()                              # closing the pipe stops ffmpeg
    return found


def pose_plays(cfg, video, cands, w, h):
    import numpy as np
    m = ig.pose_model()
    if m is None:
        sys.exit("Needs the free pose detector once:  python3 -m pip install --user ultralytics")
    W, H, fps, half = 1280, 720, 6, 1.5
    plays = []
    for n, c in enumerate(cands, 1):
        st = max(0.0, c - half)
        p = subprocess.Popen([cfg["FFMPEG"], "-v", "error", "-ss", f"{st:.2f}", "-t", f"{2 * half:.2f}",
                              "-i", video, "-an", "-vf", f"fps={fps},scale={W}:{H}", "-f", "rawvideo",
                              "-pix_fmt", "bgr24", "-"], stdout=subprocess.PIPE)
        frames, k = [], 0
        while True:
            b = p.stdout.read(W * H * 3)
            if len(b) < W * H * 3:
                break
            r = m(np.frombuffer(b, np.uint8).reshape(H, W, 3), verbose=False, imgsz=1280)[0]
            frames.append((st + k / fps, _people(r, H)))
            k += 1
        p.wait()
        plays.append(frames)
        if n % 10 == 0:
            say(f"   checked {n}/{len(cands)} moments")
    return plays


# ------------------------------------------------------------ cutting
def color_tags(cfg, path):
    import re
    r = subprocess.run([cfg["FFMPEG"], "-hide_banner", "-i", path], capture_output=True)
    m = re.search(r"yuv420p(?:10le)?\((?:tv|pc), (\w+)/(\w+)/([\w-]+)", r.stderr.decode(errors="ignore"))
    return ["-colorspace", m[1], "-color_primaries", m[2], "-color_trc", m[3], "-color_range", "tv"] if m else []


def cut(cfg, s, video, play, out):
    pre, post = float(s["PLAY_PRE"]), float(s["PLAY_POST"])
    if play["kind"] == "dig":
        pre, post = pre - 0.5, post + 0.5                  # show where the hard ball came from... and the save
    st = max(0.0, play["t"] - pre)
    ig.ff(cfg, "-ss", f"{st:.2f}", "-i", video, "-t", f"{pre + post:.2f}", "-map", "0:v:0", "-map", "0:a:0?",
          "-c:v", "libx264", "-preset", "slow", "-crf", "16", "-pix_fmt", "yuv420p", *color_tags(cfg, video),
          "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out)
    ig.ff(cfg, "-ss", f"{min(play['t'] - st, pre):.2f}", "-i", out, "-frames:v", "1", "-vf", "scale=640:-2",
          "-q:v", "3", os.path.splitext(out)[0] + ".jpg")
    meta = dict(play, source=os.path.basename(video), start=round(st, 2), moment=round(play["t"] - st, 2))
    json.dump(meta, open(os.path.splitext(out)[0] + ".json", "w"), indent=2)


# ------------------------------------------------------------ main
def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    only_list, force = "--list" in sys.argv, "--force" in sys.argv
    cfg = ig.load_config()
    s = settings(cfg)
    base = os.path.join(cfg["OUTPUTS_DIR"], "plays")
    outdir = os.path.join(base, "inprogress")
    os.makedirs(outdir, exist_ok=True); os.makedirs(os.path.join(base, "posted"), exist_ok=True)
    done_p = os.path.join(base, ".scanned.json")
    done = json.load(open(done_p)) if os.path.exists(done_p) else {}

    if args:
        vids = [a if os.path.exists(a) else os.path.join(s["INPUTS_DIR"], a) for a in args]
    else:
        vids = sorted((os.path.join(s["INPUTS_DIR"], n) for n in os.listdir(s["INPUTS_DIR"])
                       if n.lower().endswith(VIDEO_EXT) and not n.startswith(".")), key=os.path.getmtime)
    vids = [v for v in vids if os.path.exists(v)]
    if not vids:
        say(f"No videos in {s['INPUTS_DIR']}"); return

    for v in vids:
        name = os.path.splitext(os.path.basename(v))[0]
        key = f"{os.path.basename(v)}:{os.path.getsize(v)}"
        if isinstance(done.get(key), dict) and done[key].get("v") == RULES and not force and not only_list:
            say(f"-- {name}: already scanned ({done[key]['plays']} plays). --force to redo"); continue
        dur, w, h = ig.probe(cfg, v)
        say(f"== {name}  ({dur / 60:.1f} min)  motion scan...")
        cache_p = os.path.join(base, ".pose_cache.json")
        cache = json.load(open(cache_p)) if os.path.exists(cache_p) else {}
        if key in cache and not force:
            windows = cache[key]
        else:
            cands = motion_candidates(cfg, v, dur, int(s["PLAY_CANDIDATES"]), float(s["PLAY_GAP"]))
            say(f"   {len(cands)} busy moments -> checking body poses")
            windows = pose_plays(cfg, v, cands, w, h)
            cache[key] = windows
            json.dump(cache, open(cache_p, "w"))
        plays = [b for b in (score_window(f, 1280, 720) for f in windows) if b]
        plays.sort(key=lambda p: -p["score"])
        save_p = os.path.join(base, ".save_cache.json")
        saves = json.load(open(save_p)) if os.path.exists(save_p) else {}
        keep = []
        for p in plays:
            if p["score"] < float(s["PLAY_MIN_SCORE"]):
                continue
            if not all(abs(p["t"] - q["t"]) >= float(s["PLAY_GAP"]) for q in keep):
                continue
            if p["kind"] in ("dig", "dive") and s["PLAY_NEED_SAVE"] != "0":
                ck = f"{key}@{p['t']}"
                if ck not in saves:
                    saves[ck] = team_touch_after(cfg, v, p)
                    json.dump(saves, open(save_p, "w"))
                if not saves[ck]:
                    say(f"   skip {p['kind']} at {p['t']:.1f}s: ball not kept alive")
                    continue
            keep.append(p)
            if len(keep) >= int(s["PLAYS_PER_VIDEO"]):
                break
        keep.sort(key=lambda p: p["t"])
        if not keep:
            say("   no strong plays found")
        if not only_list:                                  # re-scan: replace this video's old, unposted clips
            for f in os.listdir(outdir):
                if f.startswith(name + "_play_") and f.endswith((".mp4", ".jpg", ".json")):
                    os.remove(os.path.join(outdir, f))
        for i, p in enumerate(keep, 1):
            out = os.path.join(outdir, f"{name}_play_{i:02d}_{p['kind']}.mp4")
            mm, ss = divmod(p["t"], 60)
            say(f"   {i:2d}. {p['kind']:5s} at {int(mm)}:{ss:04.1f}  score {p['score']:.2f}"
                + ("" if only_list else f"  -> {os.path.basename(out)}"))
            if not only_list:
                cut(cfg, s, v, p, out)
        if not only_list:
            done[key] = {"plays": len(keep), "v": RULES}
            json.dump(done, open(done_p, "w"), indent=2)
    if not only_list:
        say(f"Clips in {outdir}  (delete any you don't like, then: python3 ig_reels.py post-play)")


if __name__ == "__main__":
    main()
