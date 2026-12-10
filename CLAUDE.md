# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Workspace layout

Byte City AI Hackathon (RUET CSE Fest 2K27), Mission 01: **Night Watch**, a real-time fraud-rule engine exposed over HTTP. The build window is 10 Dec 2026, 6:00–10:00 PM BST, and submissions lock at 10 PM.

- This repo (remote `mihrub/Edge-Case-ByteCity-AI-Hackathon`) is what gets submitted. Four collaborators push to it. Run every command below from the repo root. `README.md` lists the open work items.
- The official spec folder is not in the repo. Unzip it **next to** the repo (as a sibling folder), because `scripts/replay_night0.py` looks for `../BYTECITY_AIHackathon_RUET_CSEFEST_2K27/` by default. The team's build brief, `Night_Watch_Coding_Agent_Prompt.md`, also lives outside the repo; the official spec overrides it.
- `BYTECITY_AIHackathon_RUET_CSEFEST_2K27/` holds the official specs. Read them, not summaries, when a detail matters:
  - `problem_set/Night_Watch_Problem_Statement.pdf`: API contract, schemas, bank mechanics (§10), scoring (§11).
  - `problem_set/Night_Watch_Rule_Language.pdf`: rule language (§1), how the desk phrases rules (§1.7, with P-03's compiled rules as a worked example), 422 semantics (§1.8), keyword table of every fact and feature (§2).
  - `problem_set/Night_Watch_Night_0.json`: practice night P-03. It lists every delivery in grader send order with its `wave` (`seq` or `ooo`) and the exact expected `status` and `body`. It is **not** the test set, so never hard-code its rules, thresholds or IDs.
  - `Byte-City-Rulebook.pdf`: competition rules.

Extract PDF text with `pdftotext -layout <file> -`. **Multi-column tables come out scrambled**: the keyword column is listed first, and the definitions follow in the same order. Re-pair them by position before you trust any feature or built-in fact definition.

## Commands (run from the repo root)

```bash
pip install -r requirements.txt
uvicorn app.main:app --port 8000 --workers 1          # dev server (never more than 1 worker)
pytest                                                # offline suite: no network, LLM never called
pytest tests/test_rules.py::test_not_turns_missing_into_true   # single test
python scripts/replay_night0.py [--base-url URL]      # replay Night 0 against a running server, diff graded fields
python scripts/mock_grader.py [-v] [--base-url URL]   # 10 hidden-style nights, hand-derived answers, §11 score
python scripts/load_test.py [--nights 20]             # latency p50/p95/p99/max under parallel nights
python scripts/compile_check.py [-k name]             # live LLM compiler vs hand-compiled texts (spends API quota)
bash test.sh --host 127.0.0.1 --port 8000 [-v]        # black-box API contract suite (needs curl and jq)
```

On Windows consoles, set `PYTHONIOENCODING=utf-8` for `compile_check.py`, because the texts include Bangla. `.env` holds `LLM_API_KEY` and is gitignored. Never commit it.

## Architecture

Python 3.12+, FastAPI, one process, one asyncio loop, all state in memory.

- `app/main.py` parses the raw body itself, so FastAPI's own 422/500 never reaches the grader. It runs `validation.py` (400 codes), then the UNKNOWN_SESSION and UNKNOWN_ACCOUNT checks. A `SESSION_START` for a new id creates the session and starts compiling its rules early.
- `app/session.py` puts events back in order per night. `submit()` handles duplicates (the stored response if the payload hash matches, otherwise PAYLOAD_MISMATCH), skipped seqs (STALE_SEQ) and waiting copies, which share one future. Each night runs one `_run()` task that processes `next_seq` and, when it's blocked with later seqs waiting, waits `gap_timeout_ms` before skipping. The payload hash leaves out `received_at`. Bank state is changed only inside that task, so nights never need a lock.
- `app/pipeline.py` implements §10.2 steps 1–7, holds, analyst verdicts, and compiling at SESSION_START/RULES_UPDATE (422 handling as in §1.8). Every processed event is appended to `session.history` as `(event, epoch_s)`, which is what features read.
- `app/rules/engine.py` runs enabled rules by `(priority, id)` and honours `stop`. **`combine()` is the single place that decides how several matched non-stop rules give one decision and its reasons**, following the organisers' clarification below. It also builds `facts` from every enabled rule's leaves (non-`event.*`, null when missing).
- `app/rules/ast.py` validates the LLM's AST strictly and evaluates it. Typed operators treat missing or wrong-typed facts as false, and `not` flips that.
- `app/features.py` defines `FEATURES`, one data row per keyword-table feature (kind, event types, key, window, whether the current event counts, target, filter). `app/facts.py` resolves `event.*` and the built-in facts. Names outside the table resolve to `MISSING`.
- `app/rules/compiler.py` turns English into an AST through Gemini REST, with JSON output only and the system prompt in `prompt.py`. It walks the model chain from `LLM_MODEL` and rests a model after a 429 for its retry delay. Results are cached in memory and in `.rule_cache.json`, keyed by compiler version and text. `app/rules/local_parser.py` is a deterministic §1.7 parser. It masks quotes and parentheses, strips the fixed outcome words, then parses not / both / either / lists / leaves, and maps each leaf to one keyword by cue words and window. It returns None when unsure. It is the fallback whenever the LLM fails or is rate limited, and it caps the LLM wait at `LLM_SOFT_BUDGET_S` when it already has an answer. If neither compiler succeeds the result is CompileError, which becomes a 422. `tests/rule_cases.py` holds the hand-compiled texts that both `tests/test_local_parser.py` and `scripts/compile_check.py` check. Tests seed the compile cache through `compiler.seed_cache()`.

Hard rules from the build brief: the LLM only proposes rule ASTs and never decides a transaction or writes explanations. Never `eval` model output. Money is integer Taka. `memo` and names are untrusted data. Never hard-code Night 0 rules or answers.

Known constraint: the **free Gemini tier allows only 20 requests per model per day**, so under grading load the local parser does most of the compiling unless a billing-enabled key is set.

## Spec essentials that span multiple documents

### Ordering, idempotency, validation
- All state is keyed by `session_id`. `seq` 1 is `SESSION_START` (sent alone and acknowledged first), and `seq` N is `SESSION_END`. Process events in seq order. A request for seq k waits, with its HTTP request held open, until k-1 has been processed or given up. If a seq is missing, wait `config.gap_timeout_ms` (1500 ms), then skip it. A copy that arrives later (at least 4 s after) gets `409 STALE_SEQ`. Every `/decide` must answer within **8 s**, including the wait. A timed-out event must have no money effect.
- Duplicate (same seq, same payload): return the **exact stored first response**, even if the rules have changed since and even if it was a 422. Same seq with a different payload: `409 PAYLOAD_MISMATCH`.
- 400 codes: `MALFORMED_JSON`, `MISSING_FIELD` (absent or null; only `memo` is optional, and `first_seen: null` is valid), `INVALID_FIELD` (wrong type, a boolean given as an integer, a non-positive amount, a bad enum, a bad timestamp), `UNKNOWN_TYPE`, `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT` (a money event's account, or an INTERNAL transfer's counterparty, missing from `config.accounts`). Each invalid test event has exactly one problem. A 400 changes no state, is not stored, and does not take its seq's turn. A 422 does take the turn.
- `ts` (`YYYY-MM-DDTHH:MM:SS+06:00`) orders events and drives every feature. `received_at` is never used.

### Money pipeline (Problem Statement §10.2)
For each new, valid money event, the first step that produces a response ends the pipeline, except that steps 5–7 always follow step 4:
1. `SALARY_CREDIT` / `REMITTANCE_IN`: credit (even into a frozen account), `APPROVE ["NONE"]`, no rules.
2. Frozen account: `DECLINE ["ACCOUNT_FROZEN"]`.
3. Available balance < amount: `DECLINE ["INSUFFICIENT_FUNDS"]`. Steps 2 and 3 return `matched_rules: []` and `actions: []`.
4. Evaluate the live ruleset.
5. HOLD while the capacity for this Dhaka-clock hour of `ts` is used up: change it to `APPROVE ["HOLD_CAPACITY_EXCEEDED"]` and leave `matched_rules` as it is. Only final HOLDs use capacity, and resolving a hold does not give it back.
6. Final DECLINE where a matched DECLINE rule has freeze: `actions=[{"type":"FREEZE","account_id":...}]`, and the account stays frozen for the rest of the night.
7. Apply the money effect, set `balance_after` (the available balance), and store the response.

APPROVE debits the amount. HOLD reserves it. DECLINE does nothing. An approved INTERNAL transfer credits the receiver immediately. A held one credits it only on LEGIT. `ANALYST_VERDICT` affects money only when the referenced seq is a still-open HOLD: FRAUD releases the reservation, LEGIT captures it. A FRAUD verdict on any TRANSFER, whatever its decision, also marks its `counterparty.account_id` as `confirmed_fraud` for later transfers. Non-money events (verdicts included) return exactly `{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}`.

### Rule engine
- Rules arrive in `SESSION_START.config.rules` and, as a full replacement, in `RULES_UPDATE`. Only `version`, `default`, and each rule's `id`, `priority` and `enabled` are JSON. Condition, outcome and stop come in the English `text`. Compile it to `{fact, op, value}`, `all`, `any` and `not`. §1.7 makes every text unambiguous: comparison words map to fixed operators, quoted strings are exact, outcome, freeze and stop words are fixed, and stop is always stated.
- A failed compile returns `422 {"error":"COMPILATION_FAILED"}`. A failed SESSION_START leaves the night with no rules, so every event uses the default. A failed RULES_UPDATE keeps the previous ruleset. The expected answer is always ACK.
- Evaluation order: enabled rules by `priority` ascending, then by `id` in codepoint order. A matching rule with stop set ends evaluation. `matched_rules` lists ids in evaluation order, and `reason_codes` come from the matched rules in order. If nothing matches, the ruleset `default` applies.
- Operators are strictly typed. Every leaf except `is_missing` is false when the fact is missing, null or of the wrong type. That includes `neq` and `not_in`, and an enclosing `not` flips the false to true. Booleans are not numbers. `contains_any` applies NFC normalization and lowercasing. Integers can exceed 32 bits. Anything not in the keyword table is missing. Enforce the text literally and add no fraud checks of your own.
- **Several matched rules (organiser clarification):** the strictest decision wins, DECLINE > HOLD > APPROVE. `reason_codes` contain only the reasons of matched rules whose decision is the winning one, in evaluation order. `matched_rules` still lists every matched rule.
- **Duplicates (organiser clarification):** same `session_id`, `seq` and payload; only `received_at` may differ.

### Facts and features (18 marks, the largest dimension)
- `facts` lists every built-in fact and feature that any **enabled rule of the live ruleset** reads, with `null` when missing. It omits `event.*` fields and anything only disabled rules read.
- History is every valid, non-duplicate event already processed tonight, in seq order, whatever its decision. A feature first read after a RULES_UPDATE still sees all earlier events, so compute from the full history, not from counters started when a rule appears.
- Windows are inclusive: `[t − W, t]` on `ts`. "Minutes since" means whole minutes, rounded down. Each feature has its own key (account, customer, card, device or payee). If the current event lacks the key, the feature is missing.
- Each definition states whether the current event counts and what the value is when nothing matches (0 or missing). For example, `f.out_sum_30m_inc`, `f.agents_90m`, `f.cp_senders_30m`, `f.senders_15m`, `f.senders_to_cp_60m` and `f.card_max_120m` include the current event. Check each one in §2.

### Scoring and submission
- Each graded field is one check: status/error, decision, reason_codes, matched_rules, actions, balance_after, and each fact value. Later answers are graded against your own earlier answers. Taka saved is fraud held or declined minus 1.5 × legitimate payments held or declined.
- The public HTTPS URL must stay up **and unchanged** until 14 Dec 2026, 10 PM. Redeploying after the deadline sets the score to zero. The README must cover setup, tech stack, all credited libraries, models and APIs, and the AI coding assistants used. The deployed commit hash is submitted.
