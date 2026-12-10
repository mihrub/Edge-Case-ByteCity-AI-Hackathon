"""One simulated night: in-order sequencing plus the bank state it drives.

Concurrency model: one asyncio event loop, one worker process. Each session
has its own runner task that processes buffered events strictly in seq order.
Sessions never share a lock, so different nights run concurrently. Bank state
is mutated only inside Session.process (called only by the runner), so there
are no races inside a night.
"""
import asyncio
import hashlib
import json
import time
from dataclasses import dataclass, field

from app.rules import compiler


def payload_hash(ev: dict) -> str:
    """Identity of a delivery. received_at is excluded: it is network metadata
    that no rule or pipeline step uses, and duplicate copies may differ in it."""
    body = {k: v for k, v in ev.items() if k != "received_at"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def err(status: int, code: str):
    return status, {"error": code}


@dataclass
class Hold:
    seq: int
    account_id: str
    amount: int
    receiver: str | None      # INTERNAL transfer receiving account, credited on LEGIT
    open: bool = True


@dataclass
class Bank:
    available: dict = field(default_factory=dict)     # account_id -> available balance
    customer_of: dict = field(default_factory=dict)   # account_id -> customer_id
    frozen: set = field(default_factory=set)
    holds: dict = field(default_factory=dict)         # seq -> Hold
    hold_count: dict = field(default_factory=dict)    # Dhaka hour key -> final HOLDs
    hold_capacity: int = 0
    confirmed_fraud: set = field(default_factory=set) # payee account ids


class Session:
    def __init__(self, session_id: str, gap_timeout_ms: int):
        self.id = session_id
        self.gap_s = gap_timeout_ms / 1000.0
        self.next_seq = 1
        self.pending: dict[int, tuple[str, dict, asyncio.Future]] = {}
        self.responses: dict[int, tuple[str, int, dict]] = {}   # seq -> (hash, status, body)
        self.skipped: set[int] = set()
        self.processed: dict[int, dict] = {}                     # seq -> event (valid, processed)
        self.history: list[tuple[dict, int]] = []                # (event, epoch_s) in seq order
        self.bank = Bank()
        self.ruleset = None                                      # app.rules.engine.Ruleset
        self.accounts: set[str] = set()
        self._arrived = asyncio.Event()
        self._running = False
        self._blocked_seq = None
        self._blocked_since = 0.0

    # ---- sequencing

    async def submit(self, seq: int, h: str, ev: dict, wait_s: float = 7.5):
        if seq in self.responses:
            h0, status, body = self.responses[seq]
            return (status, body) if h0 == h else err(409, "PAYLOAD_MISMATCH")
        if seq in self.skipped or seq < self.next_seq:
            return err(409, "STALE_SEQ")
        if seq in self.pending:
            h0, _, fut = self.pending[seq]
            if h0 != h:
                return err(409, "PAYLOAD_MISMATCH")
        else:
            fut = asyncio.get_running_loop().create_future()
            self.pending[seq] = (h, ev, fut)
            if ev["type"] == "RULES_UPDATE":
                compiler.prefetch(ev["rules"])
            self._arrived.set()
            if not self._running:
                self._running = True
                asyncio.ensure_future(self._run())
        try:
            return await asyncio.wait_for(asyncio.shield(fut), timeout=wait_s)
        except asyncio.TimeoutError:
            return 503, {"error": "TIMEOUT"}

    async def _run(self):
        from app.pipeline import process  # local import: pipeline imports Session types
        try:
            while True:
                if self.next_seq in self.pending:
                    seq = self.next_seq
                    h, ev, fut = self.pending[seq]
                    try:
                        status, body = await process(self, ev)
                    except Exception as e:  # never leave a request hanging
                        import logging
                        logging.getLogger("nightwatch").exception("processing failed: %s", e)
                        status, body = 500, {"error": "INTERNAL"}
                    self.responses[seq] = (h, status, body)
                    del self.pending[seq]
                    self.next_seq += 1
                    if not fut.done():
                        fut.set_result((status, body))
                    continue
                if not self.pending:
                    return
                # Blocked on a missing seq while later ones wait: give it gap_timeout.
                now = time.monotonic()
                if self._blocked_seq != self.next_seq:
                    self._blocked_seq = self.next_seq
                    self._blocked_since = now
                remaining = self._blocked_since + self.gap_s - now
                if remaining <= 0:
                    self.skipped.add(self.next_seq)
                    self.next_seq += 1
                    continue
                self._arrived.clear()
                try:
                    await asyncio.wait_for(self._arrived.wait(), timeout=remaining)
                except asyncio.TimeoutError:
                    pass
        finally:
            self._running = False
            if self.pending and not self._running:  # something arrived as we were exiting
                self._running = True
                asyncio.ensure_future(self._run())


class SessionStore:
    def __init__(self):
        self.sessions: dict[str, Session] = {}

    def get(self, sid: str) -> Session | None:
        return self.sessions.get(sid)

    def create(self, sid: str, gap_timeout_ms: int) -> Session:
        s = Session(sid, gap_timeout_ms)
        self.sessions[sid] = s
        return s
