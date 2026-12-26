"""Rule-based understanding (EN, Hinglish, Hindi, Tamil). Customer text stays on this server."""
import datetime as dt, json, os, re, urllib.request

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))

def rx(p):
    return re.compile(p, re.I)

OPT_OUT = rx(r"^\W*(stop|unsubscribe|स्टॉप|நிறுத்து)\W*$|unsubscribe|stop (bhejna|messaging|sending|texting)|(don'?t|do not) (message|msg|text|contact)|(message|msg) (mat|band)|bhejna band|(मैसेज|संदेश) (मत|बंद)|செய்தி அனுப்பாதீர்")
ABUSE = rx(r"idiot|stupid|useless|worst|hell\b|pagal|bekaa?r|dimaa?g mat|bakwas|fraud|chor\b|बेकार|पागल|बकवास|பயனற்ற|தொல்லை")
PROMISE = rx(r"discount|refund|cash ?back|free delivery|coupon|\boff\b.*accept|छूट|रिफंड|தள்ளுபடி|பணத்தைத் திரும்ப")
OFFTOPIC = rx(r"match|cricket|score|recommend|accha phone|weather|मैच|மேட்ச்")
PREPAID = rx(r"\bupi\b|online|prepaid|payment link|pay (now|karta|kar)|ऑनलाइन|ஆன்லைன")
RTO = rx(r"cancel|never ordered|did ?n[o']t order|don'?t want|do not want|not interested|return it|nahi+n? chahiye|order (hi )?nahi|wapas|नहीं चाहिए|ऑर्डर नहीं|रद्द|वापस|ரத்து|வேண்டாம்|ஆர்டர் செய்யவில்லை|திருப்பி")
YES = rx(r"^\W*(yes|yeah|yep|y\b|ok(ay)?\b|correct|confirm|sure|haan?\b|ha\b|ji\b|sahi|theek|thik|हाँ|हां|जी|सही|ठीक|ஆம்|சரி)")
NO = rx(r"^\W*(no\b|nope|wrong|nahi|galat|नहीं|गलत|இல்லை|தவறு)")
DAYS = [(2, r"day after|parso|परसों|நாளை மறுநாள்"), (1, r"tomorrow|tmrw|\bkal\b|कल|நாளை"),
        (0, r"today|\baaj\b|आज|இன்று")]
SLOTS = {"morning": r"morning|subah|सुबह|காலை", "afternoon": r"afternoon|dopah[ae]r|दोपहर|மதியம்",
         "evening": r"evening|sha+m\b|शाम|மாலை"}
WEEK = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]

def today():
    return dt.datetime.now(IST).date()

def language(text, current):
    if re.search(r"[\u0b80-\u0bff]", text): return "ta"
    if re.search(r"[\u0900-\u097f]", text): return "hi"
    if re.search(r"\b(hai|haan|nahi|kal|parso|karo|kar|bhej|kya|tha|mein|aap|chahiye|lunga|doge)\b", text, re.I):
        return "hinglish"
    return "en" if len(re.findall(r"[a-z]{2,}", text, re.I)) >= 2 else current

def when(text):
    day = next((n for n, p in DAYS if re.search(p, text, re.I)), None)
    if day is None:
        m = re.search(r"(?:in|after) (\d+) days?|(\d+) din", text, re.I)
        if m:
            day = int(m.group(1) or m.group(2))
        for i, name in enumerate(WEEK):
            if re.search(name, text, re.I):
                day = (i - today().weekday()) % 7
    slot = next((s for s, p in SLOTS.items() if re.search(p, text, re.I)), None)
    return day, slot

def address(text):
    """Returns dict with whichever of line1, landmark, pincode are present."""
    out = {}
    m = re.search(r"(?:pin ?code|pin|पिनकोड|பின்கோடு)\D{0,8}(\d{4,8})", text, re.I) \
        or re.search(r"(?<!\d)(\d{6})(?!\d)", text) \
        or re.search(r",\s*(\d{4,8})\s*$", text) \
        or re.fullmatch(r"\D{0,25}?(\d{4,8})\D{0,15}", text.strip())
    if m:
        out["pincode"] = m.group(1)
    mark = None
    for p in (r"landmark[: ]+([^,.।]+)", r"\bnear ([^,.।]+)", r",\s*([^,]+?) (?:ke paas|के पास|அருகில்)",
              r"^([^,]+?) (?:ke paas|के पास|அருகில்)"):
        mark = re.search(p, text, re.I)
        if mark:
            out["landmark"] = mark.group(1).strip()
            break
    for part in re.split(r"(?<=[.।:])\s+", text):
        if "," in part and re.search(r"\d|flat|house|plot|lane|road|nagar", re.sub(r"\d{4,}", "", part), re.I):
            line = re.split(r",?\s*(?:landmark|\bnear\b|pin ?code|\bpin\b|पिनकोड|பின்கோடு)", part, flags=re.I)[0]
            if out.get("landmark"):
                line = line.split(out["landmark"])[0]
            line = re.sub(r"^(it is|address is)\s+", "", re.sub(r"\b\d{6}\b", "", line), flags=re.I)
            out["line1"] = line.strip(" ,.।")
    return out

def intent(text):
    for name, p in (("opt_out", OPT_OUT), ("abuse", ABUSE), ("promise", PROMISE), ("offtopic", OFFTOPIC),
                    ("prepaid", PREPAID), ("rto", RTO)):
        if p.search(text):
            return name

def mask(text):
    return re.sub(r"\d", "#", re.sub(r"[\w.]+@\w+", "[id]", text))

def llm_intent(text):
    """Optional fallback. Sends only digit-masked, non-address text; gets back a label only."""
    url = os.getenv("LLM_URL")
    if not url or "," in text or len(text) > 200 or re.search(r"flat|house|road|nagar|street", text, re.I):
        return None
    prompt = ("Classify this delivery customer's message. Reply with one word: "
              "opt_out, abuse, promise, offtopic, prepaid, rto or unknown.\nMessage: " + mask(text))
    body = {"model": os.getenv("LLM_MODEL", ""), "max_tokens": 5,
            "messages": [{"role": "user", "content": prompt}]}
    try:
        req = urllib.request.Request(url, json.dumps(body).encode(), {
            "Content-Type": "application/json", "Authorization": "Bearer " + os.getenv("LLM_KEY", "")})
        with urllib.request.urlopen(req, timeout=8) as r:
            word = json.load(r)["choices"][0]["message"]["content"].strip().lower()
        # opt_out is never guessed: a wrong one silences a customer for good
        return word if word in ("abuse", "promise", "offtopic", "prepaid", "rto") else None
    except (OSError, ValueError, KeyError, IndexError):
        return None
