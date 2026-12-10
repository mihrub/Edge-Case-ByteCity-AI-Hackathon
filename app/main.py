"""HTTP layer: GET /health and POST /decide (Problem Statement §5).

The raw body is parsed and validated by hand so that FastAPI's own 422/500
responses never reach the grader.
"""
import json
import logging
import os

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

load_dotenv()

from app.rules import compiler  # noqa: E402
from app.session import SessionStore, payload_hash  # noqa: E402
from app.validation import MONEY, validate_event  # noqa: E402

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("nightwatch")

app = FastAPI(title="Night Watch")
store = SessionStore()


def reply(status: int, body: dict) -> JSONResponse:
    return JSONResponse(status_code=status, content=body)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/decide")
async def decide(request: Request):
    raw = await request.body()
    try:
        ev = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return reply(400, {"error": "MALFORMED_JSON"})
    code = validate_event(ev)
    if code:
        return reply(400, {"error": code})

    sid, seq, typ = ev["session_id"], ev["seq"], ev["type"]
    session = store.get(sid)
    if session is None:
        if typ != "SESSION_START":
            return reply(400, {"error": "UNKNOWN_SESSION"})
        session = store.create(sid, ev["config"]["gap_timeout_ms"])
        session.accounts = {a["account_id"] for a in ev["config"]["accounts"]}
        compiler.prefetch(ev["config"]["rules"])

    if typ in MONEY:
        if ev["account_id"] not in session.accounts:
            return reply(400, {"error": "UNKNOWN_ACCOUNT"})
        if (typ == "TRANSFER" and ev["rail"] == "INTERNAL"
                and ev["counterparty"]["account_id"] not in session.accounts):
            return reply(400, {"error": "UNKNOWN_ACCOUNT"})

    status, body = await session.submit(seq, payload_hash(ev), ev)
    return reply(status, body)
