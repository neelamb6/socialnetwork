#!/usr/bin/env python3
"""
people.py - who is who in a play clip.

  embed(crops)  what a person looks like, as 512 numbers. The same person gives nearly the same numbers
                in another game or light (OSNet-AIN person re-identification, free, runs on the CPU).
  track(...)    follows the player of a play through the whole clip, by position AND looks, so the camera
                doesn't jump to a teammate who runs past. Also finds the ball around the hit.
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
                    c = best[(pf, i)] + 0.6 * far ** 2 + miss * (g - 1) + 0.3 * max(0, g - 3)
                    if top is None or c < top[0]:
                        top = (c, (pf, i))
            if top:
                best[(f, j)] = top[0] + looks(q)
                back[(f, j)] = top[1]
                c = best[(f, j)] + (abs(end - f) - 1) * miss
                if c < done[0]:
                    done = (c, (f, j))
    path, n = [], done[1]
    while n != a:
        path.append(n)
        n = back[n]
    return path


def _ball(frames, dets, mine, k0, unit, low):
    """Ball positions around the hit {frame: (x, y)}: the ball nearest the player, followed both ways."""
    import best_plays
    import numpy as np
    det = best_plays.ball_model()
    lo, hi = min(frames), max(frames) + 1
    seen = {}
    for k in range(lo, hi):
        me = mine[min(mine, key=lambda f: abs(f - k))]
        x0 = int(min(max(me["cx"] - 480, 0), W - 960))          # only the part the upright picture can show
        r = det(np.ascontiguousarray(frames[k][:, x0:x0 + 960]), verbose=False, imgsz=1088, classes=[32], conf=0.06)[0]
        seen[k] = [(x0 + float(x), float(y)) for x, y, _, _ in r.boxes.xywh.cpu().numpy()]
    for k in list(seen):                                # balls lying on the sand
        seen[k] = [b for b in seen[k] if sum(any(math.hypot(b[0] - c[0], b[1] - c[1]) < 6 for c in seen[g])
                                              for g in seen if g != k and abs(g - k) <= 3) < 2]
    # dive / dig: the touch comes before the body lies on the sand
    a, z, late = (k0 - 9, k0 + 2, 0.03) if low else (k0 - 4, k0 + 4, 0.1)
    near = []
    for k in range(a, z + 1):
        f = min(mine, key=lambda f: abs(f - k))
        if abs(f - k) <= 2:
            near += [(math.hypot(b[0] - mine[f]["cx"], b[1] - mine[f]["cy"]) / unit + late * abs(k - k0), k, b)
                     for b in seen.get(k, [])]
    if not near or min(near)[0] > 1.6:
        return {}
    _, k, b = min(near)
    out = {k: b}
    for step in (1, -1):
        last, lk = b, k
        for g in range(k + step, hi if step > 0 else lo - 1, step):
            c = min(seen[g], key=lambda q: math.hypot(q[0] - last[0], q[1] - last[1]), default=None)
            if c and math.hypot(c[0] - last[0], c[1] - last[1]) < 0.4 * unit + 1.2 * unit * abs(g - lk):
                out[g], last, lk = c, c, g
            elif abs(g - lk) > 4:
                break
    return out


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
    k0, dets, frames, crops = int(round(moment * FPS)), [], {}, []
    while True:
        b = p.stdout.read(W * H * 3)
        if len(b) < W * H * 3:
            break
        img, k, cur = np.frombuffer(b, np.uint8).reshape(H, W, 3), len(dets), []
        if ball and -15 <= k - k0 <= 10:
            frames[k] = img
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
                       for f, (x, y) in sorted(_ball(frames, dets, mine, k0, unit, kind in ("dive", "dig")).items())]
    return out


if __name__ == "__main__":                              # used by the Docker build: fetch the model
    sys.exit(0 if net() else 1)
