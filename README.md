# Tripletex Agent — Status & Strategy Brief

**Date**: 2026-03-22 (competition ends 15:00 CET today)
**Current score**: 68.98 pts, rank ~33, 30/30 tasks attempted, ~350 tries
**Endpoint**: https://pleasant-abundance-production.up.railway.app (Railway)
**Model**: Claude Opus 4.6 via Azure AI Foundry

---

## Architecture

```
Competition platform → POST /solve → FastAPI (Railway)
  → Extract prompt + files + credentials
  → Pre-fetch entities (org numbers, emails from prompt)
  → Fix bank account if needed
  → Claude Opus 4.6 loop (max 15 iterations, 275s timeout)
    → Tool calls: tripletex_get/post/put/delete + task_complete
    → TripletexClient: HTTP to Tripletex proxy with Basic Auth
  → Return {"status": "completed"}
```

Key file: `tripletex-agent.py` (~950 lines) — everything in one file.

## Scoring Formula

```
Score = correctness (0-1) × tier_multiplier × efficiency_bonus (up to 2×)
```

- **Tier 1** (×1, max 2.0): Create employee, customer, supplier, product, department, contact, project, delete, update
- **Tier 2** (×2, max 4.0): Invoice+payment, credit note, supplier invoice, salary, travel expense, timesheet
- **Tier 3** (×3, max 6.0): Project lifecycle, year-end closing, ledger corrections, bank reconciliation, currency/agio, ledger analysis

**Efficiency bonus**: fewer API calls + fewer 4xx errors = higher bonus. Benchmarked against best-known solution every 12 hours.

**CRITICAL DISCOVERY**: The competition proxy counts ALL HTTP calls, including our pre-fetch calls. We were making 11-13 hidden calls before each task, destroying our efficiency bonus. Stripped to 2-4 essential calls — immediate improvement to perfect scores on easy tasks.

## Current Task Scores (best per task)

| Task | Score | Max | Notes |
|------|-------|-----|-------|
| 01-10 | 1.50-2.40 | 2.0 | Tier 1 — mostly good |
| 11 | 0.50 | 4.0 | Something fundamentally wrong |
| 12 | 4.00 | 4.0 | Perfect |
| 13 | 1.13 | 4.0 | Underperforming |
| 14 | 4.00 | 4.0 | Perfect |
| 15-16 | 2.80 | 4.0 | OK |
| 17 | 3.20 | 4.0 | OK |
| 18 | 4.00 | 4.0 | Perfect |
| 19 | 2.18 | 4-6 | Needs work |
| 20 | 1.50 | 4-6 | Needs work |
| 21 | 2.36 | 4-6 | Needs work |
| **22** | **0** | 4-6 | **Complete failure, unknown task type** |
| **23** | **0** | 4-6 | **Complete failure, unknown task type** |
| 24 | 2.25 | 6.0 | Needs work |
| 25 | 4.03 | 6.0 | Good |
| 26 | 4.00 | 6.0 | Good |
| 27 | 6.00 | 6.0 | PERFECT |
| 28 | 1.50 | 6.0 | Needs work |
| 29 | 1.64 | 6.0 | Needs work |
| 30 | 1.80 | 6.0 | Needs work |

## What We've Tried & Learned

### Things That Helped
1. **Stripping prefetch from 13 to 2-4 calls** — BIGGEST win. Immediately got multiple 100% scores
2. **Dynamic dates** (was hardcoded 2026-03-21) — prevents wrong-date failures
3. **Opus 4.6** over Sonnet — better reasoning on complex tasks, fewer retries
4. **Invoice POST with customer:{id:N}** — scorer needs it to find invoices
5. **Product priceIncludingVatCurrency** — missing field that scoring checks
6. **activityType:"PROJECT_GENERAL_ACTIVITY"** — was burning 6 iterations discovering this
7. **Occupation code: nameNO param** not query — query does garbage full-text search
8. **Flat amounts on corrective vouchers** — no VAT splitting on corrections
9. **VAT-locked account detection** — 3-line voucher fallback when account locked to vatType 0
10. **Salary: stop after voucher** — /salary/transaction always fails, wastes iterations

### Things That Hurt
1. **Massive prefetch** (11+ calls) — killed efficiency bonus on EVERY task
2. **Bank account fix causing 422** when number already in use — 1 error on every task
3. **Occupation code pagination** — model burned 7 iterations paginating 3600 entries
4. **Response trimming at 20 items** — ledger analysis picked wrong accounts
5. **Hardcoded dates** — broke when running on different days
6. **Navigator optimizations** (for grocery bot, not tripletex)

### Known Bugs (pushed but may not be deployed)
1. **Bank fix 422**: Was trying to set bankAccountNumber even when already set → 422 every task. Fix: skip if any account already has a number.
2. **Missing /project/participant**: Non-PM employees weren't added as project participants. Fix: POST /project/participant for each non-PM employee.

### Task Types We Fail On

**0/10 pattern — Order+Invoice+Payment**: Execution looks perfect (all 201s, 0 errors) but scores 0. Possibly the bank account issue causes invoice amounts to be wrong, or the scorer can't find the invoice.

**5/10 pattern — Ledger Analysis**: Model picks wrong top-3 expense accounts because:
- `/ledger` response was trimmed (fixed to 100 items now)
- Used `fields=*` instead of `fields=account(id,number,name),sumAmount`
- Added explicit `count=200` and INCREASE calculation guidance

**4/11 pattern — Project Lifecycle**: Missing project participant for non-PM employees. Fixed in latest push.

**16/22 pattern — Employee from PDF**: Occupation code search wastes 4+ iterations. Fixed with nameNO param and 2-attempt cap.

**Tasks 22 & 23 — Complete zeros**: Unknown task type. Can't see what they are. 5-6 tries each, all 0. Candidates:
- Receipt/expense from image (if image parsing fails)
- Some flow we haven't implemented at all
- Possible: the task creates entities but scorer checks something we don't touch

## System Prompt Structure

The system prompt (~550 lines) contains:
- Rules (batching, accuracy, dates, field names)
- Hardcoded VAT IDs (3=25%, 31=15%, etc.)
- 24 workflow sections (Employee, Customer, Supplier, Product, Department, Contact, Project, Order+Invoice, Credit Note, Payment Reversal, Supplier Invoice, Travel Expense, Salary, Activity, Timesheet, Accounting Dimension, Voucher, Reminder, Year-End Closing, Delete, Ledger Error Correction, Bank Reconciliation, Currency/Agio, Ledger Analysis)

## API Patterns That Matter

- **Fresh sandbox each submission** — IDs change every time, can't hardcode
- **Entities may be pre-provisioned** — always GET first before POST
- **Account 2400 (AP) needs supplier:{id}** on voucher postings
- **Account 1500 (AR) needs customer:{id}** on voucher postings
- **Action endpoints** (/:payment, /:send) use query params, not body
- **bankAccountNumber on supplier POST is invalid** — causes 422
- **standardTime needs fromDate** — required field
- **POST /supplierInvoice** works despite not in OpenAPI spec
- **BETA endpoints (403)**: /incomingInvoice, /employee/entitlement/:grantEntitlementsByTemplate

## Efficiency Analysis

Best-known solutions are typically:
- Create entity: 1-2 calls
- Invoice + payment: 5-7 calls
- Project lifecycle: 12-15 calls
- Year-end closing: 8-12 calls

Our overhead per task:
- Pre-fetch: 2-4 calls (org/email lookups + bank fix)
- Bank fix: 1-2 calls (GET + conditional PUT)
- These ARE counted by the proxy

## Remaining Opportunities

| Opportunity | Estimated Impact |
|-------------|-----------------|
| Fix Tasks 22 & 23 (zeros) | +8-12 pts |
| Fix bank 422 (every task) | +2-5 pts efficiency |
| Add project participant | +2-3 pts per project task |
| Improve Tier 3 correctness | +5-10 pts |
| Reduce call count further | +3-5 pts efficiency |
| **Total potential** | **+20-35 pts** |

## Files

- `tripletex-agent.py` — The entire agent (FastAPI + TripletexClient + AgentLoop + system prompt)
- `test-tier23.py` — 10-task Tier 2-3 simulation suite
- `run_eval.py` — 14-task eval set (not yet used)
- `CLAUDE.md` — Full project documentation

## Git Branch

`branch-nikolai` on `CatalystOne/norway-ai-challenge-2026-repo`
Railway auto-deploys need manual trigger: push to branch, then redeploy in Railway dashboard.
**NEVER deploy from CLI** — kills running tasks.
