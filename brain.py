#!/usr/bin/env python3
"""Freeze the best play of a Reel for a few seconds while a "brain at work" card flashes above the player
(symbols, graphs, formulas, a play diagram), then let the play happen.

  python3 brain.py clip.mp4 out.mp4 [math|physics|science|gameplan]     try it on any clip, nothing is posted
Used by ig_reels.py when REEL_FREEZE=1. Every picture and sound here is drawn by this file (nothing to license)."""
import io, math, os, random, re, subprocess, sys

THEMES = ("math", "physics", "science", "gameplan")
FPS = 30                                                 # of the card animation
YELLOW, INK, BLACK = (255, 236, 140), (30, 30, 34), (14, 9, 8)
PAPER, CHALK, RED = (240, 247, 118), (240, 240, 235), (224, 92, 84)
PUNCH = {
    "smash": ["= SMASH IT", "ANSWER: HIT HARD", "SOLUTION: BOOM", "= NO MERCY", "x = SMASH", "ANSWER: BYE, BALL", "= FULL SEND", "RESULT: OUCH"],
    "block": ["= NOPE", "ANSWER: A WALL", "SOLUTION: HANDS UP", "= ROOF", "x = BLOCK", "ANSWER: DENIED", "= RETURN TO SENDER", "RESULT: WALL"],
    "dive": ["= JUST DIVE", "ANSWER: EAT SAND", "SOLUTION: FLY", "= WORTH IT", "x = DIVE", "ANSWER: LAUNCH", "= NO FEAR", "RESULT: SANDY"],
    "dig": ["= GOT IT", "ANSWER: DIG", "SOLUTION: GET LOW", "= NOT TODAY", "x = SAVE"],
}
SYMBOLS = [r"\theta", r"\pi", r"\int", r"\partial", r"\Pi", r"\Sigma", r"\infty", r"\Delta", r"\delta", r"\sqrt{x}",
           r"\lambda", r"\phi", r"\nabla", r"\Omega"]
FORMULAS = {
    "math": [r"\int_a^b f(x)\,dx = F(b)-F(a)", r"e^{i\pi}+1=0", r"x=\frac{-b\pm\sqrt{b^2-4ac}}{2a}",
             r"\sin^2\theta+\cos^2\theta=1", r"\frac{d}{dx}\,\sin x=\cos x", r"\sum_{n=0}^{\infty}\frac{x^n}{n!}=e^x",
             r"a^2+b^2=c^2", r"\lim_{x\to 0}\frac{\sin x}{x}=1", r"\cos 2\theta = 1-2\sin^2\theta",
             r"\frac{\partial f}{\partial x}=2x+3y"],
    "physics": [r"F=m\,a", r"y=x\tan\theta-\frac{g\,x^2}{2v_0^2\cos^2\theta}", r"E_k=\frac{1}{2}mv^2", r"p=m\,v",
                r"v=v_0+g\,t", r"g=9.81\ m/s^2", r"h=\frac{v_0^2\sin^2\theta}{2g}", r"F_{AB}=-F_{BA}",
                r"J=F\,\Delta t=\Delta p", r"\omega=\frac{d\theta}{dt}"],
}
FORMULAS["science"] = [r"E=m\,c^2", r"\mathrm{H_2O}", r"\mathrm{C_6H_{12}O_6+6\,O_2\rightarrow 6\,CO_2+6\,H_2O}", r"PV=nRT", r"f=\frac{1}{T}",
                       r"\lambda=\frac{v}{f}", r"\rho=\frac{m}{V}", r"P=\frac{W}{t}", r"\mathrm{NaCl}", r"\mathrm{SiO_2}"]
FORMULAS["gameplan"] = FORMULAS["physics"] + FORMULAS["math"]
PAPERS = [PAPER, (250, 246, 226), (190, 226, 250), (250, 206, 214), (206, 242, 200)]
GLOWS = [YELLOW, (140, 226, 255), (255, 150, 190), (160, 245, 170)]


# ------------------------------------------------------------------ drawing
def _font(size):
    from PIL import ImageFont
    import ig_reels as ig
    f = ig.font()
    return ImageFont.truetype(f, size) if f else ImageFont.load_default(size)


_TEX = {}


def tex(s, px, color):
    """Formula as a transparent picture about `px` high per line (matplotlib's own math fonts, no LaTeX)."""
    from PIL import Image
    if (s, px, color) not in _TEX:
        import matplotlib
        matplotlib.use("Agg")
        from matplotlib.figure import Figure
        with matplotlib.rc_context({"mathtext.fontset": "cm"}):
            f = Figure(figsize=(0.1, 0.1), dpi=100)
            f.text(0, 0, f"${s}$", fontsize=px * 0.72, color=[c / 255 for c in color])
            b = io.BytesIO(); f.savefig(b, format="png", transparent=True, bbox_inches="tight", pad_inches=px / 100)
        im = Image.open(io.BytesIO(b.getvalue())).convert("RGBA")
        _TEX[(s, px, color)] = im.crop(im.getchannel("A").getbbox())      # matplotlib's own box cuts tall signs
    return _TEX[(s, px, color)]


def _fit(im, w, h):
    k = min(w / im.width, h / im.height, 1.0)
    return im if k >= 1 else im.resize((max(1, int(im.width * k)), max(1, int(im.height * k))), 1)


def _centre(card, im, dx=0, dy=0):
    card.alpha_composite(im, (max(0, (card.width - im.width) // 2 + dx), max(0, (card.height - im.height) // 2 + dy)))


def _blank(w, h, color):
    from PIL import Image
    return Image.new("RGBA", (w, h), color + (255,))


def c_symbol(w, h, p, s):
    from PIL import ImageFilter
    c = _blank(w, h, BLACK)
    s, col = s
    im = _fit(tex(s, int(h * 0.62), col), int(w * 0.7), int(h * 0.7))
    k = 1 + 0.10 * p
    im = im.resize((int(im.width * k), int(im.height * k)), 1)
    layer = _blank(w, h, BLACK); layer.putalpha(0)
    _centre(layer, im)
    c.alpha_composite(layer.filter(ImageFilter.GaussianBlur(h * 0.03)))
    c.alpha_composite(layer)
    return c


def c_wave(w, h, p, _):
    """A point runs round a circle and draws its sine wave."""
    from PIL import ImageDraw
    c = _blank(w, h, BLACK); d = ImageDraw.Draw(c); lw = max(2, h // 110)
    r, cx, cy = h * 0.27, w * 0.24, h * 0.52
    for i in range(-3, 4):
        d.line([(cx - r * 1.25, cy + i * r / 2.6), (cx + r * 1.25, cy + i * r / 2.6)], fill=(70, 62, 66), width=1)
        d.line([(cx + i * r / 2.6, cy - r * 1.25), (cx + i * r / 2.6, cy + r * 1.25)], fill=(70, 62, 66), width=1)
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=RED, width=lw)
    x0, x1 = w * 0.47, w * 0.95
    d.line([(x0, cy), (x1, cy)], fill=CHALK, width=lw); d.line([(x0, cy - r * 1.3), (x0, cy + r * 1.3)], fill=CHALK, width=lw)
    a = 0.3 + p * 2 * math.pi
    pts = [(x0 + (x1 - x0) * i / 80 * a / (2.2 * math.pi), cy - r * math.sin(a * i / 80)) for i in range(81)]
    d.line(pts, fill=RED, width=lw + 1, joint="curve")
    px, py = cx + r * math.cos(a), cy - r * math.sin(a)
    d.line([(cx, cy), (px, py)], fill=YELLOW, width=lw); d.line([(px, py), pts[-1]], fill=YELLOW, width=1)
    d.ellipse([px - lw * 2, py - lw * 2, px + lw * 2, py + lw * 2], fill=YELLOW)
    c.alpha_composite(_fit(tex(r"y=\sin\theta", int(h * 0.13), CHALK), w // 2, h // 5), (int(w * 0.66), int(h * 0.05)))
    return c


def c_page(w, h, p, seed):
    """A page of a textbook, moved a little like somebody is searching it."""
    from PIL import ImageDraw
    theme, n, paper = seed
    r = random.Random(n)
    c = _blank(w, h, paper); d = ImageDraw.Draw(c)
    y, lh = -int(h * 0.10 * p) + int(h * 0.05), int(h * 0.062)
    forms = r.sample(FORMULAS[theme], 3)
    for i, f in enumerate(forms):
        for _ in range(r.choice((1, 2))):
            x = int(w * 0.06)
            while x < w * 0.9:
                L = int(w * r.uniform(0.04, 0.13))
                d.rounded_rectangle([x, y, min(x + L, int(w * 0.94)), y + lh * 0.38], 2, fill=tuple(int(v * 0.42) for v in paper))
                x += L + int(w * 0.018)
            y += lh
        im = _fit(tex(f, int(h * 0.17), INK), int(w * 0.84), int(h * 0.24))
        c.alpha_composite(im, (int(w * 0.08), max(0, y + 2)))
        if i == 1:                                       # the important one gets circled
            b = [w * 0.05, y - 3, w * 0.11 + im.width, y + im.height + 8]
            d.arc(b, -80, -80 + 360 * min(1, p * 1.6), fill=(214, 40, 40), width=max(2, h // 70))
        y += im.height + int(lh * 0.6)
    return c


def c_arc(w, h, p, _):
    """Flight of the ball over the net."""
    from PIL import ImageDraw
    c = _blank(w, h, (18, 38, 66)); d = ImageDraw.Draw(c); lw = max(2, h // 90)
    for i in range(1, 12):
        d.line([(w * i / 12, 0), (w * i / 12, h)], fill=(32, 58, 92)); d.line([(0, h * i / 8), (w, h * i / 8)], fill=(32, 58, 92))
    gy = h * 0.86
    d.line([(w * 0.04, gy), (w * 0.96, gy)], fill=CHALK, width=lw)
    d.line([(w * 0.5, gy), (w * 0.5, h * 0.46)], fill=CHALK, width=lw * 2)
    pos = lambda u: (w * (0.12 + 0.76 * u), gy - h * 0.10 - h * 2.35 * u * (1 - u))
    n = max(2, int(30 * min(1, p * 1.15)))
    for i in range(n):
        x, y = pos(i / 30); q = lw * 0.9
        d.ellipse([x - q, y - q, x + q, y + q], fill=YELLOW)
    x, y = pos(n / 30); q = h * 0.055
    d.ellipse([x - q, y - q, x + q, y + q], fill=YELLOW, outline=(60, 110, 190), width=lw)
    x, y = pos(0)
    d.line([(x, y), (x + w * 0.13, y - h * 0.30)], fill=RED, width=lw + 1); d.line([(x, y), (x + w * 0.16, y)], fill=CHALK, width=1)
    c.alpha_composite(tex(r"\theta", int(h * 0.12), CHALK), (int(x + w * 0.10), int(y - h * 0.15)))
    c.alpha_composite(tex(r"v_0", int(h * 0.13), RED), (int(x + w * 0.02), int(y - h * 0.37)))
    c.alpha_composite(tex(r"g\downarrow", int(h * 0.13), CHALK), (int(w * 0.84), int(h * 0.08)))
    return c


def c_board(w, h, p, seed):
    """Coach's board: our O's, their X's, and the plan."""
    from PIL import ImageDraw
    r = random.Random(seed)
    c = _blank(w, h, (24, 74, 58)); d = ImageDraw.Draw(c); lw = max(2, h // 80)
    b = [w * 0.07, h * 0.10, w * 0.93, h * 0.90]
    d.rectangle(b, outline=CHALK, width=lw); d.line([(w * 0.5, h * 0.03), (w * 0.5, h * 0.97)], fill=CHALK, width=lw * 2)
    q = h * 0.055
    us = [(w * r.uniform(*xr), h * y) for xr, y in (((0.14, 0.2), 0.26), ((0.32, 0.42), 0.5), ((0.14, 0.24), 0.74))]
    them = [(w * r.uniform(*xr), h * y) for xr, y in (((0.58, 0.64), 0.4), ((0.76, 0.84), 0.26), ((0.72, 0.8), 0.72))]
    for x, y in us:
        d.ellipse([x - q, y - q, x + q, y + q], outline=YELLOW, width=lw)
    for x, y in them:
        d.line([(x - q, y - q), (x + q, y + q)], fill=RED, width=lw + 1); d.line([(x - q, y + q), (x + q, y - q)], fill=RED, width=lw + 1)
    a, e = us[1], (w * 0.88, h * r.choice((0.47, 0.84)))
    m = (w * 0.56, h * 0.12)
    n = max(2, int(24 * min(1, p * 1.3)))
    pts = [((1 - u) ** 2 * a[0] + 2 * u * (1 - u) * m[0] + u * u * e[0], (1 - u) ** 2 * a[1] + 2 * u * (1 - u) * m[1] + u * u * e[1])
           for u in (i / 24 for i in range(n + 1))]
    for i in range(0, len(pts) - 1, 2):
        d.line([pts[i], pts[i + 1]], fill=CHALK, width=lw + 1)
    if n >= 24:
        for s in (2.5, -2.5):
            t = math.atan2(pts[-1][1] - pts[-3][1], pts[-1][0] - pts[-3][0]) + s
            d.line([pts[-1], (pts[-1][0] + q * 1.4 * math.cos(t), pts[-1][1] + q * 1.4 * math.sin(t))], fill=CHALK, width=lw + 1)
    return c


def c_text(w, h, p, text):
    """Closing line, or the loading bar when text ends with %."""
    from PIL import ImageDraw
    c = _blank(w, h, BLACK); d = ImageDraw.Draw(c)
    bar = text.endswith("%")
    if bar:
        text = text[:-1]
    size = int(h * 0.24)
    while size > 10 and d.textlength(text, font=_font(size)) > w * 0.88:
        size -= 1
    grow = 1.0 if bar else min(1.0, 0.75 + p * 1.6)
    f = _font(max(10, int(size * grow)))
    d.text((w / 2, h * (0.38 if bar else 0.5)), text, font=f, fill=CHALK if bar else YELLOW, anchor="mm")
    if bar:
        x0, x1, y0, y1 = w * 0.12, w * 0.88, h * 0.60, h * 0.72
        d.rectangle([x0, y0, x1, y1], outline=CHALK, width=max(2, h // 90))
        d.rectangle([x0 + 4, y0 + 4, x0 + 4 + (x1 - x0 - 8) * min(1, p * 1.05), y1 - 4], fill=YELLOW)
    return c


def c_triangle(w, h, p, _):
    """a2 + b2 = c2, one square after the other."""
    from PIL import ImageDraw
    c = _blank(w, h, (38, 30, 58)); d = ImageDraw.Draw(c); lw = max(2, h // 90); u = h * 0.075
    x, y = w * 0.46, h * 0.66
    A, B, C = (x, y), (x + 4 * u, y), (x, y - 3 * u)
    sq = [([A, B, (B[0], B[1] + 3.2 * u), (A[0], A[1] + 3.2 * u)], (70, 120, 190)), ([A, C, (C[0] - 3 * u, C[1]), (A[0] - 3 * u, A[1])], (190, 84, 84)),
          ([C, B, (B[0] + 3 * u, B[1] - 4 * u), (C[0] + 3 * u, C[1] - 4 * u)], (200, 170, 70))]
    for i, (pts, col) in enumerate(sq):
        if p * 3.4 > i + 0.4:
            d.polygon(pts, fill=col); d.line(pts + pts[:1], fill=CHALK, width=lw)
    d.polygon([A, B, C], fill=(38, 30, 58)); d.line([A, B, C, A], fill=CHALK, width=lw + 1)
    c.alpha_composite(_fit(tex("a^2+b^2=c^2", int(h * 0.13), CHALK), int(w * 0.4), h // 5), (int(w * 0.03), int(h * 0.05)))
    return c


def c_atom(w, h, p, seed):
    """Electrons going round."""
    from PIL import Image, ImageDraw
    c = _blank(w, h, (10, 34, 34)); cx, cy = w / 2, h / 2; lw = max(2, h // 100); a, b = h * 0.42, h * 0.15
    d = ImageDraw.Draw(c); n = random.Random(seed).choice((2, 3))
    for i in range(n):
        r = math.pi * i / n + 0.3
        at = lambda q: (cx + a * math.cos(q) * math.cos(r) - b * math.sin(q) * math.sin(r), cy + a * math.cos(q) * math.sin(r) + b * math.sin(q) * math.cos(r))
        d.line([at(2 * math.pi * k / 60) for k in range(61)], fill=(110, 190, 180), width=lw)
        x, y = at(2 * math.pi * (1.3 * p + i / 3)); q = h * 0.034
        d.ellipse([x - q, y - q, x + q, y + q], fill=YELLOW)
    for k in range(7):
        x, y, q = cx + h * 0.045 * math.cos(k * 2.4) * (k > 0), cy + h * 0.045 * math.sin(k * 2.4) * (k > 0), h * 0.04
        d.ellipse([x - q, y - q, x + q, y + q], fill=RED if k % 2 else (90, 140, 210), outline=BLACK)
    return c


def c_pulse(w, h, p, seed):
    """Heartbeat line."""
    from PIL import ImageDraw
    c = _blank(w, h, (8, 26, 16)); d = ImageDraw.Draw(c); lw = max(2, h // 80)
    for i in range(1, 12):
        d.line([(w * i / 12, 0), (w * i / 12, h)], fill=(16, 50, 32)); d.line([(0, h * i / 8), (w, h * i / 8)], fill=(16, 50, 32))
    beat = [(0, 0), (.30, 0), (.36, -.10), (.42, 0), (.47, .08), (.52, -.85), (.58, .35), (.63, 0), (.75, -.14), (.84, 0), (1, 0)]
    pts = [((k + x) / 3 * w, h * 0.56 + y * h * 0.44) for k in range(3) for x, y in beat]
    end = w * min(1, p * 1.1); vis = [q for q in pts if q[0] <= end]
    if len(vis) > 1:
        d.line(vis, fill=(110, 235, 140), width=lw + 1, joint="curve")
    if vis:
        q = h * 0.03; x, y = vis[-1]; d.ellipse([x - q, y - q, x + q, y + q], fill=CHALK)
    return c


def c_power(w, h, p, seed):
    """Power meter running into the red."""
    from PIL import ImageDraw
    c = _blank(w, h, (30, 30, 36)); d = ImageDraw.Draw(c); cx, cy, r = w / 2, h * 0.80, h * 0.60
    for i in range(12):
        col = (90, 190, 110) if i < 5 else (236, 200, 90) if i < 9 else RED
        d.arc([cx - r, cy - r, cx + r, cy + r], 180 + i * 15 + 1, 180 + (i + 1) * 15 - 1, fill=col, width=int(h * 0.13))
    a = math.pi * (1 - min(1, p * 1.25) * 0.95 - 0.02 * math.sin(p * 40))
    d.line([(cx, cy), (cx + r * 0.80 * math.cos(a), cy - r * 0.80 * math.sin(a))], fill=CHALK, width=max(3, h // 45))
    d.ellipse([cx - h * .05, cy - h * .05, cx + h * .05, cy + h * .05], fill=CHALK)
    d.text((cx, h * 0.93), "POWER", font=_font(int(h * 0.09)), fill=CHALK, anchor="mm")
    return c


DRAWINGS = {"math": (c_wave, c_triangle), "physics": (c_arc, c_power), "science": (c_atom, c_pulse), "gameplan": (c_board,)}


def script(theme, kind, seconds, rng, answer=None):
    """[(seconds, draw function, its data)]: a different mix every time, always ending with the answer."""
    sy = iter(rng.sample(SYMBOLS, 6))
    page = lambda: (rng.uniform(0.30, 0.42), c_page, (theme, rng.randrange(10 ** 6), rng.choice(PAPERS)))
    sign = lambda: (rng.uniform(0.20, 0.30), c_symbol, (next(sy), rng.choice(GLOWS)))
    big = lambda f, s: (s, f, rng.randrange(10 ** 6))
    own = list(DRAWINGS[theme]); rng.shuffle(own)
    other = rng.choice([f for t, fs in DRAWINGS.items() if t != theme for f in fs])
    load = (0.55, c_text, rng.choice(["BRAIN LOADING%", "CALCULATING%", "THINKING%", "DOWNLOADING PLAN%", "ONE SEC%"]))
    seq = rng.choice([
        lambda: [sign(), page(), sign(), big(own[0], 1.05), sign(), page(), load],
        lambda: [big(own[0], 1.0), sign(), page(), sign(), page(), sign(), load],
        lambda: [page(), sign(), page(), big(own[0], 0.8), sign(), big(own[-1] if len(own) > 1 else other, 0.8)],
        lambda: [load, sign(), big(own[0], 1.0), page(), sign(), sign(), page()],
        lambda: [sign(), sign(), sign(), page(), big(own[0], 0.9), page(), big(other, 0.6)],
    ])()
    seq.append((0.80, c_text, answer or rng.choice(PUNCH.get(kind, PUNCH["smash"]))))
    k = seconds / sum(s[0] for s in seq)
    return [(s[0] * k, s[1], s[2]) for s in seq]


# ------------------------------------------------------------------ sound
def sound_track(path, cuts, seconds):
    """Soft tick at every card, a short rise before the play goes on."""
    import numpy as np, wave
    sr = 48000; n = int(seconds * sr); a = np.zeros(n)
    rng = np.random.default_rng(1)
    for i, t in enumerate(cuts):
        L = int(0.07 * sr); s = int(t * sr); L = min(L, n - s)
        if L <= 0:
            continue
        x = np.arange(L) / sr
        last = i == len(cuts) - 1
        a[s:s + L] += (0.30 * np.sin(2 * np.pi * (1500 if i % 2 else 1900) * x) * np.exp(-x * 90)
                       + 0.10 * rng.normal(size=L) * np.exp(-x * 160))
        if last:                                         # two-note "ding" for the answer
            for f, off in ((880, 0.0), (1318.5, 0.09)):
                q = s + int(off * sr); M = min(int(0.5 * sr), n - q); y = np.arange(M) / sr
                a[q:q + M] += 0.20 * np.sin(2 * np.pi * f * y) * np.exp(-y * 7) * np.minimum(1, y * 400)
    R = min(int(0.5 * sr), n); u = np.linspace(0, 1, R)
    noise = np.convolve(rng.normal(size=R), np.ones(24) / 24, "same")
    a[n - R:] += 0.35 * noise * u ** 3
    a[-240:] *= np.linspace(1, 0, 240)
    pcm = (np.clip(a, -0.9, 0.9) * 32767 * 0.7).astype("<i2")
    with wave.open(path, "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(sr); w.writeframes(np.repeat(pcm, 2).tobytes())


# ------------------------------------------------------------------ where and when
def _grab(cfg, video, t0, n, fps, W, H):
    import numpy as np
    r = subprocess.run([cfg["FFMPEG"], "-v", "error", "-ss", f"{max(0, t0):.3f}", "-i", video, "-an", "-vf", f"fps={fps},scale={W}:{H}",
                        "-frames:v", str(n), "-f", "rawvideo", "-pix_fmt", "bgr24", "-"], stdout=subprocess.PIPE)
    k = len(r.stdout) // (W * H * 3)
    return list(np.frombuffer(r.stdout[:k * W * H * 3], np.uint8).reshape(k, H, W, 3))


def _overlap(a, b):
    return max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))


def find_spot(cfg, video, play, w, h):
    """(freeze time, head of the player, card box): just before the touch, card over sky/trees and not over
    the player, the ball or other people."""
    import best_plays, ig_reels as ig, people
    W, H = 1280, 720
    # follow the player (and the ball) back from the play: at the freeze he can be a few metres away
    st = max(0.0, play["t"] - (2.8 if play["kind"] == "dive" else 1.6))
    trk = people.track(cfg, video, st, play["t"] - st + 0.4, play["t"] - st, play["box"], kind=play["kind"])
    if not trk or not trk.get("path"):
        return None
    moment = play["t"] - st
    if play["kind"] == "dive":
        # the play was found while he lies on the sand, maybe a second after the save: go back to when he went down
        for q in reversed([q for q in trk["path"] if q[0] <= moment]):
            if (q[4] - q[2]) * h > 1.15 * (q[3] - q[1]) * w:
                break
            moment = q[0]
    touch = st + best_plays.contact_time(trk, moment, play["kind"])
    lead = (0.40, 0.13) if play["kind"] in ("dive", "dig") else (0.33, 0.10)
    t0 = max(0.1, touch - lead[0]); fps = 15
    frames = _grab(cfg, video, t0, max(1, int((lead[0] - lead[1]) * fps) + 1), fps, W, H)
    if not frames:
        return None
    best = None
    for i, im in enumerate(frames):
        r = ig.pose_model()(im, verbose=False, imgsz=1280)[0]
        if r.keypoints is None:
            continue
        ppl = list(zip(r.boxes.xyxy.cpu().numpy(), r.keypoints.data.cpu().numpy()))
        if not ppl:
            continue
        at = min(trk["path"], key=lambda q: abs(st + q[0] - t0 - i / fps))
        if abs(st + at[0] - t0 - i / fps) > 0.2:
            continue
        me = (at[1] * W, at[2] * H, at[3] * W, at[4] * H)
        b, k = max(ppl, key=lambda q: people._iou(q[0], me))
        if people._iou(b, me) < 0.3:
            continue
        x0, y0, x1, y1 = [int(v) for v in b]
        g = im[max(0, y0):y1, max(0, x0):x1].mean(axis=2)
        sharp = float(abs(g[:, 1:] - g[:, :-1]).mean()) if g.shape[1] > 3 else 0
        score = sharp * (1 + 0.25 * i / max(1, len(frames) - 1))      # sharp, and rather close to the touch
        if best is None or score > best[0]:
            best = (score, t0 + i / fps, b, k, [q[0] for q in ppl if q[0] is not b], im)
    if not best:
        return None
    _, t, b, k, others, im = best
    face = [k[j] for j in range(5) if k[j][2] > 0.4]
    head = (float(sum(f[0] for f in face) / len(face)), float(sum(f[1] for f in face) / len(face))) if face else \
        ((b[0] + b[2]) / 2, b[1] + 0.08 * (b[3] - b[1]))
    balls = best_plays.ball_model()(im, verbose=False, imgsz=1280, classes=[32], conf=0.12)[0].boxes.xyxy.cpu().numpy()
    # far-away balls are easily missed in one picture: also where the tracking puts the ball
    balls = [tuple(q) for q in balls] + [(bx * W - 8, by * H - 8, bx * W + 8, by * H + 8) for bt, bx, by in trk.get("ball") or []
                                         if abs(st + bt - t) < 0.16]
    cw, ch = 0.30 * W, 0.30 * W * 0.66
    m = 0.02 * W; pick = None
    for x in range(int(m), int(W - cw - m) + 1, 16):
        for y in range(int(m), int(H - ch - m) + 1, 16):
            c = (x, y, x + cw, y + ch)
            grow = lambda q, g: (q[0] - g, q[1] - g, q[2] + g, q[3] + g)
            cost = math.hypot(x + cw / 2 - head[0], y + ch / 2 - head[1]) / W
            cost += 60 * _overlap(c, grow(b, 12)) / (cw * ch) + 6 * sum(_overlap(c, o) for o in others) / (cw * ch)
            cost += 3 * sum(_overlap(c, grow(q, 14)) > 0 for q in balls)
            gap = math.hypot(max(x - head[0], 0, head[0] - x - cw), max(y - head[1], 0, head[1] - y - ch))
            cost += 4 * max(0, 0.075 - gap / W)                       # room for the thought bubbles
            # nobody else of his size or bigger right at the card: it must read as the thought of this player
            cost += 0.35 * sum(math.hypot(max(x - (o[0] + o[2]) / 2, 0, (o[0] + o[2]) / 2 - x - cw), max(y - o[1], 0, o[1] - y - ch)) < 1.1 * gap
                               for o in others if o[3] - o[1] > 0.9 * (b[3] - b[1]))
            cost += 0.5 * max(0, (y + ch / 2 - head[1]) / H)          # rather above than below
            if pick is None or cost < pick[0]:
                pick = (cost, c)
    s = w / W
    return t, (head[0] * s, head[1] * s, (b[3] - b[1]) * s), tuple(v * s for v in pick[1])


# ------------------------------------------------------------------ the film
def add_freeze(cfg, src, out, play, theme=None, seconds=4.0, seed=None, answer=None):
    """Write `out`: src with a freeze at the play. Returns {"t", "seconds", "theme"}; None = no good spot."""
    from PIL import Image, ImageDraw
    import best_plays, ig_reels as ig
    rng = random.Random(seed)
    theme = theme if theme in THEMES else rng.choice(THEMES)
    dur, w, h = ig.probe(cfg, src)
    spot = find_spot(cfg, src, play, w, h)
    if not spot:
        return None
    t, head, box = spot
    info = subprocess.run([cfg["FFMPEG"], "-hide_banner", "-i", src], capture_output=True).stderr.decode(errors="ignore")
    m = re.search(r"Video:.*?([\d.]+) fps", info)
    f = float(m[1]) if m else 30.0
    rate, val = next(((r, v) for r, v in (("24000/1001", 23.976), ("24", 24), ("25", 25), ("30000/1001", 29.97), ("30", 30), ("50", 50),
                      ("60000/1001", 59.94), ("60", 60)) if abs(f - v) < 0.012), ("60", 60.0) if f > 45 else ("30", 30.0))
    if val < 24.5 and abs(f - val) > 0.012:
        rate, val = "30", 30.0
    K = int(round(t * val)); t = K / val                  # freeze on this exact picture
    N = int(round(seconds * val)); seconds = N / val
    seq = script(theme, play["kind"], seconds, rng, answer)
    starts = [sum(s[0] for s in seq[:i]) for i in range(len(seq))]
    wav = out + ".wav"; sound_track(wav, starts, seconds)

    tags = best_plays.color_tags(cfg, src)
    hdr = "arib-std-b67" in tags or "smpte2084" in tags
    matrix = "bt2020" if tags and "bt2020" in tags[1] else "bt709"
    dim = "colorchannelmixer=rr=0.78:gg=0.78:bb=0.78," if hdr else ""     # HDR white is far too bright for a card
    x, y, cw, ch = int(box[0]), int(box[1]), int(box[2] - box[0]) // 2 * 2, int(box[3] - box[1]) // 2 * 2
    aud = best_plays.sound(cfg, src)
    rate_max = int(min(20e6, 2.0e9 / (dur + seconds)))    # stays far below Instagram's 300 MB
    fc = (f"[0:v]fps={rate}:start_time=0,setsar=1,loop=loop={N}:size=1:start={K},setpts=N/({rate})/TB[b];"
          f"[1:v]{dim}scale=out_color_matrix={matrix}:out_range=tv,format=yuva420p,setpts=PTS-STARTPTS+{t:.5f}/TB[c];"
          f"[b][c]overlay=0:0:eof_action=pass:format=yuv420,format=yuv420p[v]")
    if aud:
        fc += (f";[{aud[1]}]aresample=48000:async=1:first_pts=0,aformat=sample_fmts=fltp:channel_layouts=stereo,asplit[p][q];"
               f"[p]atrim=0:{t:.5f},afade=t=out:st={max(0, t - 0.06):.3f}:d=0.06[a0];"
               f"[2:a]aformat=sample_fmts=fltp:channel_layouts=stereo[a1];"
               f"[q]atrim={t:.5f},asetpts=PTS-STARTPTS,afade=t=in:d=0.04[a2];[a0][a1][a2]concat=n=3:v=0:a=1[a]")
    else:
        fc += f";[2:a]adelay={int(t * 1000)}:all=1,apad=whole_dur={dur + seconds:.2f}[a]"
    p = subprocess.Popen([cfg["FFMPEG"], "-v", "error", "-y", "-i", src, "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{w}x{h}",
                          "-r", str(FPS), "-i", "-", "-i", wav, "-filter_complex", fc, "-map", "[v]", "-map", "[a]",
                          "-t", f"{dur + seconds:.3f}", "-c:v", "libx264", "-preset", "medium", "-crf", "16",
                          "-maxrate", str(rate_max), "-bufsize", str(rate_max * 2), "-profile:v", "high", "-pix_fmt", "yuv420p", *tags,
                          "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart", out],
                         stdin=subprocess.PIPE, stderr=open(out + ".err", "wb"))
    total = int(round(seconds * FPS)); lw = max(2, h // 360)
    near = (min(max(head[0], x), x + cw), min(max(head[1], y), y + ch))       # card edge nearest to the head
    dx, dy = near[0] - head[0], near[1] - head[1]; dist = math.hypot(dx, dy) or 1
    skip = min(0.4, 0.13 * head[2] / dist)              # start outside the hair
    try:
        for i in range(total):
            now = i / FPS
            j = max(k for k, s in enumerate(starts) if s <= now + 1e-6)
            fr = Image.new("RGBA", (w, h), (0, 0, 0, 0)); d = ImageDraw.Draw(fr)
            for n_, u in enumerate((skip, (skip + 0.84) / 2, 0.84)):        # thought bubbles from the head to the card
                if now >= 0.05 * n_:
                    r = h * (0.006 + 0.0045 * n_); px, py = head[0] + dx * u, head[1] + dy * u
                    d.ellipse([px - r, py - r, px + r, py + r], fill=(250, 250, 245, 255), outline=(20, 20, 20, 255), width=lw)
            if now >= 0.10:
                prog = min(1.0, (now - starts[j]) / seq[j][0])
                fr.alpha_composite(seq[j][1](cw, ch, prog, seq[j][2]), (x, y))
                d.rectangle([x - lw, y - lw, x + cw + lw - 1, y + ch + lw - 1], outline=(250, 250, 245, 255), width=lw)
            p.stdin.write(fr.tobytes())
        p.stdin.close()
    except BrokenPipeError:
        pass
    rc = p.wait(); err = open(out + ".err", errors="ignore").read().strip()
    for f_ in (wav, out + ".err"):
        os.remove(f_)
    if rc:
        raise RuntimeError("freeze effect: ffmpeg failed: " + err[-600:])
    return {"t": round(t, 2), "seconds": round(seconds, 2), "theme": theme}


def check():
    """Draw every card once, so a missing package or font shows up now."""
    rng = random.Random(1)
    for th in THEMES:
        for kind in PUNCH:
            for _ in range(6):
                for _, f, data in script(th, kind, 4.0, rng):
                    f(576, 380, 0.8, data)
    for s in sum(FORMULAS.values(), []) + SYMBOLS:
        tex(s, 40, CHALK)
    print("freeze cards  ok")


def main():
    if sys.argv[1:] == ["--check"]:
        return check()
    import best_plays, ig_reels as ig
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    cfg = ig.load_config()
    plays = best_plays.clip_plays(cfg, sys.argv[1])
    if not plays:
        sys.exit("No smash, block, dive or dig found in this clip.")
    r = add_freeze(cfg, sys.argv[1], sys.argv[2], plays[0], sys.argv[3] if len(sys.argv) > 3 else None)
    print(r or "The player could not be found at that moment; nothing written.")


if __name__ == "__main__":
    main()
