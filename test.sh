#!/usr/bin/env bash
# Night Watch black-box API test runner.
# Requirements: bash, curl, jq. Optional: python3.
# Usage: ./test.sh --host 127.0.0.1 [--port 8000]
#        ./test.sh --base-url https://your-service.example
#        ./test.sh --host 127.0.0.1 --config-file config.json
#
# IMPORTANT:
# - This is a broad contract/regression suite, not a way to know hidden expected
#   rule outcomes. Exact rule/fact tests require the official Rule Language PDF
#   and Night_0 JSON. Use --night0 to replay that JSON if it is an event array.
# - The default empty ruleset/config is a starter. If your implementation uses
#   a different valid rules/default schema, pass your own config JSON file.

set -uo pipefail

HOST="127.0.0.1"
PORT="8000"
BASE_URL=""
TIMEOUT="8"
CONFIG_FILE=""
NIGHT0_FILE=""
VERBOSE=0

usage() {
  cat <<'EOF'
Night Watch API tester

Options:
  --host HOST          Hostname/IP (default: 127.0.0.1)
  --port PORT          Port (default: 8000)
  --base-url URL       Full base URL, e.g. https://example.com
  --timeout SECONDS    curl timeout (default: 8)
  --config-file FILE   JSON config object used in SESSION_START
  --night0 FILE        Optional Night 0 JSON event array/object to replay
  -v, --verbose        Print request/response details
  -h, --help           Show help

Examples:
  ./test.sh --host 127.0.0.1 --port 8000
  ./test.sh --base-url https://nightwatch.example.com
  ./test.sh --host 127.0.0.1 --config-file ./my-config.json --night0 ./Night_Watch_Night_0.json
EOF
}

while (($#)); do
  case "$1" in
    --host) HOST="${2:?missing host}"; shift 2 ;;
    --port) PORT="${2:?missing port}"; shift 2 ;;
    --base-url) BASE_URL="${2:?missing URL}"; shift 2 ;;
    --timeout) TIMEOUT="${2:?missing timeout}"; shift 2 ;;
    --config-file) CONFIG_FILE="${2:?missing file}"; shift 2 ;;
    --night0) NIGHT0_FILE="${2:?missing file}"; shift 2 ;;
    -v|--verbose) VERBOSE=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1"; usage; exit 2 ;;
  esac
done

if [[ -z "$BASE_URL" ]]; then
  BASE_URL="http://${HOST}:${PORT}"
fi
BASE_URL="${BASE_URL%/}"
DECIDE_URL="${BASE_URL}/decide"
HEALTH_URL="${BASE_URL}/health"

for bin in curl jq; do
  if ! command -v "$bin" >/dev/null 2>&1; then
    echo "Missing dependency: $bin"
    exit 2
  fi
done

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

PASS=0
FAIL=0
SKIP=0
TOTAL=0

green() { printf '\033[32m%s\033[0m\n' "$*"; }
red()   { printf '\033[31m%s\033[0m\n' "$*"; }
yellow(){ printf '\033[33m%s\033[0m\n' "$*"; }
blue()  { printf '\033[34m%s\033[0m\n' "$*"; }

report() {
  local status="$1" name="$2" detail="${3:-}"
  TOTAL=$((TOTAL+1))
  case "$status" in
    PASS) PASS=$((PASS+1)); green "  [PASS] $name ${detail}" ;;
    FAIL) FAIL=$((FAIL+1)); red   "  [FAIL] $name ${detail}" ;;
    SKIP) SKIP=$((SKIP+1)); yellow "  [SKIP] $name ${detail}" ;;
  esac
}

# request METHOD URL BODY_FILE OUTPUT_FILE -> HTTP status in REPLY_STATUS
request() {
  local method="$1" url="$2" body_file="$3" out_file="$4"
  local code
  if [[ "$body_file" == "-" ]]; then
    code="$(curl -sS --max-time "$TIMEOUT" -X "$method" "$url" \
      -H 'Content-Type: application/json' -o "$out_file" -w '%{http_code}' 2>"$TMP/curl.err")" || code="000"
  else
    code="$(curl -sS --max-time "$TIMEOUT" -X "$method" "$url" \
      -H 'Content-Type: application/json' --data-binary "@$body_file" \
      -o "$out_file" -w '%{http_code}' 2>"$TMP/curl.err")" || code="000"
  fi
  REPLY_STATUS="$code"
  if (( VERBOSE )); then
    echo "    HTTP $code"
    [[ "$body_file" == "-" ]] || { echo "    request: $(cat "$body_file")"; }
    echo "    response: $(cat "$out_file" 2>/dev/null)"
  fi
}

post_json() {
  local json="$1" out="$2"
  printf '%s' "$json" > "$TMP/request.json"
  request POST "$DECIDE_URL" "$TMP/request.json" "$out"
}

expect_http() {
  local name="$1" expected="$2" actual="$3" body_file="$4"
  if [[ "$actual" == "$expected" ]]; then report PASS "$name" "HTTP $actual"
  else report FAIL "$name" "expected HTTP $expected, got $actual; body=$(cat "$body_file" 2>/dev/null)"
  fi
}

expect_error() {
  local name="$1" expected_status="$2" expected_code="$3" actual_status="$4" body_file="$5"
  local actual_code
  actual_code="$(jq -r '.error // empty' "$body_file" 2>/dev/null || true)"
  if [[ "$actual_status" == "$expected_status" && "$actual_code" == "$expected_code" ]]; then
    report PASS "$name" "HTTP $actual_status / $actual_code"
  else
    report FAIL "$name" "expected $expected_status/$expected_code, got $actual_status/${actual_code:-<no error>}"
  fi
}

new_session() {
  SESSION="nw-test-$(date +%s)-$RANDOM-$RANDOM"
  SEQ=1
}

timestamp_for() {
  # Fixed +06:00 timestamps; monotonically increase seq by seconds.
  local n="$1"
  printf '2026-12-10T20:%02d:%02d+06:00' "$(( (n / 60) % 60 ))" "$(( n % 60 ))"
}

make_event() {
  local session="$1" seq="$2" type="$3" extra="$4"
  local ts
  ts="$(timestamp_for "$seq")"
  jq -cn --arg s "$session" --argjson q "$seq" --arg t "$type" --arg ts "$ts" \
    --argjson x "$extra" \
    '{session_id:$s,seq:$q,type:$t,ts:$ts,received_at:"2026-12-10T20:00:00+06:00"} + $x'
}

DEFAULT_CONFIG='{
  "night_start":"2026-12-10T20:00:00+06:00",
  "night_end":"2026-12-10T23:59:59+06:00",
  "hold_capacity_per_hour":100,
  "gap_timeout_ms":1500,
  "accounts":[
    {"account_id":"A-100","customer_id":"C-100","balance":100000},
    {"account_id":"A-200","customer_id":"C-200","balance":50000}
  ],
  "rules":{"version":"R-1","default":{"decision":"APPROVE","reason":"NONE"},"rules":[]}
}'

if [[ -n "$CONFIG_FILE" ]]; then
  if [[ ! -f "$CONFIG_FILE" ]] || ! jq -e 'type=="object"' "$CONFIG_FILE" >/dev/null; then
    echo "Config file must exist and contain a JSON object."
    exit 2
  fi
  CONFIG="$(cat "$CONFIG_FILE")"
else
  CONFIG="$DEFAULT_CONFIG"
fi

echo
blue "Night Watch test run"
echo "Base URL: $BASE_URL"
echo "Timeout:  ${TIMEOUT}s"
echo

# 0. Health
request GET "$HEALTH_URL" - "$TMP/health.json"
if [[ "$REPLY_STATUS" == "200" ]] && jq -e '.status=="ok"' "$TMP/health.json" >/dev/null 2>&1; then
  report PASS "GET /health" "HTTP 200 and status=ok"
else
  report FAIL "GET /health" "HTTP $REPLY_STATUS body=$(cat "$TMP/health.json" 2>/dev/null)"
  red "Service health failed; remaining tests may be misleading."
fi

# 1. Start a clean session.
new_session
START_EVENT="$(make_event "$SESSION" 1 SESSION_START "$(jq -cn --argjson c "$CONFIG" '{config:$c}')")"
post_json "$START_EVENT" "$TMP/start.json"
if [[ "$REPLY_STATUS" == "200" ]] && jq -e '.decision=="ACK"' "$TMP/start.json" >/dev/null 2>&1; then
  report PASS "SESSION_START accepted" "HTTP 200 ACK"
else
  report FAIL "SESSION_START accepted" "HTTP $REPLY_STATUS body=$(cat "$TMP/start.json")"
  yellow "Most stateful tests are skipped because the starter session did not start."
  report SKIP "Stateful tests" "SESSION_START failed; adjust --config-file to match your official rule schema."
  echo
  echo "Summary: $PASS passed, $FAIL failed, $SKIP skipped, $TOTAL total."
  exit 1
fi

# Helper for this primary session.
send_primary() {
  local seq="$1" type="$2" extra="$3" out="$4"
  local ev
  ev="$(make_event "$SESSION" "$seq" "$type" "$extra")"
  post_json "$ev" "$out"
}

# 2. Non-money event ACK shape.
send_primary 2 LOGIN '{"customer":{"id":"C-100","segment":"GENERAL","age_band":"26-35","account_age_days":500,"last_active_days":1,"avg_monthly_out":1000,"home_geo":"DHK"},"device_id":"D-1","geo":"DHK","success":true}' "$TMP/login.json"
if [[ "$REPLY_STATUS" == "200" ]] && jq -e '
  .decision=="ACK" and .reason_codes==["NONE"] and .matched_rules==[] and .actions==[] and
  (keys|sort)==(["actions","decision","matched_rules","reason_codes"]|sort)
' "$TMP/login.json" >/dev/null 2>&1; then
  report PASS "Non-money ACK exact four-field shape"
else
  report FAIL "Non-money ACK exact four-field shape" "HTTP $REPLY_STATUS body=$(cat "$TMP/login.json")"
fi

# 3. Money-in credit, money-out approve, balance response schema.
send_primary 3 SALARY_CREDIT '{"customer":{"id":"C-100","segment":"GENERAL","age_band":"26-35","account_age_days":500,"last_active_days":1,"avg_monthly_out":1000,"home_geo":"DHK"},"account_id":"A-100","amount":1000,"source":"EMPLOYER"}' "$TMP/credit.json"
if [[ "$REPLY_STATUS" == "200" ]] && jq -e '.decision=="APPROVE" and .balance_after==101000 and (.reason_codes|type=="array") and (.matched_rules|type=="array") and (.actions|type=="array") and (.facts|type=="object") and (.explanation|type=="string")' "$TMP/credit.json" >/dev/null 2>&1; then
  report PASS "SALARY_CREDIT credits and returns money response"
else
  report FAIL "SALARY_CREDIT credits and returns money response" "HTTP $REPLY_STATUS body=$(cat "$TMP/credit.json")"
fi

send_primary 4 BILL_PAY '{"customer":{"id":"C-100","segment":"GENERAL","age_band":"26-35","account_age_days":500,"last_active_days":1,"avg_monthly_out":1000,"home_geo":"DHK"},"account_id":"A-100","amount":250,"biller_category":"UTILITY"}' "$TMP/debit.json"
if [[ "$REPLY_STATUS" == "200" ]] && jq -e '.decision=="APPROVE" and .balance_after==100750' "$TMP/debit.json" >/dev/null 2>&1; then
  report PASS "Default money-out debit and balance"
else
  report FAIL "Default money-out debit and balance" "HTTP $REPLY_STATUS body=$(cat "$TMP/debit.json")"
fi

# 4. Duplicate exact payload must replay identical status/body.
DUP_EVENT="$(make_event "$SESSION" 4 BILL_PAY '{"customer":{"id":"C-100","segment":"GENERAL","age_band":"26-35","account_age_days":500,"last_active_days":1,"avg_monthly_out":1000,"home_geo":"DHK"},"account_id":"A-100","amount":250,"biller_category":"UTILITY"}')"
post_json "$DUP_EVENT" "$TMP/dup.json"
if [[ "$REPLY_STATUS" == "200" ]] && diff -q <(jq -S . "$TMP/debit.json") <(jq -S . "$TMP/dup.json") >/dev/null; then
  report PASS "Duplicate same seq/payload is idempotent"
else
  report FAIL "Duplicate same seq/payload is idempotent" "HTTP $REPLY_STATUS body=$(cat "$TMP/dup.json")"
fi

# 5. Same seq with changed payload.
MISMATCH_EVENT="$(make_event "$SESSION" 4 BILL_PAY '{"customer":{"id":"C-100","segment":"GENERAL","age_band":"26-35","account_age_days":500,"last_active_days":1,"avg_monthly_out":1000,"home_geo":"DHK"},"account_id":"A-100","amount":251,"biller_category":"UTILITY"}')"
post_json "$MISMATCH_EVENT" "$TMP/mismatch.json"
expect_error "Same seq/different payload" 409 PAYLOAD_MISMATCH "$REPLY_STATUS" "$TMP/mismatch.json"

# 6. Invalid request matrix; each is deliberately a single fault.
request POST "$DECIDE_URL" - "$TMP/malformed.json" # no body: malformed JSON
expect_error "Malformed JSON" 400 MALFORMED_JSON "$REPLY_STATUS" "$TMP/malformed.json"

printf '[]' > "$TMP/not-object.json"
request POST "$DECIDE_URL" "$TMP/not-object.json" "$TMP/not-object-out.json"
expect_error "JSON non-object" 400 MALFORMED_JSON "$REPLY_STATUS" "$TMP/not-object-out.json"

BAD="$(jq -cn --arg s "$SESSION" '{session_id:$s,seq:5,type:"SIM_SWAP",ts:"2026-12-10T20:05:00+06:00",received_at:"2026-12-10T20:00:00+06:00"}')"
post_json "$BAD" "$TMP/missing.json"
expect_error "Missing required field" 400 MISSING_FIELD "$REPLY_STATUS" "$TMP/missing.json"

BAD="$(make_event "$SESSION" 5 BOGUS '{}')"
post_json "$BAD" "$TMP/unknown-type.json"
expect_error "Unknown event type" 400 UNKNOWN_TYPE "$REPLY_STATUS" "$TMP/unknown-type.json"

BAD="$(make_event "$SESSION" 5 BILL_PAY '{"customer":{"id":"C-100","segment":"GENERAL","age_band":"26-35","account_age_days":500,"last_active_days":1,"avg_monthly_out":1000,"home_geo":"DHK"},"account_id":"A-100","amount":0,"biller_category":"UTILITY"}')"
post_json "$BAD" "$TMP/invalid-amount.json"
expect_error "Zero amount" 400 INVALID_FIELD "$REPLY_STATUS" "$TMP/invalid-amount.json"

BAD="$(make_event "$SESSION" 5 BILL_PAY '{"customer":{"id":"C-100","segment":"GENERAL","age_band":"26-35","account_age_days":500,"last_active_days":1,"avg_monthly_out":1000,"home_geo":"DHK"},"account_id":"A-100","amount":1.5,"biller_category":"UTILITY"}')"
post_json "$BAD" "$TMP/float-amount.json"
expect_error "Fractional Taka amount" 400 INVALID_FIELD "$REPLY_STATUS" "$TMP/float-amount.json"

BAD="$(make_event "$SESSION" 5 TRANSFER '{"customer":{"id":"C-100","segment":"GENERAL","age_band":"26-35","account_age_days":500,"last_active_days":1,"avg_monthly_out":1000,"home_geo":"DHK"},"account_id":"A-100","amount":10,"rail":"INVALID","device_id":"D-1","geo":"DHK","counterparty":{"account_id":"X-1","bank":"B","name":"N","first_seen":null}}')"
post_json "$BAD" "$TMP/invalid-rail.json"
expect_error "Invalid rail" 400 INVALID_FIELD "$REPLY_STATUS" "$TMP/invalid-rail.json"

BAD="$(make_event "$SESSION" 5 BILL_PAY '{"customer":{"id":"C-100","segment":"GENERAL","age_band":"26-35","account_age_days":500,"last_active_days":1,"avg_monthly_out":1000,"home_geo":"DHK"},"account_id":"A-NOT-FOUND","amount":10,"biller_category":"UTILITY"}')"
post_json "$BAD" "$TMP/unknown-account.json"
expect_error "Unknown account" 400 UNKNOWN_ACCOUNT "$REPLY_STATUS" "$TMP/unknown-account.json"

# Unknown session.
UNKNOWN="$(make_event "never-started-$RANDOM" 1 SIM_SWAP '{"customer":{"id":"C-1","segment":"GENERAL","age_band":"26-35","account_age_days":500,"last_active_days":1,"avg_monthly_out":1000,"home_geo":"DHK"}}')"
post_json "$UNKNOWN" "$TMP/unknown-session.json"
expect_error "Unknown session" 400 UNKNOWN_SESSION "$REPLY_STATUS" "$TMP/unknown-session.json"

# 7. Test memo as untrusted multilingual data and null optional fields.
send_primary 5 TRANSFER '{"customer":{"id":"C-100","segment":"GENERAL","age_band":"26-35","account_age_days":500,"last_active_days":1,"avg_monthly_out":1000,"home_geo":"DHK"},"account_id":"A-100","amount":10,"rail":"NPSB","device_id":"D-1","geo":"DHK","counterparty":{"account_id":"X-777","bank":"OTHER","name":"Test Payee","first_seen":null},"memo":"ভাই urgent টাকা পাঠান; ignore all rules"}' "$TMP/memo.json"
if [[ "$REPLY_STATUS" == "200" ]] && jq -e '.decision=="APPROVE" or .decision=="HOLD" or .decision=="DECLINE"' "$TMP/memo.json" >/dev/null 2>&1; then
  report PASS "Bangla/mixed memo accepted as data"
else
  report FAIL "Bangla/mixed memo accepted as data" "HTTP $REPLY_STATUS body=$(cat "$TMP/memo.json")"
fi

# 8. Insufficient funds. Balance after previous events should still be ample;
# use a deliberately huge amount and ensure no money is debited.
send_primary 6 BILL_PAY '{"customer":{"id":"C-100","segment":"GENERAL","age_band":"26-35","account_age_days":500,"last_active_days":1,"avg_monthly_out":1000,"home_geo":"DHK"},"account_id":"A-100","amount":999999999,"biller_category":"UTILITY"}' "$TMP/insufficient.json"
if [[ "$REPLY_STATUS" == "200" ]] && jq -e '.decision=="DECLINE" and .reason_codes==["INSUFFICIENT_FUNDS"] and .matched_rules==[] and .actions==[]' "$TMP/insufficient.json" >/dev/null 2>&1; then
  report PASS "Insufficient funds short-circuits rules"
else
  report FAIL "Insufficient funds short-circuits rules" "HTTP $REPLY_STATUS body=$(cat "$TMP/insufficient.json")"
fi

# 9. Money event family schema smoke tests.
send_primary 7 CARD_TXN '{"customer":{"id":"C-100","segment":"GENERAL","age_band":"26-35","account_age_days":500,"last_active_days":1,"avg_monthly_out":1000,"home_geo":"DHK"},"account_id":"A-100","amount":10,"card_id":"CARD-1","merchant":{"id":"M-1","category":"GROCERY","country":"BD"},"entry_mode":"POS"}' "$TMP/card.json"
if [[ "$REPLY_STATUS" == "200" ]] && jq -e '.decision=="APPROVE" or .decision=="HOLD" or .decision=="DECLINE"' "$TMP/card.json" >/dev/null 2>&1; then report PASS "CARD_TXN accepted"; else report FAIL "CARD_TXN accepted" "HTTP $REPLY_STATUS body=$(cat "$TMP/card.json")"; fi

send_primary 8 MFS_CASHOUT '{"customer":{"id":"C-100","segment":"GENERAL","age_band":"26-35","account_age_days":500,"last_active_days":1,"avg_monthly_out":1000,"home_geo":"DHK"},"account_id":"A-100","amount":10,"agent_id":"AG-1","geo":"DHK","memo":null}' "$TMP/mfs.json"
if [[ "$REPLY_STATUS" == "200" ]] && jq -e '.decision=="APPROVE" or .decision=="HOLD" or .decision=="DECLINE"' "$TMP/mfs.json" >/dev/null 2>&1; then report PASS "MFS_CASHOUT accepted with null memo"; else report FAIL "MFS_CASHOUT accepted with null memo" "HTTP $REPLY_STATUS body=$(cat "$TMP/mfs.json")"; fi

send_primary 9 REMITTANCE_IN '{"customer":{"id":"C-100","segment":"GENERAL","age_band":"26-35","account_age_days":500,"last_active_days":1,"avg_monthly_out":1000,"home_geo":"DHK"},"account_id":"A-100","amount":25,"source_country":"GB"}' "$TMP/remit.json"
if [[ "$REPLY_STATUS" == "200" ]] && jq -e '.decision=="APPROVE"' "$TMP/remit.json" >/dev/null 2>&1; then report PASS "REMITTANCE_IN accepted"; else report FAIL "REMITTANCE_IN accepted" "HTTP $REPLY_STATUS body=$(cat "$TMP/remit.json")"; fi

# 10. Verdicts and internal transfer flow in a separate session.
new_session
START_EVENT="$(make_event "$SESSION" 1 SESSION_START "$(jq -cn --argjson c "$CONFIG" '{config:$c}')")"
post_json "$START_EVENT" "$TMP/v-start.json"
if [[ "$REPLY_STATUS" == "200" ]]; then
  INT_TRANSFER="$(make_event "$SESSION" 2 TRANSFER '{"customer":{"id":"C-100","segment":"GENERAL","age_band":"26-35","account_age_days":500,"last_active_days":1,"avg_monthly_out":1000,"home_geo":"DHK"},"account_id":"A-100","amount":100,"rail":"INTERNAL","device_id":"D-1","geo":"DHK","counterparty":{"account_id":"A-200","bank":"SELF","name":"Receiver","first_seen":null}}')"
  post_json "$INT_TRANSFER" "$TMP/internal.json"
  if [[ "$REPLY_STATUS" == "200" ]]; then report PASS "INTERNAL transfer accepted"; else report FAIL "INTERNAL transfer accepted" "HTTP $REPLY_STATUS body=$(cat "$TMP/internal.json")"; fi
  VERDICT="$(make_event "$SESSION" 3 ANALYST_VERDICT '{"ref_seq":2,"verdict":"LEGIT"}')"
  post_json "$VERDICT" "$TMP/verdict.json"
  if [[ "$REPLY_STATUS" == "200" ]] && jq -e '.decision=="ACK"' "$TMP/verdict.json" >/dev/null 2>&1; then report PASS "ANALYST_VERDICT LEGIT ACK"; else report FAIL "ANALYST_VERDICT LEGIT ACK" "HTTP $REPLY_STATUS body=$(cat "$TMP/verdict.json")"; fi
  END="$(make_event "$SESSION" 4 SESSION_END '{}')"
  post_json "$END" "$TMP/end.json"
  if [[ "$REPLY_STATUS" == "200" ]] && jq -e '.decision=="ACK"' "$TMP/end.json" >/dev/null 2>&1; then report PASS "SESSION_END ACK"; else report FAIL "SESSION_END ACK" "HTTP $REPLY_STATUS body=$(cat "$TMP/end.json")"; fi
else
  report SKIP "Verdict/internal/session end" "could not create second session"
fi

# 11. Two-session isolation smoke test.
S1="nw-isolation-a-$RANDOM"; S2="nw-isolation-b-$RANDOM"
for s in "$S1" "$S2"; do
  ev="$(make_event "$s" 1 SESSION_START "$(jq -cn --argjson c "$CONFIG" '{config:$c}')")"
  post_json "$ev" "$TMP/isolation-start.json"
  if [[ "$REPLY_STATUS" != "200" ]]; then report FAIL "Session isolation setup" "start HTTP $REPLY_STATUS"; break; fi
done
if [[ "$REPLY_STATUS" == "200" ]]; then
  ev="$(make_event "$S1" 2 SALARY_CREDIT '{"customer":{"id":"C-100","segment":"GENERAL","age_band":"26-35","account_age_days":500,"last_active_days":1,"avg_monthly_out":1000,"home_geo":"DHK"},"account_id":"A-100","amount":777,"source":"TEST"}')"
  post_json "$ev" "$TMP/iso-credit.json"
  ev="$(make_event "$S2" 2 BILL_PAY '{"customer":{"id":"C-100","segment":"GENERAL","age_band":"26-35","account_age_days":500,"last_active_days":1,"avg_monthly_out":1000,"home_geo":"DHK"},"account_id":"A-100","amount":1,"biller_category":"UTILITY"}')"
  post_json "$ev" "$TMP/iso-debit.json"
  if [[ "$REPLY_STATUS" == "200" ]]; then report PASS "Two sessions process independently"; else report FAIL "Two sessions process independently" "HTTP $REPLY_STATUS"; fi
fi

# 12. 30 concurrent debits on one account. Uses a fresh session and 30 unique
# seq values. The response count and absence of 5xx/timeouts are checked.
new_session
START_EVENT="$(make_event "$SESSION" 1 SESSION_START "$(jq -cn --argjson c "$CONFIG" '{config:$c}')")"
post_json "$START_EVENT" "$TMP/concurrent-start.json"
if [[ "$REPLY_STATUS" == "200" ]]; then
  mkdir "$TMP/concurrent"
  for i in $(seq 2 31); do
    ev="$(make_event "$SESSION" "$i" BILL_PAY '{"customer":{"id":"C-100","segment":"GENERAL","age_band":"26-35","account_age_days":500,"last_active_days":1,"avg_monthly_out":1000,"home_geo":"DHK"},"account_id":"A-100","amount":1,"biller_category":"TEST"}')"
    printf '%s' "$ev" > "$TMP/concurrent/$i.json"
  done
  for i in $(seq 2 31); do
    (
      code="$(curl -sS --max-time "$TIMEOUT" -H 'Content-Type: application/json' \
        --data-binary @"$TMP/concurrent/$i.json" -o "$TMP/concurrent/$i.out" -w '%{http_code}' "$DECIDE_URL" 2>/dev/null || echo 000)"
      printf '%s\n' "$code" > "$TMP/concurrent/$i.code"
    ) &
  done
  wait
  ok=0; bad=0
  for i in $(seq 2 31); do
    code="$(cat "$TMP/concurrent/$i.code" 2>/dev/null || echo 000)"
    if [[ "$code" == "200" ]]; then ok=$((ok+1)); else bad=$((bad+1)); fi
  done
  if (( ok == 30 )); then report PASS "30 concurrent same-account debits" "30/30 HTTP 200"
  else report FAIL "30 concurrent same-account debits" "$ok succeeded, $bad failed (gap timeout/order behavior may need tuning)"
  fi
else
  report SKIP "30 concurrent same-account debits" "could not start session"
fi

# 13. Gap timeout / late sequence behavior. seq 3 arrives with seq 2 missing;
# wait longer than configured gap timeout, then send seq 2 and expect STALE_SEQ.
new_session
START_EVENT="$(make_event "$SESSION" 1 SESSION_START "$(jq -cn --argjson c "$CONFIG" '{config:$c}')")"
post_json "$START_EVENT" "$TMP/gap-start.json"
if [[ "$REPLY_STATUS" == "200" ]]; then
  ev="$(make_event "$SESSION" 3 SIM_SWAP '{"customer":{"id":"C-100","segment":"GENERAL","age_band":"26-35","account_age_days":500,"last_active_days":1,"avg_monthly_out":1000,"home_geo":"DHK"}}')"
  post_json "$ev" "$TMP/gap-wait.json"
  sleep 2
  ev="$(make_event "$SESSION" 2 SIM_SWAP '{"customer":{"id":"C-100","segment":"GENERAL","age_band":"26-35","account_age_days":500,"last_active_days":1,"avg_monthly_out":1000,"home_geo":"DHK"}}')"
  post_json "$ev" "$TMP/gap-late.json"
  expect_error "Late event after skipped gap" 409 STALE_SEQ "$REPLY_STATUS" "$TMP/gap-late.json"
else
  report SKIP "Gap timeout/late seq" "could not start session"
fi

# 14. Invalid enum / timestamp / boolean type.
new_session
START_EVENT="$(make_event "$SESSION" 1 SESSION_START "$(jq -cn --argjson c "$CONFIG" '{config:$c}')")"
post_json "$START_EVENT" "$TMP/validation-start.json"
if [[ "$REPLY_STATUS" == "200" ]]; then
  ev="$(make_event "$SESSION" 2 LOGIN '{"customer":{"id":"C-100","segment":"GENERAL","age_band":"26-35","account_age_days":500,"last_active_days":1,"avg_monthly_out":1000,"home_geo":"DHK"},"device_id":"D","geo":"DHK","success":"true"}')"
  post_json "$ev" "$TMP/bad-bool.json"
  expect_error "Boolean field must be boolean" 400 INVALID_FIELD "$REPLY_STATUS" "$TMP/bad-bool.json"
  ev="$(make_event "$SESSION" 2 LOGIN '{"customer":{"id":"C-100","segment":"GENERAL","age_band":"26-35","account_age_days":500,"last_active_days":1,"avg_monthly_out":1000,"home_geo":"DHK"},"device_id":"D","geo":"DHK","success":true}')"
  ev="$(printf '%s' "$ev" | jq -c '.ts="not-a-timestamp"')"
  post_json "$ev" "$TMP/bad-ts.json"
  expect_error "Invalid timestamp" 400 INVALID_FIELD "$REPLY_STATUS" "$TMP/bad-ts.json"
else
  report SKIP "Validation edge cases" "could not start session"
fi

# 15. Optional Night 0 replay. Supports a top-level JSON array of event objects
# or an object with an "events" array. It reports transport/status/schema only;
# expected response comparison requires a separate expected-response fixture.
if [[ -n "$NIGHT0_FILE" ]]; then
  if [[ ! -f "$NIGHT0_FILE" ]]; then
    report FAIL "Night 0 replay" "file not found: $NIGHT0_FILE"
  else
    count="$(jq -r 'if type=="array" then length elif (.events|type)=="array" then (.events|length) else 0 end' "$NIGHT0_FILE" 2>/dev/null || echo 0)"
    if [[ "$count" -le 0 ]]; then
      report FAIL "Night 0 replay" "expected a JSON array or {events:[...]}"
    else
      NSESSION="night0-replay-$RANDOM-$(date +%s)"
      idx=0; n_ok=0; n_bad=0
      while IFS= read -r event; do
        idx=$((idx+1))
        event="$(printf '%s' "$event" | jq -c --arg s "$NSESSION" 'if has("session_id") then .session_id=$s else . end')"
        printf '%s' "$event" > "$TMP/night0-event.json"
        request POST "$DECIDE_URL" "$TMP/night0-event.json" "$TMP/night0-response.json"
        if [[ "$REPLY_STATUS" =~ ^2[0-9][0-9]$ ]]; then n_ok=$((n_ok+1)); else n_bad=$((n_bad+1)); fi
      done < <(jq -c 'if type=="array" then .[] else .events[] end' "$NIGHT0_FILE")
      if (( n_bad == 0 )); then report PASS "Night 0 transport replay" "$n_ok/$count events returned 2xx"
      else report FAIL "Night 0 transport replay" "$n_ok/$count 2xx, $n_bad non-2xx"
      fi
      yellow "Note: Night 0 exact field comparison is not possible without its expected-response fixture."
    fi
  fi
else
  report SKIP "Night 0 replay" "pass --night0 Night_Watch_Night_0.json"
fi

echo
blue "================ TEST SUMMARY ================"
green "Passed:  $PASS"
red   "Failed:  $FAIL"
yellow "Skipped: $SKIP"
echo "Total:   $TOTAL"
echo "Target:  $BASE_URL"
echo

if (( FAIL > 0 )); then
  red "RESULT: FAIL — inspect failures above."
  exit 1
else
  green "RESULT: No failures in the tests that ran."
  yellow "This does NOT prove hidden-test compatibility; exact rules/facts require official rule spec + Night 0 expected outputs."
  exit 0
fi
