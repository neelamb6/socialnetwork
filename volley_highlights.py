#!/usr/bin/env python3
"""
volley_highlights.py - find rallies in a volleyball video and cut highlight clips.

How it works
  1. Tracks the ball as a small bright moving dot in the sky area (night games).
  2. A rally = ball seen in most seconds, with at most --max-empty empty seconds
     in a row, lasting at least --min-rally seconds. Casual tossing while
     waiting is short and patchy, so it is skipped. Camera bumps are ignored.
  3. Longer rallies rank higher.
  4. Cuts each rally (with padding) from the ORIGINAL video, plus a
     combined highlight reel.

Requirements
  brew install ffmpeg && python3 -m pip install --user numpy

Usage
  python3 volley_highlights.py ~/Downloads/IMG_0446.MOV
  python3 volley_highlights.py match.mov --min-rally 15 --top 10 --out highlights
"""
import argparse, os, subprocess, sys, shutil
import numpy as np

def _ffmpeg():
    p = shutil.which("ffmpeg")
    if p: return p
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        sys.exit("ffmpeg not found. Run: python3 -m pip install --user numpy imageio-ffmpeg")
FFMPEG = _ffmpeg()

SR = 16000  # audio sample rate for analysis


def run(cmd):
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True).stdout


def duration(path):
    import re
    p = subprocess.run([FFMPEG, "-i", path], stderr=subprocess.PIPE, stdout=subprocess.PIPE)
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", p.stderr.decode(errors="ignore"))
    return int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])


# ---------- audio: ball-contact detection ----------
def load_audio(path):
    raw = run([FFMPEG, "-v", "error", "-i", path, "-vn", "-ac", "1", "-ar", str(SR),
               "-af", "highpass=f=800,lowpass=f=5000", "-f", "s16le", "-"])
    return np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0


def detect_hits(audio, sensitivity=3.0):
    hop = int(SR * 0.01)  # 10 ms frames
    n = len(audio) // hop
    if n < 10:
        return np.array([])
    frames = audio[: n * hop].reshape(n, hop)
    energy = np.log1p(1000 * (frames ** 2).mean(axis=1))
    flux = np.maximum(0, np.diff(energy, prepend=energy[0]))  # rises only
    # adaptive threshold: local median + k * local MAD over ~3 s window
    win = 300
    pad = np.pad(flux, win // 2, mode="edge")
    from numpy.lib.stride_tricks import sliding_window_view
    w = sliding_window_view(pad, win)[: n]
    med = np.median(w, axis=1)
    mad = np.median(np.abs(w - med[:, None]), axis=1) + 1e-6
    thr = med + sensitivity * 1.4826 * mad + 0.05
    peaks, strength = [], []
    last = -999
    for i in range(1, n - 1):
        if flux[i] > thr[i] and flux[i] >= flux[i - 1] and flux[i] >= flux[i + 1]:
            if i - last > 25:  # min 250 ms between contacts
                peaks.append(i)
                strength.append(flux[i])
                last = i
    return np.array(peaks) * 0.01, np.array(strength)


def calibrate(hits, strength, total, max_gap, min_rally, min_hits, max_rally, max_cov):
    """Raise the hit-strength threshold until rallies look realistic:
    no rally longer than max_rally and total coverage <= max_cov of the video.
    Background noise is weaker than real ball contacts, so it drops out first."""
    best = None
    for p in [0, 40, 55, 65, 72, 78, 83, 87, 90, 92, 94, 95.5, 97, 98]:
        cut = np.percentile(strength, p) if len(strength) else 0
        h = hits[strength >= cut]
        r = find_rallies(h, None, 1, max_gap, min_rally, min_hits)
        if not r:
            break
        cov = sum(x["length"] for x in r) / total
        longest = max(x["length"] for x in r)
        best = (p, h, cov, longest)
        if cov <= max_cov and longest <= max_rally:
            return best
    return best


# ---------- video: motion energy ----------
def motion_curve(path, fps=5):
    w, h = 64, 36
    raw = run([FFMPEG, "-v", "error", "-i", path, "-an",
               "-vf", f"fps={fps},scale={w}:{h},format=gray",
               "-f", "rawvideo", "-"])
    f = np.frombuffer(raw, np.uint8).reshape(-1, h, w).astype(np.float32)
    if len(f) < 2:
        return np.zeros(1), fps
    m = np.abs(np.diff(f, axis=0)).mean(axis=(1, 2))
    m = np.concatenate([[m[0]], m])
    k = np.ones(fps) / fps
    return np.convolve(m, k, mode="same"), fps


# ---------- rally grouping ----------
def find_rallies(hits, motion, mfps, max_gap, min_rally, min_hits):
    rallies = []
    if len(hits) == 0:
        return rallies
    start = prev = hits[0]
    count = 1
    for t in list(hits[1:]) + [None]:
        if t is not None and t - prev <= max_gap:
            prev, count = t, count + 1
            continue
        length = prev - start
        if length >= min_rally and count >= min_hits:
            a, b = int(start * mfps), max(int(prev * mfps), int(start * mfps) + 1)
            mot = float(motion[a:b].mean()) if motion is not None and b <= len(motion) else 0.0
            rallies.append({"start": start, "end": prev, "length": length,
                            "hits": count, "motion": mot})
        if t is not None:
            start = prev = t
            count = 1
    if rallies:
        mmax = max(r["motion"] for r in rallies) or 1
        lmax = max(r["length"] for r in rallies)
        hmax = max(r["hits"] for r in rallies)
        for r in rallies:
            r["score"] = round(0.5 * r["length"] / lmax + 0.3 * r["hits"] / hmax
                               + 0.2 * r["motion"] / mmax, 3)
    return rallies


def split_long(hits, max_rally, max_gap):
    """Recursively split any run of hits longer than max_rally at its widest gap."""
    out, stack = [], [np.asarray(hits)]
    while stack:
        h = stack.pop()
        if len(h) < 2 or h[-1] - h[0] <= max_rally:
            out.append(h); continue
        g = np.diff(h); k = int(np.argmax(g))
        stack += [h[: k + 1], h[k + 1:]]
    return out


def ball_track(path, top=0.30, fps=10, w=320, h=180):
    """Per frame: 1 if a single small bright moving blob (the ball) is in the
    sky area (top part of frame), else 0. Also returns whole-frame movement."""
    hh = int(h * top)
    pr = subprocess.Popen([FFMPEG, "-v", "error", "-i", path, "-an", "-vf",
                           f"fps={fps},scale={w}:{h},format=gray", "-f", "rawvideo", "-"],
                          stdout=subprocess.PIPE)
    buf, ball, mot, prev, last_c = [], [], [], None, None
    while True:
        b = pr.stdout.read(w * h)
        if len(b) < w * h:
            break
        full = np.frombuffer(b, np.uint8).reshape(h, w).astype(np.int16)
        mot.append(0.0 if prev is None else float(np.abs(full - prev).mean()))
        prev = full
        f = full[:hh]
        buf.append(f)
        buf = buf[-30:]
        bg = np.median(np.stack(buf[::3]), axis=0) if len(buf) >= 6 else f
        ys, xs = np.nonzero((f - bg > 35) & (f > 110))
        hit = 0
        if 2 <= len(ys) <= 30 and np.ptp(ys) <= 8 and np.ptp(xs) <= 8:
            c = (ys.mean(), xs.mean())
            # a ball in flight moves fast; a ball held or bounced while walking does not
            if last_c is not None and np.hypot(c[0] - last_c[0], c[1] - last_c[1]) >= 2.5:
                hit = 1
            last_c = c
        else:
            last_c = None
        ball.append(hit)
    pr.wait()
    return np.array(ball), np.array(mot), fps


def ball_rallies(ball, mot, fps, per_sec, max_empty, min_rally, max_rally, min_fill, shake,
                 serve_break=4, edge=3):
    """Rally = ball seen (>= per_sec frames) in most seconds, with no more than
    max_empty empty seconds in a row, lasting >= min_rally seconds."""
    n = len(ball) // fps
    if n == 0:
        return []
    bs = ball[: n * fps].reshape(n, fps).sum(1)
    ms = mot[: n * fps].reshape(n, fps).mean(1)
    seen = (bs >= per_sec) & (ms < shake)
    out, i = [], 0
    while i < n:
        if not seen[i]:
            i += 1
            continue
        j, last, gap = i, i, 0
        while j + 1 < n:
            j += 1
            if seen[j]:
                last, gap = j, 0
            else:
                gap += 1
                if gap > max_empty:
                    break
        s0, e0 = i, last + 1
        L = e0 - s0
        fill = seen[s0:e0].mean()
        # must begin with a serve: a calm break before it, and not at the very
        # start of the recording (that means the video began mid-rally)
        quiet_before = s0 >= edge and not seen[max(0, s0 - serve_break):s0].any()
        if L >= min_rally and fill >= min_fill and quiet_before:
            if L > max_rally:
                e0 = s0 + int(max_rally)
                L = e0 - s0
            out.append({"start": float(s0), "end": float(e0), "length": float(L),
                        "hits": int(seen[s0:e0].sum()), "motion": float(ms[s0:e0].mean())})
        i = last + 1
    if out:
        lmax = max(r["length"] for r in out)
        for r in out:
            r["score"] = round(r["length"] / lmax, 3)
    return out


def motion_rallies(motion, fps, active, shake, min_rally, max_rally, bridge):
    """Rally = sustained player movement. Standing between points is calm
    (~1.0-1.4); live play is ~1.8-4; camera bumps are huge (>shake) and ignored."""
    win = max(1, int(fps * 2))
    sm = np.convolve(motion, np.ones(win) / win, mode="same")   # 2 s smoothing
    on = (sm >= active) & (sm < shake)
    # close short dips (a quick pause inside a rally)
    segs, i, n = [], 0, len(on)
    while i < n:
        if on[i]:
            j = i
            while j < n and on[j]:
                j += 1
            segs.append([i / fps, j / fps]); i = j
        else:
            i += 1
    merged = []
    for s0, e0 in segs:
        if merged and s0 - merged[-1][1] <= bridge:
            merged[-1][1] = e0
        else:
            merged.append([s0, e0])
    out = []
    for s0, e0 in merged:
        L = e0 - s0
        if L < min_rally:
            continue
        if L > max_rally:  # keep the most active max_rally window
            a0, b0 = int(s0 * fps), int(e0 * fps); w = int(max_rally * fps)
            c = np.convolve(sm[a0:b0], np.ones(w), mode="valid")
            k = int(np.argmax(c)); s0 = (a0 + k) / fps; e0 = s0 + max_rally; L = max_rally
        seg = sm[int(s0 * fps):int(e0 * fps)]
        out.append({"start": s0, "end": e0, "length": L, "hits": 0,
                    "motion": float(seg.mean())})
    if out:
        lmax = max(r["length"] for r in out); mmax = max(r["motion"] for r in out)
        for r in out:
            r["score"] = round(0.7 * r["length"] / lmax + 0.3 * r["motion"] / mmax, 3)
    return out


def fmt(t):
    return f"{int(t // 60):02d}:{t % 60:05.2f}"


def cut(src, start, dur, dst):
    # re-encode for frame-accurate cuts
    run([FFMPEG, "-v", "error", "-y", "-ss", f"{start:.2f}", "-i", src, "-t", f"{dur:.2f}",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", dst])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("video")
    ap.add_argument("--out", default="highlights", help="output folder")
    ap.add_argument("--sky", type=float, default=0.30, help="top fraction of frame searched for the ball")
    ap.add_argument("--per-sec", type=int, default=2, help="ball frames needed for a second to count")
    ap.add_argument("--max-empty", type=int, default=3, help="seconds without ball allowed inside a rally")
    ap.add_argument("--min-fill", type=float, default=0.6, help="share of rally seconds with ball seen")
    ap.add_argument("--shake", type=float, default=8.0, help="movement above this = camera moving, ignored")
    ap.add_argument("--min-rally", type=float, default=20.0, help="min rally length (s)")
    ap.add_argument("--serve-break", type=int, default=4,
                    help="seconds of no ball flight needed before a serve")
    ap.add_argument("--top", type=int, default=0, help="keep only the N best rallies (0 = all)")
    ap.add_argument("--reel-max", type=float, default=90.0,
                    help="highlight reel uses best rallies up to this many seconds (0 = all)")
    ap.add_argument("--pre", type=float, default=1.0, help="seconds before first contact")
    ap.add_argument("--post", type=float, default=2.0, help="seconds after last contact")
    ap.add_argument("--max-rally", type=float, default=60.0, help="longest rally clip (s)")
    ap.add_argument("--no-cut", action="store_true", help="only list rallies, don't cut")
    a = ap.parse_args()


    total = duration(a.video)
    print(f"Video length: {fmt(total)}")
    print("Tracking the ball...")
    ball, mot, bfps = ball_track(a.video, a.sky)
    rallies = ball_rallies(ball, mot, bfps, a.per_sec, a.max_empty, a.min_rally,
                           a.max_rally, a.min_fill, a.shake, a.serve_break)
    if not rallies:
        print("No rallies found in this video.")
        sys.exit(3)
    chosen = sorted(rallies, key=lambda r: -r["score"])
    if a.top:
        chosen = chosen[: a.top]
    chosen.sort(key=lambda r: r["start"])  # keep match order

    os.makedirs(a.out, exist_ok=True)
    print(f"\n{len(rallies)} rallies found, keeping {len(chosen)}:")
    for i, r in enumerate(chosen, 1):
        print(f"  rally_{i:02d}  {fmt(r['start'])} - {fmt(r['end'])}  "
              f"{r['length']:5.1f}s")
    if a.no_cut:
        return

    print("\nCutting clips...")
    clips = []
    for i, r in enumerate(chosen, 1):
        s = max(0, r["start"] - a.pre)
        e = min(total, r["end"] + a.post)
        dst = os.path.join(a.out, f"rally_{i:02d}.mp4")
        cut(a.video, s, e - s, dst)
        clips.append(dst)
        print(f"  {dst}")

    # reel = best-scoring clips that fit in --reel-max, shown in match order
    lens = [min(total, r["end"] + a.post) - max(0, r["start"] - a.pre) for r in chosen]
    order = sorted(range(len(chosen)), key=lambda i: -chosen[i]["score"])
    pick, used = [], 0.0
    for i in order:
        if a.reel_max and used + lens[i] > a.reel_max and pick:
            continue
        pick.append(i); used += lens[i]
    reel_clips = [clips[i] for i in sorted(pick)]
    lst = os.path.join(a.out, "list.txt")
    with open(lst, "w") as f:
        for c in reel_clips:
            f.write(f"file '{os.path.abspath(c)}'\n")
    reel = os.path.join(a.out, "highlight_reel.mp4")
    run([FFMPEG, "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", reel])
    os.remove(lst)
    print(f"\nDone. Highlight reel ({len(reel_clips)} rallies, {used:.0f}s): {reel}")


if __name__ == "__main__":
    main()
