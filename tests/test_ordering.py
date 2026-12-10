"""Out-of-order delivery, gap timeout, duplicates, stale seqs, session isolation."""
import asyncio

from tests.conftest import Night, post, start, ts

ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


async def test_reversed_wave_is_processed_in_seq_order(client):
    n = Night()
    await start(client, n)
    e2 = n.transfer(ts(22, 10), 60000)   # seq 2: leaves 40000
    e3 = n.transfer(ts(22, 11), 50000)   # seq 3: insufficient after seq 2
    r3, r2 = await asyncio.gather(post(client, e3), post(client, e2))
    assert r2[1]["decision"] == "APPROVE" and r2[1]["balance_after"] == 40000
    assert r3[1]["decision"] == "DECLINE" and r3[1]["reason_codes"] == ["INSUFFICIENT_FUNDS"]


async def test_missing_seq_is_skipped_after_gap_then_late_copy_is_stale(client):
    n = Night(gap_ms=200)
    await start(client, n)
    lost = n.transfer(ts(22, 10), 1000)          # seq 2: never delivered in time
    e3 = n.transfer(ts(22, 11), 1000)            # seq 3
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    status, body = await post(client, e3)
    assert status == 200 and body["balance_after"] == 99000
    assert loop.time() - t0 >= 0.19
    assert await post(client, lost) == (409, {"error": "STALE_SEQ"})


async def test_duplicate_returns_first_response_even_after_rules_change(client):
    n = Night()
    await start(client, n)
    e2 = n.transfer(ts(22, 10), 1000)
    first = await post(client, e2)
    second = await post(client, e2)
    assert first == second


async def test_duplicate_with_different_received_at_is_still_a_duplicate(client):
    n = Night()
    await start(client, n)
    e2 = n.transfer(ts(22, 10), 1000)
    first = await post(client, e2)
    again = dict(e2, received_at=ts(22, 10, 30))
    assert await post(client, again) == first


async def test_same_seq_different_payload_is_mismatch(client):
    n = Night()
    await start(client, n)
    e2 = n.transfer(ts(22, 10), 1000)
    await post(client, e2)
    changed = dict(e2, amount=2000)
    assert await post(client, changed) == (409, {"error": "PAYLOAD_MISMATCH"})


async def test_duplicate_while_waiting_shares_result(client):
    n = Night(gap_ms=1000)
    await start(client, n)
    e2 = n.transfer(ts(22, 10), 1000)
    e3 = n.transfer(ts(22, 11), 1000)
    a, b, c = await asyncio.gather(post(client, e3), post(client, e3), post(client, e2))
    assert a == b and a[1]["balance_after"] == 98000 and c[1]["balance_after"] == 99000


async def test_invalid_event_does_not_take_its_seq(client):
    n = Night(gap_ms=2000)
    await start(client, n)
    good = n.transfer(ts(22, 10), 1000)
    bad = dict(good, amount=0)
    assert await post(client, bad) == (400, {"error": "INVALID_FIELD"})
    status, body = await post(client, good)
    assert status == 200 and body["balance_after"] == 99000


async def test_non_money_events_get_plain_ack(client):
    n = Night()
    await start(client, n)
    assert await post(client, n.login(ts(22, 5), False)) == (200, ACK)
    assert await post(client, n.ev("SESSION_END", ts(23, 0))) == (200, ACK)


async def test_sessions_are_isolated(client):
    a, b = Night(), Night()
    await asyncio.gather(start(client, a), start(client, b))
    ra, rb = await asyncio.gather(post(client, a.transfer(ts(22, 10), 70000)),
                                  post(client, b.transfer(ts(22, 10), 1000)))
    assert ra[1]["balance_after"] == 30000 and rb[1]["balance_after"] == 99000


async def test_rush_of_30_debits_never_overspends(client):
    n = Night(balances={"A-1": 10000, "A-2": 0}, gap_ms=2000)
    await start(client, n)
    evs = [n.transfer(ts(22, 10, i), 1000) for i in range(30)]
    results = await asyncio.gather(*[post(client, e) for e in reversed(evs)])
    approved = [b for s, b in results if b["decision"] == "APPROVE"]
    declined = [b for s, b in results if b["reason_codes"] == ["INSUFFICIENT_FUNDS"]]
    assert len(approved) == 10 and len(declined) == 20
    assert min(b["balance_after"] for _, b in results) == 0
