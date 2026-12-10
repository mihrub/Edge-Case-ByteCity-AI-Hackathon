"""Fact resolution for the rule engine: event.*, built-in facts, features.

Rules run only on money-out events that passed the frozen and funds checks,
so the current event is always TRANSFER, BILL_PAY, CARD_TXN or MFS_CASHOUT.
"""
from app.features import FEATURES, MISSING, compute_feature, get_path
from app.timeutil import dhaka_date, dhaka_hour, parse_date
from app.validation import MONEY_OUT

BUILTINS = {
    "account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
}


def is_reported_fact(name: str) -> bool:
    """Facts echoed in the response: everything a rule reads except event.* fields.

    Names outside the keyword table are not graded; we echo them as null.
    """
    return not name.startswith("event.")


class FactContext:
    """Resolves facts for one event, with per-event memoisation."""

    def __init__(self, event: dict, t: int, history: list, available_before: int | None,
                 confirmed_fraud: set):
        self.ev = event
        self.t = t
        self.history = history
        self.available_before = available_before
        self.confirmed_fraud = confirmed_fraud
        self._cache: dict = {}

    def get(self, name: str):
        if name not in self._cache:
            self._cache[name] = self._resolve(name)
        return self._cache[name]

    def _resolve(self, name: str):
        ev = self.ev
        if name.startswith("event."):
            return get_path(ev, name[len("event."):])
        if name.startswith("f."):
            return compute_feature(name, ev, self.t, self.history) if name in FEATURES else MISSING
        typ = ev.get("type")
        out = typ in MONEY_OUT
        transfer = typ == "TRANSFER"
        if name == "account.balance":
            return self.available_before if out and self.available_before is not None else MISSING
        if name == "txn.hour":
            return dhaka_hour(ev["ts"]) if out else MISSING
        if name == "txn.geo_is_home":
            if not out or get_path(ev, "geo") is MISSING:
                return MISSING
            return ev["geo"] == get_path(ev, "customer.home_geo")
        if name == "txn.amount_pct_of_monthly_avg":
            if not out:
                return MISSING
            avg = get_path(ev, "customer.avg_monthly_out")
            avg = avg if type(avg) is int else 0
            return ev["amount"] * 100 // max(1, avg)
        if name == "counterparty.is_new":
            return (get_path(ev, "counterparty.first_seen") is MISSING) if transfer else MISSING
        if name == "counterparty.first_seen_days":
            if not transfer:
                return MISSING
            d = parse_date(get_path(ev, "counterparty.first_seen"))
            return (dhaka_date(ev["ts"]) - d).days if d else MISSING
        if name == "counterparty.confirmed_fraud":
            return (ev["counterparty"]["account_id"] in self.confirmed_fraud) if transfer else MISSING
        if name == "counterparty.mins_since_beneficiary_add":
            if not transfer:
                return MISSING
            payee = ev["counterparty"]["account_id"]
            cust = get_path(ev, "customer.id")
            last = None
            for past, pt in self.history:
                if (past.get("type") == "BENEFICIARY_ADD"
                        and get_path(past, "customer.id") == cust
                        and get_path(past, "beneficiary.account_id") == payee):
                    last = pt
            return MISSING if last is None else (self.t - last) // 60
        return MISSING  # not in the keyword table
