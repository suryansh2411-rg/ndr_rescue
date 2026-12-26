"""TMS client: rate limit, retries with backoff, pagination, idempotent writes."""
import collections, hashlib, json, os, threading, time, urllib.error, urllib.parse, urllib.request

BASE = os.getenv("TMS_BASE_URL", "https://em6eedf3kv.ap-south-1.awsapprunner.com").rstrip("/")
_calls, _lock = collections.defaultdict(collections.deque), threading.Lock()

class TMSError(Exception):
    def __init__(self, status, msg):
        super().__init__(f"TMS {status}: {msg}")
        self.status = status

def find(obj, *keys):
    """First dict holding all keys (the docs do not fix response shapes)."""
    if isinstance(obj, dict):
        if all(k in obj for k in keys):
            return obj
        obj = list(obj.values())
    if isinstance(obj, list):
        for v in obj:
            hit = find(v, *keys)
            if hit:
                return hit

class TMS:
    def __init__(self, key, send=None, sleep=time.sleep):
        self.key, self.send, self.sleep = key, send or self._send, sleep

    def _throttle(self):
        while True:
            with _lock:
                q, now = _calls[self.key], time.time()
                while q and now - q[0] > 60:
                    q.popleft()
                if len(q) < 28:
                    q.append(now)
                    return
                wait = 60 - (now - q[0])
            self.sleep(wait)

    def _send(self, method, path, body, headers):
        req = urllib.request.Request(BASE + path, method=method, headers=headers,
                                     data=None if body is None else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

    def call(self, method, path, body=None, idem=None):
        headers = {"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"}
        if idem:
            headers["Idempotency-Key"] = idem   # identical on every retry
        status, msg = 0, "network error"
        for attempt in range(6):
            self._throttle()
            wait = min(0.5 * 2 ** attempt, 8)
            try:
                status, h, raw = self.send(method, path, body, headers)
                if status < 300:
                    return json.loads(raw or b"{}")
                msg = raw[:200].decode(errors="replace")
                if status == 429:
                    wait = float(h.get("Retry-After") or wait)
                elif status < 500:
                    break
            except (OSError, ValueError):   # lost or garbled response
                status, msg = 0, "network error"
            if attempt < 5:
                self.sleep(wait)
        raise TMSError(status, msg)

    def write(self, ndr_id, awb, action, body):
        path = f"/v1/shipments/{urllib.parse.quote(awb)}/{action}"
        idem = hashlib.sha256(f"{ndr_id}|{path}|{json.dumps(body, sort_keys=True)}".encode()).hexdigest()
        return self.call("POST", path, body, idem)

    def ndr(self, awb):
        hit = find(self.call("GET", "/v1/ndr?awb=" + urllib.parse.quote(awb)), "awb", "reason_code")
        if not hit:
            raise TMSError(404, "no NDR for this AWB")
        return hit

    def open_ndrs(self):
        page = 1
        while page:
            res = self.call("GET", f"/v1/ndr?status=open&page={page}&per_page=50")
            items = next((v for v in res.values() if isinstance(v, list)), [])
            yield from items
            page = res.get("next_page")

    def serviceable(self, pin):
        try:
            res = self.call("GET", f"/v1/pincodes/{pin}")
        except TMSError as e:
            if e.status in (400, 404, 422):
                return False
            raise
        hit = find(res, "serviceable")
        return bool(hit["serviceable"]) if hit else True
