"""HTTP server: eval hooks, customer chat, ops console, webhook, background jobs."""
import base64, hmac, json, os, threading, time, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import agent, nlu
from tms import TMSError, find

HERE = os.path.dirname(os.path.abspath(__file__))
_startlock = threading.Lock()

def env_tms():
    return agent.make_tms(os.environ["TMS_API_KEY"])

def start_once(ndr):
    key = os.environ["TMS_API_KEY"]
    nid = ndr.get("ndr_id", ndr["awb"])
    with _startlock:
        if not any(c["ndr_id"] == nid and c["key"] == key for c in agent.every()):
            return agent.start(ndr, key)[0]

def public(c):
    return {k: v for k, v in c.items() if k not in ("key", "who")}

class H(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass   # URLs carry conversation ids; keep them out of logs

    def out(self, data, code=200, ctype="application/json", extra=()):
        raw = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
        self.send_response(code)
        for k, v in (("Content-Type", ctype + "; charset=utf-8"), ("Content-Length", str(len(raw))), *extra):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def authed(self):
        pw = os.getenv("OPS_PASSWORD", "")
        want = "Basic " + base64.b64encode(f"ops:{pw}".encode()).decode()
        if pw and hmac.compare_digest(self.headers.get("Authorization", "").encode(), want.encode()):
            return True
        self.out({"error": "login required"}, 401, extra=[("WWW-Authenticate", 'Basic realm="ops"')])

    def page(self, name):
        with open(os.path.join(HERE, name), "rb") as f:
            self.out(f.read(), ctype="text/html")

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        parts = url.path.strip("/").split("/")
        if url.path == "/health":
            return self.out({"ok": True})
        if url.path == "/chat":
            return self.page("chat.html")
        if parts[:2] == ["api", "chat"] and len(parts) == 3:
            c = agent.load(parts[2])
            if not c:
                return self.out({"error": "not found"}, 404)
            return self.out([e for e in c["timeline"] if e["kind"] in ("agent", "customer")])
        if not self.authed():
            return
        if url.path == "/":
            return self.page("console.html")
        if url.path == "/api/ops":
            return self.out({"metrics": agent.metrics(), "conversations": [public(c) for c in
                             sorted(agent.every(), key=lambda c: -c["created"])]})
        self.out({"error": "not found"}, 404)

    def do_POST(self):
        parts = self.path.strip("/").split("/")
        try:
            size = int(self.headers.get("Content-Length") or 0)
            if size > 20000:
                return self.out({"error": "too large"}, 413)
            body = json.loads(self.rfile.read(size) or b"{}")
            if parts[:3] == ["api", "eval", "conversations"] and os.getenv("ENABLE_EVAL") == "1":
                if len(parts) == 3:
                    ndr = agent.make_tms(body["tms_api_key"]).ndr(body["awb"])
                    c, msgs = agent.start(ndr, body["tms_api_key"])
                    return self.out({"conversation_id": c["id"], "messages": [{"text": m} for m in msgs]})
                return self.reply(parts[3], body["text"])
            if parts[:2] == ["api", "chat"]:
                return self.reply(parts[2], str(body["text"])[:1000])
            if parts == ["api", "webhook"]:
                # only the AWB is trusted; details are re-read from the TMS
                start_once(env_tms().ndr(find(body, "awb")["awb"]))
                return self.out({"ok": True})
            if not self.authed():
                return
            # a JSON content type forces a CORS preflight, which blocks cross-site form posts
            if "application/json" not in self.headers.get("Content-Type", ""):
                return self.out({"error": "json only"}, 415)
            if parts == ["api", "demo"]:
                res = env_tms().call("POST", "/v1/sandbox/ndr", {"reason_code": body["reason_code"],
                                     "language": body["language"], "customer_name": "Demo User"})
                c = start_once(env_tms().ndr(find(res, "awb")["awb"]))
                return self.out({"id": c["id"] if c else None})
            if parts[:2] == ["api", "ops"]:
                with agent.locks[parts[2]]:
                    c = agent.load(parts[2])
                    if "human" in body:
                        c["human"] = bool(body["human"])
                        agent.event(c, "system", "Desk took over" if c["human"] else "Returned to agent")
                    if body.get("text"):
                        if c["state"] == "opted_out":
                            return self.out({"error": "customer opted out"}, 409)
                        c["human"] = True
                        agent.event(c, "agent", body["text"])
                    agent.save(c)
                return self.out({"ok": True})
            self.out({"error": "not found"}, 404)
        except TMSError as e:
            self.out({"error": str(e)[:200]}, 502)
        except (KeyError, IndexError, TypeError, ValueError):
            self.out({"error": "bad request"}, 400)

    def reply(self, cid, text):
        msgs = agent.receive(cid, text)
        if msgs is None:
            return self.out({"error": "not found"}, 404)
        self.out({"messages": [{"text": m} for m in msgs]})

def jobs():
    last = 0
    while True:
        try:
            agent.tick(int(os.getenv("REMINDER_SECONDS", "3600")))
            if os.getenv("TMS_API_KEY") and time.time() - last > 300:
                last = time.time()
                limit = int(os.getenv("POLL_LIMIT", "50"))
                for i, ndr in enumerate(env_tms().open_ndrs()):
                    if i >= limit:
                        break
                    start_once(ndr)
        except Exception as e:   # the loop must survive a month
            print("job error:", nlu.mask(str(e))[:200], flush=True)
        time.sleep(20)

if __name__ == "__main__":
    threading.Thread(target=jobs, daemon=True).start()
    port = int(os.getenv("PORT", "8000"))
    print("listening on", port, flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever()
