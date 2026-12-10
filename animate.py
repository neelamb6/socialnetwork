#!/usr/bin/env python3
"""Animated videos from your own best plays, made with a FREE model (Wan 2.2 on Hugging Face).

  python3 animate.py make [N]     make up to N new clips (default ANIM_PER_DAY) -> outputs/animated/inprogress
  python3 animate.py status       free model, token, plays to use, clips made today
  python3 ig_reels.py post-animated   posts the next one as a Reel (scheduled once a day)

How it works
  1. Picks the best smash / block / dive / dig from outputs/plays (best_plays.py), highest score first,
     never the same play twice.
  2. Takes the frame just before the ball contact, exactly as the video shows it.
  3. Sends it to a free Wan 2.2 image-to-video Space on Hugging Face (ZeroGPU) with a prompt for that
     kind of play; the model animates the moment (about 3.5 s, 832x480).
  4. Smooths it to 30 fps, scales it to 720p, and saves it with a fresh caption (.txt) next to it.

Free limits: a free Hugging Face account gets about 5 GPU minutes a day, which is roughly ONE clip.
When the quota is used up the run stops quietly and the next scheduled run tries again.

Settings (ig_config.env)
  HF_TOKEN=hf_...        free token from https://huggingface.co/settings/tokens (type: Read). Needed:
                         without it Hugging Face allows almost no runs.
  ANIM_PER_DAY=1         clips to make per day
  ANIM_SPACE=zerogpu-aoti/wan2-2-fp8da-aoti-faster   (backup tried next: ANIM_SPACE_2)
  ANIM_SECONDS=3.5       length the model makes (longer = more quota)
  ANIM_KINDS=smash,block,dive,dig
"""
import datetime as dt
import json, os, random, shutil, subprocess, sys, tempfile, time

import ig_reels as ig

DEFAULTS = {"ANIM_PER_DAY": "1", "ANIM_SPACE": "zerogpu-aoti/wan2-2-fp8da-aoti-faster",
            "ANIM_SPACE_2": "r3gm/wan2-2-fp8da-aoti-preview", "ANIM_SECONDS": "3.5",
            "ANIM_KINDS": "smash,block,dive,dig", "ANIM_LEAD": "0.6", "HF_TOKEN": ""}

PROMPTS = {
    "smash": ["the player leaps high and smashes the volleyball straight down, sand explodes where it lands, "
              "dramatic slow motion, camera holds steady",
              "explosive jump at the net, arm whips through and spikes the ball hard, sand bursts, "
              "slow-motion sports replay, steady camera",
              "the hitter flies up and crushes the ball over the net, defenders react too late, "
              "cinematic slow motion, floodlights glowing"],
    "block": ["the player jumps at the net with both arms up and blocks the spike, the ball rebounds straight down, "
              "slow motion, steady camera",
              "a huge block at the net, hands stuff the ball back, sand sprays, cinematic slow-motion replay"],
    "dive": ["the player dives full length across the sand and pops the ball up just before it lands, "
             "sand sprays everywhere, slow motion, steady camera",
             "a desperate diving save, body flying horizontally, sand bursting, the ball floats back up, "
             "cinematic slow motion"],
    "dig": ["the defender drops low and digs a hard-driven ball high into the air, sand kicks up, "
            "slow motion, steady camera",
            "a reaction dig on a hard spike, the ball pops up high, teammates run in, slow-motion replay"],
}
CAPTIONS = {
    "smash": ["Same smash, now in slow-mo cinema mode", "Replaying this one in our heads all week",
              "Physics said no. The hitter said yes.", "When the set is perfect, you send it"],
    "block": ["Not in our house, extended cut", "The wall, remastered", "Denied, now in cinematic slow-mo",
              "Stuffed so hard we had to replay it"],
    "dive": ["Sand everywhere, ball still alive", "Full layout, director's cut",
             "Gravity tried. The dive won.", "Some saves deserve a slow-motion replay"],
    "dig": ["How did that come back?", "Hard hit, harder dig", "The dig that started it all, replayed",
            "Defense wins rallies, slow-mo edition"],
}
NEG = ("blurry, low quality, distorted body, extra limbs, extra fingers, deformed face, morphing, "
       "static image, text, subtitles, watermark, cartoon")


def load():
    cfg = ig.load_config()
    for k, v in DEFAULTS.items():
        cfg[k] = os.environ.get(k) or cfg.get(k) or v
    cfg["HF_TOKEN"] = cfg["HF_TOKEN"] or os.environ.get("HUGGING_FACE_HUB_TOKEN", "")
    d = ig.dirs(cfg)
    base = os.path.join(cfg["OUTPUTS_DIR"], "animated")
    os.makedirs(os.path.join(base, "inprogress"), exist_ok=True)
    return cfg, d, base


def made_index(base):
    p = os.path.join(base, ".made.json")
    try:
        return p, json.load(open(p))
    except Exception:
        return p, {"plays": {}, "fails": {}}


def candidates(cfg, idx):
    """Best plays not animated yet, highest score first."""
    kinds = {k.strip() for k in cfg["ANIM_KINDS"].split(",") if k.strip()}
    out = []
    for folder in ig.plays_dirs(cfg):
        for n in os.listdir(folder):
            if not n.endswith(".json") or n.startswith("."):
                continue
            mp4 = os.path.join(folder, n[:-5] + ".mp4")
            if not os.path.exists(mp4) or n[:-5] in idx["plays"] or idx["fails"].get(n[:-5], 0) >= 2:
                continue
            try:
                m = json.load(open(os.path.join(folder, n)))
            except Exception:
                continue
            if m.get("kind") in kinds:
                out.append((float(m.get("score", 0)), mp4, m))
    out.sort(key=lambda x: -x[0])
    return [(mp4, m) for _, mp4, m in out]


def start_frame(cfg, clip, m, out):
    """The frame just before contact, as the video shows it, at most 832 px wide (the model's size)."""
    t = max(0.0, float(m.get("moment", 1.5)) - float(cfg["ANIM_LEAD"]))
    img = ig.still_frame(cfg, clip, t)
    w, h = img.size
    s = min(1.0, 832 / max(w, h))
    img = img.resize((int(w * s) // 16 * 16, int(h * s) // 16 * 16))
    img.save(out, quality=95)
    return out


class Quota(Exception):
    pass


def generate(cfg, image, prompt):
    """Call the free Space(s). Returns a local mp4 path. Raises Quota when today's free GPU time is gone."""
    try:
        from gradio_client import Client, handle_file
    except ImportError:
        sys.exit("Install the free client once:  python3 -m pip install gradio_client")
    last = None
    for space in [cfg["ANIM_SPACE"], cfg["ANIM_SPACE_2"]]:
        if not space:
            continue
        try:
            c = Client(space, cfg["HF_TOKEN"] or None, verbose=False)   # 2nd arg = token (old and new versions)
            kw = dict(input_image=handle_file(image), prompt=prompt, negative_prompt=NEG, steps=6,
                      duration_seconds=float(cfg["ANIM_SECONDS"]), randomize_seed=True,
                      api_name="/generate_video")
            if "r3gm" in space:
                kw["last_image"] = None
            r = c.predict(**kw)
            v = r[0]
            if isinstance(v, dict):
                v = v.get("video") or v.get("path")
            if v and os.path.exists(v):
                return v, space
            last = RuntimeError(f"{space}: no video returned")
        except Exception as e:
            msg = str(e)
            if "quota" in msg.lower() or "runs limit" in msg.lower():
                raise Quota(msg.splitlines()[0][:200])
            last = RuntimeError(f"{space}: {msg[:200]}")
    raise last or RuntimeError("no Space set")


def finish(cfg, raw, out):
    """30 fps (motion-interpolated), 720p, no audio, Instagram-friendly H.264."""
    ig.ff(cfg, "-i", raw, "-an", "-vf",
          "minterpolate=fps=30:mi_mode=mci:mc_mode=aobmc:vsbmc=1,scale=-2:720:flags=lanczos,format=yuv420p",
          "-c:v", "libx264", "-preset", "slow", "-crf", "17", "-movflags", "+faststart", out)


def today_count(idx):
    t = dt.date.today().isoformat()
    return sum(1 for v in idx["plays"].values() if v.get("made_at", "")[:10] == t)


def cmd_make(n=None):
    cfg, d, base = load()
    p, idx = made_index(base)
    want = int(n) if n else int(cfg["ANIM_PER_DAY"]) - today_count(idx)
    if want <= 0:
        ig.log(d, f"Animated: today's {cfg['ANIM_PER_DAY']} already made."); return
    if not cfg["HF_TOKEN"]:
        ig.log(d, "Animated: no HF_TOKEN in ig_config.env; Hugging Face allows almost no free runs without it.")
    todo = candidates(cfg, idx)
    if not todo:
        ig.log(d, "Animated: no new smash / block / dive / dig in outputs/plays to animate."); return
    made = 0
    for clip, m in todo:
        if made >= want:
            break
        name = os.path.splitext(os.path.basename(clip))[0]
        kind = m.get("kind", "smash")
        prompt = ig.pick_fresh(d, f"anim_prompt_{kind}", PROMPTS.get(kind, PROMPTS["smash"]))
        ig.log(d, f"Animated: {name} ({kind}, score {float(m.get('score', 0)):.2f})")
        with tempfile.TemporaryDirectory() as tmp:
            img = start_frame(cfg, clip, m, os.path.join(tmp, "start.jpg"))
            t0 = time.time()
            try:
                raw, space = generate(cfg, img, prompt)
            except Quota as e:
                ig.log(d, f"   free GPU time used up for now ({e}); the next scheduled run tries again"); break
            except Exception as e:
                idx["fails"][name] = idx["fails"].get(name, 0) + 1
                json.dump(idx, open(p, "w"), indent=2)
                ig.log(d, f"   FAILED: {e}"); continue
            out = os.path.join(base, "inprogress", f"{name}_ai.mp4")
            finish(cfg, raw, out)
        cap = ig.pick_fresh(d, f"anim_caption_{kind}", CAPTIONS.get(kind, CAPTIONS["smash"]))
        with open(os.path.splitext(out)[0] + ".txt", "w") as f:
            f.write(cap + "\n")
        idx["plays"][name] = {"kind": kind, "space": space, "prompt": prompt, "file": os.path.basename(out),
                              "made_at": dt.datetime.now().isoformat(timespec="seconds")}
        json.dump(idx, open(p, "w"), indent=2)
        made += 1
        ig.log(d, f"   made in {time.time() - t0:.0f}s -> {out}  (caption: {cap})")


def cmd_status():
    cfg, d, base = load()
    _, idx = made_index(base)
    waiting = [n for n in os.listdir(os.path.join(base, "inprogress")) if n.endswith(".mp4")]
    print(f"Model           {cfg['ANIM_SPACE']}  (backup {cfg['ANIM_SPACE_2']})")
    print(f"Hugging Face    {'token set' if cfg['HF_TOKEN'] else 'NO TOKEN: add HF_TOKEN=hf_... to ig_config.env'}")
    try:
        import gradio_client  # noqa: F401
        print("gradio_client   installed")
    except ImportError:
        print("gradio_client   MISSING: python3 -m pip install gradio_client")
    print(f"Plays to use    {len(candidates(cfg, idx))}")
    print(f"Made today      {today_count(idx)} / {cfg['ANIM_PER_DAY']}   (all time {len(idx['plays'])})")
    print(f"Waiting to post {len(waiting)}  in {os.path.join(base, 'inprogress')}")


if __name__ == "__main__":
    a = sys.argv[1:] or ["status"]
    if a[0] == "make":
        cmd_make(a[1] if len(a) > 1 else None)
    elif a[0] == "status":
        cmd_status()
    else:
        sys.exit(__doc__)
