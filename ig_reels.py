#!/usr/bin/env python3
"""
ig_reels.py - post volleyball rally clips to Instagram as Reels, 10 per day.

For each clip in outputs/inprogress (oldest first):
  1. A cover artwork is made from a frame of the rally using one of 8 local
     ffmpeg styles (neon, comic, cinematic...), rotated so posts look different.
     (Optional: set GEMINI_API_KEY to use Gemini AI art instead.)
  2. ffmpeg builds a short animated intro (slow zoom + title fade) from that
     artwork and joins it to the front of the clip. A frame of the intro is
     used as the Reel cover, so every Reel gets a new AI cover.
  3. Title, subtitle and caption come from big built-in lists (none repeats until all are used),
     with the rally length filled in. Gemini is used only if a key is set.
  4. The video is uploaded directly to Instagram (resumable upload, no public
     hosting needed) and published.
  5. The original clip is moved to outputs/posted, with a small .json record.

Commands
  python3 ig_reels.py preview  [N]   build intro/cover/caption for next N clips, no posting
  python3 ig_reels.py post-status    Reel Story: the next Reel's best real play (none = no Story; clip stays)
  python3 ig_reels.py preview-status build that Story without posting
  python3 ig_reels.py post-animated     post the next AI-animated video from outputs/animated/inprogress
  python3 ig_reels.py post-play [N]   post the next best play(s) from outputs/plays/inprogress as Stories
  python3 ig_reels.py preview-play     build the next best-play Story without posting
  python3 ig_reels.py preview-carousel  make the photo post from the next 10 queued clips (no posting)
  python3 ig_reels.py post-carousel     post it (clips stay in inprogress for their Reels)
  python3 ig_reels.py post-next      post the next clip as a Reel (respects daily limit), then move to posted
  python3 ig_reels.py status         show queue, today's count, settings
  python3 ig_reels.py set-token TOK  save a new access token (made long-lived / Page token), resume posting
  python3 ig_reels.py check-token    renew it if possible, warn 10 days before it expires (daily)
  python3 ig_reels.py install-schedule / remove-schedule
                                     macOS launchd timer that runs post-next at POST_TIMES

Settings: ig_config.env next to this script (see ig_config.example.env).
Needs only Python 3 standard library + ffmpeg.
"""
import base64, datetime as dt, json, os, random, re, shutil, subprocess, sys, time
import urllib.parse, urllib.request, urllib.error

import ssl
import locks
import logutil


def _ssl_ctx():
    # python.org Python on macOS ships without CA certs; use the system bundle.
    for ca in ("/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt", "/opt/homebrew/etc/ca-certificates/cert.pem",
               "/usr/local/etc/openssl@3/cert.pem"):
        if os.path.exists(ca):
            return ssl.create_default_context(cafile=ca)
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


SSL_CTX = _ssl_ctx()

HERE = os.path.dirname(os.path.abspath(__file__))
# CONFIG_DIR: where ig_config.env / yt_config.env / yt_token.json live (Docker mounts it at /config)
CONF_DIR = os.environ.get("CONFIG_DIR") or HERE
CONFIG_FILE = os.path.join(CONF_DIR, "ig_config.env")


def yolo_model(name):
    """YOLO weights: baked into the Docker image (YOLO_DIR), else next to the script, else downloaded."""
    for d in (os.environ.get("YOLO_DIR"), HERE):
        if d and os.path.exists(os.path.join(d, name)):
            return os.path.join(d, name)
    return name

DEFAULTS = {
    "IG_USER_ID": "",
    "IG_ACCESS_TOKEN": "",
    "GEMINI_API_KEY": "",
    "GRAPH_HOST": "https://graph.facebook.com",
    "GRAPH_VERSION": "v25.0",
    "OUTPUTS_DIR": os.path.join(os.path.dirname(HERE), "artifacts", "volleyball", "outputs"),
    "POSTS_PER_DAY": "10",
    "POST_TIMES": "07:30,09:00,11:00,12:30,15:00,17:30,18:30,19:30,20:30,21:30",
    "CLIP_PATTERN": "_rally_",          # only files containing this are posted
    "INCLUDE_HIGHLIGHT_REELS": "0",
    "SHARE_TO_FEED": "1",
    "MEDIA_HOST": "auto",      # auto = Cloudinary if CLOUDINARY_URL is set, else Cloudflare link, then litterbox
    "CLOUDINARY_URL": "",      # cloudinary://<api_key>:<api_secret>@<cloud_name> (free account; files deleted after posting)
    "GEMINI_IMAGE_MODEL": "gemini-3.1-flash-lite-image",
    "GEMINI_TEXT_MODEL": "gemini-3.5-flash-lite",
    "HASHTAGS": "#volleyball #beachvolleyball #rally #sandvolleyball #volleyballlife",
    "INTRO_SECONDS": "2.5",
    "COVER_ZOOM": "1.35",       # zoom toward the action on the cover (1.0 = full frame)
    "CAROUSEL_SIZE": "6",          # at most this many photos (only the best; 2-10)
    "CAROUSEL_MIN_PHOTOS": "3",    # fewer good photos than this = no carousel that time
    "CAROUSEL_MIN_SHARP": "0.10",  # player sharpness needed (motion-blurred shots score ~0.08)
    "CAROUSEL_MIN_PLAYER": "0.22", # player at least this share of the frame height (no tiny far players)
    "CAROUSEL_EVERY_DAYS": "3",   # cron runs post-carousel --if-due daily; posts every N days
    "STORY_BEFORE_REEL": "0",   # 1 = post-next also posts the Story first (else use post-status)
    "STORY_SECONDS": "6",      # length of each highlight Story
    "STORY_MAX": "1",          # Stories per rally: only its best real play (0 plays = no Story)
    "MIN_REEL_SECONDS": "15",  # rallies shorter than this are moved to posted, never a Reel or Short
    "REEL_NEED_PLAY": "0",     # 0 = every rally is a Reel; 1 = only rallies with a real smash/block/dive/dig
                               # (Reel Stories always need a real play)
    "REEL_FREEZE": "1",        # the day's best plays: the Reel pauses just before the play while a "brain" card shows math,
                               # science or a game plan, then the play happens (brain.py). 0 = never
    "REEL_FREEZE_PER_DAY": "2",   # only this many Reels a day, the ones with the best smash, block or dive
    "REEL_FREEZE_SECONDS": "4",
    "STORY_LEAD_MINUTES": "5",  # wait this long between Story and Reel
    "PLAY_REPLAY": "1",         # best-play Stories end with a slow-motion replay
    "VIDEO_MODE": "original",
    "HDR_TO_SDR": "0",          # 1 = re-encode iPhone HDR clips as standard video (only if Instagram rejects HDR)   # original = post the clip untouched; intro = add animated intro (re-encodes)
    "FFMPEG": "",
}

FONT_CANDIDATES = [
    "/System/Library/Fonts/Supplemental/Arial Black.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/ubuntu/Ubuntu-B.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
]

STYLES = [
    "explosive comic-book action poster with halftone dots and speed lines",
    "neon synthwave night scene with glowing magenta and cyan rim light",
    "bold sports-magazine cover look, dramatic stadium lighting, high contrast",
    "painterly watercolor splash with dynamic brush strokes",
    "retro 80s arcade style with chrome highlights and sunset gradient",
    "cinematic movie-poster look, golden hour glow, lens flare",
    "graphic pop-art with bold flat colors and thick outlines",
    "electric energy theme with lightning arcs around the ball",
]

# Local cover "art" styles: pure ffmpeg filters, no AI service needed.
LOCAL_STYLES = {   # gentle looks: lift color/mood, keep skin tones natural
    "natural_pop": "eq=saturation=1.15:contrast=1.05,unsharp=5:5:0.6",
    "cinematic":   "colorbalance=bs=0.08:bh=-0.05:rh=0.03,eq=contrast=1.06:saturation=1.1,vignette=PI/5",
    "warm_evening":"colorbalance=rm=0.04:bm=-0.03,eq=saturation=1.1:contrast=1.04,vignette=PI/5",
    "cool_night":  "colorbalance=bs=0.06:bm=0.03,eq=saturation=1.1:contrast=1.05,vignette=PI/5",
    "crisp":       "eq=contrast=1.08:saturation=1.08,unsharp=7:7:0.9,vignette=PI/6",
}

CAPTIONS = [
    "{s} seconds of pure hustle. Who won this one?",
    "This rally refused to end.",
    "Nobody let this ball drop.",
    "Watch till the end, this one is worth it.",
    "Dig, set, repeat. {s} seconds of it.",
    "When both sides refuse to give up a point.",
    "Long rally, tired legs, zero regrets.",
    "That moment the whole court holds its breath.",
    "{s} seconds and nobody quit. Respect.",
    "Point of the day? You decide.",
    "Pure effort on both sides of the net.",
    "Keep it up, keep it up, keep it up...",
    "How many touches can you count?",
    "One point. {s} seconds. All heart.",
    "Somebody check on their legs after this one.",
    "The ball just would not hit the sand.",
    "Rate this rally out of 10.",
    "Tag the teammate who never gives up.",
    "Back and forth, back and forth... then this.",
    "Sand in the shoes, fire in the heart.",
    "Defense wins rallies. This is proof.",
    "Every dig counted on this one.",
    "{s} seconds. Count the saves.",
    "This is what rec volleyball is all about.",
    "Both teams wanted this point bad.",
    "Hustle on every touch.",
    "Who had the best touch here?",
    "Turn the sound on for this one.",
    "Just one more touch... and another... and another.",
    "That rally deserved a timeout after.",
    "No easy points today.",
    "Pancake? Dig? Whatever it takes.",
    "The longest {s} seconds of their lives.",
    "Somebody had to win it eventually.",
    "Volleyball chess, beach edition.",
    "When the whole team is locked in.",
    "Drop your score for this rally in the comments.",
    "Ball up, heads up, never quit.",
    "We came to play, not to rest.",
    "This is why we keep coming back to the sand.",
]
CAPTIONS_NIGHT = [
    "Night volleyball hits different.",
    "Sand, lights, and a rally that would not stop.",
    "This is why we play under the lights.",
    "Lights on, game on.",
    "Late night, big rally.",
    "Under the lights, nobody gets tired.",
]
CAPTIONS_DAY = [
    "Sun out, rally on.",
    "Hot sand, cool rally.",
    "Daytime grind on the sand.",
    "Sunshine and nonstop hustle.",
]

# cover titles: short (fit the profile-grid crop in 1-2 lines). Never repeated until every
# one has been used, and never two covers in a row with the same main word.
TITLES = [
    "EPIC RALLY", "DON'T BLINK", "WAIT FOR IT", "NO GIVING UP", "RALLY TIME",
    "KEEP IT UP", "STILL GOING", "NEVER DROP", "HUSTLE MODE", "ALL HEART",
    "BACK AND FORTH", "ONE MORE TOUCH", "STAY ALIVE", "NO EASY POINTS", "LOCKED IN",
    "FULL SEND", "DIG DEEP", "SAND WARS", "PURE GRIT", "WHAT A POINT",
    "INSANE RALLY", "THE GRIND", "TOUCH BY TOUCH", "SAVE AFTER SAVE", "WON'T QUIT",
    "TEAMWORK", "BEACH BATTLE", "FIGHT FOR IT", "GOOD LUCK SCORING", "ALL GAS",
    "OFF THE WALL", "HOLD ON", "RALLY OF THE DAY", "ZERO QUIT", "UNREAL",
    "LEGS ON FIRE", "HEART RATE: HIGH", "TRUST THE DIG", "ONE POINT", "WORTH IT",
    "BUCKLE UP", "CAN'T STOP US", "SEND IT BACK", "KEEP IT ALIVE", "THE LONG WAY",
    "NOT TODAY", "TOO GOOD", "HERE WE GO", "THE BATTLE", "COUNT THE TOUCHES",
    "SAND STORM", "DIG IT", "VIBES ONLY", "SWEAT EQUITY", "MARATHON POINT",
    "NO BREAKS", "EARNED IT", "NO DROPS", "SAVED BY THE DIG", "WHOLE TEAM",
    "WAR AT THE NET", "THIS ONE", "WATCH THIS", "LET'S GO", "RELENTLESS",
]
TITLES_LONG = [   # 20 s and longer
    "LONG RALLY", "NONSTOP RALLY", "MARATHON RALLY", "ENDLESS", "NEVER ENDING",
    "STILL GOING...", "SO MANY TOUCHES", "LONGEST POINT", "THIS WON'T END", "MEGA RALLY",
]
TITLES_NIGHT = ["POINT OF THE NIGHT", "NIGHT SHIFT", "UNDER THE LIGHTS", "LIGHTS ON", "AFTER DARK",
                "MIDNIGHT RALLY", "NIGHT MOVES"]
TITLES_DAY = ["POINT OF THE DAY", "SUN'S OUT", "HOT SAND", "SUNSHINE RALLY", "DAY GAME", "BEACH DAY"]

SUBTITLES = ["{s} SECOND RALLY", "{s} SECONDS OF HUSTLE", "{s} SECONDS STRAIGHT", "{s} SEC, NO DROP",
             "RALLY: {s} SECONDS", "{s} SECONDS OF CHAOS", "{s} SECONDS, ALL HEART", "{s} SECONDS OF DEFENSE",
             "{s} SECONDS LONG", "{s} SECONDS OF GRIT"]


# ---------------------------------------------------------------- config
def load_config():
    cfg = dict(DEFAULTS)
    if os.path.exists(CONFIG_FILE):
        for line in open(CONFIG_FILE):
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            cfg[k.strip()] = v.strip().strip('"').strip("'")
    for k in DEFAULTS:
        if os.environ.get(k):
            cfg[k] = os.environ[k]
    if not cfg["FFMPEG"]:
        cfg["FFMPEG"] = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
    return cfg


def dirs(cfg):
    out = cfg["OUTPUTS_DIR"]
    d = {"inprogress": os.path.join(out, "inprogress"),
         "posted": os.path.join(out, "posted"),
         "work": os.path.join(out, ".ig_work"),
         "log": os.path.join(out, "logs", "instagram.log")}
    for k in ("posted", "work"):
        os.makedirs(d[k], exist_ok=True)
    os.makedirs(os.path.dirname(d["log"]), exist_ok=True)
    return d


def log(d, msg):
    line = f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}  {msg}"
    print(line, flush=True)
    with open(d["log"], "a") as f:
        f.write(line + "\n")
    logutil.prune_dir(os.path.dirname(d["log"]))


def log_error(d, where, err, **context):
    """Short line in the normal log + every detail (API reply, request, traceback) in logs/errors.log."""
    log(d, f"   {where} FAILED: {err}")
    for k, v in context.items():
        log(d, f"      {k}: {v}")
    logutil.error(os.path.dirname(d["log"]), f"instagram {where}", err, context)
    log(d, "      full details: logs/errors.log")


# ---------------------------------------------------------------- queue
def queue(cfg, d):
    files = []
    for n in os.listdir(d["inprogress"]):
        if not n.lower().endswith((".mp4", ".mov")) or n.startswith("."):
            continue
        is_reel = "highlight_reel" in n
        if cfg["CLIP_PATTERN"] in n or (is_reel and cfg["INCLUDE_HIGHLIGHT_REELS"] == "1"):
            files.append(os.path.join(d["inprogress"], n))
    files.sort(key=lambda p: (os.path.getmtime(p), p))
    sk = skipped(d) if cfg.get("REEL_NEED_PLAY", "0") == "1" else {}
    return [f for f in files if os.path.basename(f) not in sk]


SCHEDULED = "--scheduled" in sys.argv          # set by docker/crontab; buttons and make = by hand


def posted_today(d, source=None):
    """Reels posted today (saved in posted/*.json on the mounted folder, so restarts don't reset it).
    source="schedule": only scheduled ones (the daily limit); "manual": only by hand. Old records
    without a source count as by hand, so they never block the schedule."""
    today = dt.date.today().isoformat()
    n = 0
    for f in os.listdir(d["posted"]):
        if f.endswith(".json"):
            try:
                r = json.load(open(os.path.join(d["posted"], f)))
                if r.get("posted_at", "")[:10] == today and r.get("media_id") and \
                        (source is None or r.get("source", "manual") == source):
                    n += 1
            except Exception:
                pass
    return n


def ig_quota(cfg):
    """(used, total) of Instagram's own 24-hour publishing limit, or None if it can't be read."""
    try:
        j = graph(cfg, "GET", f"{cfg['IG_USER_ID']}/content_publishing_limit", {"fields": "config,quota_usage"})
        x = (j.get("data") or [{}])[0]
        return int(x.get("quota_usage", 0)), int((x.get("config") or {}).get("quota_total", 100))
    except Exception:
        return None


# ---------------------------------------------------------------- ffmpeg helpers
def ff(cfg, *args):
    r = subprocess.run([cfg["FFMPEG"], "-v", "error", "-y", *args],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if r.returncode:
        err = r.stderr.decode(errors="ignore").strip().splitlines()
        raise RuntimeError("ffmpeg failed: " + " | ".join(err[:4]))


def probe(cfg, path):
    r = subprocess.run([cfg["FFMPEG"], "-i", path], stderr=subprocess.PIPE, stdout=subprocess.PIPE)
    t = r.stderr.decode(errors="ignore")
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", t)
    dur = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else 0
    m = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", t)
    w, h = (int(m[1]), int(m[2])) if m else (1920, 1080)
    rot = re.search(r"rotat(?:e|ion)\s*[:=]\s*(-?\d+)", t)
    if rot and abs(int(rot[1])) in (90, 270):
        w, h = h, w
    return dur, w, h


def ig_unsafe(cfg, path):
    """Why Instagram would refuse this file as a Reel ('' when it is fine)."""
    r = subprocess.run([cfg["FFMPEG"], "-hide_banner", "-i", path], stderr=subprocess.PIPE, stdout=subprocess.PIPE)
    t = r.stderr.decode(errors="ignore")
    _, w, h = probe(cfg, path)
    why = []
    if max(w, h) > 1920:
        why.append(f"{w}x{h} is too big")
    m = re.search(r"Video:.*?([\d.]+) fps", t)
    if m and float(m[1]) > 60.5:
        why.append(f"{float(m[1]):.0f} fps")
    m = re.search(r"bitrate: (\d+) kb/s", t)
    if m and int(m[1]) > 24000:
        why.append(f"{int(m[1]) // 1000} Mbit/s")
    return ", ".join(why)


def make_ig_safe(cfg, d, src, out):
    """Over Instagram's Reels limits (longest side over 1920 px, over 60 fps or about
    25 Mbit/s), Instagram fails with a bare "ERROR". Scale down only, colours untouched."""
    why = ig_unsafe(cfg, src)
    _, w, h = probe(cfg, src)
    k = min(1.0, 1920 / max(w, h))
    w, h = int(w * k) // 2 * 2, int(h * k) // 2 * 2
    log(d, f"   {os.path.basename(src)}: {why}; making a {w}x{h} copy Instagram accepts")
    tmp = out + ".tmp.mp4"
    ff(cfg, "-i", src, "-map", "0:v:0", "-map", "0:a:0?",
       "-vf", f"scale={w}:{h}:flags=lanczos,fps='min(source_fps,60)'",
       "-c:v", "libx264", "-preset", "slow", "-crf", "18", "-maxrate", "20M", "-bufsize", "40M",
       "-pix_fmt", "yuv420p", "-profile:v", "high",
       "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-movflags", "+faststart", tmp)
    if os.path.exists(out):
        os.remove(out)                     # may be a hard link to the original clip: never write into it
    os.replace(tmp, out)


def is_hlg(cfg, path):
    r = subprocess.run([cfg["FFMPEG"], "-hide_banner", "-i", path], stderr=subprocess.PIPE, stdout=subprocess.PIPE)
    t = r.stderr.decode(errors="ignore")
    return "arib-std-b67" in t or "smpte2084" in t


def hlg_cube():
    """3D LUT: iPhone HLG (BT.2020) -> SDR BT.709, with soft highlight roll-off so
    faces under bright lights keep their detail instead of turning white."""
    path = os.path.join(HERE, "ig_titles", "hlg_to_sdr.cube")
    if os.path.exists(path):
        return path
    import math
    a, b, c = 0.17883277, 0.28466892, 0.55991073
    def inv_oetf(e):
        return e * e / 3 if e <= 0.5 else (math.exp((e - c) / a) + b) / 12
    M = [[1.6605, -0.5876, -0.0728], [-0.1246, 1.1329, -0.0083], [-0.0182, -0.1006, 1.1187]]
    def tone(y):  # y in nits/203 scale -> 0..1
        y *= 0.78
        k = 0.72
        return y if y <= k else k + (1 - k) * (1 - math.exp(-(y - k) / (1 - k)))
    N = 33
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(f"LUT_3D_SIZE {N}\n")
        for bi in range(N):
            for gi in range(N):
                for ri in range(N):
                    R, G, B = (inv_oetf(ri / (N - 1)), inv_oetf(gi / (N - 1)), inv_oetf(bi / (N - 1)))
                    Ys = 0.2627 * R + 0.6780 * G + 0.0593 * B
                    g = Ys ** 0.2 if Ys > 0 else 0.0           # HLG system gamma 1.2
                    R, G, B = R * g, G * g, B * g                 # display light, 1.0 = 1000 nits
                    rgb = [sum(M[i][j] * v for j, v in enumerate((R, G, B))) for i in range(3)]
                    rgb = [max(0.0, v * 1000 / 203) for v in rgb]   # 203 nits = reference white
                    Y = 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]
                    sc = tone(Y) / Y if Y > 1e-6 else 0.78
                    out = [min(1.0, v * sc) ** (1 / 2.4) for v in rgb]
                    f.write("%.5f %.5f %.5f\n" % tuple(out))
    return path


def sdr_filter(cfg, path):
    """Filter prefix that converts HDR frames to normal SDR colors (no-op for SDR)."""
    if not is_hlg(cfg, path):
        return ""
    lut = hlg_cube().replace("\\", "/").replace(":", "\\:")
    return (f"scale=in_color_matrix=bt2020:in_range=tv:out_range=pc,format=gbrp,"
            f"lut3d=file='{lut}',format=yuv420p,")


def frame(cfg, video, t, out, width=1280):
    vf = f"scale={width}:-2"   # plain frame: natural skin tones
    ff(cfg, "-ss", f"{t:.2f}", "-i", video, "-frames:v", "1", "-vf", vf, "-q:v", "2", out)


def font():
    for f in FONT_CANDIDATES:
        if os.path.exists(f):
            return f
    return None


TITLE_DIR = os.path.join(HERE, "ig_titles")


def ensure_titles():
    arc = os.path.join(HERE, "ig_titles.tar.gz")
    if not os.path.exists(os.path.join(TITLE_DIR, ".v4")) and os.path.exists(arc):
        import tarfile
        with tarfile.open(arc) as t:
            t.extractall(HERE)


def slug(t):
    return re.sub(r"[^a-z0-9]+", "_", t.lower()).strip("_")


def has_filter(cfg, name):
    r = subprocess.run([cfg["FFMPEG"], "-hide_banner", "-filters"], stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL)
    return f" {name} " in r.stdout.decode(errors="ignore")


def esc(s):
    return s.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\u2019").replace("%", "\\%")


# ---------------------------------------------------------------- Gemini
def gemini(cfg, model, parts, image=False, aspect="16:9"):
    body = {"model": model, "input": parts}
    if image:
        body["response_format"] = {"type": "image", "aspect_ratio": aspect, "image_size": "1K"}
    req = urllib.request.Request(
        "https://generativelanguage.googleapis.com/v1beta/interactions",
        data=json.dumps(body).encode(), method="POST",
        headers={"x-goog-api-key": cfg["GEMINI_API_KEY"], "Content-Type": "application/json"})
    with urllib.request.urlopen(req, context=SSL_CTX, timeout=180) as r:
        return json.loads(r.read())


def find_image(obj):
    """Return base64 image data from anywhere in a Gemini response."""
    if isinstance(obj, dict):
        oi = obj.get("output_image")
        if isinstance(oi, dict) and oi.get("data"):
            return oi["data"]
        mt = str(obj.get("mime_type") or obj.get("mimeType") or "")
        if mt.startswith("image/") and isinstance(obj.get("data"), str):
            return obj["data"]
        for v in obj.values():
            r = find_image(v)
            if r:
                return r
    elif isinstance(obj, list):
        for v in reversed(obj):
            r = find_image(v)
            if r:
                return r
    return None


def find_text(obj):
    if isinstance(obj, dict):
        if isinstance(obj.get("output_text"), str):
            return obj["output_text"]
        out = obj.get("outputs") or obj.get("output")
        if out is not None:
            t = find_text(out)
            if t:
                return t
        if obj.get("type") == "text" and isinstance(obj.get("text"), str):
            return obj["text"]
        for k, v in obj.items():
            if k in ("input",):
                continue
            t = find_text(v)
            if t:
                return t
    elif isinstance(obj, list):
        for v in reversed(obj):
            t = find_text(v)
            if t:
                return t
    return None


def b64(path):
    return base64.b64encode(open(path, "rb").read()).decode()


def ai_artwork(cfg, ref_jpg, out_png, style):
    prompt = (f"Turn this beach volleyball game photo into a striking social-media cover artwork, "
              f"style: {style}. Keep it clearly beach volleyball at night: players, net, the ball "
              f"flying high. Dynamic, energetic, vivid colors. Leave the center-lower third "
              f"relatively clean for a title. Do NOT add any text, letters, logos or watermarks.")
    resp = gemini(cfg, cfg["GEMINI_IMAGE_MODEL"],
                  [{"type": "text", "text": prompt},
                   {"type": "image", "mime_type": "image/jpeg", "data": b64(ref_jpg)}],
                  image=True, aspect="16:9")
    data = find_image(resp)
    if not data:
        raise RuntimeError("Gemini returned no image: " + json.dumps(resp)[:300])
    open(out_png, "wb").write(base64.b64decode(data))


def ai_caption(cfg, frames, length_s, title):
    prompt = (f"These are frames from a {length_s:.0f}-second beach volleyball rally filmed at night "
              f"in a recreational game. Write ONE short, fun Instagram Reel caption (max 15 words) "
              f"that matches what you see. Plain, friendly, at most one emoji. No hashtags, "
              f"no quotes. Reply with the caption only.")
    parts = [{"type": "text", "text": prompt}]
    for f in frames:
        parts.append({"type": "image", "mime_type": "image/jpeg", "data": b64(f)})
    t = find_text(gemini(cfg, cfg["GEMINI_TEXT_MODEL"], parts)) or ""
    t = t.strip().strip('"').splitlines()[0] if t.strip() else ""
    if not t:
        raise RuntimeError("empty caption")
    return t


def pick_fresh(d, key, options, avoid_words=0, save=True):
    """Pick an option not used before until every option has been used (history in work dir).
    avoid_words=N: also skip options sharing a main word with the last N picks."""
    if save:
        return locks.update_json(hist_file(d), lambda h: _pick_fresh(h, key, options, avoid_words))
    return _pick_fresh(locks.read_json(hist_file(d)), key, options, avoid_words)


def hist_file(d):
    return os.path.join(d["work"], "history.json")


def _pick_fresh(hist, key, options, avoid_words=0):
    used = hist.get(key, [])
    keep = max(1, len(options) - 1)
    fresh = [o for o in options if o not in used[-keep:]] or list(options)
    if avoid_words:
        def words(t):
            return {w for w in re.findall(r"[A-Z']+", t.upper()) if len(w) > 3}
        recent = set().union(*[words(t) for t in used[-avoid_words:]]) if used else set()
        fresh = [o for o in fresh if not words(o) & recent] or fresh
    # least recently used first, random among them
    age = {o: (len(used) - 1 - used[::-1].index(o) if o in used else -1) for o in fresh}
    oldest = min(age.values())
    choice = random.choice([o for o in fresh if age[o] == oldest] if oldest >= 0 else fresh)
    hist[key] = (used + [choice])[-400:]
    return choice


def is_night(img_path):
    """dark frame = night game under lights."""
    try:
        from PIL import Image, ImageStat
        return ImageStat.Stat(Image.open(img_path).convert("L").resize((160, 90))).mean[0] < 85
    except Exception:
        return False


def pick_title(d, dur, night):
    pool = TITLES + (TITLES_LONG if dur >= 20 else []) + (TITLES_NIGHT if night else TITLES_DAY)
    return pick_fresh(d, "title", pool, avoid_words=3)


def pick_subtitle(d, dur):
    return pick_fresh(d, "subtitle", SUBTITLES).format(s=f"{dur:.0f}")


def title_pngs(wd, title, sub, maxw=820, size=150):
    """render the cover title + subtitle (white / yellow, outlined), sized to fit."""
    t1, t2 = os.path.join(wd, "_title.png"), os.path.join(wd, "_sub.png")
    _text_png(title, size, (255, 255, 255, 255), maxw).save(t1)
    _text_png(sub, size * 72 // 150, (255, 216, 77, 255), maxw).save(t2)
    return t1, t2


# ---------------------------------------------------------------- Reel captions (play-aware)
# hook (matches the Reel's best play, else the rally) + sometimes a closer + rotating hashtags.
# Nothing repeats until its whole list has been used; hooks also avoid recent main words.
HOOKS = {
    "smash": [
        "The set was a question. The swing was the answer.",
        "Sent straight to the shadow realm.",
        "That swing had a personal grudge.",
        "Ball went down like it owed rent.",
        "Approach, jump, regret for everyone on the other side.",
        "{s} seconds of patience, one second of violence.",
        "The defense saw it coming. The defense did nothing. Smart.",
        "Some sets beg to be crushed. This one got its wish.",
        "Arm swing loaded, sand reloaded.",
        "Somebody check if the ball is okay.",
        "Quiet rally. Loud ending.",
        "Hit it like the net insulted the family.",
    ],
    "block": [
        "Rejected. Return to sender.",
        "Not in this house. Not on this sand.",
        "Built a wall and charged no rent.",
        "The spike had plans. The block had other plans.",
        "Hands up, ball down, egos bruised.",
        "That's not a block, that's a restraining order.",
        "Swing all you want. The net is closed tonight.",
        "Denied at the door, no ID check needed.",
        "Tell the hitter it's not personal. (It's personal.)",
        "Two hands, one message: nope.",
    ],
    "dive": [
        "Full layout, zero hesitation.",
        "Gravity said no. The dive said watch me.",
        "Sand in places sand should never be. Worth it.",
        "Laid out like the court was a mattress.",
        "That ball had one second to live. Not today.",
        "Who needs a clean jersey anyway?",
        "Dove in like the sand was a pool.",
        "Commitment level: fully horizontal.",
        "The sand took the hit so the point could live.",
        "Flying lessons, free of charge.",
    ],
    "dig": [
        "Hard drive? Soft hands.",
        "That spike was supposed to end it. Plot twist.",
        "Dug it up like there was treasure under there.",
        "Reaction time: suspicious.",
        "Platform locked, ball up, rally alive.",
        "Defense doesn't trend. It just wins.",
        "They swung for the highlight. We dug it instead.",
        "If it's up, it's alive. And it's up.",
        "Spiked at full speed, sent back with manners.",
        "The dig nobody saw coming, including the digger.",
    ],
    "rally": [
        "{s} seconds. Two teams. Zero chill.",
        "This point had a beginning, a middle and a sequel.",
        "Grab a snack, this rally takes a while.",
        "Legs: gone. Lungs: gone. Will to win: very much here.",
        "Every touch said 'not yet.'",
        "{s} seconds of nobody blinking.",
        "Volleyball, but make it a marathon.",
        "Rec league? This felt like the finals.",
        "Back and forth until someone finally blinked.",
        "We should have charged admission for this one.",
        "Chaos, but organized.",
        "The ball got more air time than a pilot.",
        "That's {s} seconds you won't get back. You're welcome.",
        "Nobody wanted to be the one who let it drop.",
    ],
}
HOOKS_NIGHT = ["Floodlights on, excuses off.", "After dark, the sand gets serious.",
               "Night shift on the sand.", "The moths watched. Nobody blinked."]
HOOKS_DAY = ["Sunscreen on, mercy off.", "Hot sand, cold-blooded finish.", "Broad daylight, zero mercy."]
CLOSERS = [
    "Wait for {at}.", "Watch {at} on repeat.", "The good part is at {at}.",
    "Rate it 1 to 10.", "Tag the teammate who'd make this play.", "Which touch saved it?",
    "Sound on.", "Would you have gotten this one?", "Send this to whoever says beach volleyball is easy.",
    "Run it back?", "Be honest, you replayed it.", "Drop your score in the comments.",
    "Who's on your squad next week?", "Save this for your next pregame hype.",
    "_", "__", "___",                                    # = no closer (keeps some captions short)
]
KIND_TAGS = {"smash": ["#volleyballspike", "#spike"], "block": ["#volleyballblock", "#blockparty"],
             "dive": ["#volleyballdive", "#hustle"], "dig": ["#volleyballdig", "#defensewins"],
             "rally": ["#longrally", "#rallytime"]}
EXTRA_TAGS = ["#sandvolleyball", "#volleyballlife", "#volleyballplayer", "#volleyballhighlights",
              "#volleyballseason", "#reclevelvolleyball", "#beachlife", "#volleyballislife", "#teamwork"]


def _at(t):
    t = int(round(float(t)))
    return f"{t // 60}:{t % 60:02d}"


def reel_caption(cfg, d, meta, save=True):
    """Creative caption for a Reel: hook for its best play (or the rally), maybe a closer, fresh tags.
    save=False: preview only (doesn't use up the pick)."""
    plays = meta.get("plays") or []
    kind = plays[0]["kind"] if plays and plays[0].get("kind") in HOOKS else "rally"
    night = meta.get("night")
    if night is None and meta.get("cover") and os.path.exists(meta["cover"]):
        night = is_night(meta["cover"])
    pool = HOOKS[kind] + ((HOOKS_NIGHT if night else HOOKS_DAY) if kind == "rally" else [])
    s_ = f"{float(meta.get('duration') or 0):.0f}"
    hook = pick_fresh(d, f"hook_{kind}", pool, avoid_words=3, save=save).format(s=s_)
    closers = [c for c in CLOSERS if "{at}" not in c or plays]
    close = pick_fresh(d, "closer", closers, save=save)
    close = "" if close.startswith("_") else close.format(at=_at(plays[0]["t"]) if plays else "")
    core = cfg["HASHTAGS"].split()
    tags = core[:2] + KIND_TAGS[kind][:1] + (["#nightvolleyball"] if night else [])
    extra = [t for t in EXTRA_TAGS + core[2:] if t not in tags]
    tags += [pick_fresh(d, "tag_a", extra, save=save)]
    tags += [pick_fresh(d, "tag_b", [t for t in extra if t not in tags], save=save)]
    return f"{hook} {close}".strip() + "\n\n" + " ".join(dict.fromkeys(tags))


def local_caption(d, length_s, night=False):
    pool = CAPTIONS + (CAPTIONS_NIGHT if night else CAPTIONS_DAY)
    return pick_fresh(d, "caption", pool, avoid_words=2).format(s=f"{length_s:.0f}")


def local_artwork(cfg, d, ref_jpg, out_png):
    style = pick_fresh(d, "style", list(LOCAL_STYLES))
    ff(cfg, "-i", ref_jpg, "-filter_complex", f"[0:v]{LOCAL_STYLES[style]}[o]", "-map", "[o]", out_png)
    return style


# ---------------------------------------------------------------- build reel
def build(cfg, d, clip, force=False):
    """Create work/<name>/{art.png, cover.jpg, reel.mp4, meta.json}. Returns meta."""
    name = os.path.splitext(os.path.basename(clip))[0]
    wd = os.path.join(d["work"], name)
    meta_path = os.path.join(wd, "meta.json")
    keep = {}
    if os.path.exists(meta_path):
        old = json.load(open(meta_path))
        if not force and (old.get("cover_v") == COVER_V or old.get("mode") != "original") and \
                not (old.get("freeze") and not freeze_picked(cfg, d, clip)):          # not picked (any more): untouched video
            return add_brain(cfg, d, clip, old, meta_path)
        keep = {k: old[k] for k in ("story_ids", "story_id") if old.get(k)}   # Stories already up
    os.makedirs(wd, exist_ok=True)

    dur, w, h = probe(cfg, clip)
    # Instagram: max 1920 px wide. Keep landscape, even dimensions.
    if max(w, h) > 1920:
        k = 1920 / max(w, h); w, h = int(w * k), int(h * k)
    w -= w % 2; h -= h % 2

    style = random.choice(STYLES)
    ref = os.path.join(wd, "ref.jpg")
    frame(cfg, clip, min(dur * 0.4, max(0, dur - 1)), ref)
    night = is_night(ref)
    title, sub = pick_title(d, dur, night), pick_subtitle(d, dur)
    shots = []
    for i, p in enumerate((0.2, 0.5, 0.8)):
        f = os.path.join(wd, f"f{i}.jpg"); frame(cfg, clip, dur * p, f, 640); shots.append(f)

    art = os.path.join(wd, "art.png")
    ai_ok = False
    if cfg["GEMINI_API_KEY"]:
        try:
            ai_artwork(cfg, ref, art, style); ai_ok = True
        except Exception as e:
            log(d, f"   AI artwork failed for {name}, using styled frame: {e}")
    if not ai_ok:
        style = "local:" + local_artwork(cfg, d, ref, art)

    caption_line = None
    if cfg["GEMINI_API_KEY"]:
        try:
            caption_line = ai_caption(cfg, shots, dur, title)
        except Exception as e:
            log(d, f"   AI caption failed for {name}: {e}")
    caption_line = caption_line or local_caption(d, dur, night)
    caption = f"{caption_line}\n\n{cfg['HASHTAGS']}"

    if cfg["VIDEO_MODE"] == "original":
        meta = build_cover_only(cfg, d, clip, wd, meta_path, art, title, sub, style, ai_ok, caption, dur, w, h)
        meta["night"] = night; json.dump(meta, open(meta_path, "w"), indent=2)
        if keep:
            meta.update(keep); json.dump(meta, open(meta_path, "w"), indent=2)
        return add_brain(cfg, d, clip, meta, meta_path)

    # ---- animated intro: slow zoom on artwork + title/subtitle fade-in
    T = float(cfg["INTRO_SECONDS"]); fps = 30; frames_n = int(T * fps)
    fs = max(40, h // 9)
    zoom = (f"scale={w * 2}:{h * 2}:force_original_aspect_ratio=increase,crop={w * 2}:{h * 2},"
            f"zoompan=z='min(1.0+0.0016*on,1.25)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
            f":d={frames_n}:s={w}x{h}:fps={fps},format=yuv420p,fade=t=in:st=0:d=0.3")
    intro = os.path.join(wd, "intro.mp4")
    inputs = ["-loop", "1", "-i", art, "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
    fnt = font()
    if has_filter(cfg, "drawtext") and fnt:
        fc = (f"[0:v]{zoom},drawtext=fontfile='{fnt}':text='{esc(title)}':fontsize={fs}:fontcolor=white"
              f":borderw={max(3, fs // 14)}:bordercolor=black@0.85:x=(w-tw)/2:y=h*0.58"
              f":alpha='min(1,max(0,(t-0.3)/0.5))'"
              f",drawtext=fontfile='{fnt}':text='{esc(sub)}':fontsize={fs // 2}:fontcolor=#FFD84D"
              f":borderw={max(2, fs // 24)}:bordercolor=black@0.85:x=(w-tw)/2:y=h*0.58+{int(fs * 1.15)}"
              f":alpha='min(1,max(0,(t-0.7)/0.5))'[v]")
    else:
        # pre-rendered transparent title images (made for 1080p, scaled to fit)
        t1, t2 = title_pngs(wd, title, sub, maxw=int(0.8 * 1920))
        k = h / 1080
        if os.path.exists(t1) and os.path.exists(t2):
            inputs += ["-loop", "1", "-i", t1, "-loop", "1", "-i", t2]
            fc = (f"[0:v]{zoom}[bg];"
                  f"[2:v]scale=iw*{k:.3f}:-1,format=rgba,fade=t=in:st=0.3:d=0.5:alpha=1[t1];"
                  f"[3:v]scale=iw*{k:.3f}:-1,format=rgba,fade=t=in:st=0.7:d=0.5:alpha=1[t2];"
                  f"[bg][t1]overlay=x=(W-w)/2:y=H*0.52:shortest=1[a1];"
                  f"[a1][t2]overlay=x=(W-w)/2:y=H*0.52+{int(160 * k)}:shortest=1,format=yuv420p[v]")
        else:
            log(d, f"   title images missing in {TITLE_DIR}; intro without text")
            fc = f"[0:v]{zoom}[v]"
    ff(cfg, *inputs, "-filter_complex", fc, "-map", "[v]", "-map", "1:a", "-t", f"{T}",
       "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-r", str(fps),
       "-c:a", "aac", "-b:a", "128k", "-ar", "48000", intro)

    # ---- body: normalize clip, crossfade from intro
    reel = os.path.join(wd, "reel.mp4")
    xf = 0.4
    fc = (f"[1:v]scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,"
          f"fps={fps},format=yuv420p,setsar=1,settb=AVTB[b];[0:v]fps={fps},format=yuv420p,setsar=1,settb=AVTB[a];"
          f"[a][b]xfade=transition=fade:duration={xf}:offset={T - xf}[v];"
          f"[1:a]aresample=48000,aformat=channel_layouts=stereo[ba];"
          f"[0:a][ba]acrossfade=d={xf}[au]")
    ff(cfg, "-i", intro, "-i", clip, "-filter_complex", fc, "-map", "[v]", "-map", "[au]",
       "-c:v", "libx264", "-preset", "medium", "-crf", "21", "-maxrate", "20M", "-bufsize", "40M",
       "-profile:v", "high", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-ar", "48000",
       "-movflags", "+faststart", reel)

    cover_ms = int((T - 0.6) * 1000)  # title fully visible here
    cover = os.path.join(wd, "cover.jpg")
    frame(cfg, reel, cover_ms / 1000, cover, w)
    size_mb = os.path.getsize(reel) / 1e6
    if size_mb > 295:
        raise RuntimeError(f"reel is {size_mb:.0f} MB, over Instagram's 300 MB limit")

    meta = {"clip": os.path.basename(clip), "title": title, "style": style, "ai_art": ai_ok,
            "caption": caption, "cover_ms": cover_ms, "reel": reel, "cover": cover,
            "duration": round(dur + T - xf, 1), "size_mb": round(size_mb, 1)}
    json.dump(meta, open(meta_path, "w"), indent=2)
    return meta


def _freeze_file(d):
    return os.path.join(d["work"], "freeze_plan.json")


def freeze_picked(cfg, d, clip):
    """Is this rally one of the day's best plays that get the freeze?"""
    return cfg["REEL_FREEZE"] == "1" and os.path.basename(clip) in locks.read_json(_freeze_file(d)).get("picks", {})


def _built(d, clip):
    """What is already prepared for this rally ({} = nothing)."""
    return locks.read_json(os.path.join(d["work"], os.path.splitext(os.path.basename(clip))[0], "meta.json"))


def freeze_done(d):
    """Freeze Reels posted today, on the schedule or by hand."""
    today, n = dt.date.today().isoformat(), 0
    for f in os.listdir(d["posted"]):
        if f.endswith(".json"):
            r = locks.read_json(os.path.join(d["posted"], f))
            n += bool(r.get("freeze")) and r.get("posted_at", "")[:10] == today
    return n


def plan_freeze(cfg, d, ahead=False):
    """Compare all rallies that are up today and pick the best REEL_FREEZE_PER_DAY plays (smash, block or dive).
    Runs early in the morning, before the first Reel is prepared; running it again only fills what is missing.
    ahead: after the last Reel of the day, pick from the next day's rallies already."""
    if cfg["REEL_FREEZE"] != "1":
        return {}
    today, want = dt.date.today().isoformat(), int(cfg["REEL_FREEZE_PER_DAY"])
    q = queue(cfg, d); names = {os.path.basename(c): c for c in q}
    old = locks.read_json(_freeze_file(d)).get("picks", {})
    picks = {n: v for n, v in old.items() if n in names and _built(d, names[n]).get("freeze", 1)}   # posted or not possible: out
    done = freeze_done(d)
    slots = max(0, int(cfg["POSTS_PER_DAY"]) - posted_today(d, "schedule"))
    if ahead and not slots:
        slots, done = int(cfg["POSTS_PER_DAY"]), 0
    if want - done - len(picks) > 0 and slots:
        found = []
        for c in [c for c in q[:60] if not too_short(cfg, c)][:slots]:
            n = os.path.basename(c)
            if n in picks or _built(d, c).get("freeze", 1) is None:
                continue
            best = (clip_plays(cfg, d, c) or [None])[0]             # the freeze is always at the rally's own best play
            if best and best["kind"] in ("smash", "block", "dive"):
                found.append((best["score"], n, best))
        for score, n, p in sorted(found, key=lambda x: -x[0])[:want - done - len(picks)]:
            picks[n] = {"day": today, "kind": p["kind"], "score": score, "t": p["t"]}
            log(d, f"Freeze Reel today: {n} ({p['kind']} at {p['t']:.1f}s, score {score:.2f})")
        if not found:
            log(d, "Freeze Reels: no real smash, block or dive in today's rallies; none today")
    json.dump({"picks": picks}, open(_freeze_file(d), "w"), indent=1)
    return picks


def cmd_preview_freeze(cfg, d):
    """Pick today's freeze Reels and build them, nothing is posted."""
    if cfg["REEL_FREEZE"] != "1":
        print("REEL_FREEZE=0 in ig_config.env: the freeze is switched off."); return
    print("Comparing the plays of today's rallies (can take a while the first time) ...", flush=True)
    picks = plan_freeze(cfg, d, ahead=True)
    if not picks:
        print(f"No freeze Reel waiting ({freeze_done(d)} of {cfg['REEL_FREEZE_PER_DAY']} posted today)."); return
    for c in queue(cfg, d):
        n = os.path.basename(c)
        if n in picks:
            with locks.hold("ig", "Building a freeze Reel", LOCK_WAIT, lambda m: log(d, m)):
                m = build(cfg, d, c)
            print(f"   {n}: {picks[n]['kind']}, " + (f"{m['freeze']['theme']} card" if m.get("freeze") else "no freeze possible")
                  + f"\n   {m['reel']}")


def cmd_post_freeze(cfg, d):
    """By hand: post the best freeze Reel that is waiting, out of turn. Never more than REEL_FREEZE_PER_DAY a day."""
    if cfg["REEL_FREEZE"] != "1":
        log(d, "REEL_FREEZE=0 in ig_config.env: the freeze is switched off; nothing posted."); return
    if is_paused(d):
        return
    print("Looking for the best play that is waiting (can take a while the first time) ...", flush=True)
    picks = plan_freeze(cfg, d)
    with locks.hold("ig", "Posting a freeze Reel", LOCK_WAIT, lambda m: log(d, m)):
        done, want = freeze_done(d), int(cfg["REEL_FREEZE_PER_DAY"])
        if done >= want:
            log(d, f"{done} of {want} freeze Reels are already posted today; nothing posted."); return
        files = {os.path.basename(c): c for c in queue(cfg, d)}
        for n in sorted(picks, key=lambda n: -picks[n]["score"]):
            if n in files and build(cfg, d, files[n]).get("freeze"):
                return cmd_post_next(cfg, d, [files[n]])
        log(d, "No freeze Reel is waiting for today; nothing posted.")


def add_brain(cfg, d, clip, meta, meta_path):
    """The day's best plays: pause the Reel there with a brain card. Any problem = the Reel stays as it was."""
    if "freeze" in meta or meta.get("mode") != "original" or not freeze_picked(cfg, d, clip):
        return meta
    import brain
    tmp = meta["reel"] + ".freeze.mp4"
    try:
        play = (clip_plays(cfg, d, clip) or [None])[0]          # the play it was picked for; older builds may not have it
        if not play:
            return meta
        theme, kind = pick_fresh(d, "freeze_theme", list(brain.THEMES)), play["kind"]
        r = brain.add_freeze(cfg, meta["reel"], tmp, play, theme, float(cfg["REEL_FREEZE_SECONDS"]),
                             answer=pick_fresh(d, "freeze_" + kind, brain.PUNCH[kind]))
        if r:
            os.replace(tmp, meta["reel"])          # a new file: the rally clip itself is never written to
            meta["duration"] = round(meta["duration"] + r["seconds"], 1)
            meta["size_mb"] = round(os.path.getsize(meta["reel"]) / 1e6, 1)
            log(d, f"   freeze: {r['theme']} card at {r['t']:.1f}s, just before the {kind}")
        else:
            log(d, "   freeze: player not clearly found at the play, Reel stays without it")
        meta["freeze"] = r
        json.dump(meta, open(meta_path, "w"), indent=2)
    except Exception as e:
        log_error(d, "Freeze effect", e, clip=os.path.basename(clip))
        log(d, f"   freeze effect failed ({e}); the Reel is posted without it")
        if os.path.exists(tmp):
            os.remove(tmp)
    return meta


def best_action_frame(cfg, clip, dur, fps=10, W=320, H=180, all_peaks=False):
    """Find the most eye-catching moment: the biggest burst of local movement
    (smash, dive, block, jump) that is still sharp. Returns (time_s, cx, cy, ok)
    with cx/cy = where the action is (0..1 of frame)."""
    try:
        import numpy as np
    except ImportError:
        return dur * 0.4, 0.5, 0.5, False
    pr = subprocess.Popen([cfg["FFMPEG"], "-v", "error", "-i", clip, "-an", "-vf",
                           f"fps={fps},scale={W}:{H},format=gray", "-f", "rawvideo", "-"],
                          stdout=subprocess.PIPE)
    frames = []
    while True:
        b = pr.stdout.read(W * H)
        if len(b) < W * H:
            break
        frames.append(np.frombuffer(b, np.uint8).reshape(H, W).astype(np.float32))
    pr.wait()
    n = len(frames)
    if n < 6:
        return [dur * 0.4] if all_peaks else (dur * 0.4, 0.5, 0.5, False)
    G = 8                                    # 8x8 grid of blocks
    bh, bw = H // G, W // G
    y0 = int(H * 0.25)                       # ignore high sky (ball alone isn't a player shot)
    mot = np.zeros(n); sharp = np.zeros(n); where = [(0.5, 0.5)] * n
    for i in range(1, n):
        d = np.abs(frames[i] - frames[i - 1])
        d[:y0] = 0
        blocks = d[: bh * G, : bw * G].reshape(G, bh, G, bw).mean(axis=(1, 3))
        # arms/ball up at net height (spike, block, set, serve) count double;
        # low bursts (dives) count 1.2x; mid-body running counts 1x
        wrow = np.ones(G)
        wrow[2:4] = 2.0
        wrow[6:] = 1.2
        wb = blocks * wrow[:, None]
        k = np.unravel_index(np.argmax(wb), wb.shape)
        mot[i] = wb[k]
        where[i] = ((k[1] + 0.5) / G, min(0.75, (k[0] + 1.5) / G))
        f = frames[i]
        lap = f[1:-1, 1:-1] * 4 - f[:-2, 1:-1] - f[2:, 1:-1] - f[1:-1, :-2] - f[1:-1, 2:]
        sharp[i] = lap.var()
    # camera bumps move everything: skip frames where the whole picture moves
    whole = np.array([0] + [np.abs(frames[i] - frames[i - 1]).mean() for i in range(1, n)])
    skip = int(fps * 1.0)
    valid = np.zeros(n, bool); valid[skip:n - skip] = True
    valid &= whole < (np.median(whole) * 3 + 1)
    if not valid.any():
        return [dur * 0.4] if all_peaks else (dur * 0.4, 0.5, 0.5, False)
    z = lambda a: (a - a[valid].mean()) / (a[valid].std() + 1e-6)
    peak = np.where(valid, z(mot), -9)
    if all_peaks:
        # every strong, separate burst of action (spike, block, dive...) in the rally
        mx = int(cfg.get("STORY_MAX", "3")); gap = 6 * fps
        picks = []
        for i in np.argsort(-peak):
            if peak[i] < max(2.0, 0.6 * peak.max()) or len(picks) >= mx:
                break
            if all(abs(i - p) >= gap for p in picks):
                picks.append(int(i))
        if not picks:
            picks = [int(np.argmax(peak))]
        return sorted(p / fps for p in picks)
    best, best_score = None, -1e9
    for i in np.argsort(-peak)[:6]:          # top action bursts
        lo, hi = max(skip, i - 3), min(n - skip, i + 4)
        for j in range(lo, hi):              # sharpest frame around the burst
            if not valid[j]:
                continue
            sc = 1.0 * z(mot)[j] + 0.6 * z(sharp)[j]
            if sc > best_score:
                best, best_score = j, sc
    if best is None:
        return dur * 0.4, 0.5, 0.5, False
    cx, cy = where[best]
    return best / fps, cx, cy, True


COVER_V = 2          # cover built from a confirmed play (bump to rebuild old covers)


def clip_plays(cfg, d, clip):
    """Real plays in this rally (smash/block with ball contact, saved dive/dig), best first.
    [] = none, None = pose detector not installed. Cached per clip."""
    cp = os.path.join(d["work"], "clip_plays.json")
    try:
        cache = json.load(open(cp))
    except Exception:
        cache = {}
    import best_plays
    key = f"{os.path.basename(clip)}:{os.path.getsize(clip)}#r{best_plays.RULES}"   # new rules = look again
    if key in cache:
        return cache[key]
    log(d, f"   looking for real plays in {os.path.basename(clip)} ...")
    plays = best_plays.clip_plays(cfg, clip)
    if plays is None:
        log(d, "   pose detector missing (python3 -m pip install --user ultralytics): no play check")
        return None
    plays = [{k: p[k] for k in ("t", "kind", "score", "box")} for p in plays]
    locks.update_json(cp, lambda c: c.update({key: plays}), indent=1)
    return plays


def skipped(d):
    try:
        return json.load(open(os.path.join(d["work"], "skipped.json")))
    except Exception:
        return {}


def mark_skipped(d, clip, why):
    sk = skipped(d)
    sk[os.path.basename(clip)] = {"why": why, "at": dt.datetime.now().isoformat(timespec="seconds")}
    json.dump(sk, open(os.path.join(d["work"], "skipped.json"), "w"), indent=1)


def play_frame(cfg, clip, play, w, h, out, aspect=(3, 4), size=(1080, 1440)):
    """Sharp full-resolution photo of the player making the play: whole body plus room
    for the ball, at most ~1.35x zoom so it never looks soft. Colours as recorded."""
    box = play["box"]
    t = _sharpest_time(cfg, clip, play["t"], box, w, h)
    ph = (box[3] - box[1]) * h
    ch = min(h, max(3.0 * ph, size[1] / 1.35, 0.5 * h))
    cw = ch * aspect[0] / aspect[1]
    if cw > w:
        cw = w; ch = cw * aspect[1] / aspect[0]
    cw, ch = int(cw) // 2 * 2, int(ch) // 2 * 2
    pcx, pcy = (box[0] + box[2]) / 2 * w, (box[1] + box[3]) / 2 * h
    x = int(min(max(pcx - cw / 2, 0), w - cw))
    y = int(min(max(pcy - ch * 0.55, 0), h - ch))       # player a bit below centre: ball above
    ff(cfg, "-ss", f"{t:.3f}", "-i", clip, "-frames:v", "1",
       "-vf", f"crop={cw}:{ch}:{x}:{y},scale={size[0]}:{size[1]}:flags=lanczos", "-q:v", "1", out)
    return t, (pcy - y) / ch


def _png_h(path):
    with open(path, "rb") as f:
        head = f.read(24)
    return int.from_bytes(head[20:24], "big")


def build_cover_only(cfg, d, clip, wd, meta_path, art, title, sub, style, ai_ok, caption, dur, w, h):
    """Post the clip exactly as recorded (no re-encode, HDR kept) with a generated cover."""
    reel = os.path.join(wd, "reel.mp4")
    if os.path.exists(reel):
        os.remove(reel)
    if cfg["HDR_TO_SDR"] == "1" and is_hlg(cfg, clip):
        # Optional: relabel iPhone HDR (HLG) as standard video. Keep every pixel as recorded
        # (no color math, same size/fps), relabel as standard video, high quality.
        ff(cfg, "-i", clip, "-map", "0:v:0", "-map", "0:a:0?",
           "-vf", "setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709",
           "-c:v", "libx264", "-preset", "slow", "-crf", "17", "-pix_fmt", "yuv420p",
           "-profile:v", "high", "-color_primaries", "bt709", "-color_trc", "bt709",
           "-colorspace", "bt709", "-color_range", "tv",
           "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-movflags", "+faststart", reel)
    elif ig_unsafe(cfg, clip):
        make_ig_safe(cfg, d, clip, reel)
    else:
        try:
            os.link(clip, reel)          # same file, no copy, no quality change
        except OSError:
            shutil.copy2(clip, reel)
    cover = os.path.join(wd, "cover.jpg")
    # ---- vertical 9:16 cover (1080x1920) built around the best action moment.
    # Instagram's profile grid shows only the centre 3:4 part (1080x1440), so the
    # action shot AND the title are kept inside that safe box.
    shot = os.path.join(wd, "action.jpg")
    found = clip_plays(cfg, d, clip)             # None = detector missing (no quality gate then)
    plays = found or []
    if plays:
        best = plays[0]
        t_best, act_y = play_frame(cfg, clip, best, w, h, shot)
        style = f"play:{best['kind']} @ {t_best:.1f}s"
    else:
        # no confirmed play: full-height frame of the busiest sharp moment, no zoom
        t_best, cx, cy, _ = best_action_frame(cfg, clip, dur)
        ch = h // 2 * 2; cw = int(ch * 3 / 4) // 2 * 2
        x = int(min(max(cx * w - cw / 2, 0), w - cw))
        ff(cfg, "-ss", f"{t_best:.2f}", "-i", clip, "-frames:v", "1",
           "-vf", f"crop={cw}:{ch}:{x}:0,scale=1080:1440:flags=lanczos", "-q:v", "1", shot)
        act_y, style = cy, f"frame @ {t_best:.1f}s"
    shutil.copy(shot, art)                       # plain photo, original colours (no style filter)
    full = os.path.join(wd, "full.jpg")
    ff(cfg, "-ss", f"{t_best:.2f}", "-i", clip, "-frames:v", "1", "-vf", "scale=1080:-2", "-q:v", "3", full)
    # title goes at the top or bottom of the safe box, away from the action
    # smash/block: the ball is up high, so the title goes low (on the sand)
    top = act_y > 0.45 and not (plays and plays[0]["kind"] in ("smash", "block"))
    # inside the grid crop, clear of the Reel icon in the top-right corner
    t1, t2 = title_pngs(wd, title, sub)
    bg = ("[1:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
          "gblur=sigma=30,eq=brightness=-0.12[bg];[0:v]scale=1080:1440[fg];"
          "[bg][fg]overlay=0:240[c]")
    if os.path.exists(t1) and os.path.exists(t2):
        if top:
            fc = (f"{bg};[c][2:v]overlay=x=(W-w)/2:y=330[c2];"
                  f"[c2][3:v]overlay=x=(W-w)/2:y=330+{_png_h(t1) - 30}[o]")
        else:
            sub_y = 1680 - 24 - _png_h(t2)
            fc = (f"{bg};[c][3:v]overlay=x=(W-w)/2:y={sub_y}[c2];"
                  f"[c2][2:v]overlay=x=(W-w)/2:y={sub_y - _png_h(t1) + 30}[o]")
        ff(cfg, "-i", art, "-i", full, "-i", t1, "-i", t2, "-filter_complex", fc,
           "-map", "[o]", "-frames:v", "1", "-q:v", "2", cover)
    else:
        ff(cfg, "-i", art, "-i", full, "-filter_complex", bg.replace("[c]", "[o]"),
           "-map", "[o]", "-frames:v", "1", "-q:v", "2", cover)
    size_mb = os.path.getsize(reel) / 1e6
    if size_mb > 295:
        raise RuntimeError(f"clip is {size_mb:.0f} MB, over Instagram's 300 MB limit")
    meta = {"clip": os.path.basename(clip), "title": title, "style": style, "ai_art": ai_ok,
            "caption": caption, "cover_ms": 0, "reel": reel, "cover": cover,
            "duration": round(dur, 1), "size_mb": round(size_mb, 1), "mode": "original",
            "best_t": round(t_best, 2), "plays": found, "cover_v": COVER_V}
    json.dump(meta, open(meta_path, "w"), indent=2)
    return meta


def story_moments(cfg, d, clip, meta):
    """The rally's best real plays for Stories (STORY_MAX, default 1). [] = no Story."""
    plays = meta.get("plays")
    if plays is None:
        plays = clip_plays(cfg, d, clip) or []
    return plays[:max(0, int(cfg.get("STORY_MAX", "1")))]


def build_story(cfg, d, clip, meta, t_best=None, idx=0):
    """Short vertical 1080x1920 clip of just one highlight (the play itself)."""
    wd = os.path.dirname(meta["reel"])
    out = os.path.join(wd, f"story_{idx}.mp4")
    if os.path.exists(out):
        return out
    dur, w, h = probe(cfg, clip)
    L = min(float(cfg["STORY_SECONDS"]), max(3.0, dur))
    if t_best is None:
        t_best = meta.get("best_t") or best_action_frame(cfg, clip, dur)[0]
    start = min(max(0.0, t_best - L * 0.55), max(0.0, dur - L))
    top = os.path.join(TITLE_DIR, f"story_top_{random.randrange(4)}.png")
    bot = os.path.join(TITLE_DIR, "story_bottom.png") if cfg.get("STORY_BOTTOM_TEXT") == "1" else ""
    r = subprocess.run([cfg["FFMPEG"], "-hide_banner", "-i", clip], stderr=subprocess.PIPE, stdout=subprocess.PIPE)
    info = r.stderr.decode(errors="ignore")
    tags = []
    m = re.search(r"yuv420p\(tv, (\w+)/(\w+)/([\w-]+)", info)
    if m:   # keep the camera's own color labels so skin tones stay as recorded
        tags = ["-colorspace", m[1], "-color_primaries", m[2], "-color_trc", m[3], "-color_range", "tv"]
    fc = ("[0:v]split[a][b];"
          "[a]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,gblur=sigma=28,"
          "eq=brightness=-0.15[bg];"
          "[b]scale=1080:-2:flags=lanczos[fg];[bg][fg]overlay=0:(H-h)/2[v1]")
    inputs = ["-ss", f"{start:.2f}", "-t", f"{L:.2f}", "-i", clip]
    if os.path.exists(top) and not bot:
        inputs += ["-loop", "1", "-i", top]
        fc += (";[1:v]format=rgba,fade=t=in:st=0.1:d=0.4:alpha=1[t];"
               "[v1][t]overlay=x=(W-w)/2:y=330:shortest=1,format=yuv420p[v]")
    elif os.path.exists(top) and os.path.exists(bot):
        inputs += ["-loop", "1", "-i", top, "-loop", "1", "-i", bot]
        fc += (";[1:v]format=rgba,fade=t=in:st=0.2:d=0.5:alpha=1[t];"
               "[2:v]format=rgba,fade=t=in:st=0.8:d=0.5:alpha=1[u];"
               "[v1][t]overlay=x=(W-w)/2:y=330:shortest=1[v2];"
               "[v2][u]overlay=x=(W-w)/2:y=H-430:shortest=1,format=yuv420p[v]")
    else:
        fc += ";[v1]format=yuv420p[v]"
    ff(cfg, *inputs, "-filter_complex", fc, "-map", "[v]", "-map", "0:a:0?", "-t", f"{L:.2f}",
       "-c:v", "libx264", "-preset", "slow", "-crf", "20", "-maxrate", "6M", "-bufsize", "12M",
       "-pix_fmt", "yuv420p", "-r", "30", *tags, "-c:a", "aac", "-b:a", "128k", "-ar", "48000",
       "-movflags", "+faststart", out)
    return out


def publish_story(cfg, story_path):
    """Publish a video Story. Uses the temporary link (Instagram login) or direct upload."""
    folder = os.path.dirname(story_path)
    if "graph.instagram.com" in cfg["GRAPH_HOST"]:
        name = os.path.basename(story_path)
        for backup in (False, True):
            tun = public_host(cfg, folder, [name], avoid_tunnel=backup)
            try:
                c = graph(cfg, "POST", f"{cfg['IG_USER_ID']}/media",
                          {"media_type": "STORIES", "video_url": tun.link(name)})
                return wait_and_publish(cfg, c["id"], on_finished=tun.close)
            except RuntimeError as e:
                if "processing failed" in str(e):
                    e = RuntimeError(f"{e} [link: {tun.kind}; " + (
                        "Instagram downloaded it, so the video file itself was refused]" if tun.served["hits"] and
                        not isinstance(tun, (_Litter, _Cloudinary)) else
                        "Instagram never downloaded it: link problem]" if not tun.served["hits"] else "]"))
                if backup or isinstance(tun, (_Litter, _Cloudinary)) or tun.served["hits"] or "processing failed" not in str(e) \
                        or cfg.get("MEDIA_HOST", "auto") != "auto":
                    raise e
                print("   Instagram never downloaded the Story from the temporary link; trying the backup link")
            finally:
                tun.close()
    c = graph(cfg, "POST", f"{cfg['IG_USER_ID']}/media", {"media_type": "STORIES", "upload_type": "resumable"})
    cid = c["id"]
    uri = c.get("uri") or f"https://rupload.facebook.com/ig-api-upload/{cfg['GRAPH_VERSION']}/{cid}"
    with open(story_path, "rb") as f:
        data = f.read()
    req = urllib.request.Request(uri, data=data, method="POST", headers={
        "Authorization": f"OAuth {cfg['IG_ACCESS_TOKEN']}", "offset": "0", "file_size": str(len(data))})
    with urllib.request.urlopen(req, context=SSL_CTX, timeout=600) as r:
        r.read()
    return wait_and_publish(cfg, cid)


# ---------------------------------------------------------------- Instagram
def graph(cfg, method, path, params=None):
    url = f"{cfg['GRAPH_HOST']}/{cfg['GRAPH_VERSION']}/{path}"
    params = dict(params or {}, access_token=cfg["IG_ACCESS_TOKEN"])
    data = None
    if method == "GET":
        url += "?" + urllib.parse.urlencode(params)
    else:
        data = urllib.parse.urlencode(params).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data, method=method), context=SSL_CTX, timeout=120) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        shown = {k: v for k, v in params.items() if k != "access_token"}
        raise RuntimeError(f"Instagram API error {e.code}: {e.read().decode(errors='ignore')}\n"
                           f"      request: {method} {cfg['GRAPH_HOST']}/{cfg['GRAPH_VERSION']}/{path} {json.dumps(shown)[:2000]}")
    except urllib.error.URLError as e:
        raise RuntimeError(f"Instagram API unreachable ({method} {path}): {e.reason}")


RATE_CODES = {4, 17, 32, 613}                     # Meta "too many calls" errors: wait, don't pause


def _rate_limited(err):
    t = str(err)
    m = re.search(r'"code":\s*(\d+)', t)
    return (m and int(m.group(1)) in RATE_CODES) or "request limit" in t.lower() or "rate limit" in t.lower()


def _media_error(err):
    """Instagram could not fetch/process the file (bad link or file), not an access problem."""
    t = str(err).replace(" ", "")
    return any(x in t for x in ('"code":9004', '"error_subcode":2207052', '"error_subcode":2207026',
                                 '"error_subcode":2207003', "processingfailed", "neverdownloaded", "LinkError",
                                 "temporarylink", "backuplink"))


def on_fail(d, err):
    """after a failed post: rate limit -> wait ~1 h and retry by itself; access denied -> pause."""
    if _rate_limited(err):
        until = time.time() + 3600
        open(os.path.join(d["work"], ".backoff"), "w").write(str(int(until)))
        log(d, f"   Instagram rate limit: nothing lost, will try again after "
               f"{time.strftime('%H:%M', time.localtime(until))}.")
    elif isinstance(err, LinkError):
        log(d, "   No public link could be made for Instagram (Cloudflare late or down, backup down too); the clip is fine and \n"
               "   keeps its place, the next slot tries again. To be independent of these free links: CLOUDINARY_URL in ig_config.env.")
    elif _media_error(err):
        log(d, "   Instagram could not download or process this file; posting is NOT paused. "
               "The next slot tries again (after 3 failures the clip goes to the back of the queue).")
    elif "OAuthException" in str(err) or "blocked" in str(err).lower():
        open(os.path.join(d["work"], ".paused"), "w").write(str(err))
        if '"code":190' in str(err).replace(" ", "") or "expired" in str(err).lower():
            log(d, "   Posting PAUSED: the Instagram token expired. Get a new one, then: ./dock make ig-token")
        else:
            log(d, "   Posting PAUSED (Meta blocked/denied access). Fix it, then run: make ig-resume")


def is_paused(d):
    """True (and logs why) while posting is paused or waiting out a rate limit."""
    pp, bp = os.path.join(d["work"], ".paused"), os.path.join(d["work"], ".backoff")
    if os.path.exists(pp) and _rate_limited(open(pp).read()):
        os.remove(pp)                             # old versions paused on rate limits: undo that
    if os.path.exists(pp) and _media_error(open(pp).read()):
        os.remove(pp)                             # ...and on photo download errors: undo that too
    if os.path.exists(pp):
        why = open(pp).read()
        if '"code":190' in why.replace(" ", "") or "expired" in why.lower():
            log(d, "Posting is paused: the Instagram token expired. New token: ./dock make ig-token")
        else:
            log(d, "Posting is paused after a Meta access error; see logs/instagram.log. Resume: make ig-resume")
        return True
    if os.path.exists(bp):
        try:
            until = float(open(bp).read().strip())
        except ValueError:
            until = 0
        if time.time() < until:
            log(d, f"Waiting out Instagram's rate limit until {time.strftime('%H:%M', time.localtime(until))}.")
            return True
        os.remove(bp)
    return False


def publish(cfg, meta):
    if "graph.instagram.com" in cfg["GRAPH_HOST"]:
        return publish_via_tunnel(cfg, meta)   # Instagram Login: URL upload only
    return publish_resumable(cfg, meta)        # Facebook Login: direct upload


def wait_and_publish(cfg, cid, on_finished=None):
    time.sleep(20)
    for i in range(40):  # up to ~18 min; few calls so the hourly API limit isn't used up
        s = graph(cfg, "GET", cid, {"fields": "status_code,status"})
        if s.get("status_code") == "FINISHED":
            break
        if s.get("status_code") in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram processing failed: {s}")
        time.sleep(min(45, 15 + 5 * i))
    else:
        raise RuntimeError("Instagram processing timed out")
    if on_finished:
        on_finished()
    p = graph(cfg, "POST", f"{cfg['IG_USER_ID']}/media_publish", {"creation_id": cid})
    mid = p["id"]
    try:
        link = graph(cfg, "GET", mid, {"fields": "permalink"}).get("permalink")
    except Exception:
        link = None
    return mid, link


def publish_resumable(cfg, meta):
    c = graph(cfg, "POST", f"{cfg['IG_USER_ID']}/media", {
        "media_type": "REELS", "upload_type": "resumable", "caption": meta["caption"],
        "thumb_offset": meta["cover_ms"], "share_to_feed": "true" if cfg["SHARE_TO_FEED"] == "1" else "false"})
    cid = c["id"]
    uri = c.get("uri") or f"https://rupload.facebook.com/ig-api-upload/{cfg['GRAPH_VERSION']}/{cid}"
    size = os.path.getsize(meta["reel"])
    with open(meta["reel"], "rb") as f:
        req = urllib.request.Request(uri, data=f.read(), method="POST", headers={
            "Authorization": f"OAuth {cfg['IG_ACCESS_TOKEN']}", "offset": "0", "file_size": str(size)})
    try:
        with urllib.request.urlopen(req, context=SSL_CTX, timeout=600) as r:
            up = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"upload failed {e.code}: {e.read().decode(errors='ignore')}")
    if up and up.get("success") is False:
        raise RuntimeError(f"upload rejected: {up}")
    return wait_and_publish(cfg, cid)


class LinkError(RuntimeError):
    """The public link for Instagram could not be made or opened."""


class _Litter:
    """Backup public link: the files are put on litterbox.catbox.moe for 1 hour (free, no account).
    Used when the Cloudflare link fails. Only the files Instagram needs are sent."""
    API = "https://litterbox.catbox.moe/resources/internals/api.php"

    def __init__(self, folder, names):
        import uuid
        self.kind, self.urls, self.served = "backup link (litterbox)", {}, {"bytes": 0, "hits": 1}
        for n in names:
            fp = os.path.join(folder, n)
            b = uuid.uuid4().hex
            head = "".join(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'
                           for k, v in (("reqtype", "fileupload"), ("time", "1h"))).encode()
            head += (f'--{b}\r\nContent-Disposition: form-data; name="fileToUpload"; filename="{n}"\r\n'
                     "Content-Type: application/octet-stream\r\n\r\n").encode()
            body = head + open(fp, "rb").read() + f"\r\n--{b}--\r\n".encode()
            req = urllib.request.Request(self.API, data=body, method="POST", headers={
                "Content-Type": f"multipart/form-data; boundary={b}", "User-Agent": "Mozilla/5.0"})
            try:
                with urllib.request.urlopen(req, context=SSL_CTX, timeout=600) as r:
                    url = r.read().decode().strip()
            except Exception as e:
                raise LinkError(f"backup link failed: {e}")
            if not url.startswith("https://"):
                raise LinkError(f"backup link failed: {url[:120]}")
            self.urls[n] = url

    def link(self, name):
        return self.urls[name]

    def close(self):
        pass


class _Cloudinary:
    """Main public link: files go to your free Cloudinary account just for the post, then are deleted.
    Meta downloads reliably from res.cloudinary.com (Cloudflare tunnel links are often refused).
    Set CLOUDINARY_URL=cloudinary://<api_key>:<api_secret>@<cloud_name> in ig_config.env.
    Files are stored as-is (no re-encoding), so quality is unchanged."""

    def __init__(self, cfg, folder, names):
        import hashlib
        m = re.match(r"cloudinary://([^:]+):([^@]+)@(.+)", cfg.get("CLOUDINARY_URL", "").strip())
        if not m:
            raise LinkError("CLOUDINARY_URL is not set (cloudinary://key:secret@cloud)")
        self.key, self.secret, self.cloud = m.groups()
        self._h = hashlib
        self.kind, self.urls, self.ids, self.served = "Cloudinary link", {}, [], {"bytes": 0, "hits": 1}
        for n in names:
            rtype = "video" if n.lower().endswith((".mp4", ".mov")) else "image"
            pid = f"volley_tmp/{dt.datetime.now():%Y%m%d_%H%M%S}_{os.path.splitext(n)[0]}"
            r = self._call(f"{rtype}/upload", {"public_id": pid}, os.path.join(folder, n))
            if not r.get("secure_url"):
                raise LinkError(f"Cloudinary upload failed: {r}")
            self.urls[n] = r["secure_url"]; self.ids.append((rtype, pid))

    def _call(self, what, params, file=None):
        import uuid
        params = dict(params, timestamp=str(int(time.time())))
        sig = "&".join(f"{k}={params[k]}" for k in sorted(params)) + self.secret
        params.update(api_key=self.key, signature=self._h.sha1(sig.encode()).hexdigest())
        b = uuid.uuid4().hex
        body = b"".join(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                        for k, v in params.items())
        if file:
            body += (f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="{os.path.basename(file)}"\r\n'
                     "Content-Type: application/octet-stream\r\n\r\n").encode() + open(file, "rb").read() + b"\r\n"
        body += f"--{b}--\r\n".encode()
        req = urllib.request.Request(f"https://api.cloudinary.com/v1_1/{self.cloud}/{what}", data=body,
                                     method="POST", headers={"Content-Type": f"multipart/form-data; boundary={b}"})
        try:
            with urllib.request.urlopen(req, context=SSL_CTX, timeout=600) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            raise LinkError(f"Cloudinary error {e.code}: {e.read().decode(errors='ignore')}")
        except urllib.error.URLError as e:
            raise LinkError(f"Cloudinary unreachable: {e.reason}")

    def link(self, name):
        return self.urls[name]

    def close(self):
        """Delete the files once Instagram has them (called after processing and at the end)."""
        for rtype, pid in self.ids:
            try:
                self._call(f"{rtype}/destroy", {"public_id": pid, "invalidate": "true"})
            except Exception:
                pass
        self.ids = []


def public_host(cfg, folder, names, avoid_tunnel=False):
    """A public link for the files Instagram must download.
    MEDIA_HOST=auto: Cloudinary when CLOUDINARY_URL is set, otherwise the Cloudflare temporary link,
    then litterbox. Or force one: cloudinary, tunnel, litterbox."""
    mode = cfg.get("MEDIA_HOST", "auto")
    if mode == "cloudinary" or (mode == "auto" and cfg.get("CLOUDINARY_URL", "").strip()):
        try:
            return _Cloudinary(cfg, folder, names)
        except LinkError as e:
            if mode == "cloudinary":
                raise
            print(f"   Cloudinary failed ({e}); trying the temporary link")
    if mode == "litterbox":
        return _Litter(folder, names)
    if avoid_tunnel:
        try:
            return _Litter(folder, names)
        except LinkError as e:
            print(f"   {e}; using the temporary link again", flush=True)
    # Cloudflare sometimes publishes a new link minutes late. Short wait first, then the backup link,
    # and when that is down too: keep waiting for the SAME link (a new one would start the wait again).
    try:
        return _temp_link(cfg, folder, names, 90 if mode == "auto" else 600)
    except RuntimeError as e:
        if mode == "tunnel":
            raise
        first = e
        print(f"   temporary link failed ({e}); using the backup link", flush=True)
    try:
        return _Litter(folder, names)
    except LinkError as e:
        if not isinstance(first, LinkError):            # cloudflared itself did not start: nothing to wait for
            raise LinkError(f"{first}; {e}")
        print(f"   {e}; waiting up to 10 min for the temporary link", flush=True)
        try:
            return _temp_link(cfg, folder, names, 600)
        except RuntimeError as e2:
            raise LinkError(f"temporary link: {e2}; {e}")


def _public_ips(host):
    """Addresses of `host` according to public DNS over HTTPS. The home router is not asked: it remembers a
    "does not exist" answer for minutes. [] = not published yet, None = public DNS can't be reached."""
    answered = False
    for api in ("https://dns.google/resolve", "https://cloudflare-dns.com/dns-query"):
        try:
            req = urllib.request.Request(f"{api}?name={host}&type=A", headers={"Accept": "application/dns-json"})
            with urllib.request.urlopen(req, context=SSL_CTX, timeout=10) as r:
                ans = json.loads(r.read())
            answered = answered or ans.get("Status") in (0, 3)
            ips = [x["data"] for x in ans.get("Answer", []) if x.get("type") == 1]
            if ips:
                return ips
        except Exception:
            pass
    return [] if answered else None


def _get_via(host, path, ip=None):
    """(status, first bytes) of https://host/path, connecting straight to `ip` when given."""
    import http.client, socket
    c = http.client.HTTPSConnection(host, 443, timeout=15, context=SSL_CTX)
    try:
        if ip:
            c.sock = c._context.wrap_socket(socket.create_connection((ip, 443), 15), server_hostname=host)
        c.request("GET", path, headers={"User-Agent": "facebookexternalhit/1.1"})
        r = c.getresponse()
        return r.status, r.read(64)
    finally:
        c.close()


class _Tunnel:
    """Serve one folder on a temporary public HTTPS link (Cloudflare quick tunnel,
    no account needed). One cloudflared runs for the whole job and is used again for the next file
    or retry; every use gets its own secret path, which stops working at close()."""
    live = None                                         # the running tunnel: url, proc, httpd, born
    shares = {}                                         # secret path -> (folder, served)

    def __init__(self, folder, wait=600):
        import uuid
        self.folder, self.kind = folder, "temporary link"
        cur = _Tunnel.live
        if cur and (cur["proc"].poll() is not None or (not cur["ok"] and time.time() - cur["born"] > 1800)):
            _Tunnel.stop()                              # died, or never published in 30 min: a new one
        if not _Tunnel.live:
            self._launch()
        self.url = _Tunnel.live["url"]
        self.key = uuid.uuid4().hex
        self.served = {"bytes": 0, "hits": 0}
        _Tunnel.shares[self.key] = (folder, self.served)
        ok, why = self._reachable(wait)
        if not ok:
            self.close()
            raise LinkError(f"the temporary link was made but can't be opened from the internet: {why}")
        _Tunnel.live["ok"] = True

    @staticmethod
    def exe():
        exe = shutil.which("cloudflared") or "/opt/homebrew/bin/cloudflared"
        if not os.path.exists(exe):
            raise RuntimeError("cloudflared not installed. Mac: brew install cloudflared | Ubuntu: see README")
        return exe

    @staticmethod
    def serve(shares):
        """Web server for the shared folders, on this machine only (cloudflared passes requests on). (httpd, port)"""
        import http.server, threading, socket
        sock = socket.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()

        class Quiet(http.server.SimpleHTTPRequestHandler):
            """Static files with HTTP Range support (Instagram downloads in chunks)."""
            def log_message(self, *a):
                pass

            def translate_path(self, path):
                key, _, name = path.split("?")[0].lstrip("/").partition("/")
                self.share = shares.get(key)
                if not self.share or not name or "/" in name or name.startswith("."):
                    return os.path.join(os.sep, "nonexistent", "file")
                return os.path.join(self.share[0], urllib.parse.unquote(name).replace("/", "_"))

            def handle(self):
                try:
                    super().handle()
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def send_head(self):
                rng = self.headers.get("Range")
                path = self.translate_path(self.path)
                if not rng or not os.path.isfile(path):
                    return super().send_head()
                m = re.match(r"bytes=(\d*)-(\d*)", rng)
                size = os.path.getsize(path)
                if not m:
                    return super().send_head()
                start = int(m[1]) if m[1] else max(0, size - int(m[2] or 0))
                end = int(m[2]) if (m[1] and m[2]) else size - 1
                end = min(end, size - 1)
                if start > end:
                    self.send_error(416); return None
                f = open(path, "rb"); f.seek(start)
                self.send_response(206)
                self.send_header("Content-Type", self.guess_type(path))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.send_header("Content-Length", str(end - start + 1))
                self.end_headers()
                self._remaining = end - start + 1
                return f

            def copyfile(self, src, dst):
                is_reel = bool(self.share) and self.path.split("?")[0].endswith(".mp4")
                served = self.share[1] if self.share else {"bytes": 0, "hits": 0}
                try:
                    self._copy(src, dst, is_reel, served)
                finally:
                    if is_reel and hasattr(served, "save"):
                        served.save()

            def _copy(self, src, dst, is_reel, served):
                if is_reel:
                    served["hits"] += 1
                n = getattr(self, "_remaining", None)
                while n is None or n > 0:
                    b = src.read(65536 if n is None else min(65536, n))
                    if not b:
                        break
                    dst.write(b)
                    if is_reel:
                        served["bytes"] += len(b)
                    if n is not None:
                        n -= len(b)
            def do_GET(self):
                if self.path == "/linkcheck":
                    self.send_response(200); self.send_header("Content-Length", "2")
                    self.send_header("Cache-Control", "no-store"); self.end_headers(); self.wfile.write(b"ok")
                    return
                self._remaining = None
                super().do_GET()
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), Quiet)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        return httpd, port

    def _launch(self):
        import atexit
        exe = self.exe()
        httpd, port = self.serve(_Tunnel.shares)
        why = "no link"
        for tries in range(3):                     # quick tunnels sometimes fail to start: try again
            if tries:
                time.sleep(15)
            ok, why = self._start(exe, port)
            if ok:
                break
            self._stop_proc()
        else:
            httpd.shutdown()
            raise RuntimeError(f"could not start temporary link (cloudflared: {why})")
        _Tunnel.live = {"url": self.url, "proc": self.proc, "httpd": httpd, "born": time.time(), "ok": False}
        atexit.register(_Tunnel.stop)

    def link(self, name):
        return f"{self.url}/{self.key}/{urllib.parse.quote(name)}"

    def _reachable(self, wait):
        """Open the public link like Instagram will, until it works or `wait` seconds are over."""
        host, t0, told, why = self.url.split("//")[1], time.time(), False, ""
        while True:
            try:
                ips = _public_ips(host)
                if ips == []:
                    why = "Cloudflare has not published its name yet"
                else:
                    st, body = _get_via(host, "/linkcheck", ips[0] if ips else None)
                    if st == 200 and body == b"ok":
                        if told:
                            print(f"   temporary link works after {time.time() - t0:.0f} s", flush=True)
                        return True, ""
                    why = f"HTTP {st}"
            except Exception as e:
                why = str(e) or type(e).__name__
            if _Tunnel.live["proc"].poll() is not None:
                return False, "cloudflared stopped"
            if time.time() - t0 >= wait:
                return False, f"{why} (waited {time.time() - t0:.0f} s)"
            if not told and time.time() - t0 > 20:
                told = True
                print(f"   waiting for the temporary link ({why})", flush=True)
            time.sleep(5)

    def _start(self, exe, port):
        self.proc = subprocess.Popen([exe, "tunnel", "--no-autoupdate", "--protocol", "http2", "--url", f"http://127.0.0.1:{port}"],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        self.url, last, t0, self.out = None, [], time.time(), []
        import queue as _q, threading
        lines = _q.Queue()                         # read in the background: a silent cloudflared must never
                                                   # hang the job (it would keep the Instagram lock forever)
        threading.Thread(target=lambda p=self.proc: [lines.put(x) for x in p.stderr], daemon=True).start()

        def readline():
            try:
                return lines.get(timeout=1)
            except _q.Empty:
                return ""
        while time.time() - t0 < 60 and not self.url:
            line = readline()
            if not line:
                if self.proc.poll() is None:
                    continue
                break
            self.out.append(line.rstrip())
            if " ERR " in line or "error" in line.lower():
                last.append(line.strip())
            m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line or "")
            if m:
                self.url = m.group(0)
        if not self.url:
            return False, (last[-1] if last else "no link given within 60 s")
        # wait until cloudflared reports the tunnel is connected (don't DNS-probe the
        # new hostname locally: an early miss gets cached by macOS for minutes)
        t0 = time.time()
        while time.time() - t0 < 90:
            line = readline()
            if not line:
                if self.proc.poll() is None:
                    continue
                break
            if "Registered tunnel connection" in line or "Connection registered" in line:
                return True, ""
            self.out.append(line.rstrip())
            if " ERR " in line:
                last.append(line.strip())
        return False, (last[-1] if last else "link did not connect") + \
            "\n      cloudflared output:\n" + "\n".join("        " + l for l in self.out[-200:])

    def _stop_proc(self):
        try:
            self.proc.terminate(); self.proc.wait(5)
        except Exception:
            pass

    def close(self):
        """These files are no longer public. cloudflared keeps running for the next file, until the job ends."""
        _Tunnel.shares.pop(self.key, None)

    @staticmethod
    def stop():
        cur, _Tunnel.live = _Tunnel.live, None
        if cur:
            try:
                cur["proc"].terminate(); cur["proc"].wait(5)
            except Exception:
                pass
            try:
                cur["httpd"].shutdown()
            except Exception:
                pass


# ---- link service: one temporary link that stays open all the time (docker "link" container).
# Cloudflare can take 10+ minutes to publish a new link, so it is made long before a post needs it.
def _link_dir(cfg):
    return os.path.join(cfg["OUTPUTS_DIR"], ".ig_links")


def _link_state(cfg):
    """{"url", "ok", "beat", "why"} of the link service, or None when it isn't running."""
    try:
        st = json.load(open(os.path.join(_link_dir(cfg), "state.json")))
        return st if time.time() - st["beat"] < 300 else None
    except (OSError, ValueError, KeyError):
        return None


def _temp_link(cfg, folder, names, wait):
    """The always-open link when the link service runs, otherwise a new link just for this job."""
    return _Shared(cfg, folder, names, wait) if _link_state(cfg) else _Tunnel(folder, wait)


class _Shared:
    """Files on the link service: put in a folder with a secret name, removed again at close()."""

    def __init__(self, cfg, folder, names, wait):
        import uuid
        self.kind, self.dir, t0, told = "temporary link", None, time.time(), False
        while True:
            st = _link_state(cfg) or {"why": "the link container stopped"}
            why = st.get("why") or "not ready"
            if st.get("ok"):
                host = st["url"].split("//")[1]
                try:
                    ips = _public_ips(host)
                    code, body = _get_via(host, "/linkcheck", ips[0] if ips else None)
                    if code == 200 and body == b"ok":
                        break
                    why = f"HTTP {code}"
                except Exception as e:
                    why = str(e) or type(e).__name__
            if time.time() - t0 >= wait:
                raise LinkError(f"the always-open link is not ready: {why} (waited {time.time() - t0:.0f} s)")
            if not told and time.time() - t0 > 20:
                told = True
                print(f"   waiting for the always-open link ({why})", flush=True)
            time.sleep(5)
        self.url, self.key = st["url"], uuid.uuid4().hex
        self.dir = os.path.join(_link_dir(cfg), self.key)
        os.makedirs(self.dir)
        for n in names:
            src, dst = os.path.join(folder, n), os.path.join(self.dir, n)
            try:
                os.link(src, dst)                       # same disk: no copy needed
            except OSError:
                shutil.copyfile(src, dst)

    def link(self, name):
        return f"{self.url}/{self.key}/{urllib.parse.quote(name)}"

    @property
    def served(self):
        try:
            self._served = json.load(open(os.path.join(self.dir, ".served.json")))
        except (OSError, ValueError):
            pass
        return getattr(self, "_served", {"bytes": 0, "hits": 0})

    def close(self):
        self.served                                     # keep the numbers for the error message
        shutil.rmtree(self.dir, ignore_errors=True)


class _DiskShares:
    """Link service side: secret name -> its folder on disk."""
    class Served(dict):
        def save(self):
            try:
                tmp = f"{self.path}.{os.urandom(4).hex()}"
                json.dump(dict(self), open(tmp, "w")); os.replace(tmp, self.path)
            except OSError:
                pass                                    # already closed

    def __init__(self, root):
        self.root, self.seen = root, {}

    def get(self, key):
        folder = os.path.join(self.root, key or "")
        if not re.fullmatch(r"[0-9a-f]{32}", key or "") or not os.path.isdir(folder):
            self.seen.pop(key, None)
            return None
        if key not in self.seen:
            v = self.Served(bytes=0, hits=0); v.path = os.path.join(folder, ".served.json")
            self.seen.setdefault(key, v)
        return folder, self.seen[key]


def cmd_link_service(cfg, d):
    """Keep one public link open and checked, forever. A replacement is only started when the link is really
    gone, and the old one is dropped only after the new one works."""
    import signal
    signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))
    say = lambda m: print(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}  {m}", flush=True)
    root = _link_dir(cfg); os.makedirs(root, exist_ok=True)
    exe = _Tunnel.exe()
    _, port = _Tunnel.serve(_DiskShares(root))
    links, use, why, next_try, pause = [], None, "starting", 0, 60

    def beat():
        tmp = os.path.join(root, "state.tmp")
        json.dump({"url": use and use.url, "ok": bool(use), "why": why, "beat": time.time()}, open(tmp, "w"))
        os.replace(tmp, os.path.join(root, "state.json"))

    try:
        while True:
            beat()
            for t in list(links):
                if t.proc.poll() is not None:
                    say(f"{t.url} stopped"); links.remove(t); continue
                host = t.url.split("//")[1]
                try:
                    ips = _public_ips(host)
                    if ips == []:
                        t.why = "Cloudflare has not published its name yet"
                    else:
                        code, body = _get_via(host, "/linkcheck", ips[0] if ips else None)
                        t.why = "" if code == 200 and body == b"ok" else f"HTTP {code}"
                except Exception as e:
                    t.why = str(e) or type(e).__name__
                if not t.why:
                    t.good, t.worked = time.time(), True
            old = use
            good = [t for t in links if not t.why]
            use = old if old in good else (good[0] if good else None)
            why = "" if use else (links[-1].why if links else why)
            if use and use is not old:
                say(f"link is open: {use.url}  (after {time.time() - use.born:.0f} s)")
            elif old and not use:
                say(f"link does not answer: {why}")
            if use:
                for t in [t for t in links if t is not use]:
                    t._stop_proc(); links.remove(t)
            # one that never worked gets 25 min (Cloudflare can be that late), one that did 5 min
            gone = all(time.time() - t.good > (300 if t.worked else 1500) for t in links)
            if not use and gone and time.time() >= next_try:
                beat()
                t = object.__new__(_Tunnel)
                ok, err = t._start(exe, port)
                if ok:
                    t.born = t.good = time.time(); t.worked, t.why = False, "just started"
                    links.append(t); pause = 60
                    for x in links[:-2]:                # never more than two at a time
                        x._stop_proc(); links.remove(x)
                    say(f"new link made, waiting until Cloudflare publishes it: {t.url}")
                else:
                    t._stop_proc()
                    why = f"cloudflared: {err}"
                    say(f"no link ({err}); next try in {pause} s")
                    next_try, pause = time.time() + pause, min(pause * 2, 900)
            for n in os.listdir(root):                  # left behind by a job that was killed
                p = os.path.join(root, n)
                if len(n) == 32 and os.path.isdir(p) and time.time() - os.path.getmtime(p) > 3 * 3600:
                    shutil.rmtree(p, ignore_errors=True)
            beat()
            time.sleep(30 if use else 10)
    finally:
        for t in links:
            t._stop_proc()
        try:
            os.remove(os.path.join(root, "state.json"))
        except OSError:
            pass


def publish_via_tunnel(cfg, meta):
    last, backup = None, False
    for attempt in range(3):
        try:
            return _publish_via_tunnel_once(cfg, meta, backup)
        except RuntimeError as e:
            if "never downloaded" in str(e) and not backup and cfg.get("MEDIA_HOST", "auto") == "auto":
                backup = True
                print("   Instagram never downloaded from the temporary link; trying the backup link")
                continue
            last = e
            msg = str(e)
            # token/permission/blocked errors: retrying makes things worse
            if any(f'"code":{c},' in msg or f'"code":{c}}}' in msg for c in (190, 10, 200, 4, 17, 32, 368)) \
                    or "OAuthException" in msg or "blocked" in msg.lower():
                raise
            if attempt == 2:
                break
            print(f"   attempt {attempt + 1} failed ({e}); retrying in 2 min...")
            time.sleep(120)
    raise last


def _publish_via_tunnel_once(cfg, meta, backup=False):
    folder = os.path.dirname(meta["reel"])
    tun = public_host(cfg, folder, ["reel.mp4", "cover.jpg"], avoid_tunnel=backup)
    try:
        c = graph(cfg, "POST", f"{cfg['IG_USER_ID']}/media", {
            "media_type": "REELS", "video_url": tun.link("reel.mp4"), "cover_url": tun.link("cover.jpg"),
            "caption": meta["caption"], "share_to_feed": "true" if cfg["SHARE_TO_FEED"] == "1" else "false"})
        try:
            return wait_and_publish(cfg, c["id"], on_finished=tun.close)
        except RuntimeError as e:
            if "processing failed" in str(e) or "timed out" in str(e):
                size = os.path.getsize(meta["reel"])
                got = tun.served["bytes"]
                hint = (f"Instagram could not process the video from the {tun.kind}"
                        if isinstance(tun, (_Litter, _Cloudinary)) else
                        "Instagram never downloaded the video: link problem"
                        if not tun.served["hits"] else
                        f"Instagram downloaded {got / 1e6:.0f} of {size / 1e6:.0f} MB"
                        + (": file problem" if got >= size else ": download broke off"))
                raise RuntimeError(f"{e} ({hint})")
            raise
    finally:
        tun.close()


# ---------------------------------------------------------------- commands
def next_reel(cfg, d, q=None, need_story=False, move=True):
    """The rally the next post-next will use, as (clip, meta). Reels always go in queue order.
    need_story: the first upcoming Reel whose Story is not decided yet (posted, or none because it
    has no real play). Stories post 2 h before their Reel, so each Story matches the Reel 2 h later."""
    picked = 0
    for clip in (queue(cfg, d) if q is None else q)[:40]:
        if too_short(cfg, clip):
            dur = probe(cfg, clip)[0]
            if move:
                shutil.move(clip, os.path.join(d["posted"], os.path.basename(clip)))
                log(d, f"Skipped {os.path.basename(clip)}: {dur:.0f}s, under {cfg['MIN_REEL_SECONDS']}s "
                       "(moved to posted; no Reel or Short)")
            continue
        picked += 1
        if picked > (10 if need_story else 6):
            break
        meta = build(cfg, d, clip)
        no_play = meta.get("mode") == "original" and meta.get("plays") is not None and not meta.get("plays")
        if cfg.get("REEL_NEED_PLAY", "0") == "1" and no_play:
            mark_skipped(d, clip, "no real play")
            log(d, f"Skipped {os.path.basename(clip)}: no smash, block, dive or saved dig "
                   "(stays in inprogress for YouTube)")
            continue
        if need_story and (meta.get("story_ids") or meta.get("story_none")):
            continue
        meta["_line"] = picked
        return clip, meta
    return None, None


def too_short(cfg, clip):
    """Rally clip under MIN_REEL_SECONDS (highlight reels are never too short)."""
    if "highlight_reel" in os.path.basename(clip):
        return False
    try:
        return 0 < probe(cfg, clip)[0] < float(cfg.get("MIN_REEL_SECONDS") or 0)
    except Exception:
        return False


def pending_reel_stories(cfg, d):
    """Queued rallies whose Story is decided (posted, or none) but whose Reel is not posted yet."""
    n = 0
    for clip in queue(cfg, d)[:10]:
        mp = os.path.join(d["work"], os.path.splitext(os.path.basename(clip))[0], "meta.json")
        try:
            m = json.load(open(mp))
            n += bool(m.get("story_ids") or m.get("story_none"))
        except Exception:
            pass
    return n


def reel_stories_today(d):
    """Reel Stories (post-status) posted today."""
    try:
        h = json.load(open(os.path.join(d["work"], "history.json")))
    except Exception:
        return 0
    today = dt.date.today().isoformat()
    return sum(1 for t in h.get("reel_stories", []) if t[:10] == today)


def cmd_link_test(cfg, d):
    """Check that a file can be opened from the internet the way Instagram opens it."""
    import tempfile
    folder = tempfile.mkdtemp()
    open(os.path.join(folder, "test.txt"), "w").write("volleyball link test")
    tests = [("Cloudinary (main link)", lambda: _Cloudinary(cfg, folder, ["test.jpg"]))] if cfg.get("CLOUDINARY_URL") else \
        [("Cloudinary", None)]
    tests += [("Cloudflare temporary link", lambda: _temp_link(cfg, folder, ["test.jpg"], 600)), ("backup link (litterbox)", lambda: _Litter(folder, ["test.jpg"]))]
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=red:s=320x320", "-frames:v", "1",
                    os.path.join(folder, "test.jpg")])
    want = open(os.path.join(folder, "test.jpg"), "rb").read()
    for name, make in tests:
        if make is None:
            print(f"{name}: not set up (add CLOUDINARY_URL to ig_config.env; most reliable for Instagram)"); continue
        try:
            h = make()
            req = urllib.request.Request(h.link("test.jpg"), headers={"User-Agent": "facebookexternalhit/1.1"})
            ok = urllib.request.urlopen(req, context=SSL_CTX, timeout=30).read() == want
            print(f"{name}: {'WORKS' if ok else 'wrong content'}  {h.link('test.jpg')}")
            h.close()
        except Exception as e:
            print(f"{name}: FAILED - {e}")
    print("Note: 'WORKS' means anyone can open it. Meta may still refuse some hosts (often Cloudflare links);\n"
          "Cloudinary is the one Meta reliably accepts. Errors with full details: logs/errors.log")


def cmd_post_next(cfg, d, only=None):
    clip = None
    try:
        if not (cfg["IG_USER_ID"] and cfg["IG_ACCESS_TOKEN"]):
            sys.exit(f"Set IG_USER_ID and IG_ACCESS_TOKEN in {CONFIG_FILE}")
        if is_paused(d):
            return
        limit = int(cfg["POSTS_PER_DAY"])
        if SCHEDULED and posted_today(d, "schedule") >= limit:
            log(d, f"Scheduled limit of {limit} Reels reached today "
                   f"({posted_today(d, 'manual')} more posted by hand don't count); nothing posted."); return
        qu = ig_quota(cfg)
        if qu and qu[0] >= qu[1]:
            log(d, f"Instagram's own limit is used up ({qu[0]}/{qu[1]} posts in 24 h); nothing posted."); return
        q = only or queue(cfg, d)
        if not q:
            log(d, "Queue empty: no rally clips in inprogress."); return
        clip, meta = next_reel(cfg, d, q)
        if meta is not None:
            meta.pop("_line", None)
        if meta is None:
            log(d, "No rally to post this time; nothing posted."); return
        log(d, f"Posting {os.path.basename(clip)}"
               + (f"  ({meta['plays'][0]['kind']} cover)" if meta.get("plays") else ""))
        if cfg["STORY_BEFORE_REEL"] == "1" and not meta.get("story_ids"):
            try:
                post_stories(cfg, d, clip, meta)            # remembered: no double Stories on retry
                log(d, f"   Reel in {cfg['STORY_LEAD_MINUTES']} min")
                time.sleep(float(cfg["STORY_LEAD_MINUTES"]) * 60)
            except Exception as e:
                if "OAuthException" in str(e) or "blocked" in str(e).lower():
                    raise
                log(d, f"   Story failed ({e}); posting the Reel anyway")
        if not cfg["GEMINI_API_KEY"] and not meta.get("caption_final"):
            meta["caption"] = reel_caption(cfg, d, meta)
            meta["caption_final"] = True               # a retry keeps the same caption
            json.dump(meta, open(os.path.join(os.path.dirname(meta["reel"]), "meta.json"), "w"), indent=2)
            log(d, f"   caption: {meta['caption'].splitlines()[0]}")
        # the clip stays in inprogress until the Reel itself is published
        if ig_unsafe(cfg, meta["reel"]):
            make_ig_safe(cfg, d, meta["reel"], meta["reel"])
        mid, link = publish(cfg, meta)
        base = os.path.splitext(os.path.basename(clip))[0]
        shutil.move(clip, os.path.join(d["posted"], os.path.basename(clip)))
        shutil.copy(meta["cover"], os.path.join(d["posted"], base + "_cover.jpg"))
        rec = {k: meta[k] for k in ("clip", "title", "caption", "ai_art", "duration")}
        rec["story_id"], rec["freeze"] = meta.get("story_id"), meta.get("freeze")
        rec.update(media_id=mid, permalink=link, posted_at=dt.datetime.now().isoformat(timespec="seconds"),
                   source="schedule" if SCHEDULED else "manual")
        json.dump(rec, open(os.path.join(d["posted"], base + ".json"), "w"), indent=2)
        shutil.rmtree(os.path.join(d["work"], base), ignore_errors=True)
        log(d, f"   Posted: {link or mid}  -> moved to posted/")
    except SystemExit:
        raise
    except Exception as e:
        log_error(d, "Reel", e, clip=clip and os.path.basename(clip))
        on_fail(d, e)
        try:
            if _media_error(e) and not isinstance(e, LinkError) and clip and os.path.exists(clip):
                fp = os.path.join(d["work"], "fails.json")
                fails = json.load(open(fp)) if os.path.exists(fp) else {}
                n = fails[os.path.basename(clip)] = fails.get(os.path.basename(clip), 0) + 1
                if n >= 3:
                    os.utime(clip)                       # newest file = back of the queue
                    fails.pop(os.path.basename(clip))
                    log(d, f"   {os.path.basename(clip)} failed 3 times: moved to the back of the queue")
                json.dump(fails, open(fp, "w"))
        except Exception:
            pass
        sys.exit(1)


def cmd_preview(cfg, d, n):
    q = queue(cfg, d)[:n]
    if not q:
        print("No rally clips in inprogress."); return
    for clip in q:
        print(f"Building {os.path.basename(clip)} ...")
        m = build(cfg, d, clip, force=True)
        print(f"   title:   {m['title']}   style: {m['style']}")
        cap = m["caption"] if cfg["GEMINI_API_KEY"] else reel_caption(cfg, d, m, save=False)
        print("   caption: " + cap.replace("\n\n", "  |  "))
        print(f"   reel:    {m['reel']}  ({m['duration']}s, {m['size_mb']} MB)")
        print(f"   cover:   {m['cover']}")


def cmd_status(cfg, d):
    q = queue(cfg, d)
    print(f"Queue: {len(q)} clip(s) in {d['inprogress']}")
    print("Next Reels, in posting order (Story: up / none = no real play / - = not yet):")
    for p in [c for c in q[:20] if not too_short(cfg, c)][:10]:
        mp = os.path.join(d["work"], os.path.splitext(os.path.basename(p))[0], "meta.json")
        try:
            m = json.load(open(mp))
        except Exception:
            m = {}
        st = "up" if m.get("story_ids") else "none" if m.get("story_none") else "-"
        print(f"    {os.path.basename(p):40s} Story: {st}")
    print(f"Reels today:  {posted_today(d, 'schedule')} / {cfg['POSTS_PER_DAY']} scheduled, "
          f"{posted_today(d, 'manual')} by hand (by hand doesn't use up scheduled slots)")
    qu = ig_quota(cfg)
    if qu:
        print(f"Instagram limit: {qu[0]} / {qu[1]} posts in the last 24 h")
    sk = skipped(d)
    if sk and cfg.get("REEL_NEED_PLAY", "0") == "1":
        print(f"Skipped (no real play): {len(sk)}  - list in {os.path.join(d['work'], 'skipped.json')}")
    print(f"Cover art: {'Gemini AI' if cfg['GEMINI_API_KEY'] else 'local styles (no AI service)'};  "
          f"Instagram: {'set' if cfg['IG_ACCESS_TOKEN'] and cfg['IG_USER_ID'] else 'MISSING'}")


# ---------------------------------------------------------------- access token (set / check / renew)
def _cfg_set(updates):
    """Write KEY=value lines into ig_config.env (keeps other lines and the file's permissions)."""
    lines = open(CONFIG_FILE).read().splitlines() if os.path.exists(CONFIG_FILE) else []
    left = dict(updates)
    for i, l in enumerate(lines):
        k = l.split("=", 1)[0].strip()
        if "=" in l and not l.lstrip().startswith("#") and k in left:
            lines[i] = f"{k}={left.pop(k)}"
    lines += [f"{k}={v}" for k, v in left.items()]
    mode = os.stat(CONFIG_FILE).st_mode & 0o777 if os.path.exists(CONFIG_FILE) else 0o600
    tmp = CONFIG_FILE + ".tmp"
    with open(tmp, "w") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(tmp, mode)
    try:
        os.replace(tmp, CONFIG_FILE)
    except OSError:                                # file bind-mounted on its own: write in place
        with open(CONFIG_FILE, "w") as f:
            f.write(open(tmp).read())
        os.remove(tmp)


def _http_json(url, params):
    try:
        with urllib.request.urlopen(url + "?" + urllib.parse.urlencode(params), context=SSL_CTX, timeout=60) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{e.code}: {e.read().decode(errors='ignore')}")


def _ig_login(cfg):
    return "graph.instagram.com" in cfg["GRAPH_HOST"]


def _token_expiry(cfg, tok):
    """(expires_at epoch or 0 = never, kind) for a token, asked from Meta."""
    if _ig_login(cfg):
        return 0, "instagram"            # Instagram Login tokens: tracked by IG_TOKEN_EXPIRES
    aid, sec = _fb_app(cfg)
    app = f"{aid}|{sec}" if aid and sec else tok
    r = _http_json(f"{cfg['GRAPH_HOST']}/{cfg['GRAPH_VERSION']}/debug_token",
                   {"input_token": tok, "access_token": app}).get("data", {})
    if not r.get("is_valid", True):
        raise RuntimeError((r.get("error") or {}).get("message", "token is not valid"))
    return int(r.get("expires_at") or 0), r.get("type", "").lower()


def _fb_app(cfg):
    """Meta app id/secret for Facebook Login (App settings > Basic). FB_* wins: IG_APP_* may be the Instagram app's."""
    return (cfg.get("FB_APP_ID") or cfg.get("IG_APP_ID", ""), cfg.get("FB_APP_SECRET") or cfg.get("IG_APP_SECRET", ""))


def _check_account(cfg, tok):
    r = _http_json(f"{cfg['GRAPH_HOST']}/{cfg['GRAPH_VERSION']}/{cfg['IG_USER_ID']}", {"fields": "username", "access_token": tok})
    return r.get("username", "?")


def cmd_set_token(cfg, d, tok):
    """New token from Meta -> the longest-lasting token possible -> ig_config.env, posting resumed."""
    tok = tok.strip()
    host, ver = cfg["GRAPH_HOST"], cfg["GRAPH_VERSION"]
    aid, sec = cfg.get("IG_APP_ID", ""), cfg.get("IG_APP_SECRET", "")
    kind, exp = "as given", 0
    switch = {}
    if _ig_login(cfg) and tok.startswith("EAA"):        # Facebook token -> use Facebook Login from now on
        switch = {"GRAPH_HOST": "https://graph.facebook.com"}
        print("   Facebook token (EAA...): switching to Facebook Login (GRAPH_HOST=https://graph.facebook.com).")
    elif not _ig_login(cfg) and tok.startswith("IG"):   # Instagram token -> use Instagram Login
        switch = {"GRAPH_HOST": "https://graph.instagram.com"}
        print("   Instagram token (IG...): switching to Instagram Login (GRAPH_HOST=https://graph.instagram.com).")
    cfg.update(switch)
    host = cfg["GRAPH_HOST"]
    if _ig_login(cfg):
        if sec:
            try:
                r = _http_json("https://graph.instagram.com/access_token",
                               {"grant_type": "ig_exchange_token", "client_secret": sec, "access_token": tok})
                tok, kind = r["access_token"], "long-lived (60 days)"
                exp = int(time.time()) + int(r.get("expires_in", 5184000))
            except Exception as e:
                print(f"   (exchange skipped: {str(e)[:160]}; it may already be long-lived)")
        if not exp:
            exp = int(time.time()) + 5184000 if len(tok) > 150 else 0
    else:
        aid, sec = _fb_app(cfg)
        if aid and sec:
            try:
                r = _http_json(f"{host}/{ver}/oauth/access_token",
                               {"grant_type": "fb_exchange_token", "client_id": aid, "client_secret": sec,
                                "fb_exchange_token": tok})
                tok, kind = r["access_token"], "long-lived user token (about 60 days)"
            except Exception as e:
                print(f"   (exchange skipped: {str(e)[:160]})\n"
                      "   Check FB_APP_ID / FB_APP_SECRET (Meta app > App settings > Basic).")
        else:
            print("   Tip: add FB_APP_ID and FB_APP_SECRET (Meta app > App settings > Basic) so short tokens\n"
                  "   are turned into ones that don't expire.")
        try:                                       # a Page token made from a long-lived user token never expires
            pages = _http_json(f"{host}/{ver}/me/accounts",
                               {"fields": "name,access_token,instagram_business_account", "access_token": tok})
            seen = [f"{pg.get('name')} -> Instagram {(pg.get('instagram_business_account') or {}).get('id', 'not linked')}"
                    for pg in pages.get("data", [])]
            print("   Pages this token can see: " + ("; ".join(seen) or "none (tick your Page when approving)"))
            for pg in pages.get("data", []):
                if (pg.get("instagram_business_account") or {}).get("id") == cfg["IG_USER_ID"] and pg.get("access_token"):
                    pt = pg["access_token"]
                    pexp, _ = _token_expiry(cfg, pt)
                    if pexp == 0 or pexp > time.time() + 86400 * 50:
                        tok, kind = pt, f"Page token for {pg.get('name', 'your Page')} (does not expire)"
                    break
        except Exception as e:
            print(f"   (no Page token: {str(e)[:160]})")
        try:
            exp, _ = _token_expiry(cfg, tok)
        except Exception as e:
            sys.exit(f"Meta says this token does not work: {e}")
    try:
        user = _check_account(cfg, tok)
    except Exception as e:
        sys.exit(f"This token can't reach Instagram account {cfg['IG_USER_ID']}: {e}")
    _cfg_set(dict(switch, IG_ACCESS_TOKEN=tok,
                  IG_TOKEN_EXPIRES=dt.datetime.fromtimestamp(exp).isoformat(timespec="minutes") if exp else "never"))
    for f in (".paused", ".backoff"):
        p = os.path.join(d["work"], f)
        os.path.exists(p) and os.remove(p)
    when = dt.datetime.fromtimestamp(exp).strftime("%a %b %-d %Y") if exp else "never"
    log(d, f"New Instagram token saved for @{user}: {kind}, expires {when}. Posting resumed.")


def cmd_check_token(cfg, d, renew=True):
    """Daily: renew Instagram Login tokens; warn 10 days before a Facebook token runs out."""
    tok = cfg["IG_ACCESS_TOKEN"]
    if not tok:
        log(d, "Token: IG_ACCESS_TOKEN is not set"); return
    exp = 0
    try:
        if _ig_login(cfg):
            e = cfg.get("IG_TOKEN_EXPIRES", "")
            exp = int(dt.datetime.fromisoformat(e).timestamp()) if e and e != "never" else 0
            if renew:
                r = _http_json("https://graph.instagram.com/refresh_access_token",
                               {"grant_type": "ig_refresh_token", "access_token": tok})
                exp = int(time.time()) + int(r.get("expires_in", 5184000))
                _cfg_set({"IG_ACCESS_TOKEN": r["access_token"],
                          "IG_TOKEN_EXPIRES": dt.datetime.fromtimestamp(exp).isoformat(timespec="minutes")})
                log(d, f"Token renewed: good until {dt.datetime.fromtimestamp(exp):%a %b %-d}")
                return
        else:
            exp, _ = _token_expiry(cfg, tok)
            _cfg_set({"IG_TOKEN_EXPIRES": dt.datetime.fromtimestamp(exp).isoformat(timespec="minutes") if exp else "never"})
    except Exception as e:
        log(d, f"Token PROBLEM: {e}\n   Get a new token, then: ./dock make ig-token  (or phone page > Controls)")
        return
    if not exp:
        log(d, "Token OK (does not expire)"); return
    days = (exp - time.time()) / 86400
    if days < 10:
        log(d, f"Token WARNING: expires in {days:.1f} days ({dt.datetime.fromtimestamp(exp):%a %b %-d %H:%M}). "
               "Get a new one and run: ./dock make ig-token")
    else:
        log(d, f"Token OK: expires {dt.datetime.fromtimestamp(exp):%a %b %-d} ({days:.0f} days)")


PLIST = os.path.expanduser("~/Library/LaunchAgents/com.volley.igreels.plist")


CRON_TAG = "# volley-igreels"


def _cron_set(tag, lines):
    """Replace this script's lines in the user's crontab (Linux)."""
    cur = subprocess.run(["crontab", "-l"], capture_output=True, text=True).stdout
    keep = [l for l in cur.splitlines() if tag not in l]
    new = "\n".join(keep + [f"{l}  {tag}" for l in lines]).strip() + "\n"
    subprocess.run(["crontab", "-"], input=new, text=True, check=True)


def cmd_install(cfg, d):
    times = [t.strip() for t in cfg["POST_TIMES"].split(",") if t.strip()]
    log_file = os.path.join(cfg['OUTPUTS_DIR'], 'logs', 'instagram_schedule.log')
    os.makedirs(os.path.dirname(log_file), exist_ok=True)
    if sys.platform != "darwin":
        path_env = "/usr/local/bin:/usr/bin:/bin:" + os.path.expanduser("~/.local/bin")
        lines = [f"{int(t.split(':')[1])} {int(t.split(':')[0])} * * * PATH={path_env} "
                 f"{sys.executable} {os.path.abspath(__file__)} post-next >> {log_file} 2>&1" for t in times]
        _cron_set(CRON_TAG, lines)
        print(f"Scheduled with cron: posts at {', '.join(times)} every day (server time). "
              f"Check with: crontab -l")
        return
    intervals = "".join(
        f"<dict><key>Hour</key><integer>{int(t.split(':')[0])}</integer>"
        f"<key>Minute</key><integer>{int(t.split(':')[1])}</integer></dict>" for t in times)
    path_env = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
    plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>com.volley.igreels</string>
<key>ProgramArguments</key><array>
<string>{sys.executable}</string><string>{os.path.abspath(__file__)}</string><string>post-next</string>
</array>
<key>EnvironmentVariables</key><dict><key>PATH</key><string>{path_env}</string></dict>
<key>StartCalendarInterval</key><array>{intervals}</array>
<key>StandardOutPath</key><string>{log_file}</string>
<key>StandardErrorPath</key><string>{log_file}</string>
</dict></plist>
"""
    os.makedirs(os.path.dirname(PLIST), exist_ok=True)
    open(PLIST, "w").write(plist)
    subprocess.run(["launchctl", "unload", PLIST], stderr=subprocess.DEVNULL)
    subprocess.run(["launchctl", "load", PLIST], check=True)
    print(f"Scheduled: posts at {', '.join(times)} every day (Mac must be awake).")


def cmd_remove():
    if sys.platform != "darwin":
        _cron_set(CRON_TAG, [])
        print("Schedule removed from crontab.")
        return
    subprocess.run(["launchctl", "unload", PLIST], stderr=subprocess.DEVNULL)
    if os.path.exists(PLIST):
        os.remove(PLIST)
    print("Schedule removed.")


def build_rally_story(cfg, d, clip, meta, play, idx):
    """Same look as the best-play Stories: the play cut from the rally, framed on the
    player, a label like SMASH! on top, then a slow-motion replay."""
    import best_plays
    wd = os.path.dirname(meta["reel"])
    seg = os.path.join(wd, f"play_{idx}.mp4")
    out = os.path.join(wd, f"story_{idx}.mp4")
    if not os.path.exists(out):
        best_plays.cut(cfg, best_plays.settings(cfg), clip, dict(play), seg)
        build_play_story(cfg, d, seg, out)
    return out


def post_stories(cfg, d, clip, meta, again=False):
    """One Story of the rally's best real play; none when the rally has no such play."""
    meta_path = os.path.join(os.path.dirname(meta["reel"]), "meta.json")
    plays = story_moments(cfg, d, clip, meta)
    done = {} if again else dict(meta.get("story_ids") or {})
    if not plays:
        log(d, "   no smash, block, dive or saved dig in this rally: no Story")
        return done
    for i, p in enumerate(plays):
        if str(i) in done:
            continue
        log(d, f"   Story: {p['kind']} at {p['t']:.1f}s (score {p['score']:.2f})")
        sid, _ = publish_story(cfg, build_rally_story(cfg, d, clip, meta, p, i))
        done[str(i)] = sid
        meta["story_ids"] = done; meta["story_id"] = sid
        json.dump(meta, open(meta_path, "w"), indent=2)
        log(d, f"   Story {i + 1}/{len(plays)} posted ({sid})")
        try:
            now = dt.datetime.now().isoformat(timespec="seconds")
            locks.update_json(hist_file(d), lambda h: h.update(reel_stories=(h.get("reel_stories", []) + [now])[-60:]))
        except Exception:
            pass
        if i < len(plays) - 1:
            time.sleep(30)
    return done


CAROUSEL_CAPTIONS = [
    "Best shots from this week's games. Which one is your favorite? Swipe through.",
    "Top plays, one photo each. Full rallies coming up on the page.",
    "Dives, spikes and saves. Swipe for every one.",
    "The moments that made the night. Tag who you see.",
    "Every rally, one big moment. Reels for each are on the way.",
]
FUNNY = {
    "block": ["THE WALL", "UP AT THE NET", "NOT IN MY HOUSE", "HIGH FLYER", "ROOF!"],
    "dive": ["Sand in places sand should never be", "Floor's lava? Not today.", "Gravity: 1. Ego: 0. Ball: saved.",
             "Superman called. He wants his move back.", "That's not a dive, that's a lifestyle",
             "Ball was going down. So was he.", "Face first, questions later", "Free exfoliation with every dig"],
    "hit": ["Somebody call the ball's family", "Arm on airplane mode", "That ball owed him money",
            "Physics left the chat", "Block me? In this economy?", "Reach for the sky (and the ball)",
            "Vertical: yes. Landing: we'll see.", "Hands up if you're about to get spiked"],
}
CAROUSEL_TAGS = "#volleyball #beachvolleyball #volleyballlife #sandvolleyball #volleyballplayer"


# ------------------------------------------------ real action finder (body pose)
_POSE = None


def pose_model():
    """Free local body-pose model (Ultralytics YOLO11). Install once: pip3 install ultralytics"""
    global _POSE
    if _POSE is None:
        try:
            from ultralytics import YOLO
        except ImportError:
            return None
        cwd = os.getcwd()
        os.chdir(HERE)                       # model file (~19 MB) downloads next to the script once
        try:
            _POSE = YOLO(yolo_model("yolo11s-pose.pt"))
        finally:
            os.chdir(cwd)
    return _POSE


def _person_scores(r, H):
    """Score each player: arms high above shoulders (spike/block/hit) or body laid out (dive)."""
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
        wr = [y[i] for i in (9, 10) if c[i] > 0.4]
        arm = max(0.0, (sh[1] - min(wr)) / torso) if wr else 0.0
        ang = float(np.degrees(np.arctan2(abs(sh[0] - hp[0]), abs(hp[1] - sh[1]) + 1e-6)))
        an = [y[i] for i in (15, 16) if c[i] > 0.4]
        hip_to_feet = (max(an) - hp[1]) / torso if an else 2.0
        dive = ang > 50 and hip_to_feet < 0.8          # laid out low, not just bending over
        size = float(np.sqrt(min(1.0, (b[3] - b[1]) / (0.45 * H))))
        s = (min(arm, 2.2) if arm >= 0.8 else 0.0) + (2.5 if dive else 0.0)
        if s > 0:
            out.append((float(s * size), "dive" if dive else "hit", [float(v) for v in b]))
    return out


def pose_moments(cfg, d, clip):
    """All strong action moments in a clip: [{t, score, kind, box(0..1)}], best first. Cached."""
    cache_p = os.path.join(d["work"], "pose_cache.json")
    try:
        cache = json.load(open(cache_p))
    except Exception:
        cache = {}
    key = f"{os.path.basename(clip)}:{os.path.getsize(clip)}"
    if key in cache:
        return cache[key]
    m = pose_model()
    if m is None:
        return None
    import numpy as np
    dur = probe(cfg, clip)[0]
    W, H, fps = 1280, 720, 5
    pr = subprocess.Popen([cfg["FFMPEG"], "-v", "error", "-i", clip, "-an", "-vf",
                           f"fps={fps},scale={W}:{H}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
                          stdout=subprocess.PIPE)
    found, i = [], 0
    while True:
        buf = pr.stdout.read(W * H * 3)
        if len(buf) < W * H * 3:
            break
        t = i / fps; i += 1
        if t < 1.5 or t > dur - 2.0:                   # skip walk-up and after the point ends
            continue
        r = m(np.frombuffer(buf, np.uint8).reshape(H, W, 3), verbose=False, imgsz=1280)[0]
        for sc, kind, b in _person_scores(r, H):
            if t < 3.5:
                sc *= 0.6                              # the serve: fine, but less exciting
            found.append({"t": round(t, 2), "score": round(float(sc), 3), "kind": kind,
                          "box": [b[0] / W, b[1] / H, b[2] / W, b[3] / H]})
    pr.wait()
    found.sort(key=lambda z: -z["score"])
    best = []                                          # one per moment (>= 3 s apart)
    for f in found:
        if all(abs(f["t"] - g["t"]) >= 3 for g in best):
            best.append(f)
    cache[key] = best[:5]
    json.dump(cache, open(cache_p, "w"))
    return cache[key]


def _hf(f):
    """Fine-detail level of a grey image (motion blur and soft focus lower it)."""
    import numpy as np
    b = (f[:-2, :-2] + f[:-2, 1:-1] + f[:-2, 2:] + f[1:-1, :-2] + f[1:-1, 1:-1] + f[1:-1, 2:]
         + f[2:, :-2] + f[2:, 1:-1] + f[2:, 2:]) / 9
    return float(np.abs(f[1:-1, 1:-1] - b).mean() / (f.std() + 1))


def photo_review(cfg, clip, play, w, h, span=0.35):
    """Review every frame around the play like a photographer would and keep the best one:
    the same player must be in it, the ball must be at their hands (smash/block), and of those
    frames the one where the player is sharpest wins.
    Returns {t, box, sharp, size, ball} or {"reject": reason}.
    sharp = fine detail on the player, measured at a fixed size (motion blur / soft focus lower it).
    size  = player height / frame height."""
    import numpy as np
    from PIL import Image
    import best_plays
    m, det = pose_model(), best_plays.ball_model()
    try:
        fr = subprocess.run([cfg.get("FFPROBE") or "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                             "stream=r_frame_rate", "-of", "csv=p=0", clip], capture_output=True, text=True).stdout.strip()
        a_, b_ = fr.split("/")[:2]; fps = float(a_) / float(b_ or 1)
    except Exception:
        fps = 30.0
    st = max(0.0, play["t"] - span)
    p = subprocess.Popen([cfg["FFMPEG"], "-v", "error", "-ss", f"{st:.3f}", "-t", f"{2 * span:.3f}", "-i", clip, "-an",
                          "-f", "rawvideo", "-pix_fmt", "bgr24", "-"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    bx = play["box"]
    cx0, h0 = (bx[0] + bx[2]) / 2 * w, (bx[3] - bx[1]) * h
    need_ball = play["kind"] in ("smash", "hit", "block")
    best, k, seen, with_ball = None, 0, 0, 0
    step = 2 if fps > 31 else 1                             # 60 fps: every other frame is plenty
    while True:
        raw = p.stdout.read(w * h * 3)
        if len(raw) < w * h * 3:
            break
        t = st + k / fps; k += 1
        if (k - 1) % step:
            continue
        img = np.frombuffer(raw, np.uint8).reshape(h, w, 3)
        near = [q for q in best_plays._people(m(img, verbose=False, imgsz=1280)[0], h)
                if abs(q["cx"] - cx0) < 0.5 * max(h0, q["h"]) and 0.7 < q["h"] / max(h0, 1) < 1.45]
        if not near:
            continue
        seen += 1
        q = min(near, key=lambda q: abs(q["cx"] - cx0))
        x0, y0, x1, y1 = [int(v) for v in q["box"]]
        x0, y0, x1, y1 = max(0, x0), max(0, y0), min(w, x1), min(h, y1)
        if x1 - x0 < 16 or y1 - y0 < 16:
            continue
        ball = None
        if need_ball:
            r = det(img, verbose=False, imgsz=1920, classes=[32], conf=0.12)[0]
            ph = y1 - y0
            for bb in (r.boxes.xyxy.cpu().numpy() if r.boxes is not None else []):
                bcx, bcy = (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2
                # at the hands: above the shoulders-ish, within reach of the raised arms
                if abs(bcx - (x0 + x1) / 2) < 0.55 * ph and y0 - 0.5 * ph < bcy < y0 + 0.3 * ph:
                    ball = [float(bcx) / w, float(bcy) / h]; break
            if ball is None:
                continue
            with_ball += 1
        crop = Image.fromarray(img[y0:y1, x0:x1, 1])
        f_ = 256 / max(crop.width, crop.height)              # same size for everyone (standing or laid out)
        crop = crop.resize((max(8, int(crop.width * f_)), max(8, int(crop.height * f_))), Image.BILINEAR)
        sharp = _hf(np.asarray(crop, np.float32))
        sc = sharp - 0.05 * abs(t - play["t"])
        if best is None or sc > best["_s"]:
            top = min(y0 / h, ball[1] - 0.03) if ball else y0 / h
            best = {"t": round(t, 3), "box": [x0 / w, max(0.0, top), x1 / w, y1 / h], "sharp": round(sharp, 4),
                    "size": round(max(y1 - y0, 0.8 * (x1 - x0)) / h, 3), "ball": ball, "_s": sc}
    p.stdout.close(); p.wait()
    if best:
        best.pop("_s"); return best
    if not seen:
        return {"reject": "player not found around the play"}
    return {"reject": "ball not at the player's hands in any frame" if need_ball else "player too small"}


def _sharpest_time(cfg, clip, t, box, w, h):
    """Pick the least motion-blurred frame (+-0.3 s) on the player."""
    import numpy as np
    x0, y0 = int(box[0] * w), int(box[1] * h)
    bw, bh = max(16, int((box[2] - box[0]) * w)) // 2 * 2, max(16, int((box[3] - box[1]) * h)) // 2 * 2
    st = max(0.0, t - 0.3)
    pr = subprocess.run([cfg["FFMPEG"], "-v", "error", "-ss", f"{st:.2f}", "-t", "0.6", "-i", clip,
                         "-vf", f"crop={bw}:{bh}:{x0}:{y0},format=gray", "-f", "rawvideo", "-"],
                        capture_output=True).stdout
    n = len(pr) // (bw * bh)
    if n == 0:
        return t
    best, bi = -1, 0
    for k in range(n):
        f = np.frombuffer(pr[k * bw * bh:(k + 1) * bw * bh], np.uint8).reshape(bh, bw).astype(np.float32)
        lap = f[1:-1, 1:-1] * 4 - f[:-2, 1:-1] - f[2:, 1:-1] - f[1:-1, :-2] - f[1:-1, 2:]
        v = lap.var()
        if v > best:
            best, bi = v, k
    return st + bi / 30.0


def still_frame(cfg, clip, t):
    """Full-resolution still exactly as the video shows it (original colors, brightness)."""
    from PIL import Image
    dur, W, H = probe(cfg, clip)
    # exactly the frame as the video shows it: original colors and brightness, no processing
    raw = subprocess.run([cfg["FFMPEG"], "-v", "error", "-ss", f"{t:.3f}", "-i", clip, "-frames:v", "1",
                          "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True).stdout
    img = Image.frombytes("RGB", (W, H), raw[: W * H * 3])
    g = float(cfg.get("PHOTO_GAMMA", "1.25"))          # >1 = less bright (iPhone HDR stills look washed/bright)
    if g != 1.0:
        lut = [min(255, int(255 * ((i / 255) ** g) + 0.5)) for i in range(256)]
        img = img.point(lut * 3)
    return img


_FONT_PATH = []


def _font(size):
    """Bold TrueType font for titles. Mac fonts first, then whatever bold font Linux has."""
    from PIL import ImageFont
    if not _FONT_PATH:
        import glob
        picks = ["/System/Library/Fonts/Supplemental/Arial Black.ttf",
                 "/System/Library/Fonts/Supplemental/Arial Bold Italic.ttf",
                 "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
                 "/usr/share/fonts/truetype/noto/NotoSans-BoldItalic.ttf",
                 "/usr/share/fonts/truetype/noto/NotoSans-Black.ttf",
                 "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
                 "/usr/share/fonts/truetype/ubuntu/Ubuntu-B.ttf",
                 "/usr/share/fonts/truetype/ubuntu/Ubuntu-BI.ttf",
                 "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                 "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
                 "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf"]
        picks += sorted(glob.glob("/usr/share/fonts/**/*Bold*.ttf", recursive=True))
        picks += sorted(glob.glob("/usr/share/fonts/**/*.ttf", recursive=True))
        _FONT_PATH.append(next((p for p in picks if os.path.exists(p)), None))
    if _FONT_PATH[0]:
        return ImageFont.truetype(_FONT_PATH[0], size)
    try:
        return ImageFont.load_default(size)        # Pillow 10.1+: scalable built-in font
    except TypeError:
        raise RuntimeError("no TrueType font found for titles. Ubuntu: sudo apt install fonts-dejavu-core")


def _text_png(text, size, color, maxw):
    """Bold outlined text with soft shadow, wrapped to maxw (PIL, no ffmpeg drawtext needed)."""
    from PIL import Image, ImageDraw, ImageFilter
    words = text.split()
    while True:
        f = _font(size); sw = max(3, size // 12)
        dr = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
        lines, cur = [], ""
        for w_ in words:
            test = (cur + " " + w_).strip()
            if dr.textbbox((0, 0), test, font=f, stroke_width=sw)[2] <= maxw or not cur:
                cur = test
            else:
                lines.append(cur); cur = w_
        lines.append(cur)
        if len(lines) <= 2 or size < 36:
            break
        size -= 4
    boxes = [dr.textbbox((0, 0), l, font=f, stroke_width=sw) for l in lines]
    pad, lh = size // 3, int(size * 1.15)
    W = max(b[2] - b[0] for b in boxes) + 2 * pad; H = lh * len(lines) + 2 * pad
    sh = Image.new("RGBA", (W, H), (0, 0, 0, 0)); im = sh.copy()
    for i, (l, b) in enumerate(zip(lines, boxes)):
        x = (W - (b[2] - b[0])) // 2 - b[0]; y = pad + i * lh - b[1]
        ImageDraw.Draw(sh).text((x + 4, y + 6), l, font=f, fill=(0, 0, 0, 210), stroke_width=sw, stroke_fill=(0, 0, 0, 210))
        ImageDraw.Draw(im).text((x, y), l, font=f, fill=color, stroke_width=sw, stroke_fill=(0, 0, 0, 255))
    sh = sh.filter(ImageFilter.GaussianBlur(size // 10)); sh.alpha_composite(im)
    return sh


def carousel_photo(cfg, clip, out, moment, num=None, cover=False):
    """Sharp 4:5 (1080x1350) photo framed on the player making the play."""
    from PIL import Image
    dur, w, h = probe(cfg, clip)
    box = moment["box"]
    t = moment["t"] if moment.get("reviewed") else _sharpest_time(cfg, clip, moment["t"], box, w, h)
    img = still_frame(cfg, clip, t)
    pcx, pcy = (box[0] + box[2]) / 2 * w, (box[1] + box[3]) / 2 * h
    ph = (box[3] - box[1]) * h
    ch = int(min(h, max(1350 / 1.3, 0.62 * h, 3.0 * ph)))   # whole player, max ~1.3x zoom (stays sharp)
    cw = int(ch * 4 / 5)
    x = int(min(max(pcx - cw / 2, 0), w - cw)); y = int(min(max(pcy - ch * 0.5, 0), h - ch))
    img = img.crop((x, y, x + cw, y + ch)).resize((1080, 1350), Image.LANCZOS)
    over = []
    if cover:
        over = [(os.path.join(TITLE_DIR, f"car_title_{random.randrange(3)}.png"), "top"),
                (os.path.join(TITLE_DIR, "car_swipe.png"), "bottom")]
    img = img.convert("RGBA")
    line = moment.get("joke")
    if line:
        txt = _text_png(line, 64 if not cover else 54, (255, 255, 255, 255), 980)
        y_pos = 1350 - txt.height - (140 if cover else 50)
        img.alpha_composite(txt, ((1080 - txt.width) // 2, y_pos))
    for p, where in over:
        if not os.path.exists(p):
            continue
        o = Image.open(p).convert("RGBA")
        pos = {"top": ((1080 - o.width) // 2, 50), "bottom": ((1080 - o.width) // 2, 1350 - o.height - 40),
               "corner": (24, 24)}[where]
        img.alpha_composite(o, pos)
    img.convert("RGB").save(out, quality=95, subsampling=0)
    return t


def build_carousel(cfg, d):
    """Pick the photos like an editor: every candidate play is reviewed frame by frame
    (photo_review) and only sharp, close, real-contact shots survive. Quality over quantity:
    fewer than CAROUSEL_MIN_PHOTOS good ones = no carousel this time."""
    if pose_model() is None:
        sys.exit("The photo post needs the free pose detector (finds spikes, blocks and dives).\n"
                 "Install it once:  python3 -m pip install ultralytics")
    hist = locks.read_json(hist_file(d))
    used = set(hist.get("carousel_clips", []))
    n = max(2, min(10, int(cfg["CAROUSEL_SIZE"])))
    need = max(2, min(n, int(cfg.get("CAROUSEL_MIN_PHOTOS", "3"))))
    look = int(cfg.get("CAROUSEL_LOOKAHEAD", "60"))
    min_score = float(cfg.get("CAROUSEL_MIN_SCORE", "1.0"))
    min_sharp = float(cfg.get("CAROUSEL_MIN_SHARP", "0.10"))
    min_size = float(cfg.get("CAROUSEL_MIN_PLAYER", "0.22"))
    clips = [c for c in queue(cfg, d) if "highlight_reel" not in c
             and os.path.basename(c) not in used][:look]
    good, review = [], []
    for c in clips:
        name = os.path.basename(c)
        plays = [dict(p, kind={"smash": "hit"}.get(p["kind"], p["kind"]))
                 for p in (clip_plays(cfg, d, c) or []) if p["kind"] in ("smash", "block", "dive")]
        plays = [p for p in plays if p["score"] >= min_score][:3]
        if not plays:
            review.append(f"{name}: no strong smash/block/dive"); continue
        dur, w, h = probe(cfg, c)
        best = None
        for p in plays:
            r = photo_review(cfg, c, p, w, h)
            why = r.get("reject") or ("blurry (sharpness %.3f < %.3f)" % (r["sharp"], min_sharp) if r["sharp"] < min_sharp
                                      else "player too far/small (%.0f%% of frame < %.0f%%)" % (100 * r["size"], 100 * min_size)
                                      if r["size"] < min_size else None)
            if why:
                review.append(f"{name} {p['kind']} {p['t']:.1f}s: REJECTED, {why}"); continue
            q = p["score"] * (r["sharp"] / min_sharp) * min(1.5, r["size"] / min_size)
            review.append(f"{name} {p['kind']} {r['t']:.2f}s: ok (sharp {r['sharp']:.3f}, player {100 * r['size']:.0f}%, quality {q:.2f})")
            if best is None or q > best[0]:
                best = (q, c, dict(p, t=r["t"], box=r["box"], reviewed=True, sharp=r["sharp"]))
        if best:
            good.append(best)
        print("   " + review[-1], flush=True)
    good.sort(key=lambda z: -z[0])
    picked = good[:n]
    wd = os.path.join(d["work"], "_carousel")
    shutil.rmtree(wd, ignore_errors=True); os.makedirs(wd)
    open(os.path.join(wd, "review.txt"), "w").write(
        f"Photo review {dt.datetime.now():%Y-%m-%d %H:%M}: {len(good)} good shots in {len(clips)} clips, "
        f"posting the best {len(picked)} (needs {need}).\n" + "\n".join(review) + "\n")
    if len(picked) < need:
        log(d, f"Carousel: only {len(picked)} photo(s) passed the review (need {need}); not posting a weak "
               f"carousel. Details: .ig_work/_carousel/review.txt")
        return None
    photos = []
    jokes_used = set()
    for i, (sc, c, mo) in enumerate(picked):           # best photo first (it's the cover)
        pool = [j for j in FUNNY.get(mo["kind"], FUNNY["hit"]) if j not in jokes_used] or FUNNY["hit"]
        mo = dict(mo, joke=random.choice(pool)); jokes_used.add(mo["joke"])
        out = os.path.join(wd, f"photo_{i + 1:02d}.jpg")
        t = carousel_photo(cfg, c, out, mo, num=i + 1, cover=(i == 0))
        photos.append({"clip": os.path.basename(c), "t": round(t, 2), "kind": mo["kind"], "joke": mo["joke"],
                       "score": round(sc, 3), "sharp": mo["sharp"], "file": out})
    caption = f"{pick_fresh(d, 'carousel_caption', CAROUSEL_CAPTIONS)}\n\n{CAROUSEL_TAGS}"
    meta = {"photos": photos, "caption": caption, "reviewed": 2}
    json.dump(meta, open(os.path.join(wd, "meta.json"), "w"), indent=2)
    log(d, f"Carousel: {len(photos)} photos passed the review (of {len(good)} good shots).")
    return meta


def _wait_ready(cfg, cid):
    for i in range(40):
        s = graph(cfg, "GET", cid, {"fields": "status_code"})
        if s.get("status_code") == "FINISHED":
            return
        if s.get("status_code") in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram processing failed: {s}")
        time.sleep(min(20, 3 + 3 * i))
    raise RuntimeError("Instagram processing timed out")


def cmd_preview_carousel(cfg, d):
    meta = build_carousel(cfg, d)
    if not meta:
        print("Not enough photos passed the review; see .ig_work/_carousel/review.txt"); return
    print("Delete any photo you don't like from that folder; post-carousel posts what is left.")
    print(f"\n{len(meta['photos'])} photos in {os.path.join(d['work'], '_carousel')}")
    print(f"caption: {meta['caption']}")


def cmd_post_carousel(cfg, d):
    if not (cfg["IG_USER_ID"] and cfg["IG_ACCESS_TOKEN"]):
        sys.exit(f"Set IG_USER_ID and IG_ACCESS_TOKEN in {CONFIG_FILE}")
    if is_paused(d):
        return
    if "--if-due" in sys.argv:                     # cron: only every CAROUSEL_EVERY_DAYS days
        try:
            last = json.load(open(os.path.join(d["work"], "history.json"))).get("last_carousel", "")
        except Exception:
            last = ""
        every = int(cfg.get("CAROUSEL_EVERY_DAYS", "3"))
        if last and (dt.date.today() - dt.date.fromisoformat(last[:10])).days < every:
            log(d, f"Carousel: last one {last[:10]}, next in {every} days."); return
    wd = os.path.join(d["work"], "_carousel")
    mp = os.path.join(wd, "meta.json")
    meta = json.load(open(mp)) if os.path.exists(mp) else None
    if not meta or meta.get("reviewed") != 2:          # old sets were never reviewed: build a new one
        meta = build_carousel(cfg, d)
    if not meta:
        log(d, "Carousel: not enough photos passed the review; nothing posted (tries again next time)."); return
    log(d, f"Posting photo carousel ({len(meta['photos'])} photos)")
    try:
        ig_lock = locks.acquire("ig", "Posting the carousel", LOCK_WAIT, lambda m: log(d, m))
    except locks.Busy as e:
        log(d, f"Carousel: gave up waiting, {e} is still running; tries again next time."); sys.exit(locks.BUSY)
    try:
        meta["photos"] = [p for p in meta["photos"] if os.path.exists(p["file"])]
        if len(meta["photos"]) < 2:
            raise RuntimeError("need at least 2 photos in the _carousel folder")
        names = [os.path.basename(p["file"]) for p in meta["photos"]]
        kids, backup = [], False
        while True:
            tun = public_host(cfg, wd, names, avoid_tunnel=backup)
            try:
                c = graph(cfg, "POST", f"{cfg['IG_USER_ID']}/media", {"image_url": tun.link(names[0]), "is_carousel_item": "true"})
                break
            except RuntimeError as e:
                tun.close()
                if backup or isinstance(tun, (_Litter, _Cloudinary)) or "2207052" not in str(e) or cfg.get("MEDIA_HOST", "auto") != "auto":
                    raise
                backup = True
                log(d, "   Instagram could not fetch the photos from the temporary link; trying the backup link")
        try:
            _wait_ready(cfg, c["id"]); kids.append(c["id"])
            for n in names[1:]:
                c = graph(cfg, "POST", f"{cfg['IG_USER_ID']}/media", {"image_url": tun.link(n), "is_carousel_item": "true"})
                _wait_ready(cfg, c["id"]); kids.append(c["id"])
            c = graph(cfg, "POST", f"{cfg['IG_USER_ID']}/media", {
                "media_type": "CAROUSEL", "children": ",".join(kids), "caption": meta["caption"]})
            mid, link = wait_and_publish(cfg, c["id"], on_finished=tun.close)
        finally:
            tun.close()
    except Exception as e:
        log_error(d, "Carousel", e, photos=", ".join(os.path.basename(p["file"]) for p in meta.get("photos", [])))
        on_fail(d, e)
        sys.exit(1)
    locks.update_json(hist_file(d), lambda h: h.update(
        carousel_clips=(h.get("carousel_clips", []) + [p["clip"] for p in meta["photos"]])[-500:],
        last_carousel=dt.datetime.now().isoformat(timespec="seconds")))
    keep = os.path.join(d["posted"], "carousels", dt.datetime.now().strftime("%Y-%m-%d_%H%M"))
    shutil.copytree(wd, keep)
    shutil.rmtree(wd, ignore_errors=True)
    log(d, f"   Posted: {link or mid}  (photos saved in {keep}; clips stay in inprogress)")


ANIM_CAPTIONS = [
    "When the new guy says he 'played a little in high school'",
    "Our league's newest recruit. Tryouts went well.",
    "Sand, lights and zero fear. Welcome to beach night.",
    "He doesn't know the rules. He knows the dive.",
    "POV: you finally commit to the dig",
]
ANIM_TAGS = "#volleyball #beachvolleyball #funnyanimals #aivideo #volleyballlife"


def cmd_post_animated(cfg, d):
    """Post the next AI-animated video from outputs/animated/inprogress as a Reel.
    Optional caption: a .txt file with the same name. Moves to animated/posted only after it's live."""
    base = os.path.join(cfg["OUTPUTS_DIR"], "animated")
    inp, done = os.path.join(base, "inprogress"), os.path.join(base, "posted")
    os.makedirs(inp, exist_ok=True); os.makedirs(done, exist_ok=True)
    if not (cfg["IG_USER_ID"] and cfg["IG_ACCESS_TOKEN"]):
        sys.exit(f"Set IG_USER_ID and IG_ACCESS_TOKEN in {CONFIG_FILE}")
    if is_paused(d):
        return
    vids = sorted((os.path.join(inp, n) for n in os.listdir(inp)
                   if n.lower().endswith((".mp4", ".mov")) and not n.startswith(".")), key=os.path.getmtime)
    if not vids:
        log(d, f"No animated videos in {inp}"); return
    clip = vids[0]
    name = os.path.splitext(os.path.basename(clip))[0]
    txt = os.path.join(inp, name + ".txt")
    line = open(txt).read().strip() if os.path.exists(txt) else pick_fresh(d, "anim_caption", ANIM_CAPTIONS)
    caption = line if "#" in line else f"{line}\n\nAI animation \u2022 {ANIM_TAGS}"
    wd = os.path.join(d["work"], "anim_" + name)
    os.makedirs(wd, exist_ok=True)
    reel = os.path.join(wd, "reel.mp4")
    if not os.path.exists(reel):
        try:
            os.link(clip, reel)
        except OSError:
            shutil.copy(clip, reel)
    dur = probe(cfg, clip)[0]
    cover = os.path.join(wd, "cover.jpg")              # original frame from the middle, untouched
    ff(cfg, "-ss", f"{dur * 0.5:.2f}", "-i", clip, "-frames:v", "1", "-q:v", "2", cover)
    meta = {"clip": os.path.basename(clip), "reel": reel, "cover": cover, "caption": caption,
            "title": "", "ai_art": "", "duration": round(dur, 1), "cover_ms": int(dur * 500)}
    log(d, f"Posting animated Reel {os.path.basename(clip)}")
    try:
        mid, link = publish(cfg, meta)
    except Exception as e:
        log_error(d, "post", e)
        on_fail(d, e)
        sys.exit(1)
    shutil.move(clip, os.path.join(done, os.path.basename(clip)))
    if os.path.exists(txt):
        shutil.move(txt, os.path.join(done, os.path.basename(txt)))
    json.dump({"clip": meta["clip"], "caption": caption, "media_id": mid, "permalink": link,
               "posted_at": dt.datetime.now().isoformat(timespec="seconds")},
              open(os.path.join(done, name + ".json"), "w"), indent=2)
    shutil.rmtree(wd, ignore_errors=True)
    log(d, f"   Posted: {link or mid}  -> moved to animated/posted/")


def cmd_preview_status(cfg, d):
    """Build the Story for the next Reel without posting it."""
    clip, meta = next_reel(cfg, d, need_story="--again" not in sys.argv, move=False)
    if meta is None:
        log(d, "No upcoming Reel without its Story yet; no Story."); return
    line = meta.pop("_line", 1)
    plays = story_moments(cfg, d, clip, meta)
    if not plays:
        log(d, f"Reel #{line} in line, {os.path.basename(clip)}: no smash, block, dive or saved dig; "
               "it will post without a Story."); return
    log(d, f"Next Reel Story is for Reel #{line} in line: {os.path.basename(clip)}")
    for i, p in enumerate(plays):
        out = build_rally_story(cfg, d, clip, meta, p, i)
        log(d, f"Story for {os.path.basename(clip)}: {p['kind']} at {p['t']:.1f}s -> {out}")


def cmd_post_status(cfg, d):
    """Post only the teaser Story for the next queued clip. Nothing is moved."""
    if not (cfg["IG_USER_ID"] and cfg["IG_ACCESS_TOKEN"]):
        sys.exit(f"Set IG_USER_ID and IG_ACCESS_TOKEN in {CONFIG_FILE}")
    if is_paused(d):
        return
    limit = int(cfg["POSTS_PER_DAY"])
    if SCHEDULED and posted_today(d, "schedule") + pending_reel_stories(cfg, d) >= limit and "--again" not in sys.argv:
        log(d, f"Today's {limit} Reels already have their Stories; no Reel Story."); return
    if not queue(cfg, d):
        log(d, "Queue empty: no rally clips in inprogress."); return
    clip, meta = next_reel(cfg, d, need_story="--again" not in sys.argv)
    if meta is None:
        log(d, "No upcoming Reel without its Story yet; no Story."); return
    again = "--again" in sys.argv
    name, line = os.path.basename(clip), meta.pop("_line", 1)
    peaks = story_moments(cfg, d, clip, meta)
    if not peaks:
        if not again:
            meta["story_none"] = True
            json.dump(meta, open(os.path.join(os.path.dirname(meta["reel"]), "meta.json"), "w"), indent=2)
        log(d, f"Reel #{line} in line, {name}: no smash, block, dive or saved dig, so no Story. "
               "Its Reel still posts."); return
    log(d, f"Reel Story for Reel #{line} in line: {name} ({peaks[0]['kind']}); "
           + ("it is the next Reel" if line == 1 else f"{line - 1} Reel(s) post before it"))
    if not again and len(meta.get("story_ids") or {}) >= len(peaks):
        log(d, f"Stories for {os.path.basename(clip)} already posted. "
               "Run post-next for the Reel, or add --again to post them again."); return
    log(d, f"Posting highlight Stories for {os.path.basename(clip)}")
    try:
        post_stories(cfg, d, clip, meta, again)
    except Exception as e:
        log_error(d, "Story", e)
        on_fail(d, e)
        sys.exit(1)
    log(d, "   Done. Clip stays in inprogress; run post-next to post the Reel.")

# ------------------------------------------------ best plays (from best_plays.py) as Stories
# Many per kind; pick_label never repeats one until the rest are used, and avoids sharing a main
# word with the last picks (of any kind), so Stories posted together all read differently.
PLAY_LABELS = {
    "smash": ["SMASH!", "BOOM!", "SENT IT", "SKY BALL", "GOODNIGHT", "HAMMER TIME", "NO CHANCE", "CLEARED FOR TAKEOFF",
              "THUNDER", "SAY GOODBYE", "TOO FAST TO SEE", "SAND EXPLOSION", "ABSOLUTE ROCKET", "CRUSHED IT",
              "PUT IT AWAY", "GRAVITY OFF", "HANG TIME", "HEAVY ARM", "THAT LEFT A MARK", "BYE BYE BALL", "KABOOM",
              "NEXT POINT PLEASE", "STRAIGHT DOWN", "FULL SWING", "CANNON", "NO RETURN ADDRESS", "ABOVE THE TAPE",
              "SOMEBODY DUCK", "SPIKED", "LIGHTS OUT", "FROM THE CLOUDS", "BRING THE HEAT", "MIC DROP", "ELBOW HIGH, BALL GONE",
              "ZERO MERCY", "TOP SHELF", "WHO ORDERED THAT?", "DELIVERED", "SPEED LIMIT BROKEN", "AIR MAIL", "UNREAL POWER",
              "TEE IT UP", "CASE CLOSED", "RIP TO THE SAND", "WINDMILL", "JUMP. SWING. DONE.", "FEEL THAT ONE?", "POINT!",
              "BLINK AND MISS IT", "BOUNCE THAT"],
    "dive": ["WHAT A DIVE", "FULL LAYOUT", "SAND? WHAT SAND?", "SUPERMAN", "ALL OUT", "NO FEAR", "FLYING LESSONS",
             "GOT THERE!", "BODY ON THE LINE", "HORIZONTAL", "FULL STRETCH", "ONE MORE INCH", "WHATEVER IT TAKES",
             "TAKE OFF", "SAND ANGEL", "SAVED IT", "NEVER GIVE UP ON IT", "HOW?!", "SHOWER LATER", "HEART > GRAVITY",
             "SPLASHDOWN", "LAID OUT", "STILL ALIVE", "REFUSED TO DROP", "PENGUIN SLIDE", "DIRT NAP? NOPE", "EVERY BALL COUNTS",
             "FINGERTIPS", "FACE FIRST", "THAT'S EFFORT", "BELLY LANDING", "OUTTA NOWHERE", "HUSTLE PLAY", "PURE GRIT",
             "GROUND CONTROL", "AIRBORNE", "DIVE OF THE NIGHT", "LAST SECOND RESCUE", "EATING SAND", "TOTAL COMMITMENT"],
    "block": ["ROOF!", "THE WALL", "NOT IN MY HOUSE", "STUFFED", "DENIED", "NOPE", "RETURN TO SENDER", "REJECTED",
              "CLOSED FOR BUSINESS", "ACCESS DENIED", "NOT TODAY", "NO ENTRY", "BRICK", "SHUT DOWN", "GO HOME",
              "DOOR SLAMMED", "TRY AGAIN", "HANDS UP!", "SWATTED", "BLOCK PARTY", "SKYSCRAPER", "WRONG WAY", "GOALIE MODE",
              "BIG HANDS", "NO FLY ZONE", "RIGHT BACK AT YOU", "FORTRESS", "WHO SAID YOU COULD?", "TALL ORDER", "LOCKED UP",
              "ROAD CLOSED", "PERFECT TIMING", "READ IT ALL THE WAY", "BOUNCED BACK", "NET BOSS", "PUT THAT BACK",
              "HARD PASS", "GATEKEEPER", "TURNED AWAY", "SECURITY!"],
    "dig": ["BIG DIG", "HOW DID THAT COME BACK?", "GREAT RECEIVE", "GLUED TO THE SAND", "ICE COLD", "NOTHING DROPS HERE",
            "VACUUM MODE", "SOFT HANDS", "SCOOPED", "GOT YOUR BACK", "DEFENSE WINS", "STONE COLD", "ABSORBED",
            "PLATFORM PERFECT", "LOW AND READY", "READ IT", "NICE TRY", "BALL MAGNET", "KEPT IT UP", "UP IT GOES",
            "DINNER IS SERVED", "LIBERO LIFE", "HEAT? HANDLED", "BRICK WALL, LOW VERSION", "NOT ON MY SIDE", "CLUTCH",
            "TEXTBOOK", "RALLY ON", "PICKED CLEAN", "ANTICIPATION", "KNEES BENT, BALL SENT", "SMOOTH OPERATOR", "UNTOUCHABLE? TOUCHED",
            "RESCUE MISSION", "CALM UNDER FIRE", "SECOND LIFE", "FOREARMS OF STEEL", "THANK THE DEFENSE", "ZEN MODE", "STAYED LOW"],
    "hit": ["NICE HIT", "TOP PLAY", "CLEAN CONTACT", "SMART SHOT", "WATCH THIS", "TOO GOOD", "PICK YOUR SPOT", "WELL PLAYED"],
}


def pick_label(d, kind):
    """A Story label not seen lately: unused ones first, then the longest unused."""
    pool = PLAY_LABELS.get(kind, PLAY_LABELS["hit"])

    def words(t):
        return {w for w in re.findall(r"[A-Z']+", t) if len(w) > 3}

    def pick(h):
        used = h.get("play_labels", [])
        if not used:                                   # first run with the big lists: remember the old ones
            used = [x for k in PLAY_LABELS for x in h.get("play_label_" + k, [])[-8:]]
        last = {o: i for i, o in enumerate(used)}
        never = [o for o in pool if o not in last]
        cand = never or sorted(pool, key=lambda o: last[o])[:max(3, len(pool) // 3)]
        recent = set().union(*map(words, used[-15:])) if used else set()
        choice = random.choice([o for o in cand if not words(o) & recent] or cand)
        h["play_labels"] = (used + [choice])[-600:]
        return choice
    return locks.update_json(hist_file(d), pick)


def plays_dirs(cfg):
    base = os.path.join(cfg["OUTPUTS_DIR"], "plays")
    a, b = os.path.join(base, "inprogress"), os.path.join(base, "posted")
    os.makedirs(a, exist_ok=True); os.makedirs(b, exist_ok=True)
    return a, b


def wide_clip(clip):
    """The landscape original of an upright best-play clip (the player box is measured on it)."""
    w = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(clip))), ".wide", os.path.basename(clip))
    return w if os.path.exists(w) else clip


def plays_queue(cfg):
    a, _ = plays_dirs(cfg)
    return sorted((os.path.join(a, n) for n in os.listdir(a) if n.endswith(".mp4") and not n.startswith(".")),
                  key=lambda p: (os.path.getmtime(p), p))


def build_play_story(cfg, d, clip, out):
    """1080x1920 Story: square crop on the player at native resolution (no upscaling),
    a label like SMASH! / BIG DIG on top, then a slow-motion replay of the moment."""
    meta_p = os.path.splitext(clip)[0] + ".json"
    pm = json.load(open(meta_p)) if os.path.exists(meta_p) else {}
    kind = pm.get("kind", "hit")
    clip = wide_clip(clip)
    dur, w, h = probe(cfg, clip)
    side = min(w, h)
    box = pm.get("box") or [0.4, 0.3, 0.6, 0.9]
    cx = (box[0] + box[2]) / 2 * w
    x = int(min(max(cx - side / 2, 0), w - side)) // 2 * 2
    mt = float(pm.get("moment", dur * 0.55))
    r0, r1 = max(0.0, mt - 1.2), min(dur, mt + 0.9)          # replay window
    slow = 2.0 if cfg.get("PLAY_REPLAY", "1") == "1" else 0
    label = pick_label(d, kind)
    lab_png = os.path.splitext(out)[0] + "_label.png"      # own file: two Stories may be built at once
    _text_png(label, 110, (255, 255, 255, 255), 1000).save(lab_png)
    tags = []
    info = subprocess.run([cfg["FFMPEG"], "-hide_banner", "-i", clip], capture_output=True).stderr.decode(errors="ignore")
    m = re.search(r"yuv420p(?:10le)?\((?:tv|pc), (\w+)/(\w+)/([\w-]+)", info)
    if m:
        tags = ["-colorspace", m[1], "-color_primaries", m[2], "-color_trc", m[3], "-color_range", "tv"]
    pan = str(x)
    if pm.get("track") and w > side:                    # follow the player, ball in the picture at the touch
        import best_plays
        f = best_plays.framing(pm["track"], mt, dur, side / w, kind=kind, fixed=True)
        pan = f"'iw*({best_plays._expr(f['x'])})'"
        mt = float(pm.get("contact", mt))
        r0, r1 = max(0.0, mt - 1.2), min(dur, mt + 0.9)
    fg = "scale=1080:1080:flags=lanczos"
    if slow:
        fc = (f"[0:v]crop={side}:{side}:x={pan}:y=0,split=2[m][r];[r]trim={r0:.2f}:{r1:.2f},setpts={slow}*(PTS-STARTPTS)[rs];"
              f"[m][rs]concat=n=2:v=1:a=0,split[a][b];")
        total = dur + (r1 - r0) * slow
    else:
        fc = f"[0:v]crop={side}:{side}:x={pan}:y=0,split[a][b];"
        total = dur
    fc += ("[a]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,gblur=sigma=30,"
           f"eq=brightness=-0.15[bg];[b]{fg}[fg];[bg][fg]overlay=0:(H-h)/2[v1];"
           "[1:v]format=rgba,fade=t=in:st=0.1:d=0.3:alpha=1[t];"
           "[v1][t]overlay=x=(W-w)/2:y=(H-1080)/2-h-40:shortest=1,format=yuv420p[v];"
           f"[0:a]apad=whole_dur={total:.2f}[au]")
    has_audio = "Audio:" in info
    args = ["-i", clip, "-loop", "1", "-i", lab_png, "-filter_complex",
            fc if has_audio else fc.rsplit(";", 1)[0], "-map", "[v]"]
    args += ["-map", "[au]", "-c:a", "aac", "-b:a", "128k", "-ar", "48000"] if has_audio else []
    ff(cfg, *args, "-t", f"{total:.2f}", "-c:v", "libx264", "-preset", "slow", "-crf", "19",
       "-maxrate", "8M", "-bufsize", "16M", "-pix_fmt", "yuv420p", "-r", "30", *tags,
       "-movflags", "+faststart", out)
    os.remove(lab_png)
    return out, label


def cmd_preview_play(cfg, d):
    q = plays_queue(cfg)
    if not q:
        print("No plays waiting. Run: python3 best_plays.py"); return
    out = os.path.join(d["work"], "play_story_preview.mp4")
    _, label = build_play_story(cfg, d, q[0], out)
    print(f"Preview of {os.path.basename(q[0])} ({label}): {out}")


def cmd_post_play(cfg, d, n=1):
    """Post the next best play(s) from outputs/plays/inprogress as Stories, then move them to plays/posted."""
    if not (cfg["IG_USER_ID"] and cfg["IG_ACCESS_TOKEN"]):
        sys.exit(f"Set IG_USER_ID and IG_ACCESS_TOKEN in {CONFIG_FILE}")
    if is_paused(d):
        return
    _, done = plays_dirs(cfg)
    for k in range(n):
        q = plays_queue(cfg)
        if not q:
            log(d, "No plays waiting in plays/inprogress. Run: python3 best_plays.py"); return
        clip = q[0]
        name = os.path.splitext(os.path.basename(clip))[0]
        wd = os.path.join(d["work"], "play_" + name)
        os.makedirs(wd, exist_ok=True)
        story, label = build_play_story(cfg, d, clip, os.path.join(wd, "story.mp4"))
        log(d, f"Posting play Story {os.path.basename(clip)} ({label})")
        try:
            sid, _ = publish_story(cfg, story)
        except Exception as e:
            log_error(d, "Story", e)
            on_fail(d, e)
            sys.exit(1)
        for ext in (".mp4", ".jpg", ".json"):
            src = os.path.join(os.path.dirname(clip), name + ext)
            if os.path.exists(src):
                shutil.move(src, os.path.join(done, name + ext))
        json.dump({"story_id": sid, "label": label, "posted_at": dt.datetime.now().isoformat(timespec="seconds")},
                  open(os.path.join(done, name + ".posted.json"), "w"), indent=2)
        shutil.rmtree(wd, ignore_errors=True)
        log(d, f"   Posted ({sid}) -> plays/posted/")
        if k < n - 1:
            time.sleep(30)


# what takes which lock. Buttons and the schedule wait their turn instead of failing "busy".
LOCK_WAIT = 2700
LOCKED = {"post-next": ("ig", "Posting a Reel"), "post-status": ("ig", "Posting a Reel Story"),
          "post-animated": ("ig", "Posting an animated Reel"), "post-play": ("ig", "Posting a play Story"),
          "preview": ("ig", "Building a Reel preview"), "preview-status": ("ig", "Building a Reel Story preview"),
          "post-carousel": ("carousel", "Photo carousel"), "preview-carousel": ("carousel", "Photo carousel preview")}


def main():
    ensure_titles()
    cfg = load_config()
    d = dirs(cfg)
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd not in LOCKED:
        return run_cmd(cfg, d, cmd)
    name, what = LOCKED[cmd]
    try:
        with locks.hold(name, what, LOCK_WAIT, lambda m: log(d, m)):
            run_cmd(cfg, d, cmd)
    except locks.Busy as e:
        log(d, f"{what}: gave up after {LOCK_WAIT // 60} min, {e} is still running. Nothing was posted.")
        sys.exit(locks.BUSY)


def run_cmd(cfg, d, cmd):
    if cmd == "post-play":
        cmd_post_play(cfg, d, int(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2].isdigit() else 1)
    elif cmd == "preview-play":
        cmd_preview_play(cfg, d)
    elif cmd == "set-token":
        if len(sys.argv) < 3 or not sys.argv[2].strip():
            sys.exit("usage: ig_reels.py set-token <new token>")
        cmd_set_token(cfg, d, sys.stdin.readline() if sys.argv[2] == "-" else sys.argv[2])
    elif cmd == "check-token":
        cmd_check_token(cfg, d)
    elif cmd == "plan-freeze":
        plan_freeze(cfg, d)
    elif cmd == "preview-freeze":
        cmd_preview_freeze(cfg, d)
    elif cmd == "post-freeze":
        try:
            cmd_post_freeze(cfg, d)
        except locks.Busy as e:
            log(d, f"Posting a freeze Reel: gave up, {e} is still running. Nothing was posted.")
            sys.exit(locks.BUSY)
    elif cmd == "link-service":
        cmd_link_service(cfg, d)
    elif cmd == "link-test":
        cmd_link_test(cfg, d)
    elif cmd == "post-animated":
        cmd_post_animated(cfg, d)
    elif cmd == "preview-carousel":
        cmd_preview_carousel(cfg, d)
    elif cmd == "post-carousel":
        cmd_post_carousel(cfg, d)
    elif cmd == "post-status":
        cmd_post_status(cfg, d)
    elif cmd == "preview-status":
        cmd_preview_status(cfg, d)
    elif cmd == "post-next":
        cmd_post_next(cfg, d)
    elif cmd == "preview":
        cmd_preview(cfg, d, int(sys.argv[2]) if len(sys.argv) > 2 else 1)
    elif cmd == "status":
        cmd_status(cfg, d)
    elif cmd == "install-schedule":
        cmd_install(cfg, d)
    elif cmd == "remove-schedule":
        cmd_remove()
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
