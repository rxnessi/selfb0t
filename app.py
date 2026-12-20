#!/usr/bin/env python3
"""
rxnessi sb — multi-user web host
Many people paste their own Discord token + Groq key and run isolated instances.
No Termux required.
"""
from __future__ import annotations

import os
import re
import secrets
import shutil
import signal
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from flask import Flask, jsonify, redirect, render_template_string, request, session, url_for

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)

ROOT = Path(__file__).resolve().parent
RUNTIME = ROOT / "runtime"
INSTANCES = ROOT / "instances"
INSTANCES.mkdir(exist_ok=True)

MAX_INSTANCES = int(os.environ.get("MAX_INSTANCES", "50"))
MAX_LOG_LINES = 150

_lock = threading.Lock()


@dataclass
class Instance:
    id: str
    created: float
    proc: subprocess.Popen | None = None
    started_at: float | None = None
    log: list[str] = field(default_factory=list)
    label: str = ""

    def running(self) -> bool:
        if self.proc is None:
            return False
        if self.proc.poll() is not None:
            self.proc = None
            self.started_at = None
            return False
        return True

    def uptime(self) -> str | None:
        if not self.running() or self.started_at is None:
            return None
        s = int(time.time() - self.started_at)
        return "%dh %dm %ds" % (s // 3600, (s % 3600) // 60, s % 60)

    def append(self, msg: str) -> None:
        ts = time.strftime("%H:%M:%S")
        self.log.append("[%s] %s" % (ts, msg))
        if len(self.log) > MAX_LOG_LINES:
            del self.log[:-MAX_LOG_LINES]


_instances: dict[str, Instance] = {}


def _sid() -> str:
    if "sid" not in session:
        session["sid"] = secrets.token_hex(16)
    return session["sid"]


def _get_or_create() -> Instance:
    sid = _sid()
    with _lock:
        if sid not in _instances:
            if len(_instances) >= MAX_INSTANCES:
                # drop oldest stopped
                stopped = [i for i, x in _instances.items() if not x.running()]
                if stopped:
                    oldest = min(stopped, key=lambda i: _instances[i].created)
                    _drop(oldest)
                elif len(_instances) >= MAX_INSTANCES:
                    raise RuntimeError("server full — try again later")
            _instances[sid] = Instance(id=sid, created=time.time())
        return _instances[sid]


def _drop(sid: str) -> None:
    inst = _instances.pop(sid, None)
    if not inst:
        return
    if inst.proc and inst.proc.poll() is None:
        try:
            inst.proc.kill()
        except Exception:
            pass
    d = INSTANCES / sid
    if d.exists():
        shutil.rmtree(d, ignore_errors=True)


def _work(inst: Instance) -> Path:
    d = INSTANCES / inst.id
    d.mkdir(exist_ok=True)
    # seed runtime files once
    for name in ("slip.py", "main.slip", "whitelist.txt", "pack.txt"):
        src = RUNTIME / name
        dst = d / name
        if src.exists() and not dst.exists():
            shutil.copy(src, dst)
    return d


def _safe_token(s: str) -> bool:
    s = s.strip()
    if len(s) < 50 or len(s) > 200:
        return False
    if re.search(r"[\n\r\"']", s):
        return False
    return True


def _write_boot(workdir: Path, token: str, groq: str) -> None:
    main = (workdir / "main.slip").read_text(encoding="utf-8")
    lines = []
    for line in main.splitlines():
        st = line.strip()
        if st.startswith("login("):
            continue
        if st.startswith("let TOKEN"):
            continue
        if groq and st.startswith("let GROQ_KEY"):
            continue
        lines.append(line)
    body = "\n".join(lines)
    tok = token.replace("\\", "\\\\").replace('"', '\\"')
    head = ['let TOKEN = "%s"' % tok]
    if groq:
        gk = groq.replace("\\", "\\\\").replace('"', '\\"')
        head.append('let GROQ_KEY = "%s"' % gk)
    text = "\n".join(head) + "\n" + body
    if "login(TOKEN)" not in text:
        text = text.replace('prefix "."', 'prefix "."\nlogin(TOKEN)', 1)
    (workdir / "_boot.slip").write_text(text, encoding="utf-8")


PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>rxnessi sb · multi-host</title>
<style>
  :root {
    --bg:#07070b; --card:#12121a; --line:#262633; --txt:#ececf3;
    --muted:#8f8f9f; --acc:#a855f7; --acc2:#6366f1; --ok:#22c55e; --bad:#ef4444;
  }
  * { box-sizing:border-box; }
  body {
    margin:0; min-height:100vh; color:var(--txt);
    font-family: ui-sans-serif, system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
    background:
      radial-gradient(900px 500px at 10% -10%, #3b0764 0%, transparent 55%),
      radial-gradient(700px 400px at 100% 0%, #1e1b4b 0%, transparent 50%),
      var(--bg);
  }
  .wrap { max-width:880px; margin:0 auto; padding:40px 20px 80px; }
  .hero { margin-bottom:28px; }
  .badge {
    display:inline-block; font-size:.7rem; letter-spacing:.12em; text-transform:uppercase;
    color:var(--acc); border:1px solid #6b21a8; background:#2e1065; padding:4px 10px; border-radius:999px;
    margin-bottom:12px;
  }
  h1 { margin:0 0 8px; font-size:2rem; letter-spacing:-.02em; }
  .sub { color:var(--muted); line-height:1.55; max-width:540px; }
  .grid { display:grid; gap:16px; }
  @media(min-width:720px){ .grid.two { grid-template-columns:1.1fr .9fr; } }
  .card {
    background:rgba(18,18,26,.9); border:1px solid var(--line); border-radius:16px;
    padding:22px; backdrop-filter: blur(8px);
  }
  label {
    display:block; font-size:.72rem; color:var(--muted); text-transform:uppercase;
    letter-spacing:.08em; margin:0 0 8px;
  }
  input {
    width:100%; background:#0c0c12; border:1px solid var(--line); color:var(--txt);
    border-radius:10px; padding:13px 14px; font-size:.95rem; margin-bottom:14px;
  }
  input:focus { outline:none; border-color:var(--acc); box-shadow:0 0 0 3px rgba(168,85,247,.15); }
  .row { display:flex; flex-wrap:wrap; gap:10px; }
  button {
    cursor:pointer; border:none; border-radius:10px; padding:12px 18px;
    font-weight:600; font-size:.9rem;
  }
  .go { background:linear-gradient(135deg,var(--acc),var(--acc2)); color:#fff; }
  .stop { background:#3f1d1d; color:#fecaca; }
  .ghost { background:transparent; color:var(--muted); border:1px solid var(--line); }
  .status { display:flex; align-items:center; gap:10px; font-size:.9rem; }
  .dot { width:9px; height:9px; border-radius:50%; background:var(--bad); }
  .dot.on { background:var(--ok); box-shadow:0 0 10px var(--ok); }
  pre {
    margin:0; background:#0c0c12; border:1px solid var(--line); border-radius:10px;
    padding:14px; max-height:280px; overflow:auto; font-size:.75rem; color:#a1a1aa;
    white-space:pre-wrap; font-family:ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }
  .stats { display:flex; gap:18px; flex-wrap:wrap; color:var(--muted); font-size:.85rem; }
  .stats b { color:var(--txt); }
  .hint { color:var(--muted); font-size:.85rem; line-height:1.55; }
  .hint code { background:#0c0c12; padding:2px 6px; border-radius:5px; font-size:.8rem; }
  a { color:#c084fc; text-decoration:none; }
  .foot { margin-top:22px; color:var(--muted); font-size:.75rem; }
</style>
</head>
<body>
<div class="wrap">
  <div class="hero">
    <div class="badge">multi-user host</div>
    <h1>rxnessi sb</h1>
    <p class="sub">
      Host your own instance in the browser. Paste your Discord token and Groq key —
      no Termux, no VPS setup. Each person runs isolated.
    </p>
  </div>

  <div class="grid two">
    <div class="card">
      <div class="status" style="margin-bottom:18px">
        <span class="dot {{ 'on' if running else '' }}"></span>
        <span>{{ 'your instance online' if running else 'your instance offline' }}</span>
        {% if uptime %}<span style="color:var(--muted)">· {{ uptime }}</span>{% endif %}
      </div>
      <form method="post" action="{{ url_for('start') }}">
        <label>Discord user token</label>
        <input name="token" type="password" placeholder="mfa. or token string" required autocomplete="off"/>
        <label>Groq API key (for .ai commands)</label>
        <input name="groq" type="password" placeholder="gsk_…" autocomplete="off"/>
        <label>optional label</label>
        <input name="label" type="text" placeholder="my alt" maxlength="32" autocomplete="off"/>
        <div class="row">
          <button class="go" type="submit">start my bot</button>
          <button class="stop" formaction="{{ url_for('stop') }}" formmethod="post" type="submit">stop</button>
          <button class="ghost" formaction="{{ url_for('index') }}" formmethod="get" type="submit">refresh</button>
        </div>
      </form>
    </div>

    <div class="card">
      <div class="stats" style="margin-bottom:14px">
        <div>active on server <b>{{ active }}</b></div>
        <div>capacity <b>{{ capacity }}</b></div>
      </div>
      <p class="hint">
        <b>How it works</b><br/>
        1. Get a free Groq key at <a href="https://console.groq.com" target="_blank" rel="noopener">console.groq.com</a><br/>
        2. Paste your Discord <b>user</b> token + key<br/>
        3. Hit start — your process runs on this server<br/>
        4. In Discord use prefix <code>.</code> → <code>.help</code><br/><br/>
        Your session is private to this browser. Stop when done.
        Selfbots can break Discord ToS — use at your own risk.
      </p>
    </div>
  </div>

  <div class="card" style="margin-top:16px">
    <label>your logs</label>
    <pre>{{ log }}</pre>
  </div>

  <p class="foot">rxnessi sb multi-host · isolated workdirs per session · max {{ capacity }} concurrent</p>
</div>
</body>
</html>
"""


@app.get("/")
def index():
    try:
        inst = _get_or_create()
    except RuntimeError as e:
        return str(e), 503
    with _lock:
        active = sum(1 for x in _instances.values() if x.running())
    log_txt = "\n".join(inst.log[-80:]) or "no logs yet — start your instance"
    return render_template_string(
        PAGE,
        running=inst.running(),
        uptime=inst.uptime(),
        log=log_txt,
        active=active,
        capacity=MAX_INSTANCES,
    )


@app.post("/start")
def start():
    try:
        inst = _get_or_create()
    except RuntimeError as e:
        return str(e), 503

    token = (request.form.get("token") or "").strip()
    groq = (request.form.get("groq") or "").strip()
    label = (request.form.get("label") or "").strip()[:32]
    if not _safe_token(token):
        inst.append("invalid token format")
        return redirect(url_for("index"))
    if inst.running():
        inst.append("already running — stop first")
        return redirect(url_for("index"))

    with _lock:
        active = sum(1 for x in _instances.values() if x.running())
        if active >= MAX_INSTANCES:
            inst.append("server full")
            return redirect(url_for("index"))

    if not (RUNTIME / "slip.py").exists() or not (RUNTIME / "main.slip").exists():
        inst.append("server misconfigured: missing runtime files")
        return redirect(url_for("index"))

    workdir = _work(inst)
    try:
        _write_boot(workdir, token, groq)
        inst.label = label
        inst.proc = subprocess.Popen(
            [os.environ.get("PYTHON", "python3"), "slip.py", "run", "_boot.slip"],
            cwd=str(workdir),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        inst.started_at = time.time()
        inst.append("started" + ((" · " + label) if label else ""))

        def pump(instance: Instance):
            if instance.proc is None or instance.proc.stdout is None:
                return
            for line in instance.proc.stdout:
                instance.append(line.rstrip())

        threading.Thread(target=pump, args=(inst,), daemon=True).start()
    except Exception as e:
        inst.append("start failed: %s" % e)
        inst.proc = None
        inst.started_at = None
    return redirect(url_for("index"))


@app.post("/stop")
def stop():
    inst = _get_or_create()
    if not inst.running():
        inst.append("not running")
        return redirect(url_for("index"))
    try:
        inst.proc.send_signal(signal.SIGTERM)
        try:
            inst.proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            inst.proc.kill()
        inst.append("stopped")
    except Exception as e:
        inst.append("stop error: %s" % e)
    inst.proc = None
    inst.started_at = None
    return redirect(url_for("index"))


@app.get("/api/status")
def api_status():
    inst = _get_or_create()
    with _lock:
        active = sum(1 for x in _instances.values() if x.running())
    return jsonify(
        running=inst.running(),
        uptime=inst.uptime(),
        active=active,
        capacity=MAX_INSTANCES,
        label=inst.label,
    )


@app.get("/health")
def health():
    return jsonify(ok=True)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    print("rxnessi multi-host on :%s" % port)
    app.run(host="0.0.0.0", port=port, debug=False)
