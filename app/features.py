"""Features f.* (Rule Language §1.6 and keyword table §2).

Each feature is one row of FEATURES, transcribed from the keyword table. Check
a row against the PDF before changing its computation.

General rules (§1.6):
- History: every valid, non-duplicate event already processed tonight, in seq
  order, whatever its decision.
- Key: a past event counts only if it has the same value at the key as the
  current event. If the current event has no value there, the feature is
  missing. A past event with no value there never counts.
- Window W: past ts in [t - W*60, t], both ends included.
- "Minutes since": whole minutes, rounded down.
"""
from dataclasses import dataclass, field
from typing import Any, Callable

MISSING = object()  # sentinel: the fact is missing (rendered as null in `facts`)

OUT_TYPES = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")


def get_path(ev: dict, path: str):
    """Dotted-path lookup. Returns MISSING if absent or null."""
    cur: Any = ev
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return MISSING
        cur = cur[part]
    return MISSING if cur is None else cur


def _typed(v):
    """Distinct-count identity: values of different JSON types differ."""
    return (type(v).__name__, v)


@dataclass(frozen=True)
class Feature:
    kind: str                     # count | distinct | sum | max | last | mins_since
    types: tuple                  # event types that count
    key: str                      # dotted path shared with the current event
    window: int | None = None     # minutes; None = whole night (last / mins_since)
    include_current: bool = False
    target: str | None = None     # field counted/summed/maxed/returned
    filter: Callable[[dict], bool] | None = field(default=None, compare=False)


def _fail(e):
    return e.get("success") is False


def _ok(e):
    return e.get("success") is True


def _big(e):
    a = e.get("amount")
    return type(a) is int and a >= 10000


def _small(e):
    a = e.get("amount")
    return type(a) is int and a <= 100


def _new_payee(e):
    return get_path(e, "counterparty.first_seen") is MISSING


ACC, CUST, CARD, DEV, PAYEE = "account_id", "customer.id", "card_id", "device_id", "counterparty.account_id"
CNT, DIST, SUM, MAX, LAST, SINCE = "count", "distinct", "sum", "max", "last", "mins_since"

FEATURES: dict[str, Feature] = {
    "f.agents_90m": Feature(DIST, ("MFS_CASHOUT",), ACC, 90, True, "agent_id"),
    "f.bills_20m": Feature(CNT, ("BILL_PAY",), ACC, 20),
    "f.card_30m": Feature(CNT, ("CARD_TXN",), CARD, 30),
    "f.card_cnt_5m": Feature(CNT, ("CARD_TXN",), CARD, 5),
    "f.card_count_10m": Feature(CNT, ("CARD_TXN",), CARD, 10),
    "f.card_max_120m": Feature(MAX, ("CARD_TXN",), CARD, 120, True, "amount"),
    "f.card_max_30m": Feature(MAX, ("CARD_TXN",), CARD, 30, False, "amount"),
    "f.card_txn_15m": Feature(CNT, ("CARD_TXN",), CARD, 15),
    "f.cash_count_60m": Feature(CNT, ("MFS_CASHOUT",), CUST, 60),
    "f.cash_max_45m": Feature(MAX, ("MFS_CASHOUT",), ACC, 45, False, "amount"),
    "f.cashouts_10m": Feature(CNT, ("MFS_CASHOUT",), ACC, 10),
    "f.cp_senders_30m": Feature(DIST, ("TRANSFER",), PAYEE, 30, True, "account_id"),
    "f.cust_amt_60m": Feature(SUM, ("TRANSFER", "LOGIN"), CUST, 60, False, "amount"),
    "f.dev_big_60m": Feature(CNT, ("TRANSFER", "MFS_CASHOUT"), DEV, 60, filter=_big),
    "f.dev_fail_30m": Feature(CNT, ("LOGIN",), DEV, 30, filter=_fail),
    "f.dev_people_60m": Feature(DIST, ("LOGIN", "TRANSFER"), DEV, 60, False, "customer.id"),
    "f.devices_60m": Feature(DIST, ("LOGIN",), CUST, 60, False, "device_id"),
    "f.failed_25m": Feature(CNT, ("LOGIN",), CUST, 25, filter=_fail),
    "f.last_memo": Feature(LAST, ("TRANSFER",), ACC, target="memo"),
    "f.last_out_memo": Feature(LAST, ("TRANSFER", "MFS_CASHOUT"), ACC, target="memo"),
    "f.last_reset_method": Feature(LAST, ("PASSWORD_RESET",), CUST, target="method"),
    "f.mins_since_device_change": Feature(SINCE, ("DEVICE_CHANGE",), CUST),
    "f.mins_since_fail": Feature(SINCE, ("LOGIN",), CUST, filter=_fail),
    "f.mins_since_login": Feature(SINCE, ("LOGIN",), CUST, filter=_ok),
    "f.mins_since_out": Feature(SINCE, OUT_TYPES, ACC),
    "f.mins_since_reset": Feature(SINCE, ("PASSWORD_RESET",), CUST),
    "f.mins_since_sim_swap": Feature(SINCE, ("SIM_SWAP",), CUST),
    "f.new_device": Feature(LAST, ("DEVICE_CHANGE",), CUST, target="new_device_id"),
    "f.out_cnt_60m": Feature(CNT, OUT_TYPES, ACC, 60),
    "f.out_new_sum_90m": Feature(SUM, ("TRANSFER",), ACC, 90, False, "amount", _new_payee),
    "f.out_sum_30m_inc": Feature(SUM, OUT_TYPES, ACC, 30, True, "amount"),
    "f.payers_60m": Feature(DIST, ("TRANSFER",), PAYEE, 60, False, "account_id"),
    "f.senders_15m": Feature(DIST, ("TRANSFER",), PAYEE, 15, True, "account_id"),
    "f.senders_to_cp_60m": Feature(DIST, ("TRANSFER",), PAYEE, 60, True, "account_id"),
    "f.small_card_10m": Feature(CNT, ("CARD_TXN",), CARD, 10, filter=_small),
    "f.tr_max_60m": Feature(MAX, ("TRANSFER",), ACC, 60, False, "amount"),
}
for _n in (20, 30, 45, 60):
    FEATURES[f"f.failed_logins_{_n}m"] = Feature(CNT, ("LOGIN",), CUST, _n, filter=_fail)
for _n in (10, 15, 20, 25, 30):
    FEATURES[f"f.out_count_{_n}m"] = Feature(CNT, OUT_TYPES, ACC, _n)
for _n in (15, 30, 60, 90):
    FEATURES[f"f.out_sum_{_n}m"] = Feature(SUM, OUT_TYPES, ACC, _n, False, "amount")


def compute_feature(name: str, cur: dict, cur_t: int, history: list):
    """history: list of (event, epoch_seconds) already processed, in seq order."""
    spec = FEATURES.get(name)
    if spec is None:
        return MISSING  # not in the keyword table: never compute it yourself (§1.6 item 5)
    key_val = get_path(cur, spec.key)
    if key_val is MISSING:
        return MISSING
    kv = _typed(key_val)

    def qualifies(ev, t):
        if ev.get("type") not in spec.types:
            return False
        k = get_path(ev, spec.key)
        if k is MISSING or _typed(k) != kv:
            return False
        if spec.window is not None and not (cur_t - spec.window * 60 <= t <= cur_t):
            return False
        return spec.filter is None or spec.filter(ev)

    items = [(ev, t) for ev, t in history if qualifies(ev, t)]
    if spec.include_current and qualifies(cur, cur_t):
        items.append((cur, cur_t))

    if spec.kind == CNT:
        return len(items)
    if spec.kind == DIST:
        return len({_typed(v) for ev, _ in items if (v := get_path(ev, spec.target)) is not MISSING})
    if spec.kind == SUM:
        return sum(ev["amount"] for ev, _ in items if type(ev.get("amount")) is int)
    if spec.kind == MAX:
        vals = [ev["amount"] for ev, _ in items if type(ev.get("amount")) is int]
        return max(vals) if vals else MISSING
    if spec.kind == LAST:
        if not items:
            return MISSING
        return get_path(items[-1][0], spec.target)
    if spec.kind == SINCE:
        if not items:
            return MISSING
        return (cur_t - items[-1][1]) // 60
    raise AssertionError(spec.kind)
