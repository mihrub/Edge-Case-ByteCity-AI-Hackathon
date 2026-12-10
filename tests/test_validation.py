"""400 error codes (Problem Statement §8.4)."""
from tests.conftest import Night, post, start, ts


async def raw(client, body: bytes):
    r = await client.post("/decide", content=body, headers={"content-type": "application/json"})
    return r.status_code, r.json()


async def test_malformed_json(client):
    assert await raw(client, b"{not json") == (400, {"error": "MALFORMED_JSON"})
    assert await raw(client, b"[1,2]") == (400, {"error": "MALFORMED_JSON"})


async def test_unknown_session(client):
    n = Night()
    assert await post(client, n.login(ts(22, 1), True)) == (400, {"error": "UNKNOWN_SESSION"})


async def test_field_errors(client):
    n = Night()
    await start(client, n)
    base = n.transfer(ts(22, 10), 1000)
    cases = [
        ({k: v for k, v in base.items() if k != "amount"}, "MISSING_FIELD"),
        (dict(base, amount=None), "MISSING_FIELD"),
        (dict(base, amount=True), "INVALID_FIELD"),
        (dict(base, amount=10.5), "INVALID_FIELD"),
        (dict(base, amount=-5), "INVALID_FIELD"),
        (dict(base, amount="100"), "INVALID_FIELD"),
        (dict(base, rail="SWIFT"), "INVALID_FIELD"),
        (dict(base, ts="2026-12-10 22:10:00"), "INVALID_FIELD"),
        (dict(base, ts="2026-12-10T22:10:00Z"), "INVALID_FIELD"),
        (dict(base, type="WIRE"), "UNKNOWN_TYPE"),
        (dict(base, account_id="A-404"), "UNKNOWN_ACCOUNT"),
        (dict(base, counterparty=dict(base["counterparty"], first_seen="yesterday")), "INVALID_FIELD"),
        (dict(base, customer={k: v for k, v in base["customer"].items() if k != "segment"}), "MISSING_FIELD"),
        (dict(base, customer=dict(base["customer"], segment="VIP")), "INVALID_FIELD"),
        (dict(base, rail="INTERNAL", counterparty=dict(base["counterparty"], account_id="A-404")),
         "UNKNOWN_ACCOUNT"),
    ]
    for ev, code in cases:
        assert await post(client, ev) == (400, {"error": code}), (code, ev)


async def test_memo_and_first_seen_may_be_null(client):
    n = Night()
    await start(client, n)
    status, body = await post(client, n.transfer(ts(22, 10), 1000, memo=None))
    assert status == 200 and body["decision"] == "APPROVE"


async def test_received_at_before_ts_is_accepted(client):
    """received_at is network metadata that nothing uses: never reject an event over it."""
    n = Night()
    await start(client, n)
    ev = dict(n.transfer(ts(22, 10), 1000), received_at=ts(22, 9))
    status, body = await post(client, ev)
    assert status == 200 and body["balance_after"] == 99000


async def test_ruleset_version_may_be_any_json_value(client):
    n = Night()
    n.rules = dict(n.rules, version=1)
    status, body = await post(client, n.start())
    assert status == 200 and body["decision"] == "ACK"
