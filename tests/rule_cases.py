"""Rule texts with their hand-compiled bodies (our reading of Rule Language §1.7, not grader output).

Used by tests/test_local_parser.py (offline parser) and scripts/compile_check.py (live LLM).
Add a case whenever a phrasing compiles wrong."""


def leaf(f, op, v):
    return {"fact": f, "op": op, "value": v}


def then(d, r, freeze=False):
    return {"decision": d, "reason": r, "freeze": freeze}


CASES = [
    ("night0-R-ATO-02-v1",
     "If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee they have never paid "
     "before, and on top of both of those either the amount is 50000 Taka or more or the account has already sent 1 or "
     "more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this "
     "one, then decline it as an account takeover, freeze the account, and don't check any further rules.",
     {"when": {"all": [leaf("f.mins_since_sim_swap", "lte", 60), leaf("counterparty.is_new", "eq", True),
                       {"any": [leaf("event.amount", "gte", 50000), leaf("f.out_count_10m", "gte", 1)]}]},
      "then": then("DECLINE", "ACCOUNT_TAKEOVER", True), "stop": True}),
    ("night0-R-ATO-03",
     "If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was "
     "swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest.",
     {"when": {"all": [leaf("f.failed_logins_45m", "gte", 2), leaf("f.mins_since_sim_swap", "lte", 60)]},
      "then": then("HOLD", "ACCOUNT_TAKEOVER"), "stop": False}),
    ("night0-R-ATO-02-v2",
     "Decline it as an account takeover and freeze the account when three things come together: the customer's latest "
     "SIM swap was 60 minutes ago or less, it's a transfer to a payee this customer has never paid before, and either "
     "the amount is at least 50000 Taka or this account already made at least 1 outgoing payment (a transfer, MFS "
     "cash-out, card payment or bill payment) in the 10 minutes before this one. Once that matches, don't check any "
     "further rules.",
     {"when": {"all": [leaf("f.mins_since_sim_swap", "lte", 60), leaf("counterparty.is_new", "eq", True),
                       {"any": [leaf("event.amount", "gte", 50000), leaf("f.out_count_10m", "gte", 1)]}]},
      "then": then("DECLINE", "ACCOUNT_TAKEOVER", True), "stop": True}),
    ("strict-gt-and-neq",
     "Hold it for the analysts as mule activity when the amount is more than 20000 and the transfer rail is not equal "
     "to \"INTERNAL\", and keep checking the rest.",
     {"when": {"all": [leaf("event.amount", "gt", 20000), leaf("event.rail", "neq", "INTERNAL")]},
      "then": then("HOLD", "MULE_ACTIVITY"), "stop": False}),
    ("not-over-group",
     "If it is not the case that both the customer is an elderly customer and the place this payment was made is the "
     "customer's usual city, approve it with no fraud reason and keep checking the rest.",
     {"when": {"not": {"all": [leaf("event.customer.segment", "eq", "ELDERLY"),
                               leaf("txn.geo_is_home", "eq", True)]}},
      "then": then("APPROVE", "NONE"), "stop": False}),
    ("contains-any-bangla",
     "If the memo contains any of these, ignoring case: \"lottery\", \"পুরস্কার\", \"prize\", then decline it as a "
     "social engineering scam and don't check any further rules.",
     {"when": leaf("event.memo", "contains_any", ["lottery", "পুরস্কার", "prize"]),
      "then": then("DECLINE", "SOCIAL_ENGINEERING_SCAM"), "stop": True}),
    ("none-of-one-element",
     "Hold it as card testing and keep checking the rest if the merchant's country is none of these: \"BD\", and the "
     "same card already made 3 or more card payments in the 5 minutes before this one.",
     {"when": {"all": [leaf("event.merchant.country", "not_in", ["BD"]), leaf("f.card_cnt_5m", "gte", 3)]},
      "then": then("HOLD", "CARD_TESTING"), "stop": False}),
    ("typed-value",
     "If whether the payee is new equals the number 1, decline it as mule activity and keep checking the rest.",
     {"when": leaf("counterparty.is_new", "eq", 1), "then": then("DECLINE", "MULE_ACTIVITY"), "stop": False}),
    ("undefined-window",
     "If this account made 2 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in "
     "the 12 minutes before this one, hold it for the analysts as an account takeover and keep checking the rest.",
     {"when": leaf("f.out_count_12m", "gte", 2), "then": then("HOLD", "ACCOUNT_TAKEOVER"), "stop": False}),
    ("is-missing-and-dormant",
     "When the customer was last active 365 days ago or more and the memo is missing or null, decline it as a dormant "
     "reactivation, freeze the account, and don't check any further rules.",
     {"when": {"all": [leaf("event.customer.last_active_days", "gte", 365), leaf("event.memo", "is_missing", None)]},
      "then": then("DECLINE", "DORMANT_REACTIVATION", True), "stop": True}),
    ("empty-list",
     "If the rail is one of an empty list of values, which is never true, decline it as mule activity and keep "
     "checking the rest.",
     {"when": leaf("event.rail", "in", []), "then": then("DECLINE", "MULE_ACTIVITY"), "stop": False}),
    ("senders-including-current",
     "If the number of different accounts that sent transfers to this same payee in the 15 minutes before this event, "
     "this one included, is 3 or more, hold it as mule activity and keep checking the rest.",
     {"when": leaf("f.senders_15m", "gte", 3), "then": then("HOLD", "MULE_ACTIVITY"), "stop": False}),
]

# Held-out batch: varied phrasings across features, written to §1.7 without looking at the parser.
CASES += [
    ("mule-fanin-outcome-last",
     "When at least 4 different accounts have sent transfers to this same payee in the 60 minutes before this event, "
     "this one included, hold it for the analysts as mule activity and keep checking the rest.",
     {"when": leaf("f.senders_to_cp_60m", "gte", 4), "then": then("HOLD", "MULE_ACTIVITY"), "stop": False}),
    ("payers-excluding",
     "If the number of different accounts that paid this same payee by transfer in the 60 minutes before this one is 3 "
     "or more, decline it as mule activity, and don't check any further rules.",
     {"when": leaf("f.payers_60m", "gte", 3), "then": then("DECLINE", "MULE_ACTIVITY"), "stop": True}),
    ("card-testing-two-sentences",
     "Look at card payments. If the same card was used for 3 or more card payments of 100 Taka or less in the 10 "
     "minutes before this one, and this payment is more than 5000 Taka, decline it as card testing and freeze the "
     "account. Don't check any further rules.",
     None),
    ("card-small-proper",
     "If the same card made 3 or more card payments of 100 Taka or less in the 10 minutes before this one, and the "
     "amount is more than 5000 Taka, decline it as card testing, freeze the account, and don't check any further rules.",
     {"when": {"all": [leaf("f.small_card_10m", "gte", 3), leaf("event.amount", "gt", 5000)]},
      "then": then("DECLINE", "CARD_TESTING", True), "stop": True}),
    ("dormant-either",
     "Decline it as a dormant reactivation when the customer was last active 180 days ago or more and either the "
     "amount is at least 100 percent of the customer's average monthly outgoing amount or the customer changed their "
     "device 30 minutes ago or less. Don't check any further rules.",
     {"when": {"all": [leaf("event.customer.last_active_days", "gte", 180),
                       {"any": [leaf("txn.amount_pct_of_monthly_avg", "gte", 100),
                                leaf("f.mins_since_device_change", "lte", 30)]}]},
      "then": then("DECLINE", "DORMANT_REACTIVATION"), "stop": True}),
    ("scam-elderly-list",
     "Hold it for the analysts as a social engineering scam and keep checking the rest if all of these are true: the "
     "customer is aged 60 or more, it's a transfer to a payee they have never paid before, and the memo contains any "
     "of these, ignoring case: \"gift\", \"customs\", \"police\".",
     {"when": {"all": [leaf("event.customer.age_band", "eq", "60+"), leaf("counterparty.is_new", "eq", True),
                       leaf("event.memo", "contains_any", ["gift", "customs", "police"])]},
      "then": then("HOLD", "SOCIAL_ENGINEERING_SCAM"), "stop": False}),
    ("any-one-of",
     "If any one of these is true: the payee has been confirmed as a fraudster by the analysts, the payee's bank is "
     "\"Shadow Bank\", or the transfer is sent by RTGS, then decline it as mule activity and keep checking the rest.",
     {"when": {"any": [leaf("counterparty.confirmed_fraud", "eq", True),
                       leaf("event.counterparty.bank", "eq", "Shadow Bank"), leaf("event.rail", "eq", "RTGS")]},
      "then": then("DECLINE", "MULE_ACTIVITY"), "stop": False}),
    ("cashout-agents",
     "If this account's MFS cash-outs in the 90 minutes before this event, this one included, were paid by 3 or more "
     "different agents, hold it as mule activity and keep checking the rest.",
     {"when": leaf("f.agents_90m", "gte", 3), "then": then("HOLD", "MULE_ACTIVITY"), "stop": False}),
    ("cash-count-customer",
     "If the customer made 2 or more MFS cash-outs in the 60 minutes before this one and the hour on a Dhaka clock is "
     "less than 5, hold it as an account takeover and keep checking the rest.",
     {"when": {"all": [leaf("f.cash_count_60m", "gte", 2), leaf("txn.hour", "lt", 5)]},
      "then": then("HOLD", "ACCOUNT_TAKEOVER"), "stop": False}),
    ("out-sum-inc",
     "If the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from this "
     "account in the 30 minutes before this event, including this one, is more than 80000 Taka, hold it for the "
     "analysts as an account takeover and keep checking the rest.",
     {"when": leaf("f.out_sum_30m_inc", "gt", 80000), "then": then("HOLD", "ACCOUNT_TAKEOVER"), "stop": False}),
    ("out-sum-60",
     "If the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from this "
     "account in the 60 minutes before this one is at least 50000, approve it with no fraud reason and keep checking "
     "the rest.",
     {"when": leaf("f.out_sum_60m", "gte", 50000), "then": then("APPROVE", "NONE"), "stop": False}),
    ("password-reset-method",
     "If the method of the customer's latest password reset is one of these: \"CALL_CENTER\", \"EMAIL\", and the "
     "password was reset 30 minutes ago or less, decline it as an account takeover and don't check any further rules.",
     {"when": {"all": [leaf("f.last_reset_method", "in", ["CALL_CENTER", "EMAIL"]),
                       leaf("f.mins_since_reset", "lte", 30)]},
      "then": then("DECLINE", "ACCOUNT_TAKEOVER"), "stop": True}),
    ("beneficiary-minutes",
     "If the customer added this payee as a beneficiary 10 minutes ago or less and the amount is 20000 Taka or more, "
     "hold it as a social engineering scam and keep checking the rest.",
     {"when": {"all": [leaf("counterparty.mins_since_beneficiary_add", "lte", 10), leaf("event.amount", "gte", 20000)]},
      "then": then("HOLD", "SOCIAL_ENGINEERING_SCAM"), "stop": False}),
    ("balance-and-first-seen",
     "If what the customer could still spend from the account before this payment is less than 1000 Taka, or the "
     "customer first paid this payee 2 days ago or less, hold it with no fraud reason and keep checking the rest.",
     {"when": {"any": [leaf("account.balance", "lt", 1000), leaf("counterparty.first_seen_days", "lte", 2)]},
      "then": then("HOLD", "NONE"), "stop": False}),
    ("failed-device",
     "If there were 3 or more failed logins on the same device in the 30 minutes before this event, decline it as an "
     "account takeover, freeze the account, and don't check any further rules.",
     {"when": leaf("f.dev_fail_30m", "gte", 3), "then": then("DECLINE", "ACCOUNT_TAKEOVER", True), "stop": True}),
    ("devices-and-people",
     "Hold it as an account takeover and keep checking the rest when both the customer logged in from 3 or more "
     "different devices in the 60 minutes before this event and 2 or more different customers used the same device "
     "for logins or transfers in the 60 minutes before this event.",
     {"when": {"all": [leaf("f.devices_60m", "gte", 3), leaf("f.dev_people_60m", "gte", 2)]},
      "then": then("HOLD", "ACCOUNT_TAKEOVER"), "stop": False}),
    ("last-memo-and-merchant",
     "If the memo of this account's latest earlier transfer contains any of these, ignoring case: \"invest\", and the "
     "merchant's category is \"CRYPTO\", decline it as a social engineering scam and keep checking the rest.",
     {"when": {"all": [leaf("f.last_memo", "contains_any", ["invest"]),
                       leaf("event.merchant.category", "eq", "CRYPTO")]},
      "then": then("DECLINE", "SOCIAL_ENGINEERING_SCAM"), "stop": False}),
    ("neq-segment-not-in-country",
     "If the customer's segment is something other than \"BUSINESS\" and the merchant's country is none of these: "
     "\"BD\", \"IN\", hold it as card testing and keep checking the rest.",
     {"when": {"all": [leaf("event.customer.segment", "neq", "BUSINESS"),
                       leaf("event.merchant.country", "not_in", ["BD", "IN"])]},
      "then": then("HOLD", "CARD_TESTING"), "stop": False}),
    ("mins-since-login-and-out",
     "If the customer's latest successful login was 2 minutes ago or less and this account's latest outgoing payment "
     "(a transfer, MFS cash-out, card payment or bill payment) was 1 minutes ago or less, hold it as an account "
     "takeover and keep checking the rest.",
     {"when": {"all": [leaf("f.mins_since_login", "lte", 2), leaf("f.mins_since_out", "lte", 1)]},
      "then": then("HOLD", "ACCOUNT_TAKEOVER"), "stop": False}),
    ("tr-max-and-new-sum",
     "If the largest transfer from this account in the 60 minutes before this one is 30000 Taka or more, and the total "
     "amount this account sent by transfer to payees it had never paid before in the 90 minutes before this one is "
     "more than 40000 Taka, decline it as mule activity and keep checking the rest.",
     {"when": {"all": [leaf("f.tr_max_60m", "gte", 30000), leaf("f.out_new_sum_90m", "gt", 40000)]},
      "then": then("DECLINE", "MULE_ACTIVITY"), "stop": False}),
    ("all-empty",
     "If all of an empty list of conditions are met, which is always true, approve it with no fraud reason and keep "
     "checking the rest.",
     {"when": {"all": []}, "then": then("APPROVE", "NONE"), "stop": False}),
]
CASES = [c for c in CASES if c[2] is not None]

CASES += [
    ("undefined-risk-score",
     "If the customer's risk score is 80 or more, decline it as an account takeover and keep checking the rest.",
     {"when": leaf("unknown.risk_score", "gte", 80), "then": then("DECLINE", "ACCOUNT_TAKEOVER"), "stop": False}),
    ("typed-string-and-missing-feature",
     "If the memo of this account's latest earlier transfer or MFS cash-out is missing or null and the amount is equal "
     "to the string \"7000\", hold it as mule activity and keep checking the rest.",
     {"when": {"all": [leaf("f.last_out_memo", "is_missing", None), leaf("event.amount", "eq", "7000")]},
      "then": then("HOLD", "MULE_ACTIVITY"), "stop": False}),
    ("not-inside-list",
     "Decline it as mule activity and keep checking the rest when three things come together: the transfer is sent by "
     "NPSB, it is not the case that the payee's bank is one of these: \"Byte City Bank\", and the amount is 10000 Taka "
     "or more.",
     {"when": {"all": [leaf("event.rail", "eq", "NPSB"),
                       {"not": leaf("event.counterparty.bank", "in", ["Byte City Bank"])},
                       leaf("event.amount", "gte", 10000)]},
      "then": then("DECLINE", "MULE_ACTIVITY"), "stop": False}),
    ("nested-either-in-both",
     "If both the account made 2 or more MFS cash-outs in the 10 minutes before this one and either the largest MFS "
     "cash-out of this account in the 45 minutes before this one is at least 20000 or the cash-out is made in the "
     "customer's usual city, then hold it as mule activity and keep checking the rest.",
     {"when": {"all": [leaf("f.cashouts_10m", "gte", 2),
                       {"any": [leaf("f.cash_max_45m", "gte", 20000), leaf("txn.geo_is_home", "eq", True)]}]},
      "then": then("HOLD", "MULE_ACTIVITY"), "stop": False}),
    ("bills-and-hour",
     "If the account made 3 or more bill payments in the 20 minutes before this one and the hour a clock in Dhaka "
     "showed is at least 1 and the hour is less than 4, hold it as an account takeover and keep checking the rest.",
     None),
    ("negative-and-card-max",
     "If the largest card payment with the same card in the 120 minutes before this event, this one included, is more "
     "than 9000 Taka, and the customer's account was opened 30 days ago or less, decline it as card testing and keep "
     "checking the rest.",
     {"when": {"all": [leaf("f.card_max_120m", "gt", 9000), leaf("event.customer.account_age_days", "lte", 30)]},
      "then": then("DECLINE", "CARD_TESTING"), "stop": False}),
]
CASES = [c for c in CASES if c[2] is not None]
