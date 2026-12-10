"""Request validation (Problem Statement §7, §8.4).

validate_event(body) checks everything that does not need session state and
returns an error code or None. Session checks (UNKNOWN_SESSION, UNKNOWN_ACCOUNT)
live in app.main because they need the night's config.
"""
from app.timeutil import parse_date, parse_ts

MISSING = "MISSING_FIELD"
INVALID = "INVALID_FIELD"

SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}
RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
ENTRY_MODES = {"ONLINE", "POS"}
VERDICTS = {"FRAUD", "LEGIT"}
DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
REASONS = {
    "ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING", "DORMANT_REACTIVATION", "NONE",
}

MONEY_IN = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY_OUT = {"TRANSFER", "BILL_PAY", "CARD_TXN", "MFS_CASHOUT"}
MONEY = MONEY_IN | MONEY_OUT


class Invalid(Exception):
    def __init__(self, code: str):
        self.code = code


# ---- primitive checks (return True when the present, non-null value is acceptable)

def is_int(v):
    return type(v) is int  # bool is a subclass of int: excluded on purpose


def is_str(v):
    return isinstance(v, str)


def is_bool(v):
    return isinstance(v, bool)


def is_pos_int(v):
    return is_int(v) and v > 0


def is_nonneg_int(v):
    return is_int(v) and v >= 0


def is_ts(v):
    return parse_ts(v) is not None


def enum(values):
    return lambda v: isinstance(v, str) and v in values


def req(obj: dict, key: str, check, *, nullable=False):
    """Required field. nullable=True: the key must exist but may be null."""
    if key not in obj:
        raise Invalid(MISSING)
    v = obj[key]
    if v is None:
        if nullable:
            return
        raise Invalid(MISSING)
    if not check(v):
        raise Invalid(INVALID)


def opt(obj: dict, key: str, check):
    v = obj.get(key)
    if v is not None and not check(v):
        raise Invalid(INVALID)


def req_obj(obj: dict, key: str, fields):
    """Required nested object whose fields are all checked."""
    if key not in obj or obj[key] is None:
        raise Invalid(MISSING)
    sub = obj[key]
    if not isinstance(sub, dict):
        raise Invalid(INVALID)
    for f in fields:
        f(sub)


def F(key, check, **kw):
    return lambda o: req(o, key, check, **kw)


CUSTOMER = [
    F("id", is_str), F("segment", enum(SEGMENTS)), F("age_band", enum(AGE_BANDS)),
    F("account_age_days", is_nonneg_int), F("last_active_days", is_nonneg_int),
    F("avg_monthly_out", is_nonneg_int), F("home_geo", is_str),
]
COUNTERPARTY = [
    F("account_id", is_str), F("bank", is_str), F("name", is_str),
    F("first_seen", lambda v: parse_date(v) is not None, nullable=True),
]
BENEFICIARY = [F("account_id", is_str), F("bank", is_str), F("name", is_str)]
MERCHANT = [F("id", is_str), F("category", is_str), F("country", is_str)]
RULE = [F("id", is_str), F("priority", is_int), F("enabled", is_bool), F("text", is_str)]
DEFAULT = [F("decision", enum(DECISIONS)), F("reason", enum(REASONS))]


def check_ruleset(o):
    if not isinstance(o, dict):
        raise Invalid(INVALID)
    req(o, "version", lambda v: True)  # "for your logs only" (Rule Language §1.2): any JSON value
    req_obj(o, "default", DEFAULT)
    req(o, "rules", lambda v: isinstance(v, list))
    for r in o["rules"]:
        if not isinstance(r, dict):
            raise Invalid(INVALID)
        for f in RULE:
            f(r)


def check_accounts(v):
    if not isinstance(v, list):
        return False
    for a in v:
        if not isinstance(a, dict):
            raise Invalid(INVALID)
        req(a, "account_id", is_str)
        req(a, "customer_id", is_str)
        req(a, "balance", is_nonneg_int)
    return True


CONFIG = [
    F("night_start", is_ts), F("night_end", is_ts),
    F("hold_capacity_per_hour", is_nonneg_int), F("gap_timeout_ms", is_nonneg_int),
    F("accounts", check_accounts),
    lambda o: (req(o, "rules", lambda v: isinstance(v, dict)), check_ruleset(o["rules"])),
]


def _customer(e):
    req_obj(e, "customer", CUSTOMER)


def _memo(e):
    opt(e, "memo", is_str)


# Per-type field checks, in schema order (Problem Statement §7.3).
TYPE_FIELDS = {
    "SESSION_START": [lambda e: req_obj(e, "config", CONFIG)],
    "SESSION_END": [],
    "RULES_UPDATE": [lambda e: (req(e, "rules", lambda v: isinstance(v, dict)), check_ruleset(e["rules"]))],
    "ANALYST_VERDICT": [F("ref_seq", is_pos_int), F("verdict", enum(VERDICTS))],
    "BENEFICIARY_ADD": [_customer, lambda e: req_obj(e, "beneficiary", BENEFICIARY)],
    "BILL_PAY": [_customer, F("account_id", is_str), F("amount", is_pos_int), F("biller_category", is_str)],
    "CARD_TXN": [_customer, F("account_id", is_str), F("amount", is_pos_int), F("card_id", is_str),
                 lambda e: req_obj(e, "merchant", MERCHANT), F("entry_mode", enum(ENTRY_MODES))],
    "DEVICE_CHANGE": [_customer, F("old_device_id", is_str), F("new_device_id", is_str)],
    "LOGIN": [_customer, F("device_id", is_str), F("geo", is_str), F("success", is_bool)],
    "MFS_CASHOUT": [_customer, F("account_id", is_str), F("amount", is_pos_int), F("agent_id", is_str),
                    F("geo", is_str), _memo],
    "PASSWORD_RESET": [_customer, F("device_id", is_str), F("method", is_str)],
    "REMITTANCE_IN": [_customer, F("account_id", is_str), F("amount", is_pos_int), F("source_country", is_str)],
    "SALARY_CREDIT": [_customer, F("account_id", is_str), F("amount", is_pos_int), F("source", is_str)],
    "SIM_SWAP": [_customer],
    "TRANSFER": [_customer, F("account_id", is_str), F("amount", is_pos_int), F("rail", enum(RAILS)),
                 F("device_id", is_str), F("geo", is_str), lambda e: req_obj(e, "counterparty", COUNTERPARTY),
                 _memo],
}


def validate_event(e) -> str | None:
    """Return a 400 error code, or None if the event is structurally valid."""
    if not isinstance(e, dict):
        return "MALFORMED_JSON"
    try:
        req(e, "session_id", is_str)
        req(e, "seq", is_pos_int)
        if "type" not in e or e["type"] is None:
            raise Invalid(MISSING)
        if not isinstance(e["type"], str):
            raise Invalid(INVALID)
        if e["type"] not in TYPE_FIELDS:
            return "UNKNOWN_TYPE"
        req(e, "ts", is_ts)
        # received_at must be a valid timestamp, but its relation to ts is not checked:
        # no rule or pipeline step uses it (§7.2), and rejecting a real event over it
        # would lose the event and stall the night behind its missing seq.
        req(e, "received_at", is_ts)
        for check in TYPE_FIELDS[e["type"]]:
            check(e)
    except Invalid as err:
        return err.code
    return None
