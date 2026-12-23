#!/usr/bin/env python3
"""
play_groups.py - put the play clips of the same person together in one folder.

  outputs/plays/players/2026-12-03_player_01/IMG_1325_play_02_smash.mp4  (+ who.jpg)

How: for every clip in plays/inprogress and plays/posted it looks at the player in the clip
(the box saved by best_plays.py) and records what they wear: shirt / bare skin colour and
shorts colour, from the body-pose points. Clips from the same game day with the same outfit
go in the same folder. Faces are too small/turned away in game footage, so outfits are used;
that is why groups never mix different days (people change clothes).
It is strict on purpose: when two outfits look only a bit alike (e.g. dark clothes under night
lights) it makes a new folder instead of mixing people. Merge folders by moving the clips.

The folders hold hard links (no extra disk space). Posting still works from plays/inprogress.
  - Rename a folder (e.g. 2026-12-03_player_01 -> Sam): the name is kept, and new plays of
    the same person from that day keep going into "Sam".
  - Wrong person, or the same person split in two folders? Move the clip(s) into the right
    folder; they stay there, and new plays are compared with every clip in that folder.
  - Clips where the player can't be seen well go to players/unknown/.
  - Delete a clip in inprogress and it disappears from the player folder on the next run.

Usage
  python3 play_groups.py            # update the player folders
  python3 play_groups.py --redo     # forget all groups and sort everything again
Settings (env or ig_config.env): PLAY_GROUP_DIST=0.30  (lower = stricter, more folders)
"""
import json, os, re, shutil, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ig_reels as ig

AUTO = re.compile(r"^\d{4}-\d\d-\d\d_player_\d+$")
CLIP = re.compile(r"_play_\d+_[a-z]+\.mp4$")


def say(msg):
    print(time.strftime("%H:%M:%S"), " ", msg, flush=True)


def _frame(cfg, clip, t, W=1920, H=1080):
    import numpy as np
    r = subprocess.run([cfg["FFMPEG"], "-v", "error", "-ss", f"{max(0.0, t):.2f}", "-i", clip, "-frames:v", "1",
                        "-vf", f"scale={W}:{H}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
                       capture_output=True)
    if len(r.stdout) < W * H * 3:
        return None
    return np.frombuffer(r.stdout[:W * H * 3], np.uint8).reshape(H, W, 3)


def _hist(hsv, mask):
    """colour histogram of a body part: 12 hues x 3 saturations, plus 8 greys by brightness."""
    import numpy as np
    px = hsv[mask > 0]
    if len(px) < 40:
        return None
    h, s, v = px[:, 0].astype(int), px[:, 1].astype(int), px[:, 2].astype(int)
    out = np.zeros(12 * 3 + 8)
    grey = (s < 30) | (v < 35)
    np.add.at(out, (h[~grey] * 12 // 180) * 3 + np.minimum(s[~grey] * 3 // 256, 2), 1)
    np.add.at(out, 36 + np.minimum(v[grey] * 8 // 256, 7), 1)
    return out / out.sum()


PARTS = {"shirt": 0.35, "shorts": 0.25, "arms": 0.2, "head": 0.2}


def _masks(shape, x, y, c):
    """body-part masks from pose points (COCO order)."""
    import cv2
    import numpy as np
    P = lambda i: np.array([x[i], y[i]])
    torso = float(np.hypot(*((P(5) + P(6)) / 2 - (P(11) + P(12)) / 2)))
    out = {}
    q = np.array([P(5), P(6), P(12), P(11)])                # shirt: shoulders -> hips, pulled in
    mid = q.mean(0)
    m = np.zeros(shape, np.uint8)
    cv2.fillPoly(m, [((q - mid) * 0.75 + mid).astype(np.int32)], 1)
    out["shirt"] = m
    if min(c[13], c[14]) > 0.3:                             # shorts: hips -> 45% to the knees
        hp, kn = np.array([P(11), P(12)]), np.array([P(13), P(14)])
        low = hp + 0.45 * (kn - hp)
        q = np.array([hp[0], hp[1], low[1], low[0]])
        mid = q.mean(0)
        m = np.zeros(shape, np.uint8)
        cv2.fillPoly(m, [((q - mid) * 0.8 + mid).astype(np.int32)], 1)
        out["shorts"] = m
    m = np.zeros(shape, np.uint8)                           # upper arms: sleeve or bare skin
    for a, b in ((5, 7), (6, 8)):
        if min(c[a], c[b]) > 0.3:
            pa, pb = P(a), P(b)
            pa = pa + 0.2 * (pb - pa)
            cv2.line(m, tuple(pa.astype(int)), tuple((pa + 0.7 * (pb - pa)).astype(int)), 1, max(2, int(0.15 * torso)))
    if m.any():
        out["arms"] = m
    hd = [i for i in (0, 1, 2, 3, 4) if c[i] > 0.3]          # head: hair / cap / hood
    if hd:
        cx, cy = float(np.mean(x[hd])), float(np.mean(y[hd]))
        m = np.zeros(shape, np.uint8)
        cv2.circle(m, (int(cx), int(cy - 0.08 * torso)), max(3, int(0.22 * torso)), 1, -1)
        out["head"] = m
    return out


def signature(cfg, clip, meta):
    """outfit of the player in this clip: colour histograms per body part + a crop for who.jpg."""
    import cv2
    import numpy as np
    pm = ig.pose_model()
    W, H = 1920, 1080
    bx = meta["box"]
    tx, ty = (bx[0] + bx[2]) / 2 * W, (bx[1] + bx[3]) / 2 * H
    parts, crop = {k: [] for k in PARTS}, None
    for dt in (-1.0, -0.6, -0.3, 0.0, 0.4):
        img = _frame(cfg, clip, meta["moment"] + dt)
        if img is None:
            continue
        r = pm(img, verbose=False, imgsz=1280)[0]
        if r.keypoints is None:
            continue
        best = None
        for k, b in zip(r.keypoints.data.cpu().numpy(), r.boxes.xyxy.cpu().numpy()):
            x, y, c = k[:, 0], k[:, 1], k[:, 2]
            if min(c[5], c[6], c[11], c[12]) < 0.4:
                continue
            cx, cy = float(np.mean(x[[5, 6, 11, 12]])), float(np.mean(y[[5, 6, 11, 12]]))
            d = np.hypot(cx - tx, cy - ty)
            if best is None or d < best[0]:
                best = (d, x, y, c, b, cx, cy)
        if best is None or best[0] > 0.15 * W:
            continue
        _, x, y, c, b, tx, ty = best                       # follow the player
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        for k, m in _masks(img.shape[:2], x, y, c).items():
            hs = _hist(hsv, m)
            if hs is not None:
                parts[k].append(hs)
        size = float(b[3] - b[1])
        if crop is None or size > crop[2]:
            crop = (meta["moment"] + dt, [float(v) for v in b], size)
    sig = {k: (np.mean(v, 0).tolist() if v else None) for k, v in parts.items()}
    sig["crop"] = crop[:2] if crop else None
    return sig if sig["shirt"] is not None else None


def dist(a, b):
    """0 = same outfit, 1 = nothing alike (Hellinger distance over the body parts both show)."""
    import numpy as np
    d = w = 0.0
    for k, wk in PARTS.items():
        p, q = a.get(k), b.get(k)
        if p and q and len(p) == len(q):
            d += wk * float(np.sqrt(max(0.0, 1 - np.sum(np.sqrt(np.array(p) * np.array(q))))))
            w += wk
    return d / w if w else 1.0


def day_of(cfg, inputs, meta, clip):
    """game day: recording date of the source video (phone metadata), else file date."""
    src = os.path.join(inputs, meta.get("source", ""))
    if meta.get("source") and os.path.exists(src):
        r = subprocess.run([cfg["FFMPEG"], "-i", src], capture_output=True, text=True, errors="ignore")
        m = re.search(r"com\.apple\.quicktime\.creationdate\s*:\s*(\d{4}-\d\d-\d\d)", r.stderr or "")
        if m:                                           # iPhone: local date of the recording
            return m.group(1)
        m = re.search(r"creation_time\s*:\s*(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)", r.stderr or "")
        if m:                                           # UTC -> local date (evening games)
            import calendar
            utc = calendar.timegm(time.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S"))
            return time.strftime("%Y-%m-%d", time.localtime(utc))
        return time.strftime("%Y-%m-%d", time.localtime(os.path.getmtime(src)))
    return time.strftime("%Y-%m-%d", time.localtime(os.path.getmtime(clip)))


def who_jpg(cfg, clip, sig, out):
    """crop of the player (so you can tell who the folder is)."""
    if not sig or not sig.get("crop"):
        return
    t, (x0, y0, x1, y1) = sig["crop"]
    pad = 0.25 * (y1 - y0)
    x0, y0 = max(0, x0 - pad), max(0, y0 - pad)
    w, h = min(1920 - x0, x1 - x0 + 2 * pad), min(1080 - y0, y1 - y0 + 2 * pad)
    ig.ff(cfg, "-ss", f"{max(0.0, t):.2f}", "-i", clip, "-frames:v", "1",
          "-vf", f"scale=1920:1080,crop={int(w)}:{int(h)}:{int(x0)}:{int(y0)},scale=-2:480",
          "-q:v", "3", out)


def _link(src, dst):
    if os.path.exists(dst):
        os.remove(dst)
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def _tidy(pdir):
    """remove auto folders (and 'unknown') that have no clips left."""
    for g in os.listdir(pdir):
        gd = os.path.join(pdir, g)
        if os.path.isdir(gd) and (AUTO.match(g) or g == "unknown") and not any(CLIP.search(x) for x in os.listdir(gd)):
            shutil.rmtree(gd, ignore_errors=True)


def group(cfg, redo=False):
    base = os.path.join(cfg["OUTPUTS_DIR"], "plays")
    pdir = os.path.join(base, "players")
    os.makedirs(pdir, exist_ok=True)
    import best_plays
    st = best_plays.settings(cfg)
    inputs, thr = st["INPUTS_DIR"], float(st["PLAY_GROUP_DIST"])
    sig_p = os.path.join(pdir, ".signatures.json")
    sigs = json.load(open(sig_p)) if os.path.exists(sig_p) and not redo else {}

    # all current clips (name -> path); inprogress wins over posted
    clips = {}
    for sub in ("posted", "inprogress"):
        d = os.path.join(base, sub)
        for n in os.listdir(d) if os.path.isdir(d) else []:
            if CLIP.search(n):
                clips[n] = os.path.join(d, n)

    def ident(p):
        st = os.stat(p)
        return f"{st.st_size}:{int(st.st_mtime)}"

    if redo:
        for g in os.listdir(pdir):
            if AUTO.match(g):
                shutil.rmtree(os.path.join(pdir, g), ignore_errors=True)

    # what is already in folders. Drop clips that were deleted or re-cut (different content).
    folders = {}
    for g in sorted(os.listdir(pdir)):
        gd = os.path.join(pdir, g)
        if not os.path.isdir(gd) or g.startswith("."):
            continue
        folders[g] = []
        for n in os.listdir(gd):
            if not CLIP.search(n):
                continue
            p = os.path.join(gd, n)
            src = clips.get(n)
            if src is None or not os.path.samefile(src, p) and ident(src) != ident(p):
                for e in (".mp4", ".jpg"):
                    q = os.path.join(gd, n[:-4] + e)
                    if os.path.exists(q):
                        os.remove(q)
                continue
            folders[g].append(n)

    placed = {n for v in folders.values() for n in v}
    todo = sorted(n for n in clips if n not in placed)
    if not todo:
        _tidy(pdir)
        say("player folders up to date")
        return
    say(f"sorting {len(todo)} new play(s) by player outfit...")
    for n in sorted(clips):
        p = clips[n]
        if n in sigs and sigs[n].get("id") == ident(p):
            continue
        meta_p = p[:-4] + ".json"
        if not os.path.exists(meta_p):
            continue
        meta = json.load(open(meta_p))
        try:
            sg = signature(cfg, ig.wide_clip(p), meta)
        except Exception as e:
            say(f"   {n}: could not read the player ({e})")
            sg = None
        sigs[n] = {"id": ident(p), "sig": sg, "day": day_of(cfg, inputs, meta, p)}
        json.dump(sigs, open(sig_p, "w"))

    for n in todo:
        info = sigs.get(n)
        if not info or not info.get("sig"):
            g = "unknown"
            folders.setdefault(g, [])
        else:
            day, best = info["day"], None
            for g, members in folders.items():
                same = [sigs[m]["sig"] for m in members if m in sigs and sigs[m].get("sig") and sigs[m]["day"] == day]
                if not same:
                    continue
                d = sum(dist(info["sig"], o) for o in same) / len(same)      # average linkage
                if d < thr and (best is None or d < best[0]):
                    best = (d, g)
            if best:
                g = best[1]
            else:
                k = 1 + max([int(x.rsplit("_", 1)[1]) for x in folders if AUTO.match(x) and x.startswith(day)] or [0])
                g = f"{day}_player_{k:02d}"
                folders[g] = []
        gd = os.path.join(pdir, g)
        os.makedirs(gd, exist_ok=True)
        _link(clips[n], os.path.join(gd, n))
        jp = clips[n][:-4] + ".jpg"
        if os.path.exists(jp):
            _link(jp, os.path.join(gd, n[:-4] + ".jpg"))
        if not os.path.exists(os.path.join(gd, "who.jpg")) and info and info.get("sig"):
            who_jpg(cfg, ig.wide_clip(clips[n]), info["sig"], os.path.join(gd, "who.jpg"))
        folders[g].append(n)
        say(f"   {n}  ->  players/{g}/")

    _tidy(pdir)
    say(f"Player folders in {pdir}  (rename a folder to the person's name; it is kept)")


if __name__ == "__main__":
    group(ig.load_config(), redo="--redo" in sys.argv)
