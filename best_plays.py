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
     Smashes and blocks: the ball is followed around the hit (YOLO11 sports-ball detector).
       smash -> the player must be in the air AND the ball must be seen leaving the hand fast;
       block -> a fast ball must touch the hands. Standing swings, tips, sets and hits where
       the ball was not clearly seen are basic hits: dropped.
  4. Ranked by jump + reach + ball speed; the best PLAYS_PER_VIDEO, at least PLAY_GAP seconds
     apart (at most 2 digs per video). Fewer good plays = fewer clips.

Usage
  python3 best_plays.py                 # all new videos in inputs/
  python3 best_plays.py IMG_1234.MOV    # one video (path or name in inputs/)
  python3 best_plays.py --list          # only print what it would cut
  python3 best_plays.py --force         # redo videos already scanned
Settings (env or ig_config.env): PLAYS_PER_VIDEO=6  PLAY_MIN_SCORE=2.0  PLAY_DIG_MIN=2.4  PLAY_PRE=3.0  PLAY_POST=2.5
  PLAY_NEED_SAVE=0   keep dives/digs even when the ball wasn't saved
  PLAY_NEED_CONTACT=0  skip the ball-contact check on smashes/blocks (faster)
  PLAY_SHAPE=vertical  clips are cut upright (1080x1920) around the player and follow them through the play,
                     with the ball in the picture at the hit. Player and ball too far apart = wider view
                     with blurred bars.
                     landscape = the whole picture. The landscape original of each clip is kept in
                     outputs/plays/.wide/ (Stories, player sorting and animated videos are made from it)
  PLAY_WORKERS=auto  videos scanned at the same time: up to 4, fewer if the machine has under 8 CPU
                     threads or little free memory. A number = exactly that many (1 = one by one)
  PLAY_GROUPS=0      don't sort the clips into per-player folders (plays/players/)
"""
import json, os, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ig_reels as ig

SET = {"PLAYS_PER_VIDEO": "6", "PLAY_MIN_SCORE": "2.0", "PLAY_DIG_MIN": "2.4", "PLAY_PRE": "3.0", "PLAY_POST": "2.5",
       "PLAY_GAP": "6", "PLAY_CANDIDATES": "auto", "PLAY_NEED_SAVE": "1", "PLAY_NEED_CONTACT": "1",
       "PLAY_GROUPS": "1", "PLAYER_MATCH": "0.18", "PLAYERS_MAX": "18", "PLAY_WORKERS": "auto", "PLAY_SHAPE": "vertical", "INPUTS_DIR": ""}
SMASH_SPEED = 10.0   # ball speed (torso lengths / s) that counts as an attack (soft sets ~2-5, smashes 12+)
SET_SPEED = 4.5      # slower than this off the hand = a set, not a hit
RULES = 6          # bump when the play rules change: old videos are re-scored from the pose cache
FRAME = 4          # bump when the upright cut changes: existing clips are made again from .wide/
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


_TAG = ""                                               # "[IMG_1234] " when videos run in parallel


def say(msg):
    print(f"{time.strftime('%H:%M:%S')}  {_TAG}{msg}", flush=True)


# ------------------------------------------------------------ shared json files (safe in parallel)
def jload(path):
    try:
        return json.load(open(path))
    except Exception:
        return {}


def jset(path, items, indent=None):
    """merge items into a json file under a lock, so parallel videos never lose each other's data."""
    import fcntl
    with open(path + ".lock", "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        d = jload(path)
        d.update(items)
        tmp = f"{path}.{os.getpid()}.tmp"
        json.dump(d, open(tmp, "w"), indent=indent)
        os.replace(tmp, path)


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


def _same_body(p, q):
    """Same player for jump measuring: close by and the same torso length (arms up/down
    changes the box height, the torso stays the same)."""
    r = q["torso"] / p["torso"]
    return abs(p["cx"] - q["cx"]) < 0.5 * max(p["h"], q["h"]) and 0.75 < r < 1.33


def _match(p, ppl, same=_same):
    """Closest detection of the same player in another frame (or None)."""
    best = None
    for q in ppl:
        if same(p, q):
            d = abs(p["cx"] - q["cx"]) + abs(p["feet"] - q["feet"])
            if best is None or d < best[0]:
                best = (d, q)
    return best[1] if best else None


def _full_body(p):
    """Whole player visible: ankles found and the box is as tall as a standing body.
    Someone half hidden behind another player has a box ending at the waist."""
    return p["hip_feet"] < 1.99 and p["h"] >= 2.6 * p["torso"]


def _tracks(frames):
    """Follow every player frame to frame (small steps are reliable, big jumps between
    far-apart frames are not). Returns per frame {person index: track id} and the camera's
    vertical drift per frame (phone moving/tilting), measured from all matched players."""
    import math
    ids, cam, nxt = [], [0.0], 0
    prev = None
    for k, (_, ppl) in enumerate(frames):
        cur = {}
        if prev is not None:
            pairs = []
            for a_, p in enumerate(frames[k - 1][1]):
                for b_, q in enumerate(ppl):
                    c = (abs(p["cx"] - q["cx"]) + abs(p["feet"] - q["feet"])) / max(p["h"], q["h"]) \
                        + 1.5 * abs(math.log(q["torso"] / p["torso"]))
                    if c < 1.1:
                        pairs.append((c, a_, b_))
            pairs.sort()
            used_a, used_b, dy = set(), set(), []
            for c, a_, b_ in pairs:
                if a_ in used_a or b_ in used_b:
                    continue
                used_a.add(a_); used_b.add(b_)
                cur[b_] = prev[a_]
                dy.append(ppl[b_]["feet"] - frames[k - 1][1][a_]["feet"])
            dy.sort()
            cam.append(cam[-1] + (dy[len(dy) // 2] if len(dy) >= 3 else 0.0))
        for b_ in range(len(ppl)):
            if b_ not in cur:
                cur[b_] = nxt; nxt += 1
        ids.append(cur)
        prev = cur
    return ids, cam


def _lift(frames, i, p, trk):
    """How far the player's feet are off the ground at frame i, in standing heights.
    A jump goes up AND comes down: the feet must be lower both before and after (within
    0.9 s). Walking toward the net also moves the feet up the picture but never back down."""
    if not _full_body(p):
        return 0.0, 0.0
    ids, cam = trk
    me = ids[i][frames[i][1].index(p)]
    here = p["feet"] - cam[i]
    stand = 3.3 * p["torso"]
    side = {True: [], False: []}
    for j in range(max(0, i - 5), min(len(frames), i + 6)):
        if j == i:
            continue
        for k, q in enumerate(frames[j][1]):
            if ids[j][k] == me and _full_body(q):
                side[j < i].append((q["feet"] - cam[j]) - here)
    run_in = max(side[True] or [0.0]) / stand           # moved up the picture = ran in toward the net
    if side[True] and side[False]:
        return min(max(side[True]), max(side[False])) / stand, run_in
    one = max(side[True] or side[False] or [0.0]) / stand
    # jump at the edge of the checked moment: only one side seen. Count it only when the
    # rise is big (walking toward the net moves the feet much less)
    return (one if one >= 0.25 else 0.0), run_in


def score_window(frames, W, H):
    """frames: [(t, [people])]. Returns the best play of each kind in this window (list).

    Only four kinds count:
      smash : hitting arm high above the head, off the ground, AT THE NET
      block : both hands up together above the head, off the ground, AT THE NET
      dive  : body laid out with the hips down on the sand (feet visible)
      dig   : very low stance, forearms together (must be followed by a team touch - checked later)
    "At the net" = at least 2 players behind the hitter (closer to the camera). A server stands
    at the back line with nobody behind, so serves - and players standing next to the camera -
    never count. Standing overhead touches (sets, free balls, catching the ball) are ignored.
    """
    best = {}
    trk = _tracks(frames)
    for i, (t, ppl) in enumerate(frames):
        for p in ppl:
            if p["h"] < 0.15 * H:                           # far-away dot of a player
                continue
            if p["feet"] > 0.96 * H or p["box"][0] < 2 or p["box"][2] > W - 2:
                continue                                    # cut off by the frame edge: can't judge
            size = min(1.0, p["h"] / (0.30 * H)) ** 0.7     # near-side players count most
            kind, s, need_ball = None, 0.0, False
            bw = p["box"][2] - p["box"][0]
            legs = p["hip_feet"] < 1.99                     # ankles were found
            if legs and p["hip_feet"] < 0.7 and (p["ang"] > 55 or (bw > 1.0 * p["h"] and p["ang"] > 35)):
                kind, s = "dive", 3.0                       # hips at ankle height = down on the sand
                size = min(1.0, bw / (0.30 * H)) ** 0.7     # laid-out body: judge size by its length
            elif p["arm"] >= 0.85:
                # airborne: feet higher now than 0.3-0.8 s before/after
                lift, run_in = _lift(frames, i, p, trk)
                behind = sum(1 for q in ppl if q is not p and q["h"] >= 0.10 * H
                             and q["feet"] > p["feet"] + 0.03 * H)
                at_net = behind >= 2 and p["h"] <= 0.5 * H
                # a jump at the net, or a hard hit at the net straight after running in
                # (arm fully stretched). A raised hand while walking/standing doesn't count.
                attack = lift > 0.10 or (p["arm"] >= 1.15 and run_in >= 0.15)
                if attack and at_net:
                    both_up = p["wr_gap"] < 0.7 and p["wr_y"] < -0.9   # both hands high, side by side
                    kind = "block" if both_up else "smash"
                    # every jump at the net passes; higher jump / reach ranks first.
                    # No size penalty: all net players are about the same distance away.
                    s = 2.0 + min(max(lift, run_in / 2), 0.4) / 0.4 + 0.5 * min(max(p["arm"] - 0.85, 0.0), 0.6) / 0.6
                    size = 1.0
                elif at_net and p["arm"] >= 1.0:
                    # standing / small-hop hit at the net: only kept if the ball check
                    # sees a hard hit (or a block of one) - never on the pose alone
                    both_up = p["wr_gap"] < 0.7 and p["wr_y"] < -0.9
                    kind, s, size = ("block" if both_up else "smash"), 1.7 + 0.3 * min(p["arm"] - 1.0, 0.5) / 0.5, 1.0
                    need_ball = True
            elif legs and p["hip_knee"] < 0.55 and p["hip_feet"] < 1.15 and p["wr_gap"] < 0.6 and p["wr_y"] > 0.6:
                low = max(0.0, 1.15 - p["hip_feet"])
                kind, s = "dig", 2.0 + 2.0 * low            # deep low forearm pass = great receive
            if kind and s * size > (best[kind]["score"] if kind in best else 0):
                best[kind] = {"t": round(t, 2), "kind": kind, "score": round(float(s * size), 3), "need_ball": need_ball,
                              "box": [float(v) for v in (p["box"][0] / W, p["box"][1] / H,
                                                         p["box"][2] / W, p["box"][3] / H)]}
    out = list(best.values())                               # smash and block = same moment: keep one
    if "smash" in best and "block" in best and abs(best["smash"]["t"] - best["block"]["t"]) < 1.0:
        out.remove(min(best["smash"], best["block"], key=lambda b: b["score"]))
    return out


_BALL = None


def ball_model():
    """Free local object detector (YOLO11, 'sports ball' class) used to see the ball."""
    global _BALL
    if _BALL is None:
        from ultralytics import YOLO
        cwd = os.getcwd()
        os.chdir(HERE)                                  # model file (~19 MB) downloads next to the script once
        try:
            _BALL = YOLO(ig.yolo_model("yolo11s.pt"))
        finally:
            os.chdir(cwd)
    return _BALL


def ball_contact(cfg, video, play, fps=12, half=0.8):
    """Watch the ball around a smash/block moment. Returns (kind or None, info).

    contact = the ball passes within reach of the player's hands while they are above the head
    smash   = after contact the ball flies off fast (a hit, not a set)
    block   = the ball came in fast (an attack) and the player's hands stopped/turned it
    A slow ball in and out is a set / tip / free ball -> None.
    Speeds are in the player's torso lengths per second, so near and far players compare."""
    import math
    import numpy as np
    det, pm = ball_model(), ig.pose_model()
    W, H = 1920, 1080
    st = max(0.0, play["t"] - half)
    pr = subprocess.Popen([cfg["FFMPEG"], "-v", "error", "-ss", f"{st:.2f}", "-t", f"{2 * half:.2f}", "-i", video,
                           "-an", "-vf", f"fps={fps},scale={W}:{H}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    bx = play["box"]
    tx, ty = (bx[0] + bx[2]) / 2 * W, (bx[1] + bx[3]) / 2 * H        # where the player is
    frames = []
    while True:
        b = pr.stdout.read(W * H * 3)
        if len(b) < W * H * 3:
            break
        img = np.frombuffer(b, np.uint8).reshape(H, W, 3)
        r = det(img, verbose=False, imgsz=1920, classes=[32], conf=0.12)[0]
        balls = [(float(x), float(y), float(c)) for (x, y, _, _), c in
                 zip(r.boxes.xywh.cpu().numpy(), r.boxes.conf.cpu().numpy())]
        rp = pm(img, verbose=False, imgsz=1280)[0]
        me = None
        if rp.keypoints is not None:
            for k in rp.keypoints.data.cpu().numpy():
                x, y, c = k[:, 0], k[:, 1], k[:, 2]
                if min(c[5], c[6], c[11], c[12]) < 0.4:
                    continue
                cx, cy = float(np.mean(x[[5, 6, 11, 12]])), float(np.mean(y[[5, 6, 11, 12]]))
                d = math.hypot(cx - tx, cy - ty)
                if me is None or d < me[0]:
                    torso = math.hypot((x[5] + x[6]) / 2 - (x[11] + x[12]) / 2, (y[5] + y[6]) / 2 - (y[11] + y[12]) / 2)
                    me = (d, cx, cy, torso, (y[5] + y[6]) / 2,
                          [(float(x[i]), float(y[i])) for i in (9, 10) if c[i] > 0.3])
        if me:
            tx, ty = me[1], me[2]                       # follow the player as they move
        frames.append({"t": st + len(frames) / fps, "balls": balls, "me": me})
    pr.wait()
    # drop balls lying still on the sand / held by people waiting (same spot for several frames)
    for i, f in enumerate(frames):
        f["ball"] = None
        moving = []
        for (x, y, c) in f["balls"]:
            still = sum(1 for g in frames[max(0, i - 3):i + 4] if g is not f and
                        any(math.hypot(x - a, y - b_) < 6 for a, b_, _ in g["balls"]))
            if still < 2:
                moving.append((c, x, y))
        if moving:
            f["ball"] = max(moving)[1:]
    # closest approach of the ball to a raised hand (along the ball's path between frames)
    best = None
    for i in range(len(frames) - 1):
        f, g = frames[i], frames[i + 1]
        if not f["me"] or not f["ball"]:
            continue
        _, _, _, torso, sh_y, wr = f["me"]
        p0 = f["ball"]
        p1 = g["ball"] or p0
        for (wx, wy) in wr:
            if wy > sh_y:                               # hand not above the shoulder
                continue
            vx, vy = p1[0] - p0[0], p1[1] - p0[1]
            L = vx * vx + vy * vy
            u = 0.0 if L == 0 else max(0.0, min(1.0, ((wx - p0[0]) * vx + (wy - p0[1]) * vy) / L))
            d = math.hypot(p0[0] + u * vx - wx, p0[1] + u * vy - wy) / max(torso, 1.0)
            if best is None or d < best[0]:
                best = (d, i, torso)
    info = {"reach": round(best[0], 2) if best else None}
    if not best or best[0] > 1.0:
        return None, info                               # the ball never got to the hands

    def speed(idx):
        pts = [(frames[k]["t"], frames[k]["ball"]) for k in idx if 0 <= k < len(frames) and frames[k]["ball"]]
        if len(pts) < 2:
            return None
        (t0, a), (t1, b_) = pts[0], pts[-1]
        return math.hypot(b_[0] - a[0], b_[1] - a[1]) / (t1 - t0) / best[2]

    i = best[1]
    v_in, v_out = speed(range(i - 3, i + 1)), speed(range(i + 1, i + 5))
    info.update(v_in=v_in and round(v_in, 1), v_out=v_out and round(v_out, 1), at=round(frames[i]["t"], 2))
    return contact_kind(info), info


def contact_kind(info):
    """smash / block / set / None (unclear) from the measured ball contact."""
    if info.get("reach") is None or info["reach"] > 1.0:
        return None
    v_in, v_out = info.get("v_in"), info.get("v_out")
    if v_out is not None and v_out >= SMASH_SPEED:
        return "smash"
    if v_in is not None and v_in >= SMASH_SPEED and (v_out is None or v_out < v_in):
        return "block"
    if v_out is not None and v_out < SET_SPEED and (v_in or 0) < SMASH_SPEED:
        return "set"                                        # ball clearly just lifted (set / free ball)
    return None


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
    for c in cands:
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
    return plays


def confirm_plays(cfg, s, v, key, windows, base, limit, gap=None):
    """Score the pose windows and keep only real plays: saved dives/digs, smashes and
    blocks with the ball checked. Best first."""
    gap = float(s["PLAY_GAP"]) if gap is None else gap
    plays = [dict(b, _win=i) for i, f in enumerate(windows) for b in score_window(f, 1280, 720)]
    plays.sort(key=lambda p: -p["score"])
    save_p = os.path.join(base, ".save_cache.json")
    saves = jload(save_p)
    con_p = os.path.join(base, ".contact_cache.json")
    contacts = jload(con_p)
    good, checked = [], 0
    for p in plays:
        if p["score"] < float(s["PLAY_DIG_MIN" if p["kind"] == "dig" else "PLAY_MIN_SCORE"]):
            continue
        if p.get("need_ball"):
            continue                                   # not in the air: a basic hit
        if any(abs(p["t"] - q["t"]) < 1.0 for q in good):
            continue                                   # same moment, already confirmed
        ck = f"{key}@{p['t']}"
        if p["kind"] in ("dig", "dive"):
            if s["PLAY_NEED_SAVE"] != "0":
                if ck not in saves:
                    saves[ck] = team_touch_after(cfg, v, p)
                    jset(save_p, {ck: saves[ck]})
                if not saves[ck]:
                    say(f"   skip {p['kind']} at {p['t']:.1f}s: ball not kept alive")
                    continue
        elif s["PLAY_NEED_CONTACT"] != "0":
            if ck not in contacts:
                if checked >= 40:                      # ~10-15 s each: only the 40 best jumps of a video
                    continue
                checked += 1
                try:
                    contacts[ck] = list(ball_contact(cfg, v, p))
                except Exception as e:                 # no ball model: only clearly big jumps count
                    say(f"   ball check failed ({e}); keeping big jumps only")
                    contacts[ck] = ["?", {}]
                jset(con_p, {ck: contacts[ck]})
            kind, info = contacts[ck]
            kind = "?" if kind == "?" else contact_kind(info)
            if kind in ("smash", "block"):
                p["kind"] = kind
                speed = info["v_out" if kind == "smash" else "v_in"]
                p["ball_speed"] = speed
                p["score"] = round(p["score"] + min(1.5, max(0.0, speed - SMASH_SPEED) / 6), 3)
            elif not (kind == "?" and p["score"] >= 2.8):
                say(f"   skip {p['kind']} at {p['t']:.1f}s: " + (
                    "ball only set, not hit" if kind == "set" else "no hard ball contact seen"))
                continue
        good.append(p)
    keep = []
    for p in sorted(good, key=lambda p: -p["score"]):
        if all(abs(p["t"] - q["t"]) >= gap for q in keep) and \
                not (p["kind"] == "dig" and sum(q["kind"] == "dig" for q in keep) >= 2):
            keep.append(p)
        if len(keep) >= limit:
            break
    for p in keep:
        p.pop("_win")
    return keep


def clip_plays(cfg, clip, limit=3):
    """Real plays inside one rally clip (for its Story and Reel cover). Best first.
    Returns None when the pose detector isn't installed."""
    if ig.pose_model() is None:
        return None
    s = settings(cfg)
    base = os.path.join(cfg["OUTPUTS_DIR"], "plays")
    os.makedirs(base, exist_ok=True)
    key = f"{os.path.basename(clip)}:{os.path.getsize(clip)}"
    dur, w, h = ig.probe(cfg, clip)
    cache_p = os.path.join(base, ".pose_cache.json")
    cache = jload(cache_p)
    if key not in cache:
        cands = motion_candidates(cfg, clip, dur, max(6, int(dur / 3)), 4.0)
        jset(cache_p, {key: pose_plays(cfg, clip, cands, w, h), key + "#n": len(cands)})
        cache = jload(cache_p)
    return confirm_plays(cfg, s, clip, key, cache[key], base, limit, gap=3.0)


# ------------------------------------------------------------ cutting
def color_tags(cfg, path):
    import re
    r = subprocess.run([cfg["FFMPEG"], "-hide_banner", "-i", path], capture_output=True)
    m = re.search(r"yuv420p(?:10le)?\((?:tv|pc), (\w+)/(\w+)/([\w-]+)", r.stderr.decode(errors="ignore"))
    return ["-colorspace", m[1], "-color_primaries", m[2], "-color_trc", m[3], "-color_range", "tv"] if m else []


def sound(cfg, video):
    """ffmpeg name of the normal sound track. Some iPhone clips have a spatial one first, which can't be read."""
    r = subprocess.run([cfg["FFMPEG"], "-hide_banner", "-i", video], capture_output=True).stderr.decode(errors="ignore")
    tracks = [l for l in r.splitlines() if "Stream #0:" in l and "Audio:" in l]
    n = next((i for i, l in enumerate(tracks) if "Audio: none" not in l and "Audio: unknown" not in l), None)
    return ["-map", f"0:a:{n}"] if n is not None else []


def wide_path(clip):
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(clip))), ".wide", os.path.basename(clip))


def contact_time(trk, moment, kind=""):
    """When the ball is touched. A dive is found by the body lying on the sand, which is 0.2-0.6 s after the
    touch, so for dives and digs it is the moment the ball is nearest to the player."""
    if kind not in ("dive", "dig"):
        return moment
    best = None
    for t, bx, by in trk.get("ball") or []:
        if not moment - 1.2 <= t <= moment + 0.3:
            continue
        x0, y0, x1, y1 = min(trk["path"], key=lambda p: abs(p[0] - t))[1:]
        d = (max(x0 - bx, 0, bx - x1) * 16 / 9) ** 2 + max(y0 - by, 0, by - y1) ** 2
        if best is None or d < best[0] - 1e-5:
            best = (d, t)
    return best[1] if best and best[0] < 0.25 ** 2 else max(0.0, moment - 0.3)


def framing(trk, moment, length, ratio, hd=False, kind="", fixed=False):
    """Where the crop looks, so the ball is always in the picture. ratio = crop width / picture width (9:16 upright).
    Returns {"w": crop width, "y": top edge, "x": [[t, left edge], ...], "bars": True when wider than `ratio`}; all 0-1.

      - the camera goes along with the ball for the whole clip, and keeps the player in the picture as well
        whenever both fit; ball not found: it follows the player
      - a small, far-away player is zoomed in (up to 1.25x, 1.6x for 4K video)
      - ball and player too far apart, or the player was lost for a while: wider crop, blurred bars
      - fixed: always exactly `ratio` wide (square Stories)"""
    import math
    path, spots = trk["path"], sorted(trk.get("ball") or [])
    pad, step = 0.02, 0.1
    hit = contact_time(trk, moment, kind)
    low_play = kind in ("dive", "dig")

    def at(t):                                          # player box, held / filled in when not seen
        if t <= path[0][0]:
            return path[0][1:]
        for p, q in zip(path, path[1:]):
            if t <= q[0]:
                u = (t - p[0]) / max(q[0] - p[0], 1e-6)
                return [a + (b - a) * u for a, b in zip(p[1:], q[1:])]
        return path[-1][1:]

    def ball(t):                                        # ball position, filled in while blurred or above the picture
        for p, q in zip(spots, spots[1:]):
            if p[0] - 0.01 <= t <= q[0] + 0.01 and q[0] - p[0] < 1.65:
                u = (t - p[0]) / max(q[0] - p[0], 1e-6)
                return [a + (b - a) * u for a, b in zip(p[1:], q[1:])]
        return next((s[1:] for s in spots if abs(s[0] - t) < 0.06), None)

    def need(t, w=9.0):                                 # left/right edges that must be visible
        x0, _, x1, _ = at(t)
        b = ball(t)
        if not b:
            return x0 - pad, x1 + pad
        a, c = min(x0 - pad, b[0] - 2 * pad), max(x1 + pad, b[0] + 2 * pad)
        return (a, c) if c - a <= w else (b[0] - 2 * pad, b[0] + 2 * pad)
    near = [hit + k / 10 for k in range(-6, 7) if 0 <= hit + k / 10 <= length]
    core = [t for t in near if -(0.35 if low_play else 0.25) <= t - hit <= 0.25]
    seen = sum(1 for p in path if abs(p[0] - hit) <= 1.0) / 21
    apart = max(b - a for a, b in (need(t) for t in core))
    w = ratio
    if fixed:
        pass
    elif apart > 1.12 * ratio or seen < 0.4:           # a little too wide: no bars for that
        w = min(1.6 * ratio, max(apart, 1.35 * ratio if seen < 0.4 else 0), 1.0)
    else:                                               # room to zoom in on someone far away?
        tall = sorted(at(t)[3] - at(t)[1] for t in near)[len(near) // 2]
        balls = [max(s[2], 0.05) for s in spots]
        top = min([at(t)[1] for t in near] + balls) - 0.05
        low = max(at(t)[3] for t in near) + 0.05
        z = min(1.6 if hd else 1.25, 0.30 / max(tall, 0.01), 1 / max(low - top, 0.01), ratio / max(apart, 0.01))
        w = ratio / max(1.0, z)
    hgt = w / ratio                                     # crop height (1 = full picture)
    y = min(max((top + low) / 2 - hgt / 2, 0.0), 1 - hgt) if hgt < 1 else 0.0

    # camera middle: smooth, but inside [lo, hi], where player (and ball, around the touch) are in the picture
    ts = [k * step for k in range(int(length / step) + 2)]
    lo, hi, want = [], [], []
    for t in ts:
        a, b = need(t, w)
        x0, _, x1, _ = at(t)
        c = (x0 + x1) / 2
        lo.append(b - w / 2); hi.append(a + w / 2)
        if lo[-1] > hi[-1]:
            lo[-1] = hi[-1] = (a + b) / 2
        want.append(min(max(c, lo[-1]), hi[-1]))
    xs = list(want)
    g = [math.exp(-(k * step / 0.35) ** 2 / 2) for k in range(12)]
    for _ in range(25):                                 # smooth, push back inside, again: starts to move early
        ys = []
        for k in range(len(xs)):
            js = range(max(0, k - 11), min(len(xs), k + 12))
            ys.append(sum(g[abs(j - k)] * xs[j] for j in js) / sum(g[abs(j - k)] for j in js))
        xs = [min(max(0.7 * v + 0.3 * c, a), b) for v, c, a, b in zip(ys, want, lo, hi)]
    soft = [sum(xs[max(0, k - 1):k + 2]) / len(xs[max(0, k - 1):k + 2]) for k in range(len(xs))]
    keys = [[round(t, 2), round(min(max(x - w / 2, 0.0), 1 - w), 5)] for t, x in zip(ts, soft)]
    return {"w": round(w, 5), "y": round(y, 5), "x": keys, "bars": w > ratio * 1.001}


def _expr(xs):
    """ffmpeg expression: straight lines between the [t, x] points (balanced, so it nests only a few deep)."""
    def part(i, j):
        if j - i == 1:
            (t0, a), (t1, b) = xs[i], xs[j]
            return f"{a:.5f}+{(b - a) / (t1 - t0):.5f}*(t-{t0:.2f})"
        m = (i + j) // 2
        return f"if(lt(t,{xs[m][0]:.2f}),{part(i, m)},{part(m, j)})"
    return part(0, len(xs) - 1)


def cut_vertical(cfg, wide, meta, out):
    """Upright 1080x1920 clip of a play, made from its landscape clip. Colours untouched."""
    length, w, h = ig.probe(cfg, wide)
    ratio = h * 9 / 16 / w
    trk = meta.get("track") or {"path": [[meta["moment"], *meta["box"]]], "ball": []}
    f = framing(trk, meta["moment"], length, ratio, hd=h > 1500, kind=meta.get("kind", ""))
    W = round(1080 / f["w"] / 2) * 2                    # enlarged first: the camera move is smoother
    HH = round(W * h / w / 2) * 2
    crop = f"scale={W}:{HH}:flags=lanczos,crop=1080:{min(1920, HH)}:x='iw*({_expr(f['x'])})':y={int(f['y'] * HH)}"
    if f["bars"]:
        fc = (f"[0:v]{crop},split[a][b];[b]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,"
              f"gblur=sigma=12,eq=brightness=-0.12,scale=1080:1920[bg];[bg][a]overlay=0:(H-h)/2,setsar=1[v]")
    else:
        fc = f"[0:v]{crop},setsar=1[v]"
    ig.ff(cfg, "-i", wide, "-filter_complex", fc, "-map", "[v]", "-map", "0:a:0?",
          "-c:v", "libx264", "-preset", "slow", "-crf", "17", "-pix_fmt", "yuv420p", *color_tags(cfg, wide),
          "-c:a", "copy", "-movflags", "+faststart", out)


def finish_clip(cfg, wide, out, meta):
    """Follow the player in the landscape clip, make the upright clip, thumbnail and .json."""
    if "track" not in meta:
        try:
            import people
            dur, _, _ = ig.probe(cfg, wide)
            meta["track"] = people.track(cfg, wide, 0, dur, meta["moment"], meta["box"], kind=meta.get("kind", ""))
        except Exception as e:
            say(f"   could not follow the player ({e}); camera stays on the spot of the hit")
            meta["track"] = None
    if wide != out:
        cut_vertical(cfg, wide, meta, out + ".part.mp4")
        os.replace(out + ".part.mp4", out)
    meta["frame"] = FRAME
    if meta.get("track"):
        meta["contact"] = round(contact_time(meta["track"], meta["moment"], meta.get("kind", "")), 2)
    ig.ff(cfg, "-ss", f"{meta.get('contact', meta['moment']):.2f}", "-i", out, "-frames:v", "1", "-vf",
          "scale=360:-2" if wide != out else "scale=640:-2", "-q:v", "3", os.path.splitext(out)[0] + ".jpg")
    json.dump(meta, open(os.path.splitext(out)[0] + ".json", "w"), indent=2)


def cut(cfg, s, video, play, out, shape="landscape"):
    pre, post = float(s["PLAY_PRE"]), float(s["PLAY_POST"])
    if play["kind"] == "dig":
        pre, post = pre - 0.5, post + 0.5                  # show where the hard ball came from... and the save
    st = max(0.0, play["t"] - pre)
    _, w, h = ig.probe(cfg, video)
    wide = wide_path(out) if shape == "vertical" and w / h > 0.6 else out     # filmed upright: nothing to crop
    os.makedirs(os.path.dirname(wide), exist_ok=True)
    ig.ff(cfg, "-ss", f"{st:.2f}", "-i", video, "-t", f"{pre + post:.2f}", "-map", "0:v:0", *sound(cfg, video),
          "-c:v", "libx264", "-preset", "slow", "-crf", "16", "-pix_fmt", "yuv420p", *color_tags(cfg, video),
          "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", wide)
    finish_clip(cfg, wide, out, dict(play, source=os.path.basename(video), start=round(st, 2), moment=round(play["t"] - st, 2)))


def old_cuts(base):
    """Upright clips made by an older version of the camera: [(folder, name, meta)], unposted ones first."""
    out = []
    for d in (os.path.join(base, "inprogress"), os.path.join(base, "posted")):
        for n in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            p = os.path.join(d, n[:-4] + ".json")
            if n.endswith(".mp4") and not n.startswith(".") and os.path.exists(wide_path(os.path.join(d, n))) and os.path.exists(p):
                try:
                    meta = json.load(open(p))
                except ValueError:
                    continue
                if meta.get("frame") != FRAME and meta.get("frame_fails", 0) < 2:
                    out.append((d, n, meta))
    return out


def reframe(cfg, base):
    """Make those clips again from the landscape original, without scanning the video again."""
    import play_groups
    old = old_cuts(base)
    pdir = os.path.join(base, "players")
    for i, (d, n, meta) in enumerate(old, 1):
        say(f"new upright cut {i}/{len(old)}: {n}")
        clip, when = os.path.join(d, n), os.path.getmtime(os.path.join(d, n))
        fresh = {k: v for k, v in meta.items() if k not in ("path", "track", "contact", "frame_fails")}
        try:
            finish_clip(cfg, wide_path(clip), clip, fresh)
            os.utime(clip, (when, when))                # keeps its place in the queue
            for g in os.listdir(pdir) if os.path.isdir(pdir) else []:      # stays in the folder you put it in
                if os.path.exists(os.path.join(pdir, g, n)):
                    for f in (n, n[:-4] + ".jpg"):
                        play_groups._link(os.path.join(d, f), os.path.join(pdir, g, f))
        except Exception as e:
            say(f"   {n} FAILED: {e}")
            json.dump(dict(meta, frame_fails=meta.get("frame_fails", 0) + 1), open(clip[:-4] + ".json", "w"), indent=2)


# ------------------------------------------------------------ main
def scan_video(cfg, s, v, only_list=False, force=False):
    """find, check and cut the best plays of one video."""
    base = os.path.join(cfg["OUTPUTS_DIR"], "plays")
    outdir = os.path.join(base, "inprogress")
    name = os.path.splitext(os.path.basename(v))[0]
    key = f"{os.path.basename(v)}:{os.path.getsize(v)}"
    dur, w, h = ig.probe(cfg, v)
    say(f"== {name}  ({dur / 60:.1f} min)  motion scan...")
    cache_p = os.path.join(base, ".pose_cache.json")
    cache = jload(cache_p)
    want = int(s["PLAY_CANDIDATES"]) if s["PLAY_CANDIDATES"] != "auto" else max(60, int(dur / 6))
    if force or key not in cache:
        cache[key], cache[key + "#n"] = [], 0
    windows = cache[key]
    if cache.get(key + "#n", 60) < want:                # first scan, or older scan with fewer moments
        cands = motion_candidates(cfg, v, dur, want, float(s["PLAY_GAP"]))
        have = [(f[0][0] + f[-1][0]) / 2 for f in windows if f]
        new = [c for c in cands if all(abs(c - u) > 1.5 for u in have)]
        say(f"   {len(cands)} busy moments ({len(new)} new) -> checking body poses")
        for i in range(0, len(new), 20):               # saved as it goes: a restart continues from here
            windows += pose_plays(cfg, v, new[i:i + 20], w, h)
            jset(cache_p, {key: windows})
            say(f"   {min(i + 20, len(new))}/{len(new)} moments checked")
        jset(cache_p, {key: windows, key + "#n": want})
    del cache
    keep = confirm_plays(cfg, s, v, key, windows, base, int(s["PLAYS_PER_VIDEO"]))
    keep.sort(key=lambda p: p["t"])
    if not keep:
        say("   no strong plays found")
    if not only_list:                                  # re-scan: replace this video's old, unposted clips
        for f in os.listdir(outdir):
            if f.startswith(name + "_play_") and f.endswith((".mp4", ".jpg", ".json")):
                os.remove(os.path.join(outdir, f))
                if f.endswith(".mp4") and os.path.exists(wide_path(os.path.join(outdir, f))):
                    os.remove(wide_path(os.path.join(outdir, f)))
    for i, p in enumerate(keep, 1):
        out = os.path.join(outdir, f"{name}_play_{i:02d}_{p['kind']}.mp4")
        mm, ss = divmod(p["t"], 60)
        say(f"   {i:2d}. {p['kind']:5s} at {int(mm)}:{ss:04.1f}  score {p['score']:.2f}"
            + ("" if only_list else f"  -> {os.path.basename(out)}"))
        if not only_list:
            cut(cfg, s, v, p, out, s["PLAY_SHAPE"])
    if not only_list:
        jset(os.path.join(base, ".scanned.json"), {key: {"plays": len(keep), "v": RULES}}, indent=2)
    return len(keep)


def worker_count(want, videos):
    """How many videos to scan at once. auto: up to 4, 2 CPU threads and 1.5 GB of free memory for each."""
    if str(want).strip().lower() != "auto":
        return max(1, min(int(want), videos))
    cores, free = os.cpu_count() or 2, None
    try:
        free = next(int(x.split()[1]) / 1e6 for x in open("/proc/meminfo") if x.startswith("MemAvailable"))
    except (OSError, StopIteration):
        pass                                            # not Linux
    n = max(1, min(4, max(2, cores // 2), int(free / 1.5) if free is not None else 4, videos))
    if n < min(4, videos):
        say(f"{n} at a time instead of {min(4, videos)}: {cores} CPU threads"
            + (f", {free:.1f} GB memory free" if free is not None else "") + " (PLAY_WORKERS=4 forces 4)")
    return n


def _worker(job):
    """one video in its own process (parallel mode)."""
    global _TAG
    v, only_list, force, n = job
    _TAG = f"[{os.path.splitext(os.path.basename(v))[0]}] "
    try:
        import torch                                   # share the CPU cores between the videos
        torch.set_num_threads(max(1, (os.cpu_count() or 2) // n))
    except Exception:
        pass
    cfg = ig.load_config()
    try:
        return scan_video(cfg, settings(cfg), v, only_list, force)
    except Exception as e:
        say(f"FAILED: {e}")
        return None


def finish(cfg, s, base):
    """After cutting: tidy up, re-cut old upright clips, sort the player folders."""
    wide = os.path.join(base, ".wide")
    for f in os.listdir(wide) if os.path.isdir(wide) else []:                     # clips you deleted
        if not any(os.path.exists(os.path.join(base, x, f)) for x in ("inprogress", "posted")):
            os.remove(os.path.join(wide, f))
    reframe(cfg, base)
    if s["PLAY_GROUPS"] != "0":
        try:
            import play_groups                         # same person's plays -> plays/players/<folder>
            play_groups.group(cfg)
        except Exception as e:
            say(f"player folders skipped ({e})")
    say(f"Clips in {os.path.join(base, 'inprogress')}  (delete any you don't like, then: python3 ig_reels.py post-play)")


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    only_list, force = "--list" in sys.argv, "--force" in sys.argv
    cfg = ig.load_config()
    s = settings(cfg)
    base = os.path.join(cfg["OUTPUTS_DIR"], "plays")
    outdir = os.path.join(base, "inprogress")
    os.makedirs(outdir, exist_ok=True); os.makedirs(os.path.join(base, "posted"), exist_ok=True)
    done = jload(os.path.join(base, ".scanned.json"))

    if args:
        vids = [a if os.path.exists(a) else os.path.join(s["INPUTS_DIR"], a) for a in args]
    else:
        vids = sorted((os.path.join(s["INPUTS_DIR"], n) for n in os.listdir(s["INPUTS_DIR"])
                       if n.lower().endswith(VIDEO_EXT) and not n.startswith(".")), key=os.path.getmtime)
    vids = [v for v in vids if os.path.exists(v)]
    if not vids:
        say(f"No videos in {s['INPUTS_DIR']}")
    todo = []
    for v in vids:
        key = f"{os.path.basename(v)}:{os.path.getsize(v)}"
        if isinstance(done.get(key), dict) and done[key].get("v") == RULES and not force and not only_list:
            say(f"-- {os.path.splitext(os.path.basename(v))[0]}: already scanned ({done[key]['plays']} plays). --force to redo")
        else:
            todo.append(v)

    n = worker_count(s["PLAY_WORKERS"], len(todo))
    if n > 1:                                          # 2+ new videos: scan them at the same time
        import multiprocessing as mp
        from concurrent.futures import ProcessPoolExecutor
        say(f"{len(todo)} videos, scanning {n} at a time")
        jobs, left = {}, []
        with ProcessPoolExecutor(max_workers=n, mp_context=mp.get_context("spawn")) as ex:
            jobs = {v: ex.submit(_worker, (v, only_list, force, n)) for v in todo}
            for v, j in jobs.items():
                try:
                    j.result()
                except Exception:                      # a scan was killed, almost always out of memory
                    left.append(v)
        if left:
            say(f"A scan was stopped by the system (out of memory?): doing {len(left)} videos one by one")
            for v in left:                             # continues from the moments already checked
                with ProcessPoolExecutor(max_workers=1, mp_context=mp.get_context("spawn")) as ex:
                    try:
                        ex.submit(_worker, (v, only_list, False, 1)).result()
                    except Exception as e:
                        say(f"{os.path.basename(v)} FAILED: {e}")
    else:
        for v in todo:
            scan_video(cfg, s, v, only_list, force)
    if not only_list:
        finish(cfg, s, base)


if __name__ == "__main__":
    main()
