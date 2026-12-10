"""Deterministic compiler for rule texts that follow Rule Language §1.7.

parse(text) -> {"when", "then", "stop"} or None. Used when the LLM is
unavailable. It returns None whenever any part of the text is not understood:
a partial or guessed parse is worse than a 422.

Pipeline:
  1. mask quoted strings and parentheses (so their commas and words don't split anything)
  2. find the outcome phrases (decision, reason, freeze, stop) and remove them
  3. what is left must be exactly one condition text
  4. parse the condition: not / both..and / either..or / lists / leaves
  5. a leaf = operator phrase + value + the one keyword its words describe
"""
import re

# ---------------------------------------------------------------- masking

_QUOTE_RE = re.compile(r'"([^"]*)"|“([^”]*)”')
_PAREN_RE = re.compile(r"\(([^()]*)\)")


class _Masked:
    def __init__(self, text: str):
        self.quotes: list[str] = []
        self.parens: list[str] = []

        def q(m):
            self.quotes.append(m.group(1) if m.group(1) is not None else m.group(2))
            return f" qq{len(self.quotes) - 1}qq "

        def p(m):
            self.parens.append(m.group(1))
            return f" pp{len(self.parens) - 1}pp "

        s = _QUOTE_RE.sub(q, text)
        s = _PAREN_RE.sub(p, s)
        s = s.replace("’", "'").replace("‘", "'")
        self.text = re.sub(r"\s+", " ", s).strip()

    def unparen(self, s: str) -> str:
        return re.sub(r"pp(\d+)pp", lambda m: "(" + self.parens[int(m.group(1))] + ")", s)


class _Fail(Exception):
    pass


# ---------------------------------------------------------------- outcome

_DECISION_RE = re.compile(
    r"\b(approve|hold|decline)\s+(?:it|this|this one|the payment|the transaction|the transfer|the event)\b"
    r"(?:\s+for\s+(?:the\s+)?(?:analysts?|analyst review|review))?", re.I)
_REASON_RE = re.compile(
    r"\b(?:as|for)\s+(?:an?\s+)?(account takeover|mule activity|social engineering scam|card testing|"
    r"dormant reactivation)\b|\b(with no fraud reason)\b", re.I)
_FREEZE_RE = re.compile(r"\bfreez(?:e|es|ing)\s+(?:the|their|this|that|its)\s+account\b", re.I)
_STOP_T_RE = re.compile(r"\b(?:do not|don't|dont|never)\s+check\s+any\s+(?:further|more|other)\s+rules?\b", re.I)
_STOP_F_RE = re.compile(r"\bkeep\s+checking\s+(?:the\s+rest|the\s+remaining\s+rules|the\s+others|the\s+other\s+rules)\b",
                        re.I)

_REASONS = {"account takeover": "ACCOUNT_TAKEOVER", "mule activity": "MULE_ACTIVITY",
            "social engineering scam": "SOCIAL_ENGINEERING_SCAM", "card testing": "CARD_TESTING",
            "dormant reactivation": "DORMANT_REACTIVATION", "with no fraud reason": "NONE"}

_FILLER_RE = re.compile(
    r"^(?:once|when|if|after|as soon as)?\s*(?:that|it|this|the rule|all of that|this rule)\s+"
    r"(?:matches|happens|is the case|is true|holds)$|^(?:then|and|also|so|otherwise|in that case)$", re.I)


def _outcome(s: str):
    decisions = {m.group(1).upper() for m in _DECISION_RE.finditer(s)}
    reasons = {(m.group(1) or m.group(2)).lower() for m in _REASON_RE.finditer(s)}
    stop_t, stop_f = bool(_STOP_T_RE.search(s)), bool(_STOP_F_RE.search(s))
    if len(decisions) != 1 or len(reasons) != 1 or stop_t == stop_f:
        raise _Fail("outcome")
    decision = decisions.pop()
    freeze = bool(_FREEZE_RE.search(s))
    if freeze and decision != "DECLINE":
        raise _Fail("freeze on non-decline")
    then = {"decision": decision, "reason": _REASONS[reasons.pop()], "freeze": freeze}
    marked = s
    for rx in (_DECISION_RE, _REASON_RE, _FREEZE_RE, _STOP_T_RE, _STOP_F_RE):
        marked = rx.sub(" | ", marked)
    return then, stop_t, marked


def _condition_text(marked: str) -> str:
    chunks = re.split(r"\||(?<=[.!?])\s+", marked)
    found = []
    for c in chunks:
        c = c.strip()
        c = re.sub(r"^[\s,.;:]+|[\s,.;:]+$", "", c)
        c = re.sub(r"^(?:and|then|also|,)\s+", "", c, flags=re.I)
        c = re.sub(r"\s+(?:and|then|,)$", "", c, flags=re.I)
        c = re.sub(r"^(?:if|when|whenever|only if|in case)\s+", "", c, flags=re.I)
        c = re.sub(r"[\s,.;:]+$", "", c)
        c = re.sub(r",?\s*then$", "", c, flags=re.I)
        if not c or not re.search(r"[a-z]", c, re.I) or _FILLER_RE.match(c):
            continue
        found.append(c)
    if len(found) != 1:
        raise _Fail(f"condition chunks: {found}")
    return found[0]


# ---------------------------------------------------------------- normalisation of fixed phrases

def _normalise(s: str) -> str:
    s = re.sub(r"\ball of an empty list of conditions(?: are met| is met| hold| are true)?,?\s*which is always true",
               " ALLEMPTY ", s, flags=re.I)
    s = re.sub(r"\bany(?: one)? of an empty list of conditions(?: is met| holds| is true)?,?\s*which is never true",
               " ANYEMPTY ", s, flags=re.I)
    s = re.sub(r"\bone of an empty list of values,?\s*which is never true", " one of EMPTYLIST ", s, flags=re.I)
    s = re.sub(r"\bnone of an empty list of values,?\s*which is always true", " none of EMPTYLIST ", s, flags=re.I)
    s = re.sub(r"\bcontains any of (?:these|the following),?\s*ignoring case\s*:?", " containsanyof ", s, flags=re.I)
    s = re.sub(r",?\s*(?:with\s+)?(?:this one included|including this one|this one counted|counting this one|"
               r"this one also counts|this event included|including this event|including the current one|"
               r"the current one included)(?:\s+(?:too|as well|also))?(?:\s*,(?!\s*(?:and|or)\b))?", " INCL ", s,
               flags=re.I)
    s = re.sub(r",?\s*(?:not counting this one|this one not counted|excluding this one)", " EXCL ", s, flags=re.I)
    s = re.sub(r"\b(?:of|for) (?:at least 10000(?: taka)?|10000(?: taka)? or more)(?: taka)?(?: each)?\b", " BIGAMT ", s,
               flags=re.I)
    s = re.sub(r"\b(?:of|for) (?:at most 100(?: taka)?|no more than 100(?: taka)?|100(?: taka)? or less)(?: taka)?"
               r"(?: each)?\b", " SMALLAMT ", s, flags=re.I)
    s = re.sub(r"\baged (\d+) or (?:more|older)\b", r" AGED\1PLUS ", s, flags=re.I)
    return re.sub(r"\s+", " ", s).strip()


# ---------------------------------------------------------------- operator phrases

_UNIT = r"(?:\s*(?:taka|tk|minutes?|mins?|days?|times?|percent|%|hours?|payments?|logins?|transfers?))?"
_OPS = [
    ("is_missing", re.compile(r"\b(?:is|are|was)\s+missing or null\b", re.I)),
    ("contains_any", re.compile(r"\bcontainsanyof\s*(?P<list>.+)$", re.I)),
    ("not_in", re.compile(r"\b(?:is|are|was)\s+none of(?: these| the following)?(?: values)?\s*:?\s*(?P<list>.+)$",
                          re.I)),
    ("in", re.compile(r"\b(?:is|are|was)\s+one of(?: these| the following)?(?: values)?\s*:?\s*(?P<list>.+)$", re.I)),
    ("neq", re.compile(r"\b(?:is not equal to|is something other than|is anything other than|does not equal|"
                       r"is different from)\s+(?P<v>the number -?\d+|the string qq\d+qq|qq\d+qq|-?\d+|true|false|null|"
                       r"[A-Za-z0-9_+\-]+)", re.I)),
    ("gte", re.compile(r"(?P<v>-?\d+)" + _UNIT + r"(?:\s+ago)?\s+or more\b|\bat least\s+(?P<v2>-?\d+)", re.I)),
    ("lte", re.compile(r"(?P<v>-?\d+)" + _UNIT + r"(?:\s+ago)?\s+or less\b|\bno more than\s+(?P<v2>-?\d+)", re.I)),
    ("gt", re.compile(r"(?<!no )\bmore than\s+(?P<v>-?\d+)", re.I)),
    ("lt", re.compile(r"\b(?:less|fewer) than\s+(?P<v>-?\d+)", re.I)),
    ("eq", re.compile(r"\b(?:is equal to|equals|is exactly|is|are|was)\s+(?P<v>(?:the number -?\d+|the string qq\d+qq|"
                      r"qq\d+qq|-?\d+|true|false|null|the boolean (?:true|false))(?:\s*(?:taka|minutes|days))?)\s*$",
                      re.I)),
]


def _op_matches(s: str):
    out = []
    for op, rx in _OPS:
        for m in rx.finditer(s):
            out.append((op, m))
    return out


def _count_ops(s: str) -> int:
    n = 0
    spans = []
    for op, m in _op_matches(s):
        if any(m.start() < e and s_ < m.end() for s_, e in spans):
            continue
        spans.append((m.start(), m.end()))
        n += 1
    return n + len(_implicit_all(s))


# ---------------------------------------------------------------- implicit leaves (no operator word)

_RAILS = {"npsb": "NPSB", "beftn": "BEFTN", "rtgs": "RTGS", "internal": "INTERNAL"}
_SEGMENTS = {"student": "STUDENT", "salaried": "SALARIED", "business": "BUSINESS", "elderly": "ELDERLY",
             "expat family": "EXPAT_FAMILY", "expat-family": "EXPAT_FAMILY", "general": "GENERAL"}
_TYPES = {"transfer": "TRANSFER", "mfs cash-out": "MFS_CASHOUT", "mfs cash out": "MFS_CASHOUT",
          "mfs cashout": "MFS_CASHOUT", "cash-out": "MFS_CASHOUT", "card payment": "CARD_TXN",
          "bill payment": "BILL_PAY", "login": "LOGIN", "sim swap": "SIM_SWAP", "device change": "DEVICE_CHANGE",
          "password reset": "PASSWORD_RESET", "beneficiary add": "BENEFICIARY_ADD", "salary credit": "SALARY_CREDIT",
          "incoming remittance": "REMITTANCE_IN", "remittance": "REMITTANCE_IN", "analyst verdict": "ANALYST_VERDICT"}

_IMPLICIT = [
    (re.compile(r"\b(?:payee|recipient|someone|account)\b[^,]*\b(?:has|have|had)\s+never\s+(?:been\s+)?paid\b|"
                r"\bnever paid (?:before|them|this payee)|\bnew payee\b|^the (?:payee|recipient) is new$", re.I),
     lambda m: ("counterparty.is_new", "eq", True)),
    (re.compile(r"\bpayee\b[^,]*\b(?:has been|was|is)\s+confirmed\s+(?:as\s+)?(?:a\s+)?fraud|"
                r"\bconfirmed\s+(?:the|this|that)\s+(?:payee|recipient)\s+(?:as|to be)\s+(?:a\s+)?fraud|"
                r"\b(?:payee|recipient)\b[^,]*\bis\s+an?\s+confirmed\s+fraud", re.I),
     lambda m: ("counterparty.confirmed_fraud", "eq", True)),
    (re.compile(r"\b(?:place|city|district|location)\b[^,]*\b(?:is|was)\s+(?:in\s+)?(?:the customer's|their|his|her)\s+"
                r"usual\s+(?:city|district|place)(?: or district)?$|\b(?:made|happened|is)\s+in\s+(?:the customer's|their)\s+"
                r"usual\s+(?:city|district)$", re.I),
     lambda m: ("txn.geo_is_home", "eq", True)),
    (re.compile(r"\b(?:sent|made|paid|going)\s+(?:by|over|via|through|on)\s+(npsb|beftn|rtgs)\b", re.I),
     lambda m: ("event.rail", "eq", _RAILS[m.group(1).lower()])),
    (re.compile(r"\b(?:it'?s|it is|this is)\s+an?\s+internal transfer\b", re.I),
     lambda m: ("event.rail", "eq", "INTERNAL")),
    (re.compile(r"^(?:it'?s|it is|this is|the event is)\s+an?\s+(transfer|mfs cash-?\s?out|card payment|bill payment)$",
                re.I),
     lambda m: ("event.type", "eq", _TYPES[m.group(1).lower().replace("cash out", "cash-out")
                                         .replace("cashout", "cash-out")])),
    (re.compile(r"\b(?:the customer is (?:an? )?|(?:it'?s|it is) (?:from )?an? )(elderly|student|salaried|business|"
                r"expat[ -]family|general)(?: customer)?$", re.I),
     lambda m: ("event.customer.segment", "eq", _SEGMENTS[m.group(1).lower()])),
    (re.compile(r"\bAGED(\d+)PLUS\b", re.I),
     lambda m: ("event.customer.age_band", "eq", "60+") if m.group(1) == "60" else None),
    (re.compile(r"\b(?:made|paid|used)\s+online\b|\bonline card payment\b", re.I),
     lambda m: ("event.entry_mode", "eq", "ONLINE")),
    (re.compile(r"\bat a point of sale\b|\bin person at a shop\b", re.I),
     lambda m: ("event.entry_mode", "eq", "POS")),
]


def _implicit_all(s: str):
    out = []
    for rx, f in _IMPLICIT:
        m = rx.search(s)
        if m:
            r = f(m)
            if r:
                out.append(r)
    return out


# ---------------------------------------------------------------- condition grammar

_WORD_RE = re.compile(r"[A-Za-z']+|[,;:]")


def _split_points(s: str, words: tuple):
    """Character offsets of depth-0 connector words (and/or) or commas, honouring both/either nesting."""
    stack: list[str] = []
    points = []
    for m in _WORD_RE.finditer(s):
        w = m.group(0).lower()
        if w == "both":
            stack.append("and")
        elif w == "either":
            stack.append("or")
        elif w in ("and", "or"):
            if w == "or" and re.match(r"\s+(?:more|less|older|younger|null|fewer|later|earlier)\b", s[m.end():], re.I):
                continue  # part of an operator phrase: "50000 or more", "missing or null"
            if stack and stack[-1] == w:
                stack.pop()
                continue
            if not stack and w in words:
                points.append((m.start(), m.end(), w))
        elif w in (",", ";") and not stack and w in words:
            points.append((m.start(), m.end(), w))
    return points


_VALUE_ONLY = re.compile(r"^(?:and |or )?(?:qq\d+qq|-?\d+|true|false|null|the number -?\d+|the string qq\d+qq|"
                         r"[A-Z][A-Z0-9_+\-]*|\d+-\d+|60\+)$", re.I)


def _list_items(s: str):
    """Split a spoken list at depth-0 commas; return (items, connector)."""
    pts = _split_points(s, (",", ";"))
    if not pts:
        return [s], None
    items, prev = [], 0
    for a, b, _ in pts:
        items.append(s[prev:a])
        prev = b
    items.append(s[prev:])
    merged: list[str] = []
    for it in (x.strip() for x in items):
        if not it:
            continue
        if merged and _VALUE_ONLY.match(it):
            merged[-1] += ", " + it
        else:
            merged.append(it)
    conns = set()
    cleaned = []
    for i, it in enumerate(merged):
        m = re.match(r"^(and|or)\s+", it, re.I)
        if m:
            conns.add(m.group(1).lower())
            it = it[m.end():]
        cleaned.append(it)
    if len(cleaned) > 1 and not conns and _count_ops(s) - len(_implicit_all(s)) <= 1:
        # commas around an aside ("payees it never paid before, in the 90 minutes before this one, is ..."):
        # a single comparison is one leaf, not a list
        return [re.sub(r"\s*[,;]\s*", " ", s).strip()], None
    if len(cleaned) > 1 and len(conns) != 1:
        raise _Fail("list connector")
    return cleaned, (conns.pop() if conns else None)


_INTRO_ALL = re.compile(
    r"^(?:the following |these )?(?:two|three|four|five|six|\d+|all|both)\s+(?:things|conditions)"
    r"(?:\s+(?:come together|are all true|are true|all hold|hold|happen together|all apply|apply|are met))?\s*:\s*(.+)$|"
    r"^all of (?:these|the following)(?:\s+(?:things|conditions))?(?:\s+(?:are true|hold|are met))?\s*:\s*(.+)$",
    re.I)
_INTRO_ANY = re.compile(
    r"^(?:any one|any|at least one|one or more|either one) of (?:these|the following)(?:\s+(?:things|conditions))?"
    r"(?:\s+(?:is true|holds|happens|is met))?\s*:\s*(.+)$", re.I)
_LEAD_FILLER = re.compile(
    r"^(?:on top of (?:both of )?(?:that|those|these|this|them)(?: (?:two|conditions|things))?,?\s*|also,?\s*|"
    r"in addition,?\s*|additionally,?\s*|that\s+|the fact that\s+)", re.I)


def _cond(s: str, m: _Masked, depth=0):
    if depth > 12:
        raise _Fail("depth")
    s = s.strip().strip(",;:. ")
    while True:
        new = _LEAD_FILLER.sub("", s, count=1).strip()
        if new == s:
            break
        s = new
    if not s:
        raise _Fail("empty")
    if s == "ALLEMPTY":
        return {"all": []}
    if s == "ANYEMPTY":
        return {"any": []}
    nm = re.match(r"^it is not the case that\s+(.+)$", s, re.I)
    if nm:
        return {"not": _cond(nm.group(1), m, depth + 1)}
    for rx, key in ((_INTRO_ALL, "all"), (_INTRO_ANY, "any")):
        im = rx.match(s)
        if im:
            body = im.group(1) or (im.group(2) if im.lastindex and im.lastindex >= 2 else None)
            items, conn = _list_items(body)
            if len(items) == 1:
                items, conn = _binary_items(body)
            if conn and conn != ("and" if key == "all" else "or"):
                raise _Fail("intro/connector mismatch")
            return {key: [_cond(x, m, depth + 1) for x in items]}
    bm = re.match(r"^(both|either)\s+(.+)$", s, re.I)
    if bm:
        word = "and" if bm.group(1).lower() == "both" else "or"
        return _binary(bm.group(2), word, m, depth)
    # a flat spoken list "A, B, and C"
    items, conn = _list_items(s)
    if len(items) > 1:
        return {"all" if conn == "and" else "any": [_cond(x, m, depth + 1) for x in items]}
    # bare "A and B" / "A or B": split when both sides parse on their own (implicit leaves such as
    # "the customer is elderly" have no operator word, so the operator count alone can miss them)
    for word in ("and", "or"):
        pts = _split_points(s, (word,))
        if pts:
            try:
                return _binary(s, word, m, depth, top=True)
            except _Fail:
                pass
    return _leaf(s, m)


def _binary_items(s: str):
    for word in ("and", "or"):
        pts = _split_points(s, (word,))
        if pts:
            return [s[:pts[0][0]], s[pts[0][1]:]], word
    return [s], None


def _binary(s: str, word: str, m: _Masked, depth: int, top=False):
    """Split 'X <word> Y' at a depth-0 connector; try each candidate until both sides parse."""
    pts = _split_points(s, (word,))
    last_err = None
    for a, b, _ in pts:
        left, right = s[:a].strip(" ,"), s[b:].strip(" ,")
        try:
            parts = [_cond(left, m, depth + 1), _cond(right, m, depth + 1)]
        except _Fail as e:
            last_err = e
            continue
        key = "all" if word == "and" else "any"
        # flatten "A and B and C" said as a bare chain
        flat = []
        for p in parts:
            flat.extend(p[key] if top and key in p and len(p) == 1 else [p])
        return {key: flat}
    raise _Fail(f"binary split: {last_err}")


# ---------------------------------------------------------------- leaves

def _value(tok: str, m: _Masked):
    tok = tok.strip().strip(".,;")
    tok = re.sub(r"\s*(?:taka|minutes|days)$", "", tok, flags=re.I)
    mm = re.fullmatch(r"(?:the string\s+)?qq(\d+)qq", tok, re.I)
    if mm:
        return m.quotes[int(mm.group(1))]
    mm = re.fullmatch(r"(?:the number\s+)?(-?\d+)", tok, re.I)
    if mm:
        return int(mm.group(1))
    low = tok.lower().removeprefix("the boolean ").strip()
    if low in ("true", "false"):
        return low == "true"
    if low == "null":
        return None
    raise _Fail(f"value {tok!r}")


_ENUM_WORDS = {
    "event.rail": _RAILS,
    "event.customer.segment": _SEGMENTS,
    "event.entry_mode": {"online": "ONLINE", "pos": "POS", "point of sale": "POS"},
    "event.type": _TYPES,
    "event.verdict": {"fraud": "FRAUD", "legit": "LEGIT"},
}


def _enum_value(fact: str, tok: str, m: _Masked):
    tok = tok.strip().strip(".,;")
    if fact in _ENUM_WORDS and not re.search(r"qq\d+qq", tok):
        key = re.sub(r"^(?:an?|the)\s+", "", tok.lower()).strip()
        key = re.sub(r"\s+(?:customers?|transfers?|payments?)$", "", key)
        if key.upper() in _ENUM_WORDS[fact].values():
            return key.upper()
        if key in _ENUM_WORDS[fact]:
            return _ENUM_WORDS[fact][key]
    if fact == "event.customer.age_band" and re.fullmatch(r"\d+-\d+|60\+", tok):
        return tok
    return _value(tok, m)


def _values(lst: str, fact: str, m: _Masked):
    lst = lst.strip().strip(".")
    if lst.strip() == "EMPTYLIST":
        return []
    parts = re.split(r"\s*,\s*(?:and\s+|or\s+)?|\s+(?:and|or)\s+", lst)
    return [_enum_value(fact, p, m) for p in parts if p.strip()]


def _window(t: str):
    w = re.search(r"\b(?:in|during|over|within)\s+the\s+(?:last\s+|past\s+|previous\s+)?(\d+)\s+minutes?\b", t)
    if not w:
        w = re.search(r"\b(\d+)\s+minutes?\s+before\s+(?:this|the current)\b", t)
    return int(w.group(1)) if w else None


def _leaf(s: str, m: _Masked):
    imp = _implicit_all(s)
    ops = [(op, x) for op, x in _op_matches(s)]
    if not ops:
        if len(imp) == 1:
            f, op, v = imp[0]
            return {"fact": f, "op": op, "value": v}
        raise _Fail(f"leaf without operator: {s!r}")
    # prefer the most specific operator: explicit list/missing/neq ops first, then numeric, then eq
    order = [o for o, _ in _OPS]
    op, om = sorted(ops, key=lambda x: order.index(x[0]))[0]
    numeric = [x for x in ops if x[0] in ("gte", "lte", "gt", "lt")]
    if len({(x[1].start(), x[1].end()) for x in numeric}) > 1:
        raise _Fail("several numeric comparisons in one leaf")
    text = m.unparen(s).lower()
    window = _window(text)
    rest = (s[:om.start()] + " " + s[om.end():]).strip()
    fact = _fact(m.unparen(rest).lower(), text, window, op)
    if fact is None:
        raise _Fail(f"no keyword for {s!r}")
    if op == "is_missing":
        value = None
    elif op in ("in", "not_in", "contains_any"):
        value = _values(om.group("list"), fact, m)
        if op == "contains_any" and not all(isinstance(v, str) for v in value):
            raise _Fail("contains_any values")
    elif op in ("gte", "lte", "gt", "lt"):
        g = om.groupdict()
        value = int(g.get("v") or g.get("v2"))
        if fact == "event.customer.age_band":
            raise _Fail("age band compared numerically")
    else:
        value = _enum_value(fact, om.group("v"), m)
    return {"fact": fact, "op": op, "value": value}


def _has(t, *ws):
    return any(w in t for w in ws)


_OUT_RE = re.compile(r"outgoing payments?|transfers?,? (?:mfs )?cash-?outs?,? card payments?,? (?:or|and) bill payments?")


def _fact(phrase: str, t: str, w, op):
    """The one keyword the leaf's words describe. phrase = leaf without its operator; t = whole leaf."""
    since = bool(re.search(r"\bago\b|\bsince\b|minutes (?:have )?passed|how long", t)) and w is None
    maxx = _has(t, "largest", "biggest", "highest", "maximum", "max ")
    summ = bool(re.search(r"\btotal\b|\bsum\b|\badd(?:s|ed)? up\b|\bcombined\b|altogether|in total", t))
    distinct = _has(t, "different", "distinct")
    incl = "incl" in t
    W = w

    def win(name_fmt, allowed):
        if W is None:
            return None
        return name_fmt.format(W) if W in allowed else name_fmt.format(W) + "_undefined"

    # --- history features
    if _has(t, "sim"):
        return "f.mins_since_sim_swap" if since or "swap" in t else None
    if _has(t, "password"):
        if _has(t, "method", "how the password", "how it was reset", "way"):
            return "f.last_reset_method"
        return "f.mins_since_reset" if since else None
    if re.search(r"device change|changed (?:their |the |his |her )?device|moved the account|switched (?:to a new )?device",
                 t):
        if since:
            return "f.mins_since_device_change"
        if _has(t, "new device"):
            return "f.new_device"
        return None
    if _has(t, "beneficiar") or re.search(r"(?:added|saved) (?:this|the) payee", t):
        return "counterparty.mins_since_beneficiary_add" if _has(t, "minute") else None
    if re.search(r"fail\w*\s+(?:to\s+)?log|failed log-?ins?|unsuccessful log|log-?in failures?", t):
        if _has(t, "same device", "this device", "that device", "the device"):
            return "f.dev_fail_30m" if W == 30 else (f"f.dev_fail_{W}m" if W else None)
        if since:
            return "f.mins_since_fail"
        if W == 25:
            return "f.failed_25m"
        if W in (20, 30, 45, 60):
            return f"f.failed_logins_{W}m"
        return f"f.failed_logins_{W}m" if W else None
    if re.search(r"success\w*\s+log|logged in successfully|log(?:ged)? in successfully|last (?:successful )?log-?in", t) \
            and since:
        return "f.mins_since_login"
    if distinct:
        if _has(t, "agent"):
            return "f.agents_90m" if W == 90 else (f"f.agents_{W}m" if W else None)
        if _has(t, "device") and _has(t, "log"):
            if _has(t, "customer", "people", "person") and not _has(t, "devices"):
                return "f.dev_people_60m" if W == 60 else (f"f.dev_people_{W}m" if W else None)
            return "f.devices_60m" if W == 60 else (f"f.devices_{W}m" if W else None)
        if _has(t, "customer", "people", "person") and _has(t, "device"):
            return "f.dev_people_60m" if W == 60 else (f"f.dev_people_{W}m" if W else None)
        if _has(t, "payee", "recipient", "receiving account", "counterparty", "same account they"):
            if W == 15 and incl:
                return "f.senders_15m"
            if W == 30 and incl:
                return "f.cp_senders_30m"
            if W == 60:
                return "f.senders_to_cp_60m" if incl else "f.payers_60m"
            return f"f.senders_{W}m_undefined" if W else None
        return None
    if _has(t, "bigamt") and _has(t, "device"):
        return "f.dev_big_60m" if W == 60 else (f"f.dev_big_{W}m" if W else None)
    if _has(t, "smallamt") and _has(t, "card"):
        return "f.small_card_10m" if W == 10 else (f"f.small_card_{W}m" if W else None)
    if _OUT_RE.search(t):
        if since and not summ:
            return "f.mins_since_out"
        if summ:
            if W == 30 and incl:
                return "f.out_sum_30m_inc"
            if W in (15, 30, 60, 90) and not incl:
                return f"f.out_sum_{W}m"
            return f"f.out_sum_{W}m_undefined" if W else None
        if maxx:
            return None
        if W == 60 and not incl:
            return "f.out_cnt_60m"
        if W in (10, 15, 20, 25, 30) and not incl:
            return f"f.out_count_{W}m"
        return f"f.out_count_{W}m_undefined" if W else None
    if _has(t, "memo") and re.search(r"previous|\blast\b|latest|earlier|most recent|prior", t):
        return "f.last_out_memo" if _has(t, "cash") else "f.last_memo"
    if summ and _has(t, "transfer") and _has(t, "log"):
        return "f.cust_amt_60m" if W == 60 else (f"f.cust_amt_{W}m" if W else None)
    if summ and _has(t, "transfer") and re.search(r"never (?:been )?paid|new payees?|not paid before|first time", t):
        return "f.out_new_sum_90m" if W == 90 else (f"f.out_new_sum_{W}m" if W else None)
    if _has(t, "card payment", "card transaction", "same card", "this card", "the card was used"):
        if maxx:
            if W == 120 and incl:
                return "f.card_max_120m"
            if W == 30 and not incl:
                return "f.card_max_30m"
            return f"f.card_max_{W}m_undefined" if W else None
        if W is not None:
            return {5: "f.card_cnt_5m", 10: "f.card_count_10m", 15: "f.card_txn_15m",
                    30: "f.card_30m"}.get(W, f"f.card_count_{W}m_undefined")
    if _has(t, "cash-out", "cash out", "cashout"):
        if maxx:
            return "f.cash_max_45m" if W == 45 else (f"f.cash_max_{W}m" if W else None)
        if W == 60:
            return "f.cash_count_60m"
        if W == 10:
            return "f.cashouts_10m"
        if W is not None:
            return f"f.cashouts_{W}m_undefined"
    if re.search(r"bill payments?|\bbills\b|\bpaid (?:a |\d+ )?(?:or more )?bills?\b", t) and W is not None:
        return "f.bills_20m" if W == 20 else f"f.bills_{W}m"
    if maxx and _has(t, "transfer") and W is not None:
        return "f.tr_max_60m" if W == 60 else f"f.tr_max_{W}m"
    if W is not None:
        return None  # a windowed count we don't recognise: don't guess
    if re.search(r"\b(?:risk|fraud|credit|trust)\s+(?:score|rating|level)\b|\bscore\b", t):
        return "unknown.risk_score"  # not in the keyword table (§1.6 item 5): a missing fact, never computed

    # --- built-in facts
    if _has(t, "first paid"):
        return "counterparty.first_seen_days"
    if re.search(r"whether .*(?:payee|recipient).*(?:new|never)", t) or _has(t, "payee is new"):
        return "counterparty.is_new"
    if _has(t, "confirmed"):
        return "counterparty.confirmed_fraud"
    if _has(t, "percent", "%", "per cent") and _has(t, "average monthly", "monthly average"):
        return "txn.amount_pct_of_monthly_avg"
    if re.search(r"whether .*usual (?:city|district|place)|is (?:the customer's|their) usual (?:city|district)", t):
        return "txn.geo_is_home"
    if _has(t, "hour"):
        return "txn.hour"
    if _has(t, "balance", "could still spend", "can still spend", "available"):
        return "account.balance"

    # --- event fields
    if _has(t, "average monthly", "monthly average", "monthly outgoing"):
        return "event.customer.avg_monthly_out"
    if _has(t, "last active", "inactive", "last activity"):
        return "event.customer.last_active_days"
    if _has(t, "opened", "account age", "days old", "account is"):
        return "event.customer.account_age_days"
    if _has(t, "age band", "aged", "age group"):
        return "event.customer.age_band"
    if _has(t, "segment"):
        return "event.customer.segment"
    if _has(t, "memo", "note", "message"):
        return "event.memo"
    if _has(t, "rail"):
        return "event.rail"
    if _has(t, "merchant"):
        if _has(t, "country"):
            return "event.merchant.country"
        if _has(t, "categor", "sells", "kind of merchant", "type of merchant"):
            return "event.merchant.category"
        return "event.merchant.id"
    if _has(t, "biller", "kind of bill", "type of bill", "bill categor"):
        return "event.biller_category"
    if _has(t, "entry mode", "how the card was used"):
        return "event.entry_mode"
    if _has(t, "payee", "recipient", "counterparty"):
        if _has(t, "bank"):
            return "event.counterparty.bank"
        if _has(t, "name"):
            return "event.counterparty.name"
        if _has(t, "account"):
            return "event.counterparty.account_id"
        return None
    if _has(t, "agent"):
        return "event.agent_id"
    if _has(t, "card"):
        return "event.card_id"
    if _has(t, "device"):
        return "event.device_id"
    if _has(t, "usual city", "usual district", "home city", "home district"):
        return "event.customer.home_geo"
    if _has(t, "city", "district", "place", "location", "made from", "geo"):
        return "event.geo"
    if _has(t, "amount"):
        return "event.amount"
    if _has(t, "event type", "kind of event", "type of event"):
        return "event.type"
    if _has(t, "customer id", "customer's id"):
        return "event.customer.id"
    return None


# ---------------------------------------------------------------- entry point

def parse(text: str):
    try:
        m = _Masked(text)
        then, stop, marked = _outcome(m.text)
        cond_text = _normalise(_condition_text(marked))
        when = _cond(cond_text, m)
        return {"when": _clean(when), "then": then, "stop": stop}
    except (_Fail, ValueError, IndexError, KeyError, TypeError, AttributeError):
        return None


def _clean(c):
    """Undefined-window names keep a marker suffix while parsing; strip it (they are simply missing facts)."""
    if "all" in c or "any" in c:
        k = "all" if "all" in c else "any"
        return {k: [_clean(x) for x in c[k]]}
    if "not" in c:
        return {"not": _clean(c["not"])}
    return dict(c, fact=c["fact"].removesuffix("_undefined"))
