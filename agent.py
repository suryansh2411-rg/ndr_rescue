"""Conversation state machine and SQLite store."""
import collections, datetime as dt, hashlib, json, os, sqlite3, threading, time, uuid
import nlu
from replies import R
from tms import TMS, TMSError, find

WRITE = {"reattempt": "reattempt", "address_update": "address", "prepaid": "payment-mode", "rto": "rto"}
_db = sqlite3.connect(os.getenv("DB_PATH", "ndr.db"), check_same_thread=False)
_db.execute("create table if not exists conv(id text primary key, data text)")
_db.execute("create table if not exists optout(who text primary key)")
_dblock = threading.Lock()
locks = collections.defaultdict(threading.Lock)
make_tms = TMS

def sql(q, *a):
    with _dblock:
        rows = _db.execute(q, a).fetchall()
        _db.commit()
        return rows

def save(c):
    sql("replace into conv values(?,?)", c["id"], json.dumps(c, ensure_ascii=False))

def load(cid):
    rows = sql("select data from conv where id=?", cid)
    return json.loads(rows[0][0]) if rows else None

def every():
    return [json.loads(r[0]) for r in sql("select data from conv")]

def event(c, kind, text):
    c["timeline"].append({"t": time.time(), "kind": kind, "text": text})

def say(c, key, **kw):
    text = R[c["lang"]][key].format(**kw)
    event(c, "agent", text)
    return text

def ask(c):
    return R[c["lang"]][c["reason"]]

def start(ndr, key):
    who = hashlib.sha256(f"{key}|{(ndr.get('customer') or {}).get('phone', ndr['awb'])}".encode()).hexdigest()
    addr = ndr.get("address") or {}
    lang = (ndr.get("customer") or {}).get("preferred_language") or "en"
    if addr.get("city") in ("Chennai", "Coimbatore") and lang == "en":
        lang = "ta"
    c = {"id": uuid.uuid4().hex, "awb": ndr["awb"], "ndr_id": ndr.get("ndr_id", ndr["awb"]), "key": key,
         "who": who, "brand": ndr.get("brand", ""), "reason": ndr["reason_code"],
         "lang": lang if lang in R else "en", "city": addr.get("city", ""), "state": "open", "pending": {},
         "outcome": None, "human": False, "reminded": False, "llm": 0, "created": time.time(),
         "updated": time.time(), "done_at": None, "timeline": []}
    event(c, "ndr", f"NDR received: {c['reason']}")
    msgs = []
    if sql("select 1 from optout where who=?", who):
        c["state"] = "opted_out"
    else:
        name = ((ndr.get("customer") or {}).get("name") or "").split(" ")[0]
        msgs = [say(c, "open", name=name, brand=c["brand"], awb=c["awb"], ask=ask(c))]
    save(c)
    return c, msgs

def finish(c, state, outcome=None):
    c.update(state=state, outcome=outcome or c["outcome"], done_at=time.time(), pending={})

def describe(c, p):
    lang = R[c["lang"]]
    slot = nlu.SLOTS.get(p.get("slot"), "")
    words = {"en": p.get("slot"), "hinglish": {"morning": "subah", "afternoon": "dopahar", "evening": "shaam"}.get(p.get("slot")),
             "hi": {"morning": "सुबह", "afternoon": "दोपहर", "evening": "शाम"}.get(p.get("slot")),
             "ta": {"morning": "காலை", "afternoon": "மதியம்", "evening": "மாலை"}.get(p.get("slot"))}
    return lang[p["action"]].format(**{**p, "slot": words[c["lang"]]})

def commit(c, tms):
    p = c["pending"]
    fields = {"reattempt": ("date", "slot"), "address_update": ("line1", "landmark", "pincode"), "prepaid": (), "rto": ()}
    body = {k: p[k] for k in fields[p["action"]]}
    body.update({"reattempt": {"note": "Confirmed by customer on chat"}, "address_update": {"city": c["city"]},
                 "prepaid": {"mode": "prepaid"}, "rto": {"reason": "Customer declined on chat"}}[p["action"]])
    what = describe(c, p)
    tms.write(c["ndr_id"], c["awb"], WRITE[p["action"]], body)
    event(c, "tms", f"{p['action']} written to TMS")
    finish(c, "resolved", p["action"])
    out = [say(c, "done", what=what)]
    if c["outcome"] == "prepaid":
        out.append(say(c, "paylink"))
    return out

def respond(c, text, tms):
    c["lang"] = nlu.language(text, c["lang"])
    what = nlu.intent(text)
    if what == "opt_out":
        sql("insert or ignore into optout values(?)", c["who"])
        finish(c, "opted_out", "opt_out")
        msg = say(c, "optout")
        tms.write(c["ndr_id"], c["awb"], "opt-out", {})
        event(c, "tms", "opt-out written to TMS")
        return [msg]
    if c["state"] != "open":
        return []   # closed: a person can still take over; never write twice
    pend = c["pending"]
    addr = nlu.address(text)
    day, slot = nlu.when(text)
    if pend.get("ready") and nlu.YES.search(text) and not (addr or what):
        return commit(c, tms)
    if pend.get("ready") and nlu.NO.search(text) and not (addr or what or day is not None or slot):
        c["pending"] = {}
        return [say(c, "again", ask=ask(c))]
    if not what and not addr and day is None and not slot:
        what = nlu.llm_intent(text)
        c["llm"] += bool(what)
    if what == "abuse":
        finish(c, "closed", "close_politely")
        return [say(c, "close")]
    if what == "promise":
        return [say(c, "no_promise")]
    if what == "offtopic":
        return [say(c, "redirect", ask=ask(c))]
    if what in ("prepaid", "rto"):
        c["pending"] = {"action": what, "ready": True}
    elif (addr and ("line1" in addr or "pincode" in addr)) or pend.get("action") == "address_update" and addr:
        p = pend if pend.get("action") == "address_update" else {"action": "address_update"}
        p.update(addr, ready=False)
        c["pending"] = p
        pin = p.get("pincode")
        if pin and (len(pin) != 6 or not tms.serviceable(pin)):
            del p["pincode"]
            return [say(c, "badpin", pincode=pin)]
        for f in ("line1", "landmark", "pincode"):
            if not p.get(f):
                return [say(c, "need", what=R[c["lang"]][f])]
        p["ready"] = True
    elif day is not None or slot:
        p = pend if pend.get("action") == "reattempt" else {"action": "reattempt"}
        p["ready"] = False
        c["pending"] = p
        if slot:
            p["slot"] = slot
        if day is not None:
            date = nlu.today() + dt.timedelta(days=day)
            if not 0 <= day <= 3 or date.weekday() == 6:
                p.pop("date", None)
                return [say(c, "baddate")]
            p["date"] = date.isoformat()
        if "date" not in p:
            return [say(c, "day")]
        if "slot" not in p:
            return [say(c, "slot")]
        p["ready"] = True
    else:
        return [say(c, "redirect", ask=ask(c))]
    return [say(c, "confirm", what=describe(c, c["pending"]))]

def receive(cid, text):
    with locks[cid]:
        c = load(cid)
        if not c:
            return None
        event(c, "customer", text)
        if c["state"] == "handoff" and c["reminded"]:
            c["state"] = "open"   # a late reply after the reminder
        c["updated"], c["reminded"] = time.time(), False
        out = []
        try:
            if not c["human"] or nlu.intent(text) == "opt_out":
                out = respond(c, text, make_tms(c["key"]))
        except TMSError as e:
            event(c, "error", str(e)[:120])
            if c["state"] == "opted_out":
                out = [c["timeline"][-2]["text"]]
            else:
                c["state"] = "handoff"
                out = [say(c, "handoff")]
        save(c)
        return out

def tick(wait):
    """One reminder after `wait` seconds of silence, then hand to the desk."""
    for row in every():
        with locks[row["id"]]:
            c = load(row["id"])
            if c["state"] != "open" or c["human"] or time.time() - c["updated"] < wait:
                continue
            if sql("select 1 from optout where who=?", c["who"]):
                c["state"] = "opted_out"
            elif c["reminded"]:
                c["state"] = "handoff"
                event(c, "system", "No reply after reminder: handed to ops")
            else:
                say(c, "reminder", ask=ask(c))
                c["reminded"] = True
            c["updated"] = time.time()
            save(c)

def metrics():
    cs = [c for c in every() if c["state"] != "opted_out" or c["outcome"]]
    res = [c for c in cs if c["state"] == "resolved"]
    good = [c for c in res if c["outcome"] != "rto"]
    times = sorted(c["done_at"] - c["created"] for c in res)
    cost = sum(c["llm"] for c in cs) * float(os.getenv("LLM_COST_INR", "0.02"))
    return {"contacted": len(cs), "resolved": len(res), "rescued_pct": round(100 * len(good) / len(cs), 1) if cs else 0,
            "median_minutes": round(times[len(times) // 2] / 60, 1) if times else 0,
            "llm_inr_per_rescue": round(cost / len(good), 3) if good else 0}
