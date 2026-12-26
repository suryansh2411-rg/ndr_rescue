# NDR rescue agent

Contacts customers after a failed delivery, understands English, Hinglish, Hindi and Tamil, confirms the fix and writes it to the TMS. Python 3.10+ standard library only: nothing to install.

## Run locally
1. Get a key: `curl -X POST $TMS_BASE_URL/v1/sandbox/tenants -H "Content-Type: application/json" -d '{"name":"me"}'`
2. Set the variables in `.env.example` in your shell (the file is not loaded automatically).
3. `python app.py`, open http://localhost:8000 (user `ops`, password `OPS_PASSWORD`).

Press **Create** for a demo NDR, select the row, then open **customer chat**.

## Flow
TMS (poll every 5 min, or `POST /api/webhook`) → `agent.py` → web chat → `tms.py` write-back → ops console.

| File | Role |
|---|---|
| `tms.py` | rate limit, retries, pagination, idempotency keys |
| `nlu.py`, `replies.py` | understanding and fixed replies |
| `agent.py` | conversation states, reminder, metrics, SQLite |
| `app.py` | eval hooks (`ENABLE_EVAL=1`), chat, console API |

## Tests
`python -m unittest discover -s tests` and `python eval.py`.

The eval scores 300/300 on the sample conversations. The rules were written while looking at those samples, so this is **not** an estimate for unseen wording. It also uses a fake TMS.

## Privacy and safety
Phone numbers are stored only as a hash. No customer text goes to a third party unless `LLM_URL` is set, and then only short non-address messages with digits masked (names are not masked). Replies are fixed templates. The desk's own typed replies are not filtered.

## Deploy (Render)
New → Blueprint (or Web Service from this repo, Docker), then set `OPS_PASSWORD` and `TMS_API_KEY`.

Free instances sleep after 15 minutes without traffic and lose local files on restart. Ping `/health` every 10 minutes. For durable data, use a paid instance with a disk and set `DB_PATH` to a file on it.

## Known limits
No real WhatsApp or voice, no per-brand config, one server process. Polling takes the first `POLL_LIMIT` open NDRs.
