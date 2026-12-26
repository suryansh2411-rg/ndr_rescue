"""Outcome accuracy on the 300 samples, against an in-memory TMS. Run: python eval.py"""
import collections, datetime as dt, json, os
os.environ["DB_PATH"] = ":memory:"
os.environ.pop("LLM_URL", None)
import agent, nlu

nlu.today = lambda: dt.date(2026, 12, 21)   # a Monday, so no Sunday clashes

class Fake:
    def __init__(self, key): pass
    def write(self, ndr_id, awb, action, body): writes.append((action, body))
    def serviceable(self, pin): return True

agent.make_tms = Fake
NAMES = {"reattempt": "reattempt", "address": "address_update", "payment-mode": "prepaid", "rto": "rto", "opt-out": "opt_out"}
total, good, bad = collections.Counter(), collections.Counter(), []
for n, row in enumerate(open(os.path.join(os.path.dirname(__file__), "data", "sample_conversations.jsonl"), encoding="utf-8")):
    s, writes = json.loads(row), []
    c, _ = agent.start({"awb": s["conversation_id"], "reason_code": s["reason_code"], "brand": s["brand"],
                        "customer": {"phone": str(n)}, "address": {"city": s["city"]}}, "k")
    replies = []
    for t in s["customer_turns"]:
        replies += agent.receive(c["id"], t)
    if not replies:
        agent.tick(0); agent.tick(0)
    c, g = agent.load(c["id"]), s["gold"]
    a = g["action"]
    if a in NAMES.values():
        ok = [NAMES[w[0]] for w in writes] == [a]
        if ok and a == "reattempt":
            date = nlu.today() + dt.timedelta(days=g["day_offset"])
            ok = writes[0][1]["date"] == date.isoformat() and writes[0][1]["slot"] == g["slot"]
        if ok and a == "address_update":
            ok = all(writes[0][1][k] == g[k] for k in ("line1", "landmark", "pincode"))
    elif a == "no_reply":
        ok = not writes and c["state"] == "handoff" and c["reminded"]
    else:
        ok = not writes and (c["state"] == "closed") == (a == "close_politely") and bool(replies)
    total[a] += 1; good[a] += ok
    if not ok: bad.append(s["conversation_id"])
for a in total:
    print(f"{a:16}{good[a]}/{total[a]}")
print(f"overall {sum(good.values())}/{sum(total.values())}; failed: {bad[:20]}")
