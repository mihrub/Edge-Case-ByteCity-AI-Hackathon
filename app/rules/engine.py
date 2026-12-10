"""Running a compiled ruleset against one event (Rule Language §1, Problem Statement §10.2 step 4)."""
from dataclasses import dataclass, field

from app.facts import is_reported_fact
from app.features import MISSING
from app.rules.ast import evaluate, facts_of

SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


@dataclass
class Ruleset:
    version: str
    default: dict                       # {"decision", "reason"}
    rules: list = field(default_factory=list)  # compiled rules, all of them (enabled or not)

    @property
    def ordered(self):
        """Enabled rules: priority ascending, ties by id in code-point order."""
        return sorted((r for r in self.rules if r["enabled"]), key=lambda r: (r["priority"], r["id"]))

    def reported_facts(self) -> list:
        """Every non-event fact read by any enabled rule (whether or not it ran)."""
        out: list = []
        for r in self.ordered:
            facts_of(r["when"], out)
        return [f for f in out if is_reported_fact(f)]


@dataclass
class RuleResult:
    decision: str
    reason_codes: list
    matched: list          # compiled rules that matched, in evaluation order
    facts: dict


def combine(matched: list, default: dict) -> tuple[str, list]:
    """Final decision and reason codes from the matched rules.

    Organiser clarification: the strictest decision wins (DECLINE > HOLD >
    APPROVE), and reason_codes hold only the reasons of matched rules whose
    decision is that winning decision, in evaluation order, de-duplicated,
    with NONE dropped when another reason is present. matched_rules (built by
    the caller) still lists every matched rule.
    """
    if not matched:
        return default["decision"], [default["reason"]]
    decision = max((r["then"]["decision"] for r in matched), key=SEVERITY.__getitem__)
    reasons: list = []
    for r in matched:
        if r["then"]["decision"] == decision and r["then"]["reason"] not in reasons:
            reasons.append(r["then"]["reason"])
    if len(reasons) > 1 and "NONE" in reasons:
        reasons.remove("NONE")
    return decision, reasons


def run_rules(ruleset: Ruleset, ctx) -> RuleResult:
    matched = []
    for rule in ruleset.ordered:
        if evaluate(rule["when"], ctx.get):
            matched.append(rule)
            if rule["stop"]:
                break
    decision, reasons = combine(matched, ruleset.default)
    facts = {}
    for name in ruleset.reported_facts():
        v = ctx.get(name)
        facts[name] = None if v is MISSING else v
    return RuleResult(decision, reasons, matched, facts)
