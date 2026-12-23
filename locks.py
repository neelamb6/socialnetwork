#!/usr/bin/env python3
"""
locks.py - one job of a kind at a time, and you can always see who is holding things up.

  ig      publishing to Instagram (Reels, Stories, carousel): held only while posting
  story   building the game-day Stories (never blocks Reels)
  carousel building/reviewing the photo carousel (never blocks Reels)
  detect  cutting plays / rallies (hours of work)
  yt      YouTube Shorts      ytvideo  the full-video upload

A lock belongs to the process: when it ends, crashes or the container restarts, the lock is free
again by itself. Next to each lock a .who file says what is running and since when.

  python3 locks.py run detect --wait 0 --what "Game day" -- python3 daily.py process
"""
import contextlib
import datetime as dt
import errno
import fcntl
import json
import os
import sys
import time

BUSY = 75


class Busy(RuntimeError):
    """Someone else holds the lock and we waited long enough."""


def path(name):
    d = os.environ.get("LOCKDIR") or "/tmp"
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, ("" if os.environ.get("LOCKDIR") else "volley_") + name + ".lock")


def who(name):
    """'Game day: cutting best plays (since 2:10 PM)' or '' when nobody told us."""
    try:
        w = json.load(open(path(name) + ".who"))
        t = dt.datetime.fromisoformat(w["since"])
        return f"{w['what']}{': ' + w['step'] if w.get('step') else ''} (since {t:%-I:%M %p})"
    except Exception:
        return ""


def note(name, step):
    """Tell others which step the running job is at."""
    try:
        w = json.load(open(path(name) + ".who"))
        w["step"] = step
        _write(path(name) + ".who", w)
    except Exception:
        pass


def _write(p, obj):
    tmp = f"{p}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f)
    os.replace(tmp, p)


def acquire(name, what, wait=0, say=print):
    """Open file holding the lock. Raises Busy after `wait` seconds."""
    f = open(path(name), "a")
    end, told = time.time() + wait, False
    while True:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except OSError as e:
            if e.errno not in (errno.EAGAIN, errno.EACCES):
                raise
            by = who(name) or "another job"
            if time.time() >= end:
                f.close()
                raise Busy(by)
            if not told:
                say(f"{what}: waiting for {by} to finish; starts by itself after that.")
                told = True
            time.sleep(1)
    _write(path(name) + ".who", {"what": what, "since": dt.datetime.now().isoformat(timespec="seconds"),
                                 "pid": os.getpid()})
    return f


@contextlib.contextmanager
def hold(name, what, wait=0, say=print):
    f = acquire(name, what, wait, say)
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            os.remove(path(name) + ".who")
        f.close()


# ---------------------------------------------------------------- shared json files
def read_json(p, default=None):
    try:
        return json.load(open(p))
    except Exception:
        return {} if default is None else default


def update_json(p, fn, default=None, indent=None):
    """Change a json file that several jobs write: fn(data) edits it, under a lock, and it is
    swapped in whole, so nobody ever reads half a file or loses another job's change."""
    with open(p + ".lock", "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        data = read_json(p, None if default is None else json.loads(json.dumps(default)))
        res = fn(data)
        tmp = f"{p}.{os.getpid()}.tmp"
        with open(tmp, "w") as f:
            json.dump(data, f, indent=indent)
        os.replace(tmp, p)
        return res


def main():
    a = sys.argv[1:]
    if len(a) < 4 or a[0] != "run" or "--" not in a:
        sys.exit(__doc__)
    i = a.index("--")
    opt, cmd, name = a[2:i], a[i + 1:], a[1]
    wait = float(opt[opt.index("--wait") + 1]) if "--wait" in opt else 0
    what = opt[opt.index("--what") + 1] if "--what" in opt else os.path.basename(cmd[-1])
    stamp = lambda m: print(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}  {m}", flush=True)
    try:
        f = acquire(name, what, wait, stamp)
    except Busy as e:
        stamp(f"{what}: not started, {e} is still running.")
        sys.exit(BUSY)
    os.set_inheritable(f.fileno(), True)          # the job itself holds the lock from here on
    sys.stdout.flush()
    os.execvp(cmd[0], cmd)


if __name__ == "__main__":
    main()
