#!/usr/bin/env python3
"""
upload_server.py - a small web page to send game videos from your phone to the server's
inputs/ folder, and to download what is in there. Python standard library only.

  python3 upload_server.py            # http://<server-ip>:8088  (same Wi-Fi as the phone)
  make upload-server                  # same; cron @reboot keeps it running (crontab.server)

Set a password first (in ig_config.env):   UPLOAD_PASSWORD=something-long
Optional:  UPLOAD_PORT=8088

Uploads stream straight to disk as inputs/.<name>.part and get their real name only
when complete, so half-uploaded files are never processed. Large videos (several GB) are fine.
Downloads support resume (HTTP Range); "Download all" streams one .zip (no compression).
"""
import datetime as dt
import hmac
import json
import os
import re
import sys
import urllib.parse
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ig_reels as ig  # noqa: E402

VIDEO_EXT = (".mov", ".mp4", ".m4v", ".avi", ".mkv")
CFG = ig.load_config()


def conf(key, default=""):
    v = os.environ.get(key)
    if v:
        return v
    if os.path.exists(ig.CONFIG_FILE):
        for line in open(ig.CONFIG_FILE):
            if line.strip().startswith(key + "="):
                return line.split("=", 1)[1].strip().strip('"\'')
    return default


OUT = CFG["OUTPUTS_DIR"]
INPUTS = os.environ.get("INPUT_DIR") or os.path.join(os.path.dirname(OUT.rstrip("/")), "inputs")
PASSWORD = conf("UPLOAD_PASSWORD")
PORT = int(conf("UPLOAD_PORT", "8088"))


def safe_name(n):
    n = os.path.basename(urllib.parse.unquote(n or "")).strip()
    n = re.sub(r"[^A-Za-z0-9._ -]", "_", n)
    return n if n and not n.startswith(".") else ""


def human(b):
    for u in ("B", "KB", "MB", "GB"):
        if b < 1024 or u == "GB":
            return f"{b:.1f} {u}" if u != "B" else f"{b} B"
        b /= 1024


def status_of(name):
    """rallies / plays / youtube marks from daily.py's index (if it has run)."""
    try:
        v = json.load(open(os.path.join(OUT, ".daily", "index.json")))["videos"].get(name, {})
    except Exception:
        v = {}
    return " ".join(k for k in ("rallies", "plays", "youtube") if v.get(k)) or "waiting"


PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Volleyball uploads</title>
<style>
 body{font:16px -apple-system,system-ui,sans-serif;margin:0;background:#f4f5f7;color:#1d1f23}
 header{background:#12355b;color:#fff;padding:16px 18px;font-weight:600;font-size:18px}
 main{max-width:640px;margin:auto;padding:14px}
 .card{background:#fff;border-radius:12px;padding:16px;margin:12px 0;box-shadow:0 1px 3px #0001}
 h2{font-size:15px;margin:0 0 10px;color:#12355b;text-transform:uppercase;letter-spacing:.04em}
 input[type=password]{width:100%;padding:12px;font-size:16px;border:1px solid #ccd;border-radius:8px;box-sizing:border-box}
 .btn{display:block;width:100%;padding:14px;font-size:17px;font-weight:600;border:0;border-radius:10px;
      background:#1f6feb;color:#fff;margin-top:10px;text-align:center;text-decoration:none;box-sizing:border-box}
 .btn.alt{background:#e8eef7;color:#12355b}
 .pick{border:2px dashed #9ab;border-radius:10px;padding:22px;text-align:center;color:#456}
 .row{display:flex;justify-content:space-between;align-items:center;padding:10px 0;border-top:1px solid #eee;gap:8px}
 .row:first-child{border-top:0}
 .name{font-weight:600;word-break:break-all}.meta{color:#667;font-size:13px}
 .bar{height:8px;background:#e3e7ee;border-radius:4px;overflow:hidden;margin-top:6px}
 .bar i{display:block;height:100%;width:0;background:#1f6feb}
 .ok{color:#137333}.err{color:#b3261e}
 a.dl{color:#1f6feb;font-weight:600;text-decoration:none;white-space:nowrap}
</style></head><body>
<header>Volleyball uploads</header><main>
<div class="card" id="login" style="display:none"><h2>Password</h2>
 <input type="password" id="pw" placeholder="Upload password" autocomplete="current-password">
 <button class="btn" onclick="savePw()">Continue</button></div>
<div id="app" style="display:none">
 <div class="card"><h2>Send videos to the server</h2>
  <label class="pick">Tap to choose game videos<br><span class="meta">from Photos or Files, several at once</span>
   <input type="file" id="files" accept="video/*" multiple style="display:none" onchange="queueFiles()"></label>
  <div id="up"></div>
  <button class="btn" id="go" onclick="startUpload()" style="display:none">Upload</button></div>
 <div class="card"><h2>In inputs on the server</h2><div id="list" class="meta">Loading...</div>
  <a class="btn alt" id="all" href="#">Download all (.zip)</a></div>
 <p class="meta" style="text-align:center">Keep this page open until uploads finish.
  <a href="#" onclick="localStorage.removeItem('pw');location.reload()">Sign out</a></p>
</div></main>
<script>
let pw=localStorage.getItem('pw')||'', picked=[];
const $=id=>document.getElementById(id);
function show(){ if(pw){$('app').style.display='';$('login').style.display='none';load()} else $('login').style.display=''; }
function savePw(){ pw=$('pw').value; localStorage.setItem('pw',pw); show(); }
function size(b){ return b>1e9?(b/1e9).toFixed(2)+' GB':(b/1e6).toFixed(0)+' MB'; }
async function load(){
  const r=await fetch('/api/list',{headers:{'X-Password':pw}});
  if(r.status==401){localStorage.removeItem('pw');pw='';$('app').style.display='none';show();return}
  const j=await r.json();
  $('all').href='/download-all?pw='+encodeURIComponent(pw);
  $('list').innerHTML=j.files.length?j.files.map(f=>`<div class="row"><div><div class="name">${f.name}</div>
   <div class="meta">${size(f.size)} · ${f.time} · ${f.status}</div></div>
   <a class="dl" href="/files/${encodeURIComponent(f.name)}?pw=${encodeURIComponent(pw)}" download>Download</a></div>`).join('')
   :'No videos in inputs right now.';
}
function queueFiles(){
  picked=[...$('files').files];
  $('up').innerHTML=picked.map((f,i)=>`<div class="row"><div style="flex:1"><div class="name">${f.name}</div>
   <div class="meta" id="m${i}">${size(f.size)} · ready</div><div class="bar"><i id="b${i}"></i></div></div></div>`).join('');
  $('go').style.display=picked.length?'':'none';
}
function sendOne(f,i){ return new Promise(res=>{
  const x=new XMLHttpRequest(); x.open('PUT','/upload?name='+encodeURIComponent(f.name));
  x.setRequestHeader('X-Password',pw);
  x.upload.onprogress=e=>{ if(e.lengthComputable){ const p=e.loaded/e.total*100; $('b'+i).style.width=p+'%';
     $('m'+i).textContent=size(f.size)+' · '+p.toFixed(0)+'%'; } };
  x.onload=()=>{ const ok=x.status==200; $('m'+i).innerHTML=size(f.size)+' · '+(ok?'<span class=ok>uploaded</span>':'<span class=err>failed: '+x.responseText+'</span>'); res(ok); };
  x.onerror=()=>{ $('m'+i).innerHTML='<span class=err>connection lost, try again</span>'; res(false); };
  x.send(f); }); }
async function startUpload(){
  $('go').disabled=true; $('go').textContent='Uploading...';
  for(let i=0;i<picked.length;i++) await sendOne(picked[i],i);
  $('go').disabled=false; $('go').textContent='Upload'; load();
}
show();
</script></body></html>"""


class H(BaseHTTPRequestHandler):
    server_version = "VolleyUpload/1"

    def log_message(self, fmt, *a):
        sys.stderr.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}  {self.client_address[0]}  {fmt % a}\n")

    def _authed(self):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        given = self.headers.get("X-Password") or (q.get("pw") or [""])[0]
        return bool(PASSWORD) and hmac.compare_digest(given.encode(), PASSWORD.encode())

    def _send(self, code, body, ctype="text/plain; charset=utf-8"):
        b = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/":
            return self._send(200, PAGE, "text/html; charset=utf-8")
        if not self._authed():
            return self._send(401, "wrong password")
        if path == "/api/list":
            files = []
            for n in sorted(os.listdir(INPUTS)):
                fp = os.path.join(INPUTS, n)
                if n.lower().endswith(VIDEO_EXT) and not n.startswith(".") and os.path.isfile(fp):
                    st = os.stat(fp)
                    files.append({"name": n, "size": st.st_size, "status": status_of(n),
                                  "time": dt.datetime.fromtimestamp(st.st_mtime).strftime("%b %d %H:%M")})
            return self._send(200, json.dumps({"files": files}), "application/json")
        if path.startswith("/files/"):
            return self._file(safe_name(path[7:]))
        if path == "/download-all":
            return self._zip()
        self._send(404, "not found")

    def _file(self, name):
        fp = os.path.join(INPUTS, name)
        if not name or not os.path.isfile(fp):
            return self._send(404, "not found")
        size = os.path.getsize(fp)
        start, end = 0, size - 1
        m = re.match(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
        if m and (m[1] or m[2]):
            start = int(m[1]) if m[1] else max(0, size - int(m[2]))
            end = min(int(m[2]), size - 1) if (m[1] and m[2]) else size - 1
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Disposition", f'attachment; filename="{name}"')
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        with open(fp, "rb") as f:
            f.seek(start)
            left = end - start + 1
            try:
                while left > 0:
                    b = f.read(min(1 << 20, left))
                    if not b:
                        break
                    self.wfile.write(b); left -= len(b)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _zip(self):
        class W:                                     # zipfile writes into the socket as it goes
            def __init__(s, w): s.w, s.n = w, 0
            def write(s, b): s.w.write(b); s.n += len(b); return len(b)
            def tell(s): return s.n
            def flush(s): pass
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Disposition", f'attachment; filename="inputs_{dt.date.today()}.zip"')
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            with zipfile.ZipFile(W(self.wfile), "w", zipfile.ZIP_STORED, allowZip64=True) as z:
                for n in sorted(os.listdir(INPUTS)):
                    fp = os.path.join(INPUTS, n)
                    if n.lower().endswith(VIDEO_EXT) and not n.startswith(".") and os.path.isfile(fp):
                        with open(fp, "rb") as src, z.open(zipfile.ZipInfo.from_file(fp, n), "w", force_zip64=True) as dst:
                            while True:
                                b = src.read(1 << 20)
                                if not b:
                                    break
                                dst.write(b)
        except (BrokenPipeError, ConnectionResetError):
            pass
        self.close_connection = True

    def do_PUT(self):
        if not self._authed():
            return self._send(401, "wrong password")
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        name = safe_name((q.get("name") or [""])[0])
        if not name or not name.lower().endswith(VIDEO_EXT):
            return self._send(400, "only video files (.mov .mp4 .m4v)")
        try:
            left = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            left = 0
        if left <= 0:
            return self._send(411, "no data")
        os.makedirs(INPUTS, exist_ok=True)
        final = os.path.join(INPUTS, name)
        if os.path.exists(final) and os.path.getsize(final) == left:
            self._drain(left)
            return self._send(200, "already on the server")
        if os.path.exists(final):                     # same name, different video: keep both
            base, ext = os.path.splitext(name)
            name = f"{base}_{dt.datetime.now():%H%M%S}{ext}"
            final = os.path.join(INPUTS, name)
        part = os.path.join(INPUTS, f".{name}.part")
        try:
            with open(part, "wb") as f:
                while left > 0:
                    b = self.rfile.read(min(1 << 20, left))
                    if not b:
                        break
                    f.write(b); left -= len(b)
        except (ConnectionResetError, BrokenPipeError):
            pass
        if left:
            os.path.exists(part) and os.remove(part)
            return self._send(400, "upload interrupted")
        os.replace(part, final)
        self.log_message("saved %s", final)
        self._send(200, "ok")

    def _drain(self, n):
        while n > 0:
            b = self.rfile.read(min(1 << 20, n))
            if not b:
                break
            n -= len(b)


def main():
    if not PASSWORD:
        sys.exit(f"Set UPLOAD_PASSWORD=... in {ig.CONFIG_FILE} first (anyone on the network could upload otherwise).")
    os.makedirs(INPUTS, exist_ok=True)
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), H)
    print(f"Upload page: http://<this-server-ip>:{PORT}   (inputs: {INPUTS})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
