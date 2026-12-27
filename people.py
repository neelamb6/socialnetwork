#!/usr/bin/env python3
"""
people.py - who is who in a play clip.

  embed(crops)  what a person looks like, as 512 numbers. The same person gives nearly the same numbers
                in another game or light (OSNet-AIN person re-identification, free, runs on the CPU).
  track(...)    follows the player of a play through the whole clip, by position AND looks, so the camera
                doesn't jump to a teammate who runs past. Also follows the ball.
Used by best_plays.py (upright cut) and play_groups.py (one folder per player).
"""
import math, os, subprocess, sys, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ig_reels as ig

WEIGHTS = "osnet_ain_x1_0_msmt17.pt"
URL = ("https://huggingface.co/kaiyangzhou/osnet/resolve/main/osnet_ain_x1_0_msmt17_256x128_amsgrad_ep50_lr0.0015_"
       "coslr_b64_fb10_softmax_labsmth_flip_jitter.pth")
W, H, FPS = 1920, 1080, 10
_NET = None


def net():
    """The re-identification model, or None when it can't be loaded (then colours are used)."""
    global _NET
    if _NET is None:
        try:
            import torch
            import osnet_ain
            path = ig.yolo_model(WEIGHTS)
            if not os.path.exists(path):                # baked into the Docker image; else downloaded once (17 MB)
                path = os.path.join(HERE, WEIGHTS)
                urllib.request.urlretrieve(URL, path + ".tmp")
                os.replace(path + ".tmp", path)
            sd = torch.load(path, map_location="cpu", weights_only=False)
            sd = {k.replace("module.", ""): v for k, v in sd.get("state_dict", sd).items() if "classifier" not in k}
            m = osnet_ain.osnet_ain_x1_0()
            miss = [k for k in m.load_state_dict(sd, strict=False).missing_keys if "classifier" not in k]
            if miss:
                raise RuntimeError(f"wrong model file {path}")
            _NET = m.eval()
        except Exception as e:
            print(f"   player recognition model not available ({e}); using outfit colours", flush=True)
            _NET = False
    return _NET or None


def embed(crops):
    """[BGR crop, ...] -> one unit vector per crop."""
    import cv2
    import numpy as np
    import torch
    m, out = net(), []
    for i in range(0, len(crops), 32):
        X = []
        for c in crops[i:i + 32]:
            a = cv2.resize(c, (128, 256))[:, :, ::-1].astype(np.float32) / 255
            X.append(((a - [0.485, 0.456, 0.406]) / [0.229, 0.224, 0.225]).transpose(2, 0, 1))
        with torch.no_grad():
            f = m(torch.tensor(np.array(X, np.float32))).numpy()
        out.append(f / np.linalg.norm(f, axis=1, keepdims=True))
    return np.concatenate(out) if out else np.zeros((0, 512))


def _iou(a, b):
    x = max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    return x / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - x + 1e-6)


def _walk(dets, a, ref, unit, step):
    """Cheapest path of one person from detection a = (frame, index), forward or backward in time.
    Every frame costs: how far the person moved, how different they look from `ref`, or a fixed price
    when they are not seen."""
    # never dearer than "not seen": someone lying on the sand looks unlike himself standing
    looks = lambda q: 0.0 if ref is None else min(0.35, 4.0 * max(0.0, 1 - float(q["emb"] @ ref) - 0.12))
    # someone on the other side of the net: much smaller, and his feet are higher in the picture
    feet = dets[a[0]][a[1]]["box"][3] - 0.35 * unit
    small = lambda q: min(0.6, 2.0 * max(0.0, math.log(unit / q["size"]) - 0.3)) if q["box"][3] < feet else 0.0
    miss, best, back = 0.45, {a: 0.0}, {}
    end = len(dets) if step > 0 else -1
    done = (abs(end - a[0]) * miss, a)
    for f in range(a[0] + step, end, step):
        for j, q in enumerate(dets[f]):
            top = None
            for g in range(1, 9):                       # up to 0.8 s hidden behind someone
                pf = f - g * step
                if (pf - a[0]) * step < 0:
                    break
                for i, p in enumerate(dets[pf]):
                    if (pf, i) not in best:
                        continue
                    r = q["size"] / p["size"]
                    d = math.hypot(q["cx"] - p["cx"], q["cy"] - p["cy"]) / unit
                    far = d / (0.12 + 3.5 * g / FPS)    # 3.5 body heights a second = a sprint
                    if far > 1.3 or not 0.6 < r < 1.67:
                        continue
                    # in 0.1 s nobody leaves his own outline: no overlap = most likely someone else
                    same = _iou(p["box"], q["box"])
                    move = 0.6 * far ** 2 * (1 - same) + (1.6 * max(0.0, 1 - same / 0.2) if g < 5 else 0.0)
                    c = best[(pf, i)] + move + miss * (g - 1) + 0.3 * max(0, g - 3)
                    if top is None or c < top[0]:
                        top = (c, (pf, i))
            if top:
                best[(f, j)] = top[0] + looks(q) + small(q)
                back[(f, j)] = top[1]
                c = best[(f, j)] + (abs(end - f) - 1) * miss
                if c < done[0]:
                    done = (c, (f, j))
    path, n = [], done[1]
    while n != a:
        path.append(n)
        n = back[n]
    return path


def _ball(seen, mine, unit):
    """The game ball through the WHOLE clip {frame: (x, y)}. seen = [[(x, y, size, confidence), ...] per frame].
    Balls lying still are dropped, then the best chain of positions a flying ball can really make is taken.
    A ball that left through the top of the picture may stay away longer (up to 1.6 s) before it is back."""
    move = [[b for b in cur if sum(any(math.hypot(b[0] - c[0], b[1] - c[1]) < 8 for c in o)
                                   for g, o in enumerate(seen) if g != k) < 5] for k, cur in enumerate(seen)]
    best, back = {}, {}
    for f, cur in enumerate(move):
        for j, q in enumerate(cur):
            own = 0.15 + q[3]
            if f in mine:                               # a ball at the player counts more than one of the next court
                p = mine[f]
                own += 0.5 * max(0.0, 1 - math.hypot(q[0] - p["cx"], q[1] - p["cy"]) / (1.5 * unit))
            top = (0.0, None)
            for g in range(1, min(f, 16) + 1):
                for i, p in enumerate(move[f - g]):
                    size = math.sqrt(p[2] * q[2])
                    r, d = q[2] / p[2], math.hypot(q[0] - p[0], q[1] - p[1])
                    above = max(p[1], q[1]) < 0.22 * H
                    if g > (16 if above else 6) or not 0.45 < r < 2.2 or d > size * (4 + 7 * min(g, 4)):
                        continue
                    c = best[(f - g, i)] - 0.25 * d / (size * (4 + 7 * min(g, 4))) - (0.03 if above else 0.08) * (g - 1)
                    if c > top[0]:
                        top = (c, (f - g, i))
            best[(f, j)], back[(f, j)] = top[0] + own, top[1]
    if not best:
        return {}
    n, out = max(best, key=best.get), {}
    while n:
        out[n[0]] = move[n[0]][n[1]][:2]
        n = back[n]
    return out if len(out) >= 4 else {}


def track(cfg, video, start, length, moment, box, ball=True, kind=""):
    """Follow the player whose box (0-1) is `box` at `moment` (seconds after start) through the clip.
    Returns {"path": [[t, x0, y0, x1, y1]], "ball": [[t, x, y]], "emb": looks or None, "crop": best view},
    all positions 0-1, or None when nobody is found there."""
    import numpy as np
    pm = ig.pose_model()
    if pm is None:
        return None
    p = subprocess.Popen([cfg["FFMPEG"], "-v", "error", "-ss", f"{start:.2f}", "-t", f"{length:.2f}", "-i", video,
                          "-an", "-vf", f"fps={FPS},scale={W}:{H}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    k0, dets, seen, crops = int(round(moment * FPS)), [], [], []
    if ball:
        import best_plays
        find = best_plays.ball_model()
    while True:
        b = p.stdout.read(W * H * 3)
        if len(b) < W * H * 3:
            break
        img, k, cur = np.frombuffer(b, np.uint8).reshape(H, W, 3), len(dets), []
        if ball:                                        # whole picture, full size: the ball is only 15-40 pixels
            o = find(img, verbose=False, imgsz=W, classes=[32], conf=0.08)[0].boxes
            seen.append([(*(float(v) for v in b[:3]), float(c)) for b, c in zip(o.xywh.cpu().numpy(), o.conf.cpu().numpy())])
        r = pm(img, verbose=False, imgsz=1280)[0]
        for kp, bx in zip(r.keypoints.data.cpu().numpy(), r.boxes.xyxy.cpu().numpy()) if r.keypoints is not None else []:
            x0, y0, x1, y1 = (float(v) for v in bx)
            if max(y1 - y0, x1 - x0) < 0.07 * H or x1 - x0 < 8 or y1 - y0 < 8:
                continue
            c, tor = kp[:, 2], None
            if min(c[5], c[6], c[11], c[12]) > 0.4:
                tor = 3.3 * float(np.linalg.norm((kp[5, :2] + kp[6, :2] - kp[11, :2] - kp[12, :2]) / 2))
            cur.append({"box": (x0, y0, x1, y1), "cx": (x0 + x1) / 2, "cy": (y0 + y1) / 2,
                        "size": max(tor or 0, y1 - y0, 0.8 * (x1 - x0)), "good": tor is not None})
            crops.append(img[max(0, int(y0)):int(y1) + 1, max(0, int(x0)):int(x1) + 1])
        dets.append(cur)
    p.wait()
    if not dets:
        return None
    known = net() is not None
    E = iter(embed(crops) if known else [None] * len(crops))
    for cur in dets:
        for q in cur:
            q["emb"] = next(E)
    # the player at the hit
    want = (box[0] * W, box[1] * H, box[2] * W, box[3] * H)
    cand = [(_iou(q["box"], want) - 0.1 * abs(f - k0), f, j) for f in range(max(0, k0 - 2), min(len(dets), k0 + 3))
            for j, q in enumerate(dets[f])]
    if not cand or max(cand)[0] < 0.1:
        return None
    _, f0, j0 = max(cand)
    a = (f0, j0)
    unit = max(3.3 * 0.25 * (want[3] - want[1]), dets[f0][j0]["size"], 1.1 * (want[2] - want[0]))   # body height, also when laid out
    ref, nodes = dets[f0][j0]["emb"], [a]
    for _ in range(3):                                  # 2nd/3rd pass: looks averaged over the path so far
        nodes = sorted(_walk(dets, a, ref, unit, -1) + [a] + _walk(dets, a, ref, unit, 1))
        if not known:
            break
        own = [dets[f][j]["emb"] for f, j in nodes if abs(f - f0) <= 12]
        ref = np.mean(own, 0)
        ref = ref / np.linalg.norm(ref)
    if known:                                           # after a long gap: only if it really looks like the same person
        for step in (1, -1):
            side = sorted((n for n in nodes if (n[0] - f0) * step >= 0), key=lambda n: n[0] * step)
            for i in range(1, len(side)):
                if abs(side[i][0] - side[i - 1][0]) >= 5:
                    far = 1 - float(np.mean([dets[f][j]["emb"] @ ref for f, j in side[i:]]))
                    if far > 0.17:
                        nodes = [n for n in nodes if n not in side[i:]]
                        break
    mine = {f: dets[f][j] for f, j in nodes}
    out = {"path": [[round(f / FPS, 2)] + [round(v / s, 4) for v, s in zip(q["box"], (W, H, W, H))]
                    for f, q in sorted(mine.items())], "ball": [], "emb": None, "crop": None}
    # looks: the clearest views (whole upright body, not covered by someone else)
    def clear(f):
        q = mine[f]
        over = max([_iou(q["box"], o["box"]) for o in dets[f] if o is not q] or [0])
        tall = (q["box"][3] - q["box"][1]) / max(q["box"][2] - q["box"][0], 1)
        inside = q["box"][0] > 3 and q["box"][2] < W - 3 and q["box"][3] < H - 3
        return (q["good"] + inside + min(tall, 2.0) / 2 - 2 * over)
    view = sorted(mine, key=clear, reverse=True)[:max(8, len(mine) // 3)]
    if known:
        e = np.mean([mine[f]["emb"] for f in view], 0)
        out["emb"] = [round(float(v), 4) for v in e / np.linalg.norm(e)]
    f = max(view, key=lambda f: clear(f) + mine[f]["size"] / H)
    out["crop"] = [round(f / FPS, 2), [round(v, 1) for v in mine[f]["box"]]]
    if ball:
        out["ball"] = [[round(f / FPS, 2), round(x / W, 4), round(y / H, 4)]
                       for f, (x, y) in sorted(_ball(seen, mine, unit).items())]
    return out


if __name__ == "__main__":                              # used by the Docker build: fetch the model
    sys.exit(0 if net() else 1)
