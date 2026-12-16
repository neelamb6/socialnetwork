"""Shared logging helpers: full error details in errors.log, and logs kept for LOG_KEEP_DAYS (3) days.

Every log line starts with 'YYYY-MM-DD HH:MM:SS'. Lines without a date (tracebacks, tool output)
belong to the dated line above them and are kept or dropped with it. Nothing is cut by line count."""
import datetime as dt
import os
import re
import time
import traceback

KEEP_DAYS = int(os.environ.get("LOG_KEEP_DAYS", "3"))
_DATE = re.compile(rb"^(\d{4}-\d{2}-\d{2})[ T]\d{2}:\d{2}")


def prune(path, days=KEEP_DAYS):
    """Drop entries older than `days` days from one log file (keeps everything newer, any length)."""
    if not os.path.exists(path):
        return
    cutoff = (dt.date.today() - dt.timedelta(days=days)).isoformat().encode()
    keep, cur_ok, changed = [], True, False
    with open(path, "rb") as f:
        for line in f:
            m = _DATE.match(line)
            if m:
                cur_ok = m.group(1) >= cutoff
            if cur_ok:
                keep.append(line)
            else:
                changed = True
    if changed:
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            f.writelines(keep)
        os.replace(tmp, path)


def prune_dir(logdir, days=KEEP_DAYS):
    """Prune every *.log in logdir (and logs/ui) at most once an hour."""
    mark = os.path.join(logdir, ".pruned")
    try:
        if os.path.exists(mark) and time.time() - os.path.getmtime(mark) < 3600:
            return
        open(mark, "w").close()
        for root in (logdir, os.path.join(logdir, "ui")):
            if not os.path.isdir(root):
                continue
            for n in os.listdir(root):
                fp = os.path.join(root, n)
                if root.endswith("ui") and n.endswith(".log") and \
                        time.time() - os.path.getmtime(fp) > days * 86400:
                    os.remove(fp)                 # old button-run logs
                elif n.endswith(".log"):
                    prune(fp, days)
    except Exception:
        pass


def error(logdir, where, err, context=None):
    """Write the full error (message, details, traceback) to errors.log. Returns the text."""
    now = f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}"
    tb = "".join(traceback.format_exception(type(err), err, err.__traceback__)) if isinstance(err, BaseException) else ""
    parts = [f"{now}  ERROR in {where}: {err}"]
    for k, v in (context or {}).items():
        parts.append(f"    {k}: {v}")
    if tb:
        parts.append("    traceback:\n" + "\n".join("      " + l for l in tb.rstrip().splitlines()))
    text = "\n".join(parts)
    try:
        os.makedirs(logdir, exist_ok=True)
        with open(os.path.join(logdir, "errors.log"), "a") as f:
            f.write(text + "\n")
    except Exception:
        pass
    return text
