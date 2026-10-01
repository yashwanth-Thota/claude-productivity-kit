#!/usr/bin/env python3
"""kit-monitor — a small always-on backend that streams writes to the kit's
persistent stores (agent scratchpad, knowledge, mental models, sessions, context
contracts, discernment log) to a live browser UI over Server-Sent Events.

stdlib only. Binds to 127.0.0.1 (personal infra — never exposed on the network).
Config (optional) at ~/.claude/monitor-config.json:
    {"port": 8787,
     "project_roots": ["~/Desktop", "~/code"],   # scanned for project mental-model.db
     "mental_model_dbs": ["/extra/project/.claude/mental-model.db"]}
"""
from claude_home import CLAUDE_HOME
import json
import queue
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import monitor_stores

CONFIG_PATH = CLAUDE_HOME / "monitor-config.json"
POLL_INTERVAL = 1.0
HEARTBEAT = 15
ASK_TIMEOUT = 90
REPLAY_SUBDIR = "session-replays"
_STOPWORDS = {"the", "and", "for", "what", "when", "where", "which", "that", "this",
              "with", "from", "have", "did", "was", "were", "are", "how", "why", "who",
              "about", "into", "over", "your", "you", "kit", "show", "tell", "give"}


def load_config():
    try:
        return json.loads(CONFIG_PATH.read_text())
    except Exception:
        return {}


def gather_context(stores, question, limit=24):
    """Retrieve records relevant to `question` across all stores — the whole
    question first, then each significant word — deduped and capped. Grounds the
    chat answer in what's actually in the stores."""
    q = (question or "").strip()
    if not q:
        return []
    queries = [q] + [w for w in re.findall(r"[a-zA-Z0-9_]{4,}", q.lower())
                     if w not in _STOPWORDS]
    seen, out = set(), []
    for qq in queries:
        for e in monitor_stores.search_stores(stores, qq, limit):
            key = (e["store"], e["title"], e["detail"])
            if key in seen:
                continue
            seen.add(key)
            out.append(e)
            if len(out) >= limit:
                return out
    return out


def build_ask_prompt(question, context, history):
    lines = ["You are a concise assistant with read-only access to the user's Claude Code "
             "productivity data (agent scratchpad, knowledge base, indexed sessions, per-project "
             "mental models, session contracts, and discernment scores). Answer using the CONTEXT "
             "records below; if they're insufficient, say so briefly rather than guessing. Be "
             "specific and cite the store names you drew from."]
    if context:
        lines.append("\nCONTEXT (matching records):")
        for e in context:
            ts = f" ({e['ts']})" if e.get("ts") else ""
            det = f" — {e['detail']}" if e.get("detail") else ""
            lines.append(f"- [{e['label']}] {e['title']}{det}{ts}")
    else:
        lines.append("\nCONTEXT: (no matching records found)")
    for m in (history or [])[-6:]:
        who = "User" if m.get("role") == "user" else "Assistant"
        lines.append(f"\n{who}: {m.get('content', '')}")
    lines.append(f"\nUser: {question}\nAssistant:")
    return "\n".join(lines)


def _claude_answer(question, context, history):
    import claude_cli
    return claude_cli.ask(build_ask_prompt(question, context, history), timeout=ASK_TIMEOUT)


# Lazy, cached Whisper model for the /api/transcribe voice endpoint. Loaded once
# on first use (adds ~1-3GB to this process only if voice is actually used).
_whisper = {"model": None, "lock": threading.Lock()}


def _whisper_model_name():
    """Reuse the voice-bar's config if it declares a whisper model; else 'base'."""
    try:
        cfg = json.loads((CLAUDE_HOME / "voice-menubar-settings.json").read_text())
        return cfg.get("whisper_model") or "base"
    except Exception:
        return "base"


def transcribe_audio(audio_bytes: bytes) -> str:
    """Transcribe raw browser audio (webm/opus etc.) via local Whisper.
    Whisper's internal ffmpeg decodes the container, so no manual conversion."""
    import tempfile, os
    import whisper
    with _whisper["lock"]:
        if _whisper["model"] is None:
            _whisper["model"] = whisper.load_model(_whisper_model_name(), device="cpu")
        model = _whisper["model"]
    tmp = tempfile.NamedTemporaryFile(suffix=".webm", delete=False)
    try:
        tmp.write(audio_bytes)
        tmp.close()
        result = model.transcribe(tmp.name, fp16=False, language="en")
        return (result.get("text") or "").strip()
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass


# Swappable so tests never shell out to a real Claude.
answer_fn = _claude_answer


def graph_payload(memory_file) -> dict:
    """Parse a memory-server JSONL graph file into {nodes, links} for the graph
    view: strip the kit: type/relation prefix, dedupe entities by name, and drop
    links whose endpoints aren't present as nodes."""
    nodes, links, seen = [], [], set()
    mf = Path(memory_file)
    if mf.exists():
        for line in mf.read_text().splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                o = json.loads(line)
            except Exception:
                continue
            if o.get("type") == "entity":
                name = o.get("name")
                if not name or name in seen:
                    continue
                seen.add(name)
                et = str(o.get("entityType", "")).replace("kit:", "") or "node"
                nodes.append({"id": name, "label": name, "type": et,
                              "obs": o.get("observations", [])})
            elif o.get("type") == "relation":
                links.append({"source": o.get("from"), "target": o.get("to"),
                              "rel": str(o.get("relationType", "")).replace("kit:", "")})
    ids = {n["id"] for n in nodes}
    links = [l for l in links if l["source"] in ids and l["target"] in ids]
    return {"nodes": nodes, "links": links}


class Broker:
    """Fan-out of write events to connected SSE clients (one queue per client)."""

    def __init__(self):
        self._clients = set()
        self._lock = threading.Lock()

    def subscribe(self):
        q = queue.Queue(maxsize=2000)
        with self._lock:
            self._clients.add(q)
        return q

    def unsubscribe(self, q):
        with self._lock:
            self._clients.discard(q)

    def publish(self, event):
        with self._lock:
            clients = list(self._clients)
        for q in clients:
            try:
                q.put_nowait(event)
            except queue.Full:
                pass


def poller(stores, cursors, broker, stop):
    while not stop.is_set():
        for s in stores:
            try:
                evs, cursors[s.key] = s.records_after(cursors.get(s.key))
            except Exception:
                evs = []
            for e in evs:
                broker.publish(e)
        stop.wait(POLL_INTERVAL)


class Handler(BaseHTTPRequestHandler):
    stores = None
    broker = None
    replay_dir = None

    def log_message(self, *a):
        pass  # keep the launchd log clean

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            self._bytes(PAGE.encode(), "text/html; charset=utf-8")
        elif path == "/api/snapshot":
            self._snapshot()
        elif path == "/api/search":
            self._search()
        elif path == "/api/replay":
            self._replay()
        elif path == "/api/activity":
            self._activity()
        elif path == "/api/graph":
            self._graph()
        elif path == "/api/discernment":
            self._discernment()
        elif path == "/api/spend":
            self._spend()
        elif path == "/api/stream":
            self._stream()
        else:
            self.send_error(404)

    def do_POST(self):
        p = self.path.split("?", 1)[0]
        if p == "/api/ask":
            self._ask()
        elif p == "/api/transcribe":
            self._transcribe()
        else:
            self.send_error(404)

    def _bytes(self, body, ctype):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _snapshot(self):
        data = {
            "stores": [{"key": s.key, "label": s.label, "count": s.count()} for s in self.stores],
            # discernment feeds the trend chart, so give it a longer tail
            "events": {s.key: s.snapshot(30 if s.key == "discernment" else 15) for s in self.stores},
        }
        self._bytes(json.dumps(data).encode(), "application/json")

    def _search(self):
        q = (parse_qs(urlparse(self.path).query).get("q", [""])[0]).strip()
        results = monitor_stores.search_stores(self.stores, q) if q else []
        self._bytes(json.dumps({"query": q, "results": results}).encode(), "application/json")

    def _activity(self):
        sess = next((s for s in self.stores if s.key == "sessions"), None)
        by_day = sess.daily_counts("date") if sess else {}
        self._bytes(json.dumps({"sessions_by_day": by_day,
                                "today": time.strftime("%Y-%m-%d"),
                                "health": monitor_stores.indexing_health()}).encode(), "application/json")

    def _graph(self):
        """Serve the memory knowledge graph for the Obsidian-style force view."""
        payload = graph_payload(CLAUDE_HOME / "memory-graph.json")
        self._bytes(json.dumps(payload).encode(), "application/json")

    def _discernment(self):
        try:
            n = int(parse_qs(urlparse(self.path).query).get("limit", ["300"])[0])
        except ValueError:
            n = 300
        n = max(1, min(n, 5000))
        store = next((s for s in self.stores if s.key == "discernment"), None)
        evs = store.snapshot(n) if store else []   # newest-first
        self._bytes(json.dumps({"events": evs, "total": store.count() if store else 0}).encode(),
                    "application/json")

    def _spend(self):
        """Per-model spend, split interactive (transcripts) vs hook (spend.db)."""
        try:
            import spend_tracker
            month = parse_qs(urlparse(self.path).query).get("month", [None])[0]
            if month == "all":
                month = None
            elif not month:
                month = time.strftime("%Y-%m")
            rep = spend_tracker.build_report(month)

            def rows(agg):
                return [dict(key=k, **v) for k, v in
                        sorted(agg.items(), key=lambda kv: kv[1]["cost"], reverse=True)]

            payload = {
                "month": rep["month"],
                "interactive": rows(rep["interactive_by_model"]),
                "hook": rows(rep["hook_by_model"]),
                "by_source": rows(rep["hook_by_source"]),
                "interactive_total": sum(v["cost"] for v in rep["interactive_by_model"].values()),
                "hook_total": sum(v["cost"] for v in rep["hook_by_model"].values()),
            }
        except Exception as e:  # never take the page down over spend accounting
            payload = {"error": str(e), "month": "", "interactive": [], "hook": [],
                       "by_source": [], "interactive_total": 0, "hook_total": 0}
        self._bytes(json.dumps(payload).encode(), "application/json")

    def _replay(self):
        # Path.name strips any directory components → no traversal out of replay_dir.
        safe = Path(parse_qs(urlparse(self.path).query).get("file", [""])[0]).name
        p = (self.replay_dir / safe) if self.replay_dir else None
        if p and safe.endswith(".md") and p.is_file():
            body = {"found": True, "file": safe, "markdown": p.read_text(errors="ignore")}
        else:
            body = {"found": False, "file": safe}
        self._bytes(json.dumps(body).encode(), "application/json")

    def _ask(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            body = {}
        question = (body.get("question") or "").strip()
        if not question:
            self._bytes(json.dumps({"error": "empty question"}).encode(), "application/json")
            return
        context = gather_context(self.stores, question)
        try:
            answer = answer_fn(question, context, body.get("history") or [])
        except Exception as e:
            answer = f"_Ask failed: {e}_"
        used = sorted({e["label"] for e in context})
        self._bytes(json.dumps({"answer": answer, "used": used}).encode(), "application/json")

    def _transcribe(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            audio = self.rfile.read(n) if n else b""
        except Exception:
            audio = b""
        if not audio:
            self._bytes(json.dumps({"error": "no audio"}).encode(), "application/json")
            return
        try:
            text = transcribe_audio(audio)
            self._bytes(json.dumps({"text": text}).encode(), "application/json")
        except Exception as e:
            self._bytes(json.dumps({"error": f"transcribe failed: {e}"}).encode(), "application/json")

    def _stream(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        q = self.broker.subscribe()
        try:
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
            while True:
                try:
                    e = q.get(timeout=HEARTBEAT)
                    self.wfile.write(f"event: write\ndata: {json.dumps(e)}\n\n".encode())
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            self.broker.unsubscribe(q)


PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Kit Monitor</title>
<link href="https://fonts.googleapis.com/css2?family=Poppins:wght@300;400;500;600;700&display=swap" rel="stylesheet">
<script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
<script src="https://cdn.jsdelivr.net/npm/marked/marked.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/force-graph"></script>
<style>
  :root{--bg:#faf9f5;--text:#141413;--card:#fff;--card2:#f0efe9;--border:#e5e4e0;
    --muted:#b0aea5;--accent:#d97757;--hover:#faf9f5;--detail:#3a3833;
    --shadow:rgba(0,0,0,.06);--grid:#e5e4e0;--pill:#fff;}
  :root[data-theme=dark]{--bg:#191817;--text:#e8e6e1;--card:#232220;--card2:#2d2b28;--border:#34322d;
    --muted:#918d84;--accent:#d97757;--hover:#2a2825;--detail:#c4c1b8;
    --shadow:rgba(0,0,0,.4);--grid:#34322d;--pill:#3d3a34;}
  body{transition:background .2s,color .2s}
  *{box-sizing:border-box;margin:0;padding:0}
  body{background:var(--bg);color:var(--text);line-height:1.55;
    font-family:'Poppins',-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
  .wrap{max-width:1200px;margin:0 auto;padding:22px}
  header{display:flex;align-items:center;gap:13px;flex-wrap:wrap;margin-bottom:20px;position:sticky;top:0;
    background:var(--bg);padding:6px 0;z-index:10}
  header h1{font-size:1.35rem;font-weight:600}
  .dot{width:9px;height:9px;border-radius:50%;background:#b0aea5;box-shadow:0 0 0 3px #b0aea522}
  .dot.on{background:#788c5d;box-shadow:0 0 0 3px #788c5d33}
  .status{color:var(--muted);font-size:.8rem}
  .search{margin-left:auto;position:relative}
  .search input{font-family:inherit;font-size:.9rem;padding:9px 30px 9px 15px;width:290px;color:var(--text);
    border:1px solid var(--border);border-radius:22px;background:#fff;outline:none}
  .search input:focus{border-color:var(--accent)}
  .search .clr{position:absolute;right:11px;top:50%;transform:translateY(-50%);cursor:pointer;
    color:var(--muted);display:none;font-size:.8rem}
  .card{background:var(--card);border-radius:12px;box-shadow:0 2px 8px rgba(0,0,0,.06);padding:20px;margin-bottom:20px}
  .card h2{font-size:1.02rem;font-weight:600;margin-bottom:14px}
  .strip{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-bottom:20px}
  .stat{background:var(--card);border-radius:12px;box-shadow:0 2px 8px rgba(0,0,0,.06);padding:14px 16px;
    cursor:pointer;user-select:none;transition:opacity .15s,transform .15s}
  .stat:hover{transform:translateY(-1px)}
  .stat.off{opacity:.32}
  .stat .lbl{font-size:.7rem;color:var(--muted);display:flex;align-items:center;gap:7px;
    text-transform:uppercase;letter-spacing:.03em}
  .stat .n{font-size:1.7rem;font-weight:700;margin-top:4px}
  .swatch{width:9px;height:9px;border-radius:2px;display:inline-block;flex:none}
  .two-col{display:grid;grid-template-columns:1fr 1fr;gap:20px}
  @media(max-width:820px){.two-col{grid-template-columns:1fr}}
  .chart-container{height:250px;position:relative}
  .item{padding:11px 14px;border-left:3px solid var(--border);border-bottom:1px solid var(--border)}
  .item:last-child{border-bottom:none}
  .item.new{animation:flash 1.6s ease-out}
  @keyframes flash{0%{background:#d9775718}100%{background:transparent}}
  .row{display:flex;justify-content:space-between;gap:10px;align-items:baseline}
  .badge{font-size:.67rem;padding:2px 9px;border-radius:20px;font-weight:600;white-space:nowrap}
  time{color:var(--muted);font-size:.7rem;white-space:nowrap}
  .title{font-weight:500}
  .detail{color:#3a3833;margin-top:4px;font-size:.85rem;white-space:pre-wrap;word-break:break-word;max-height:6em;overflow:hidden}
  .tags{margin-top:6px;display:flex;flex-wrap:wrap;gap:5px}
  .tag{font-size:.67rem;color:var(--muted);background:#f0efe9;border-radius:6px;padding:1px 7px}
  .empty{color:var(--muted);padding:26px;text-align:center;font-style:italic}
  #results,#chat{display:none}
  .rhead{display:flex;justify-content:space-between;align-items:center;margin-bottom:6px}
  .link{color:var(--accent);cursor:pointer;font-size:.8rem;user-select:none}
  #feed .item:first-child{border-top-left-radius:6px;border-top-right-radius:6px}
  .item.session{cursor:pointer}
  .item.session:hover{background:#faf9f5}
  .hint{margin-top:4px;font-size:.75rem;color:var(--accent)}
  .mode{display:flex;background:#f0efe9;border-radius:20px;padding:3px}
  .mode button{font-family:inherit;font-size:.8rem;border:none;background:none;color:var(--muted);
    padding:5px 13px;border-radius:18px;cursor:pointer}
  .mode button.on{background:#fff;color:var(--text);box-shadow:0 1px 3px rgba(0,0,0,.1);font-weight:500}
  .msg{margin:14px 0;display:flex;flex-direction:column;max-width:88%;animation:msgin .22s ease-out}
  @keyframes msgin{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:none}}
  .msg.user{margin-left:auto;align-items:flex-end}
  .msg.bot{margin-right:auto;align-items:flex-start}
  .msg .who{font-size:.62rem;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);margin:0 4px 4px}
  .msg .bubble{border-radius:14px;padding:10px 14px;font-size:.9rem;line-height:1.5;
    box-shadow:0 1px 2px var(--shadow);word-break:break-word}
  .msg.user .bubble{background:var(--accent);color:#fff;border-bottom-right-radius:5px}
  .msg.user .bubble code,.msg.user .bubble a{color:#fff}
  .msg.bot .bubble{background:var(--card2);color:var(--text);border-bottom-left-radius:5px}
  .dots{display:inline-flex;gap:4px;padding:2px 0}
  .dots span{width:6px;height:6px;border-radius:50%;background:var(--muted);animation:blink 1.2s infinite}
  .dots span:nth-child(2){animation-delay:.2s} .dots span:nth-child(3){animation-delay:.4s}
  @keyframes blink{0%,60%,100%{opacity:.25}30%{opacity:1}}
  .msg .bubble h1,.msg .bubble h2,.msg .bubble h3{font-size:1rem;margin:.5em 0 .3em}
  .msg .bubble p{margin:.4em 0}
  .msg .bubble code{background:#f0efe9;padding:1px 5px;border-radius:4px;font-size:.85em}
  .msg .bubble pre{background:#f0efe9;padding:10px;border-radius:8px;overflow:auto}
  .used{font-size:.7rem;color:var(--muted);margin-top:4px}
  .overlay{display:none;position:fixed;inset:0;background:rgba(20,20,19,.45);z-index:50;padding:40px 16px;overflow:auto}
  .overlay.on{display:block}
  .modal{background:#fff;max-width:820px;margin:0 auto;border-radius:12px;box-shadow:0 10px 40px rgba(0,0,0,.25);padding:26px 30px}
  .modal .mclose{float:right;cursor:pointer;color:var(--muted);font-size:1.1rem}
  .modal .md h1{font-size:1.3rem;margin:.3em 0 .5em}
  .modal .md h2{font-size:1.05rem;margin:.8em 0 .3em}
  .modal .md code{background:#f0efe9;padding:1px 5px;border-radius:4px;font-size:.85em}
  .modal .md pre{background:#f0efe9;padding:12px;border-radius:8px;overflow:auto}
  .modal .md ul{padding-left:20px}
  .glance{display:grid;grid-template-columns:repeat(4,1fr);gap:16px;margin-bottom:20px}
  @media(max-width:600px){.glance{grid-template-columns:1fr}}
  .gcard{background:var(--card);border-radius:12px;box-shadow:0 2px 8px rgba(0,0,0,.06);padding:20px;text-align:center}
  .gcard .gn{font-size:2.2rem;font-weight:700;color:var(--accent);line-height:1.1}
  .gcard .gl{font-size:.72rem;color:var(--muted);margin-top:6px;text-transform:uppercase;letter-spacing:.04em}
  .hwrap{overflow-x:auto}
  .hmonths{display:flex;margin-bottom:4px}
  .hmonth{width:13px;font-size:.62rem;color:var(--muted);white-space:nowrap;flex:none}
  .hrows{display:flex;gap:2px}
  .hcol{display:flex;flex-direction:column;gap:2px}
  .hcell{width:11px;height:11px;border-radius:2px}
  .hlegend{display:flex;align-items:center;gap:6px;margin-top:12px;font-size:.72rem;color:var(--muted)}
  .hlegend .hcell{display:inline-block}
  .ranges{display:flex;gap:3px;background:#f0efe9;border-radius:16px;padding:3px}
  .ranges button{font-family:inherit;font-size:.72rem;border:none;background:none;color:var(--muted);
    padding:3px 10px;border-radius:14px;cursor:pointer}
  .ranges button.on{background:#fff;color:var(--text);box-shadow:0 1px 3px rgba(0,0,0,.1);font-weight:500}
  /* theme-adaptive surfaces (variable-driven, work in both light and dark) */
  .card,.stat,.gcard{box-shadow:0 1px 3px var(--shadow);border:1px solid var(--border)}
  .search input{background:var(--card2);color:var(--text);border-color:var(--border)}
  .tag,.msg .bubble code,.msg .bubble pre,.modal .md code,.modal .md pre{background:var(--card2)}
  .mode,.ranges{background:var(--card2)}
  .mode button.on,.ranges button.on{background:var(--pill);color:var(--text);box-shadow:0 1px 3px var(--shadow)}
  .modal{background:var(--card)}
  .detail{color:var(--detail)}
  .item.session:hover{background:var(--hover)}
  .themebtn{border:1px solid var(--border);background:var(--card2);color:var(--text);cursor:pointer;
    font-size:1rem;line-height:1;border-radius:20px;padding:7px 11px;user-select:none}
  .themebtn:hover{border-color:var(--accent)}
  ::-webkit-scrollbar{width:10px;height:10px}
  ::-webkit-scrollbar-thumb{background:var(--border);border-radius:5px}
  ::-webkit-scrollbar-track{background:transparent}
  /* Ask-mode split: dashboard widgets left, chat right */
  #chat{display:none}
  body.ask #main{display:grid;grid-template-columns:1.35fr 1fr;gap:20px;align-items:start}
  body.ask #chat{display:flex;flex-direction:column;position:sticky;top:70px;max-height:calc(100vh - 90px)}
  body.ask #chat #chatlog{flex:1;overflow-y:auto;min-height:220px}
  @media(max-width:900px){body.ask #main{grid-template-columns:1fr}
    body.ask #chat{position:static;max-height:none}}
  /* Graph mode — Obsidian-style force-directed memory graph */
  #graphwrap{display:none}
  body.graph #dash,body.graph #chat{display:none}
  body.graph #graphwrap{display:block;position:relative}
  #gtoolbar{display:flex;gap:16px;align-items:center;flex-wrap:wrap;margin-bottom:12px;font-size:13px;color:var(--muted)}
  #gtoolbar label{display:flex;gap:5px;align-items:center;cursor:pointer;user-select:none}
  #gtoolbar .gdot{width:10px;height:10px;border-radius:50%;display:inline-block}
  #gcount{color:var(--muted)}
  #gsearch{margin-left:auto;background:var(--card2);border:1px solid var(--border);border-radius:8px;padding:7px 12px;color:var(--text);font-size:13px;min-width:180px}
  #graphview{height:calc(100vh - 160px);background:var(--card);border-radius:14px;border:1px solid var(--border);overflow:hidden}
  .gpanel{position:absolute;right:22px;top:130px;width:300px;max-height:62vh;overflow:auto;background:var(--card);border:1px solid var(--border);border-radius:12px;padding:16px;font-size:13px;display:none;box-shadow:0 6px 22px var(--shadow);z-index:5}
  .gpanel.on{display:block}
  .gpanel h3{margin:0 0 4px;font-size:15px;color:var(--text);word-break:break-word}
  .gpanel .gtype{font-size:11px;text-transform:uppercase;letter-spacing:.05em;color:var(--muted);margin-bottom:10px}
  .gpanel .gobs{margin:0;padding-left:16px;color:var(--detail);line-height:1.5}
  .gpanel .gobs li{margin:3px 0}
</style>
<script>try{document.documentElement.dataset.theme=localStorage.getItem("kitmon-theme")||"dark"}catch(e){document.documentElement.dataset.theme="dark"}</script>
</head>
<body>
<div class="wrap">
  <header>
    <span class="dot" id="dot"></span>
    <h1>Kit Monitor</h1>
    <span class="status" id="status">connecting…</span>
    <div class="mode" id="mode">
      <button data-m="search" class="on">Search</button><button data-m="ask">Ask</button><button data-m="graph">Graph</button>
    </div>
    <div class="search"><input id="q" placeholder="Search all stores…" autocomplete="off" spellcheck="false"><span class="clr" id="clr">✕</span></div>
    <button class="themebtn" id="micbtn" title="Voice input (local Whisper)" style="display:none">🎙️</button>
    <button class="themebtn" id="themebtn" title="Toggle light/dark">🌙</button>
  </header>

  <div id="main">
  <div id="dash">

  <div class="glance" id="glance">
    <div class="gcard"><div class="gn" id="g-today">–</div><div class="gl">Today's Sessions</div></div>
    <div class="gcard"><div class="gn" id="g-streak">–</div><div class="gl">Current Streak</div></div>
    <div class="gcard"><div class="gn" id="g-disc">–</div><div class="gl" id="g-disc-lbl">Discernment Avg (last 30)</div></div>
    <div class="gcard"><div class="gn" id="g-health">–</div><div class="gl" id="g-health-lbl">Indexing</div></div>
  </div>

  <div class="strip" id="strip"></div>

  <div class="card"><h2>Session Activity (last 52 weeks)</h2>
    <div class="hwrap"><div class="hmonths" id="hmonths"></div><div class="hrows" id="hrows"></div>
      <div class="hlegend"><span>Less</span>
        <span class="hcell" style="background:#e5e4e0"></span><span class="hcell" style="background:#f5c4b4"></span>
        <span class="hcell" style="background:#eda98a"></span><span class="hcell" style="background:#d97757"></span>
        <span>More</span></div></div>
  </div>

  <div class="two-col">
    <div class="card">
      <div class="rhead"><h2>Discernment Trend</h2>
        <div class="ranges" id="tranges"><button data-n="30" class="on">30</button><button data-n="100">100</button><button data-n="300">300</button><button data-n="all">All</button></div>
      </div>
      <div class="chart-container"><canvas id="trend"></canvas></div>
    </div>
    <div class="card">
      <h2>Discernment by Model</h2>
      <div style="overflow-x:auto;-webkit-overflow-scrolling:touch">
      <table id="modelTable" style="min-width:520px;width:100%;border-collapse:collapse;font-size:13px">
        <thead><tr style="text-align:right;color:#8a8780">
          <th style="text-align:left;padding:4px 6px">Model</th>
          <th style="padding:4px 6px">Comp</th><th style="padding:4px 6px">Prod</th>
          <th style="padding:4px 6px">Proc</th><th style="padding:4px 6px">Perf</th>
          <th style="padding:4px 6px">Retry%</th><th style="padding:4px 6px">n</th>
        </tr></thead>
        <tbody id="modelRows"><tr><td colspan="7" style="padding:6px;color:#8a8780">No data in range.</td></tr></tbody>
      </table>
      </div>
    </div>
    <div class="card"><h2>Records per Store</h2><div class="chart-container"><canvas id="bars"></canvas></div></div>
  </div>

  <div class="card">
    <div class="rhead"><h2>💸 Spend<span id="spendTotal" style="font-weight:400;color:#8a8780"></span></h2>
      <div class="ranges" id="spendRanges"><button data-month="cur" class="on">This month</button><button data-month="all">All</button></div>
    </div>
    <div style="color:#8a8780;font-size:12px;margin:2px 0 8px">Interactive sessions vs kit hook calls, per model. $ are list-price estimates (hook rows use CLI-reported cost); token counts are exact.</div>
    <div style="overflow-x:auto;-webkit-overflow-scrolling:touch">
    <table id="spendTable" style="min-width:600px;width:100%;border-collapse:collapse;font-size:13px">
      <thead><tr style="text-align:right;color:#8a8780">
        <th style="text-align:left;padding:4px 6px">Model</th>
        <th style="padding:4px 6px">Source</th><th style="padding:4px 6px">Calls</th>
        <th style="padding:4px 6px">Input</th><th style="padding:4px 6px">Output</th>
        <th style="padding:4px 6px">Cache rd</th><th style="padding:4px 6px">Est $</th>
      </tr></thead>
      <tbody id="spendRows"><tr><td colspan="7" style="padding:6px;color:#8a8780">Loading…</td></tr></tbody>
    </table>
    </div>
  </div>

  <div class="card" id="results">
    <div class="rhead"><h2 id="rtitle">Search</h2><span class="link" id="rclose">← back to live feed</span></div>
    <div id="rlist"></div>
  </div>

  <div class="card" id="feedcard">
    <h2>Live Writes</h2>
    <div id="feed"><div class="empty" id="empty">Waiting for writes… new writes to any store appear here in real time.</div></div>
  </div>
  </div><!-- /#dash -->

  <div id="graphwrap">
    <div id="gtoolbar">
      <span id="gcount"></span>
      <label><span class="gdot" style="background:#d97757"></span><input type="checkbox" class="gfilter" data-t="session" checked> Sessions</label>
      <label><span class="gdot" style="background:#5b9bd5"></span><input type="checkbox" class="gfilter" data-t="topic" checked> Topics</label>
      <label><span class="gdot" style="background:#e0a15e"></span><input type="checkbox" class="gfilter" data-t="insight" checked> Insights</label>
      <label><span class="gdot" style="background:#a48ad4"></span><input type="checkbox" class="gfilter" data-t="project" checked> Projects</label>
      <input id="gsearch" placeholder="focus a node…" autocomplete="off" spellcheck="false">
    </div>
    <div id="graphview"></div>
    <div class="gpanel" id="gpanel"></div>
  </div>

  <div class="card" id="chat">
    <div class="rhead"><h2>Ask your stores</h2><span class="link" id="chatclear">clear</span></div>
    <div id="chatlog"><div class="empty">Ask a question about your scratchpad, knowledge, sessions, mental models, contracts or discernment scores. Answers are grounded in matching records.</div></div>
  </div>
  </div><!-- /#main -->
</div>
<div class="overlay" id="overlay"><div class="modal"><span class="mclose" id="mclose">✕</span><div class="md" id="mbody"></div></div></div>
<script>
let GRID="#34322d", curRange="30";
function themeCharts(){
  const cs=getComputedStyle(document.documentElement);
  GRID=(cs.getPropertyValue('--grid').trim())||GRID;
  if(window.Chart){ Chart.defaults.color=cs.getPropertyValue('--muted').trim(); Chart.defaults.borderColor=GRID; }
}
function applyTheme(t){
  document.documentElement.dataset.theme=t;
  try{ localStorage.setItem('kitmon-theme',t); }catch(e){}
  const b=document.getElementById('themebtn'); if(b) b.textContent=(t==='dark')?'☀️':'🌙';
  themeCharts();
  if(window._lastStores) buildBars(window._lastStores);   // rebuild so baked-in chart colors follow the theme
  if(trendChart) setRange(curRange);
}
const PALETTE=["#d97757","#6a9bcc","#788c5d","#8a6fae","#4a9d8e","#c99a3f","#c2705a","#b0aea5"];
const HIDE_TAGS=new Set(["composite","product","process","performance"]);  // shown in detail / chart already
const colors={}, counts={}, labels={}, filter=new Set();
let order=[], feed, strip, empty, barChart=null, trendChart=null, trendN=0, discComp=[];
const FEED_MAX=300; let trendMax=30;  // trendMax = live rolling window; follows the selected range

const esc=s=>(s==null?"":String(s)).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const num=v=>(typeof v==="number"?v:(v==null||v===""?null:(isNaN(+v)?null:+v)));
const md2html=s=>window.marked?marked.parse(String(s||"")):"<pre>"+esc(s)+"</pre>";
function color(k){ if(!(k in colors)){colors[k]=PALETTE[order.length%PALETTE.length];order.push(k);} return colors[k]; }

function itemHTML(e,isNew){
  const c=color(e.store), lbl=labels[e.store]||e.store, isSession=e.store==="sessions";
  let tags="";
  if(e.extra) tags=Object.entries(e.extra)
    .filter(([k,v])=>v!=null&&v!==""&&!HIDE_TAGS.has(k))
    .map(([k,v])=>`<span class="tag">${esc(k)}: ${esc(v)}</span>`).join("");
  const bodyHTML=isSession
    ? `<div class="hint">▶ click to open session replay</div>`
    : (e.detail?`<div class="detail">${esc(e.detail)}</div>`:"");
  return `<div class="item ${isNew?"new":""} ${isSession?"session":""}" data-store="${esc(e.store)}"
    ${isSession?`data-file="${esc(e.detail)}"`:""} style="border-left-color:${c}">
    <div class="row"><div><span class="badge" style="background:${c}22;color:${c}">${esc(lbl)}</span>
    <span class="title">${esc(e.title)||"(untitled)"}</span></div><time>${esc(e.ts)}</time></div>
    ${bodyHTML}
    ${tags?`<div class="tags">${tags}</div>`:""}</div>`;
}

function applyFilter(){
  document.querySelectorAll("#feed .item").forEach(el=>{
    el.style.display=(filter.size===0||filter.has(el.dataset.store))?"":"none";
  });
}

function renderStrip(stores){
  strip.innerHTML="";
  stores.forEach(s=>{
    counts[s.key]=s.count; labels[s.key]=s.label; color(s.key);
    const c=colors[s.key];
    const el=document.createElement("div");
    el.className="stat"; el.dataset.key=s.key;
    el.innerHTML=`<div class="lbl"><span class="swatch" style="background:${c}"></span>${esc(s.label)}</div>
      <div class="n" id="n-${esc(s.key)}">${s.count}</div>`;
    el.onclick=()=>{ filter.has(s.key)?filter.delete(s.key):filter.add(s.key);
      document.querySelectorAll(".stat").forEach(x=>x.classList.toggle("off",filter.size>0&&!filter.has(x.dataset.key)));
      applyFilter(); };
    strip.appendChild(el);
  });
}

function prepend(e,isNew){
  if(empty){empty.remove();empty=null;}
  feed.insertAdjacentHTML("afterbegin",itemHTML(e,isNew));
  while(feed.children.length>FEED_MAX) feed.lastElementChild.remove();
  applyFilter();
}

function bump(store){
  counts[store]=(counts[store]||0)+1;
  const n=document.getElementById("n-"+store); if(n)n.textContent=counts[store];
  if(barChart){ const i=barChart.data.labels.indexOf(labels[store]||store);
    if(i>=0){ barChart.data.datasets[0].data[i]=counts[store]; barChart.update("none"); } }
}

function buildBars(stores){
  window._lastStores=stores;
  if(barChart){ barChart.destroy(); barChart=null; }
  if(!window.Chart) return;
  barChart=new Chart(document.getElementById("bars"),{type:"bar",
    data:{labels:stores.map(s=>s.label),
      datasets:[{data:stores.map(s=>s.count),backgroundColor:stores.map(s=>colors[s.key]+"cc"),borderRadius:5}]},
    options:{indexAxis:"y",responsive:true,maintainAspectRatio:false,
      plugins:{legend:{display:false}},
      scales:{x:{beginAtZero:true,grid:{color:GRID},ticks:{precision:0,font:{family:"'Poppins',sans-serif"}}},
              y:{grid:{display:false},ticks:{font:{family:"'Poppins',sans-serif",size:11}}}}}});
}

const trendDS=(label,data,c)=>({label,data,borderColor:c,backgroundColor:c+"20",tension:.3,fill:false,pointRadius:2,pointHoverRadius:5,spanGaps:true});
function buildTrend(events){
  if(!window.Chart) return;
  trendN=0; if(trendChart){ trendChart.destroy(); trendChart=null; }   // rebuildable on range change
  const chron=(events||[]).slice().reverse();  // snapshot is newest-first
  const labs=[],prod=[],proc=[],perf=[];
  chron.forEach(e=>{const x=e.extra||{}; trendN++; labs.push("#"+trendN);
    prod.push(num(x.product)); proc.push(num(x.process)); perf.push(num(x.performance));});
  trendChart=new Chart(document.getElementById("trend"),{type:"line",
    data:{labels:labs,datasets:[
      trendDS("Product",prod,"#d97757"),trendDS("Process",proc,"#6a9bcc"),trendDS("Performance",perf,"#788c5d"),
      {label:"Threshold",data:labs.map(()=>6.5),borderColor:"#b0aea5",borderDash:[5,5],pointRadius:0,fill:false}]},
    options:{responsive:true,maintainAspectRatio:false,
      plugins:{legend:{position:"top",labels:{usePointStyle:true,padding:14,font:{family:"'Poppins',sans-serif",size:11}}}},
      scales:{y:{min:0,max:10,grid:{color:GRID},ticks:{font:{family:"'Poppins',sans-serif"}}},
              x:{grid:{display:false},ticks:{font:{family:"'Poppins',sans-serif"}}}}}});
}

function pushTrend(e){
  if(!trendChart) return;
  const x=e.extra||{}; trendN++;
  const d=trendChart.data;
  d.labels.push("#"+trendN);
  d.datasets[0].data.push(num(x.product)); d.datasets[1].data.push(num(x.process));
  d.datasets[2].data.push(num(x.performance)); d.datasets[3].data.push(6.5);
  while(d.labels.length>trendMax){ d.labels.shift(); d.datasets.forEach(s=>s.data.shift()); }
  trendChart.update("none");
}

function applyTrend(events,isAll){
  buildTrend(events);   // rebuilds chart from the fetched window
  discComp=(events||[]).map(e=>num((e.extra||{}).composite)).filter(x=>x!=null).reverse();
  trendMax=isAll?100000:events.length;
  updateDiscAvg();
  $("g-disc-lbl").textContent=`Discernment Avg (${isAll?"all":"last"} ${discComp.length})`;
  buildModelTable(events);
}
function buildModelTable(events){
  const by={};
  (events||[]).forEach(e=>{
    const x=e.extra||{}, m=x.model||"unknown";
    (by[m]=by[m]||[]).push(x);
  });
  const avg=a=>a.length?a.reduce((s,v)=>s+v,0)/a.length:null;
  const col=(rows,k)=>avg(rows.map(r=>num(r[k])).filter(v=>v!=null));
  const fmt=v=>v==null?"–":v.toFixed(1);
  const rows=Object.entries(by).map(([m,rs])=>{
    const comps=rs.map(r=>num(r.composite)).filter(v=>v!=null);
    const retry=comps.length?Math.round(comps.filter(c=>c<6.5).length/comps.length*100):0;
    return {isC:m.startsWith("claude-"),m,comp:avg(comps),
            prod:col(rs,"product"),proc:col(rs,"process"),perf:col(rs,"performance"),retry,n:rs.length};
  }).sort((a,b)=>(a.isC-b.isC)||((b.comp||0)-(a.comp||0)));  // local first, Claude baseline last
  const html=rows.map(r=>{
    const tag=r.isC?' <span style="color:#8a8780">← baseline</span>':"";
    return `<tr style="text-align:right;border-top:1px solid #2a2a28">
      <td style="text-align:left;padding:4px 6px">${r.m}${tag}</td>
      <td style="padding:4px 6px">${fmt(r.comp)}</td><td style="padding:4px 6px">${fmt(r.prod)}</td>
      <td style="padding:4px 6px">${fmt(r.proc)}</td><td style="padding:4px 6px">${fmt(r.perf)}</td>
      <td style="padding:4px 6px">${r.retry}%</td><td style="padding:4px 6px">${r.n}</td></tr>`;
  }).join("");
  $("modelRows").innerHTML=html||'<tr><td colspan="7" style="padding:6px;color:#8a8780">No data in range.</td></tr>';
}
function setRange(dataN){
  curRange=dataN;
  const isAll=dataN==="all", n=isAll?100000:+dataN;
  document.querySelectorAll("#tranges button").forEach(b=>b.classList.toggle("on",b.dataset.n===dataN));
  fetch("/api/discernment?limit="+n).then(r=>r.json()).then(d=>applyTrend(d.events,isAll)).catch(()=>{});
}

const MON=["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
const isoLocal=d=>d.getFullYear()+"-"+String(d.getMonth()+1).padStart(2,"0")+"-"+String(d.getDate()).padStart(2,"0");
const hcolor=n=>n>=3?"#d97757":n===2?"#eda98a":n===1?"#f5c4b4":"#e5e4e0";
function renderHeatmap(byDay,todayIso){
  const WEEKS=53, today=new Date(todayIso+"T00:00:00");
  const end=new Date(today); end.setDate(end.getDate()+(6-end.getDay()));   // Saturday of this week
  const start=new Date(end); start.setDate(start.getDate()-(WEEKS*7-1)-start.getDay());  // back to a Sunday
  let months="",rows="",d=new Date(start),lastM=-1;
  for(let w=0;w<WEEKS;w++){
    const m=d.getMonth();
    months+=`<div class="hmonth">${m!==lastM?MON[m]:""}</div>`; lastM=m;
    let col="";
    for(let dow=0;dow<7;dow++){
      const iso=isoLocal(d), n=byDay[iso]||0, future=d>today;
      col+=`<div class="hcell" style="background:${future?"transparent":hcolor(n)}" title="${iso} — ${n} session${n===1?"":"s"}"></div>`;
      d.setDate(d.getDate()+1);
    }
    rows+=`<div class="hcol">${col}</div>`;
  }
  $("hmonths").innerHTML=months; $("hrows").innerHTML=rows;
}
function streakFrom(byDay,todayIso){
  let d=new Date(todayIso+"T00:00:00");
  // Grace for "today isn't done yet": if there's no session today, start from
  // yesterday so an active streak isn't shown as 0 mid-day.
  if(!((byDay[isoLocal(d)]||0)>0)) d.setDate(d.getDate()-1);
  let s=0;
  while((byDay[isoLocal(d)]||0)>0){ s++; d.setDate(d.getDate()-1); }
  return s;
}
function fmtAge(h){
  if(h==null) return "—";
  if(h<1) return Math.max(1,Math.round(h*60))+"m";
  if(h<48) return Math.round(h)+"h";
  return Math.round(h/24)+"d";
}
function updateDiscAvg(){
  $("g-disc").textContent=discComp.length?(discComp.reduce((a,b)=>a+b,0)/discComp.length).toFixed(1):"—";
}
function loadActivity(){
  fetch("/api/activity").then(r=>r.json()).then(a=>{
    const by=a.sessions_by_day||{}, today=a.today;
    renderHeatmap(by,today);
    $("g-today").textContent=by[today]||0;
    const st=streakFrom(by,today); $("g-streak").textContent=st+(st===1?" day":" days");
    const h=a.health||{};
    if((h.unindexed_replays||0)>0){
      $("g-health").textContent=h.unindexed_replays;
      $("g-health-lbl").textContent="Replays not indexed";
    }else{
      $("g-health").textContent=fmtAge(h.age_hours);
      $("g-health-lbl").textContent="Last indexed";
    }
  }).catch(()=>{});
}

let spendMonth="cur";
const fmtUsd=v=>"$"+(v||0).toLocaleString(undefined,{minimumFractionDigits:2,maximumFractionDigits:2});
const fmtInt=v=>(v||0).toLocaleString();
function loadSpend(){
  const qs=spendMonth==="all"?"?month=all":"";
  fetch("/api/spend"+qs).then(r=>r.json()).then(d=>{
    if(d.error){ $("spendRows").innerHTML='<tr><td colspan="7" style="padding:6px;color:#8a8780">'+d.error+'</td></tr>'; $("spendTotal").textContent=""; return; }
    const line=(r,src)=>`<tr style="text-align:right;border-top:1px solid #2a2a28">
      <td style="text-align:left;padding:4px 6px">${r.key}</td>
      <td style="padding:4px 6px">${src}</td><td style="padding:4px 6px">${fmtInt(r.calls)}</td>
      <td style="padding:4px 6px">${fmtInt(r.input)}</td><td style="padding:4px 6px">${fmtInt(r.output)}</td>
      <td style="padding:4px 6px">${fmtInt(r.cache_read)}</td><td style="padding:4px 6px">${fmtUsd(r.cost)}</td></tr>`;
    const rows=[...(d.interactive||[]).map(r=>line(r,"session")),...(d.hook||[]).map(r=>line(r,"hook"))];
    $("spendRows").innerHTML=rows.join("")||'<tr><td colspan="7" style="padding:6px;color:#8a8780">No data.</td></tr>';
    const tot=(d.interactive_total||0)+(d.hook_total||0);
    $("spendTotal").textContent=" · "+d.month+" · "+fmtUsd(tot)+" (sessions "+fmtUsd(d.interactive_total)+" + hooks "+fmtUsd(d.hook_total)+")";
  }).catch(()=>{ $("spendRows").innerHTML='<tr><td colspan="7" style="padding:6px;color:#8a8780">fetch failed</td></tr>'; });
}
function setSpendMonth(m){ spendMonth=m; document.querySelectorAll("#spendRanges button").forEach(b=>b.classList.toggle("on",b.dataset.month===m)); loadSpend(); }

let searchTimer=null, mode="search", chatLog=[];
const $=id=>document.getElementById(id);
const CHAT_PLACEHOLDER=`<div class="empty">Ask a question about your scratchpad, knowledge, sessions, mental models, contracts or discernment scores. Answers are grounded in matching records.</div>`;

function show(which){  // dash-column content: "feed" | "results" (chat is driven by body.ask)
  $("feedcard").style.display=which==="feed"?"":"none";
  $("results").style.display=which==="results"?"":"none";
}

function setMode(m){
  mode=m;
  document.body.classList.toggle("ask", m==="ask");   // split layout: widgets left, chat right
  document.body.classList.toggle("graph", m==="graph");
  document.querySelectorAll("#mode button").forEach(b=>b.classList.toggle("on",b.dataset.m===m));
  const qi=$("q"); qi.value=""; $("clr").style.display="none";
  qi.placeholder = m==="ask" ? "Ask about your stores… (Enter, or 🎙️)" : "Search all stores…";
  $("micbtn").style.display = m==="ask" ? "" : "none";
  document.querySelector(".search").style.display = m==="graph" ? "none" : "";   // graph has its own focus box
  if(m==="graph"){ initGraph(); return; }
  show("feed");   // dashboard stays visible in the left column in both modes
  qi.focus();
}

// ── Memory graph (Obsidian-style force-directed view) ────────────────────────
const G_TYPE_COLOR={session:"#d97757",topic:"#5b9bd5",insight:"#e0a15e",project:"#a48ad4"};
const gTypeColor=t=>G_TYPE_COLOR[t]||"#8a8780";
const gEsc=s=>String(s).replace(/[&<>]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;"}[c]));
let GRAPH=null, gData=null, gAdj={}, gSel=null, gInited=false;

function gNeighbor(id){ return gSel && gAdj[gSel] && gAdj[gSel].has(id); }
function gRefresh(){ if(GRAPH){ GRAPH.nodeColor(GRAPH.nodeColor()).linkColor(GRAPH.linkColor()).linkWidth(GRAPH.linkWidth()); } }

function gFocus(n){
  gSel=n.id; gRefresh();
  const nb=gAdj[n.id]?gAdj[n.id].size:0;
  const obs=(n.obs&&n.obs.length)?`<ul class="gobs">${n.obs.map(o=>`<li>${gEsc(o)}</li>`).join("")}</ul>`:"";
  $("gpanel").innerHTML=`<h3>${gEsc(n.label)}</h3><div class="gtype">${gEsc(n.type)} · ${nb} connections</div>${obs}`;
  $("gpanel").classList.add("on");
  if(GRAPH){ GRAPH.centerAt(n.x,n.y,600); GRAPH.zoom(2.4,600); }
}
function gSearchFocus(q){
  q=(q||"").trim().toLowerCase(); if(!q||!gData) return;
  const n=gData.nodes.find(x=>x.label.toLowerCase().includes(q));
  if(n) gFocus(n);
}
function applyGraphFilter(){
  if(!GRAPH||!gData) return;
  const on=new Set([...document.querySelectorAll(".gfilter:checked")].map(c=>c.dataset.t));
  const nodes=gData.nodes.filter(n=>on.has(n.type));
  const ids=new Set(nodes.map(n=>n.id));
  const nid=e=>typeof e==="object"?e.id:e;
  const links=gData.links.filter(l=>ids.has(nid(l.source))&&ids.has(nid(l.target)));
  GRAPH.graphData({nodes,links});
}
function initGraph(){
  const el=$("graphview");
  if(gInited){ if(GRAPH) GRAPH.width(el.clientWidth).height(el.clientHeight); return; }
  gInited=true;
  fetch("/api/graph").then(r=>r.json()).then(d=>{
    gData=d;
    const deg={}; gAdj={};
    d.links.forEach(l=>{
      deg[l.source]=(deg[l.source]||0)+1; deg[l.target]=(deg[l.target]||0)+1;
      (gAdj[l.source]=gAdj[l.source]||new Set()).add(l.target);
      (gAdj[l.target]=gAdj[l.target]||new Set()).add(l.source);
    });
    d.nodes.forEach(n=>n.degree=deg[n.id]||0);
    GRAPH=ForceGraph()(el)
      .width(el.clientWidth).height(el.clientHeight)
      .backgroundColor("rgba(0,0,0,0)")
      .nodeId("id").nodeLabel(n=>n.label)
      .nodeVal(n=>1+Math.min(n.degree,25)).nodeRelSize(3)
      .nodeColor(n=> gSel ? ((n.id===gSel||gNeighbor(n.id))?gTypeColor(n.type):"rgba(140,135,128,.15)") : gTypeColor(n.type))
      .linkColor(l=> gSel ? ((l.source.id===gSel||l.target.id===gSel)?"#d97757":"rgba(140,135,128,.05)") : "rgba(140,135,128,.22)")
      .linkWidth(l=> (gSel && (l.source.id===gSel||l.target.id===gSel))?2:1)
      .onNodeClick(n=>gFocus(n))
      .onBackgroundClick(()=>{ gSel=null; $("gpanel").classList.remove("on"); gRefresh(); });
    applyGraphFilter();
    $("gcount").textContent=`${d.nodes.length} nodes · ${d.links.length} links`;
    document.querySelectorAll(".gfilter").forEach(c=>c.addEventListener("change",applyGraphFilter));
    $("gsearch").addEventListener("keydown",ev=>{ if(ev.key==="Enter") gSearchFocus(ev.target.value); });
  }).catch(()=>{ $("gcount").textContent="graph unavailable — run scripts/memory_graph_dump.py"; });
}

let mediaRec=null, mediaChunks=[], micOn=false;
async function toggleMic(){
  const btn=$("micbtn"), qi=$("q");
  if(micOn){ if(mediaRec) mediaRec.stop(); return; }
  try{
    const stream=await navigator.mediaDevices.getUserMedia({audio:true});
    mediaChunks=[]; mediaRec=new MediaRecorder(stream);
    mediaRec.ondataavailable=e=>{ if(e.data.size) mediaChunks.push(e.data); };
    mediaRec.onstop=async()=>{
      micOn=false; btn.textContent="🎙️"; btn.style.color="";
      stream.getTracks().forEach(t=>t.stop());
      const blob=new Blob(mediaChunks,{type:"audio/webm"});
      if(!blob.size) return;
      const prev=qi.placeholder; qi.placeholder="transcribing…";
      try{
        const r=await fetch("/api/transcribe",{method:"POST",headers:{"Content-Type":"audio/webm"},body:blob});
        const d=await r.json(); qi.placeholder=prev;
        if(d.text){ qi.value=d.text; if(mode==="ask") doAsk(d.text); }
        else qi.placeholder=d.error||"transcribe failed";
      }catch(e){ qi.placeholder="transcribe error"; }
    };
    mediaRec.start(); micOn=true; btn.textContent="⏹"; btn.style.color="var(--accent)";
  }catch(e){ qi.placeholder="mic unavailable — allow mic access"; }
}

function doSearch(raw){
  const q=raw.trim();
  $("clr").style.display=q?"block":"none";
  if(!q){ show("feed"); return; }
  fetch("/api/search?q="+encodeURIComponent(q)).then(r=>r.json()).then(d=>{
    const n=d.results.length;
    $("rtitle").textContent=`Search: “${d.query}” — ${n} result${n===1?"":"s"}`;
    $("rlist").innerHTML = n ? d.results.map(e=>itemHTML(e,false)).join("")
      : `<div class="empty">No matches across any store.</div>`;
    show("results");
  }).catch(()=>{});
}

function addMsg(role,html,used){
  if(chatLog.length===0) $("chatlog").innerHTML="";
  const u=used&&used.length?`<div class="used">grounded in: ${used.map(esc).join(", ")}</div>`:"";
  $("chatlog").insertAdjacentHTML("beforeend",
    `<div class="msg ${role==="user"?"user":"bot"}"><div class="who">${role==="user"?"You":"Claude"}</div><div class="bubble">${html}</div>${u}</div>`);
}
function doAsk(raw){
  const q=raw.trim(); if(!q) return;
  const hist=chatLog.slice();
  addMsg("user",esc(q)); chatLog.push({role:"user",content:q}); $("q").value="";
  const think=document.createElement("div");
  think.className="msg bot"; think.innerHTML=`<div class="who">Claude</div><div class="bubble"><span class="dots"><span></span><span></span><span></span></span></div>`;
  $("chatlog").appendChild(think);
  fetch("/api/ask",{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({question:q,history:hist})}).then(r=>r.json()).then(d=>{
    think.remove(); const a=d.answer||"(no answer)";
    addMsg("bot",md2html(a),d.used); chatLog.push({role:"assistant",content:a});
  }).catch(e=>{think.remove();addMsg("bot",esc("Ask failed: "+e));});
}

function openReplay(file){
  $("mbody").innerHTML="<p>Loading…</p>"; $("overlay").classList.add("on");
  fetch("/api/replay?file="+encodeURIComponent(file)).then(r=>r.json()).then(d=>{
    $("mbody").innerHTML = d.found ? md2html(d.markdown)
      : `<p>No replay found for <code>${esc(d.file)}</code>.</p>`;
  }).catch(e=>{$("mbody").innerHTML="<p>"+esc("Failed: "+e)+"</p>";});
}
const closeModal=()=>$("overlay").classList.remove("on");

async function init(){
  feed=$("feed"); strip=$("strip"); empty=$("empty");
  applyTheme(localStorage.getItem("kitmon-theme")||"dark");
  $("themebtn").onclick=()=>applyTheme(document.documentElement.dataset.theme==="dark"?"light":"dark");
  try{
    const snap=await (await fetch("/api/snapshot")).json();
    snap.stores.forEach(s=>color(s.key));
    renderStrip(snap.stores);
    buildBars(snap.stores);
    setRange("30");     // seeds the trend chart + discernment avg
    loadActivity();     // heatmap + today/streak glance cards
    loadSpend();        // per-model spend: interactive sessions vs kit hooks
    const all=[];
    snap.stores.forEach(s=>(snap.events[s.key]||[]).forEach(e=>all.push(e)));
    all.sort((a,b)=>String(a.ts).localeCompare(String(b.ts)));  // oldest→newest
    all.forEach(e=>prepend(e,false));                            // prepend → newest on top
  }catch(err){ $("status").textContent="snapshot failed: "+err; }

  const qi=$("q");
  qi.addEventListener("input",()=>{ if(mode!=="search") return;
    clearTimeout(searchTimer); searchTimer=setTimeout(()=>doSearch(qi.value),220); });
  qi.addEventListener("keydown",ev=>{ if(mode==="ask"&&ev.key==="Enter"){ev.preventDefault();doAsk(qi.value);} });
  $("clr").onclick=()=>{qi.value="";doSearch("");qi.focus();};
  $("rclose").onclick=()=>setMode("search");
  $("chatclear").onclick=()=>{chatLog=[];$("chatlog").innerHTML=CHAT_PLACEHOLDER;};
  $("micbtn").onclick=toggleMic;
  document.querySelectorAll("#mode button").forEach(b=>b.onclick=()=>setMode(b.dataset.m));

  document.addEventListener("click",ev=>{
    const it=ev.target.closest(".item.session"); if(it&&it.dataset.file) openReplay(it.dataset.file);
  });
  $("mclose").onclick=closeModal;
  $("overlay").onclick=ev=>{ if(ev.target===$("overlay")) closeModal(); };
  document.addEventListener("keydown",ev=>{ if(ev.key==="Escape") closeModal(); });
  document.querySelectorAll("#tranges button").forEach(b=>b.onclick=()=>setRange(b.dataset.n));
  document.querySelectorAll("#spendRanges button").forEach(b=>b.onclick=()=>setSpendMonth(b.dataset.month));

  connect();
}

function connect(){
  const es=new EventSource("/api/stream");
  const dot=document.getElementById("dot"), status=document.getElementById("status");
  es.onopen=()=>{dot.classList.add("on");status.textContent="live";};
  es.onerror=()=>{dot.classList.remove("on");status.textContent="reconnecting…";};
  es.addEventListener("write",ev=>{
    const e=JSON.parse(ev.data);
    prepend(e,true); bump(e.store);
    if(e.store==="discernment"){ pushTrend(e);
      const c=num((e.extra||{}).composite);
      if(c!=null){ discComp.push(c); if(discComp.length>trendMax) discComp.shift(); updateDiscAvg(); } }
  });
}
init();
</script></body></html>
"""


def main():
    cfg = load_config()
    port = int(cfg.get("port", 8787))
    stores = monitor_stores.build_stores(cfg)
    broker = Broker()
    cursors = {s.key: s.initial_cursor() for s in stores}
    stop = threading.Event()
    threading.Thread(target=poller, args=(stores, cursors, broker, stop), daemon=True).start()

    Handler.stores = stores
    Handler.broker = broker
    Handler.replay_dir = CLAUDE_HOME / REPLAY_SUBDIR
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"[monitor] http://127.0.0.1:{port} — watching {len(stores)} stores", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        stop.set()


if __name__ == "__main__":
    main()
