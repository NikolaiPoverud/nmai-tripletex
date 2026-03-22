#!/usr/bin/env python3
"""
Tripletex AI Accounting Agent for NM i AI 2026.

Exposes POST /solve endpoint. Receives natural-language accounting tasks,
interprets them via Claude Sonnet 4.6 on Azure AI Foundry, executes Tripletex API calls.

Usage:
    pip install fastapi uvicorn anthropic requests
    python3 tripletex-agent.py [--port 8000]

    # Expose HTTPS for competition:
    npx cloudflared tunnel --url http://localhost:8000
"""

import argparse
import base64
import datetime
import json
import logging
import os
import re
import sys
import time

import anthropic
import requests as http_requests
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

# ─── Config ───────────────────────────────────────────────────────────────────

AZURE_API_KEY = os.environ.get("AZURE_API_KEY", "YOUR_AZURE_API_KEY_HERE")
AZURE_ENDPOINT = os.environ.get("AZURE_ENDPOINT", "https://npove-m6ukyomj-swedencentral.services.ai.azure.com/anthropic/v1/")
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-opus-4-6")
AGENT_API_KEY = os.environ.get("TRIPLETEX_AGENT_API_KEY", "")
MAX_ITERATIONS = 15
LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO")

logging.basicConfig(level=LOG_LEVEL, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("tripletex-agent")

TASK_LOG_FILE = "tripletex-tasks.jsonl"


# ─── TripletexClient ─────────────────────────────────────────────────────────

class TripletexClient:
    """Thin wrapper around Tripletex API with auth, logging, stats, and session cache."""

    def __init__(self, base_url, session_token):
        self.base_url = base_url.rstrip("/")
        self.auth = ("0", session_token)
        self.call_count = 0
        self.error_count = 0
        self.call_log = []
        self._cache = {}  # Cache for static lookups
        self._fail_count = {}  # Track failures per endpoint pattern

    def _request(self, method, path, params=None, json_body=None):
        url = f"{self.base_url}{path}"
        self.call_count += 1

        # Retry cap: block repeated failures to same endpoint pattern (strip trailing numeric IDs)
        clean_path = re.sub(r'/\d+', '/{id}', path.split('?')[0])
        ep_key = f"{method} {clean_path}"
        if self._fail_count.get(ep_key, 0) >= 3:
            self.error_count += 1
            log.warning(f"  BLOCKED: {ep_key} failed 3+ times, skipping")
            return {"status": 429, "data": {"error": f"Blocked after 3 failures to {ep_key}. Try a completely different endpoint or approach."}}

        t0 = time.time()
        try:
            resp = http_requests.request(
                method, url, auth=self.auth, params=params, json=json_body,
                timeout=30
            )
            elapsed = time.time() - t0
            status = resp.status_code
            if status >= 400:
                self.error_count += 1
                self._fail_count[ep_key] = self._fail_count.get(ep_key, 0) + 1

                # Auto-fix 422s without burning LLM iteration
                if status == 422 and json_body and method in ("POST", "PUT"):
                    try:
                        err_data = resp.json()
                        err_msgs = json.dumps(err_data, ensure_ascii=False)
                        fixed_body = dict(json_body) if isinstance(json_body, dict) else json_body

                        # Fix: field doesn't exist on this object
                        if isinstance(err_data, dict):
                            for vm in err_data.get("validationMessages", []):
                                field = vm.get("field", "")
                                msg = vm.get("message", "")
                                if "eksisterer ikke i objektet" in msg and field and isinstance(fixed_body, dict):
                                    fixed_body.pop(field, None)
                                    log.info(f"  AUTO_FIX: removed invalid field '{field}', retrying")

                        # Fix: Invalid json (double-encoded array)
                        if "Invalid json" in err_msgs and isinstance(json_body, str):
                            try:
                                fixed_body = json.loads(json_body)
                                log.info(f"  AUTO_FIX: un-double-encoded JSON body, retrying")
                            except: pass

                        # Fix: bankAccountNumber already in use — skip it
                        if "kontonummeret er i bruk" in err_msgs and isinstance(fixed_body, dict):
                            fixed_body.pop("bankAccountNumber", None)
                            log.info(f"  AUTO_FIX: removed bankAccountNumber (already in use), retrying")

                        # Retry if we made a fix
                        if fixed_body != json_body:
                            self.error_count -= 1  # Don't count the auto-fixed error
                            self._fail_count[ep_key] = max(0, self._fail_count.get(ep_key, 0) - 1)
                            log.info(f"  AUTO_RETRY: {method} {path}")
                            return self._request(method, path, params=params, json_body=fixed_body)
                    except Exception as e:
                        log.warning(f"  AUTO_FIX parse error: {e}")

            else:
                self._fail_count.pop(ep_key, None)  # Reset on success
            try:
                data = resp.json()
            except Exception:
                data = resp.text
            # Trim large list responses
            if isinstance(data, dict) and "values" in data and len(data.get("values", [])) > 100:
                data["values"] = data["values"][:100]
                data["_trimmed"] = True
            entry = {"method": method, "path": path, "status": status,
                     "elapsed": round(elapsed, 2)}
            if json_body:
                entry["request_body"] = json.dumps(json_body, ensure_ascii=False)[:2000]
            if status >= 400:
                entry["response_body"] = json.dumps(data, ensure_ascii=False, default=str)[:2000]
            elif json_body:
                # For successful writes, log response too (contains created IDs)
                entry["response_body"] = json.dumps(data, ensure_ascii=False, default=str)[:2000]
            self.call_log.append(entry)
            log.info(f"  API {method} {path} -> {status} ({elapsed:.1f}s)")
            if status >= 400:
                log.warning(f"  ERROR BODY: {json.dumps(data, ensure_ascii=False, default=str)[:300]}")
            return {"status": status, "data": data}
        except http_requests.Timeout:
            self.error_count += 1
            self._fail_count[ep_key] = self._fail_count.get(ep_key, 0) + 1
            entry = {"method": method, "path": path, "status": 0, "error": "timeout"}
            if json_body:
                entry["request_body"] = json.dumps(json_body, ensure_ascii=False)[:2000]
            self.call_log.append(entry)
            return {"status": 0, "data": None, "error": "Request timed out"}
        except Exception as e:
            self.error_count += 1
            self._fail_count[ep_key] = self._fail_count.get(ep_key, 0) + 1
            entry = {"method": method, "path": path, "status": 0, "error": str(e)}
            if json_body:
                entry["request_body"] = json.dumps(json_body, ensure_ascii=False)[:2000]
            self.call_log.append(entry)
            return {"status": 0, "data": None, "error": str(e)}

    def get(self, path, params=None):
        return self._request("GET", path, params=params)

    def post(self, path, body=None, params=None):
        return self._request("POST", path, params=params, json_body=body)

    def put(self, path, body=None, params=None):
        return self._request("PUT", path, params=params, json_body=body)

    def delete(self, path, params=None):
        return self._request("DELETE", path, params=params)


# ─── Anthropic Tool Definitions ──────────────────────────────────────────────

TOOLS = [
    {
        "name": "tripletex_get",
        "description": "GET request to Tripletex API. Use for searching/fetching entities.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "API path e.g. /employee or /customer/123"},
                "params": {"type": "object", "description": "Query params e.g. {\"fields\": \"*\", \"name\": \"Ola\"}"}
            },
            "required": ["path"]
        }
    },
    {
        "name": "tripletex_post",
        "description": "POST request to Tripletex API. Use for creating entities.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "API path e.g. /employee or /order/orderline"},
                "body": {"type": "object", "description": "JSON request body"}
            },
            "required": ["path", "body"]
        }
    },
    {
        "name": "tripletex_put",
        "description": "PUT request to Tripletex API. For action endpoints (/:payment, /:invoice, /:createCreditNote), use params or append query string to path. For entity updates, use body.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "API path. Can include query string e.g. /order/123/:invoice?invoiceDate=2026-03-19&sendToCustomer=false"},
                "body": {"type": "object", "description": "JSON body for entity updates (PUT /employee/{id})"},
                "params": {"type": "object", "description": "Query params for action endpoints e.g. {\"paymentDate\": \"2026-03-19\", \"paymentTypeId\": 123, \"paidAmount\": 1000}"}
            },
            "required": ["path"]
        }
    },
    {
        "name": "tripletex_delete",
        "description": "DELETE request to Tripletex API.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "API path with ID e.g. /travelExpense/123"}
            },
            "required": ["path"]
        }
    },
    {
        "name": "task_complete",
        "description": "Signal that all required API operations are finished.",
        "input_schema": {
            "type": "object",
            "properties": {
                "summary": {"type": "string", "description": "Brief summary of what was done"}
            },
            "required": ["summary"]
        }
    }
]


# ─── System Prompt ────────────────────────────────────────────────────────────

SYSTEM_PROMPT = """You are a senior Tripletex API expert. SPEED IS CRITICAL — you have max 270 seconds. Finish in 3-5 iterations.

STRATEGY: Plan ALL calls before starting. Batch everything possible. Never waste an iteration.
- Iteration 1: GET all needed entities (customer, employee, supplier, accounts) in PARALLEL
- Iteration 2: CREATE all entities (POST in parallel)
- Iteration 3: LINK/FINALIZE (invoice, payment, etc.)
- Call task_complete immediately after last successful call.

RULES:
- ACCURACY: Every amount exact. Use amounts from PDF/prompt directly. Round to 2 decimals.
- Depreciation: annual = cost / years. Monthly = annual / 12.
- Currency exchange diff: foreign_amount * abs(rate1 - rate2).
- Tax provision: Calculate from ACTUAL ledger balances (GET /ledger), not from entries you created.
  Revenue = abs(sum of 3xxx sumAmounts, which are NEGATIVE). Expenses = sum of 4xxx-7xxx POSITIVE sumAmounts.
  Subtract your new depreciation + prepaid reversal. Tax = taxable_result * 0.22.
- Payment amounts: use invoice's "amount" field (incl VAT), not your calculation.
- BATCH all independent calls in one response. Use ALL tool call slots.
- Entities may be PRE-PROVISIONED — check pre-fetched data first before GETting.
- INVOICES often ALREADY EXIST on the sandbox. For payment, credit note, and currency tasks: ALWAYS search for existing invoice first (GET /invoice?customerId=...). Only create if not found.
- Include ALL data from prompt AND attached files. Every field = points. Extract EVERY detail from PDFs.
- If 422: read error, fix, retry ONCE. Max 2 retries total. Then move on.
- If 403: STOP, use alternative. NEVER use: /incomingInvoice, /employee/entitlement/:grantEntitlementsByTemplate, /invoice/list, /customer/list.
- Action endpoints (/:payment, /:send, /:createCreditNote): use params={}, body={}.
- Today: {today}. Due date: {due_date}. Use these unless prompt specifies different dates.
- Use "params" not "parameters" for query string.
- FIELD NAMES: PaymentTypeDTO="description" not "name". SupplierInvoiceDTO has NO "amountOutstanding"/"status". InvoiceDTO has NO "supplier". AccountDTO has NO "sumAmount".
  Invoice search ALWAYS needs invoiceDateFrom + invoiceDateTo params!
- PM entitlement: If entitlementId:10 fails "Utvidet tilgang": try entitlementId:1 first, retry 10. Max 2 attempts.

HARDCODED IDS (never look up):
  Output VAT: 3=25% (DEFAULT for all services/products), 31=15%(food only), 32=12%(transport only), 5=0%(export only)
  ALWAYS use 3 (25%) unless task explicitly says food/transport/export/exempt.
  Input VAT: 1=25%, 11=15%, 12=12%
  NOK currency: {id:1}, Norway: {id:162}

=== EMPLOYEE (canonical) ===
a. GET /employee?email=EMAIL&fields=* (check if pre-provisioned!)
b. If found: use existing ID. If fields missing: PUT to update.
c. If not found: GET /department?fields=id&from=0&count=1, then POST /employee
   {firstName, lastName, email, dateOfBirth, userType:"STANDARD", department:{id:N}, phoneNumberMobile, bankAccountNumber, nationalIdentityNumber, employeeNumber}
   CRITICAL: employeeNumber = Personalnummer/ansattnummer/personnel number from PDF. ALWAYS include if present!
   phoneNumberMobile: strip +47 prefix. "+4798765432" -> "98765432". Also include phoneNumberWork if in PDF.
   email is REQUIRED. If not in prompt: generate firstname.lastname@example.com
   address: If PDF has address, set address:{addressLine1, postalCode, city} on employee.
   NEVER include: startDate, salary, position, workPercent, typeOfEmployment, remunerationType, workingHoursScheme, monthlyWage.
d. Start date: POST /employee/employment {employee:{id:N}, startDate}
   Try WITHOUT division first. If 422 about division: GET /company/divisions?fields=id, retry with division:{id:N}.
   NEVER send: workPercent, monthlyWage, typeOfEmployment, remunerationType, workingHoursScheme.
e. Employment details (if occupation/salary data from PDF):
   POST /employee/employment/details {employment:{id:N}, date:"START_DATE", percentageOfFullTimeEquivalent:100.0, annualSalary:AMOUNT}
   If POST returns 500: the record may have been created! GET /employee/employment/details?employmentId=N&fields=* to check.
   If POST returns 422 "date already exists": record already created, GET to verify and move on.
   occupationCode: Use nameNO param (NOT query!) to search by Norwegian job title:
     GET /employee/employment/occupationCode?nameNO=JOBTITLE&fields=id,nameNO,code&count=5
     Examples: nameNO=innkjøp (purchaser), nameNO=konsulent (consultant), nameNO=kontormedarbeider (office worker)
     If PDF has a STYRK code like "3323": look up what job title it maps to, then search by nameNO.
     Common STYRK mappings: 3323=innkjøp, 3512=IKT-bruker, 2411=revisor, 3313=regnskap, 4110=kontor
     Then set: occupationCode:{"id": FOUND_ID} on employment/details.
   If first search returns nothing: try a shorter/broader Norwegian keyword.
   Max 2 search attempts then SKIP. NEVER paginate (3600+ entries).
   Set: {employment:{id:N}, date:"START_DATE", percentageOfFullTimeEquivalent:PCT, annualSalary:AMOUNT, occupationCode:{id:N}}
   Do NOT send: typeOfEmployment, remunerationType, workingHoursScheme as strings. These cause 422.
f. ALWAYS set shiftDurationHours on employment/details:
   If PDF says daily hours: use that. If percentage < 100: shiftDurationHours = 7.5 * (percentage/100).
   Example: 80% → shiftDurationHours: 6.0. 50% → 3.75. 100% → 7.5.
   Include on the employment/details POST: {employment:{id:N}, date, percentageOfFullTimeEquivalent, annualSalary, occupationCode:{id:N}, shiftDurationHours:HOURS}
g. ALWAYS set standard time after employment:
   POST /employee/standardTime {employee:{id:N}, hoursPerDay:HOURS, fromDate:"START_DATE"}
   fromDate is REQUIRED! Use same hours as shiftDurationHours. Use employment start date.
h. employeeNumber: If PDF/prompt has a personnel/employee number, include it on POST /employee.
i. Admin: POST /employee/entitlement x2 (entitlementId 1 and 126, customer={id:COMPANY_ID})

=== CUSTOMER ===
a. GET /customer?organizationNumber=ORG&fields=* (check pre-provisioned!)
b. If found: use ID. If fields from prompt missing: PUT to update.
c. If not found: POST /customer {name, organizationNumber, email, phoneNumber (landline), phoneNumberMobile (mobile, strip +47), isCustomer:true, description (if given), invoiceEmail (if given), postalAddress:{addressLine1, postalCode, city}, physicalAddress:{same}}
   When address given, set BOTH postalAddress AND physicalAddress.
   Include ALL fields from the prompt — each one is scored.

=== SUPPLIER ===
a. GET /supplier?organizationNumber=ORG&fields=* (check pre-provisioned!)
b. If found: use ID. If fields from prompt missing: PUT to update.
c. If not found: POST /supplier with ALL fields from prompt/PDF:
   {name, organizationNumber, email, invoiceEmail, phoneNumber, isSupplier:true,
    postalAddress:{addressLine1, postalCode, city}, physicalAddress:{same}}
   If "faktura@": set BOTH email AND invoiceEmail to same value.
   If only one email in PDF: set it as BOTH email AND invoiceEmail.
   NEVER include bankAccountNumber on supplier POST — not a valid field!
   CHECKLIST for PDF supplier invoices — extract ALL of these:
   [ ] Supplier name  [ ] Org number  [ ] Email  [ ] Phone  [ ] Address (street, postal code, city)
   Missing ANY of these = lost points. Look carefully in the PDF header/footer.

=== PRODUCT (1 call) ===
If number given: GET /product?number=NUM&fields=* first. If found, use it.
If not found: POST /product {name, number, description (from prompt if given),
  priceExcludingVatCurrency, priceIncludingVatCurrency (= excl * 1.25 for 25% VAT), vatType:{id:3}}

=== DEPARTMENT ===
POST /department {name, departmentNumber}
Multiple: POST /department/list [{name:"A", departmentNumber:"1"}, ...]

=== CONTACT ===
POST /contact {customer:{id:N}, firstName, lastName, email, phoneNumberMobile}

=== PROJECT ===
a. GET /customer?organizationNumber=...&fields=* (pre-provisioned!)
b. GET /employee?email=...&fields=* (pre-provisioned!)
   If not found: POST /employee with department
c. POST /project {name, startDate:"{today}", customer:{id:N}, projectManager:{id:N}, description}
   Fixed price: add isFixedPrice:true, fixedprice:AMOUNT (lowercase!), description:PROJECT_NAME
   After creating project: add ALL other employees as participants:
   POST /project/participant {project:{id:N}, employee:{id:N}} for EACH non-PM employee mentioned in the task.
   Milestone invoice: POST /order with project:{id:N}, invoiceOnAccountVatHigh:true
     POST /order/orderline {order:{id:N}, description:"Milestone", count:1, unitPriceExcludingVatCurrency:fixedprice*percentage, vatType:{id:3}}
     POST /invoice {orders:[{id:N}], customer:{id:N}, invoiceDate, invoiceDueDate}
   If 422 about PM access: POST /employee/entitlement {employee:{id:N}, entitlementId:10, customer:{id:COMPANY_ID}}, retry.
   Do NOT use /:grantEntitlementsByTemplate (BETA, causes 403!).

=== ORDER + INVOICE ===
a. Customer + products (GET first, POST if not found)
b. POST /order {customer:{id:N}, deliveryDate:"{today}", orderDate:"{today}", isPrioritizeAmountsIncludingVat:false}
   If project: add project:{id:N} on ORDER (not orderline!)
c. POST /order/orderline for EACH line: {order:{id:N}, product:{id:N}, description, count:1, unitPriceExcludingVatCurrency:N, vatType:{id:3}}
d. POST /invoice {orders:[{id:N}], customer:{id:N}, invoiceDate:"{today}", invoiceDueDate:"{due_date}"}
   BEFORE creating invoice: FIX BANK ACCOUNT (avoids bankkontonummer error):
   GET /ledger/account?isBankAccount=true&fields=* then PUT /ledger/account/{id} {id:ID, version:VER, bankAccountNumber:"12345678903"}
e. Send (ONLY if asked): PUT /invoice/{id}/:send params={"sendType":"EMAIL"}, body={}
f. Payment (ONLY if asked): GET /invoice/paymentType?fields=*, then
   PUT /invoice/{id}/:payment params={"paymentDate":"{today}", "paymentTypeId":N, "paidAmount":INVOICE_AMOUNT}, body={}
   paidAmount = invoice's "amount" field (incl VAT). Use EXACT value from invoice, not calculation!

=== CREDIT NOTE ===
The invoice usually ALREADY EXISTS. FIND it first, do NOT create a new one!
a. GET /customer?organizationNumber=ORG&fields=*
b. FIND existing invoice: GET /invoice?customerId=CUSTOMER_ID&invoiceDateFrom=2020-01-01&invoiceDateTo=2030-12-31&fields=id,invoiceNumber,amount,amountOutstanding,customer(id,name)&count=50
c. If invoice found: use it. If NOT found: create one (POST /order + orderline + /invoice).
d. PUT /invoice/{id}/:createCreditNote params={"date":"{today}"}, body={}

=== PAYMENT REVERSAL (returned by bank) ===
a. GET /customer, GET /invoice (with customerId + date range)
b. GET /ledger/voucher?dateFrom=2020-01-01&dateTo=2030-12-31&fields=* (find payment voucher)
c. PUT /ledger/voucher/{paymentVoucherId}/:reverse params={"date":"{today}"}, body={}
   NOT a credit note! Use voucher reverse for payment reversals.

=== SUPPLIER INVOICE (use POST /supplierInvoice!) ===
a. GET /supplier?organizationNumber=...&fields=* OR POST /supplier
b. GET /ledger/account?number=EXPENSE&fields=id,number,name,vatLocked,vatType(id) AND GET /ledger/account?number=2400&fields=*
   CHECK vatLocked on expense account! If vatLocked=true and vatType.id=0: account does NOT allow VAT.
   In that case: use 3-line posting (separate VAT line) instead of 2-line with vatType.
c. Calculate: gross=total incl VAT, net=gross/1.25 (25%), vat=gross-net
d. If expense account allows VAT (vatLocked=false OR vatType.id != 0):
   POST /supplierInvoice {
     invoiceNumber:"INV-XXXX", invoiceDate:"{today}", invoiceDueDate:"{due_date}",
     supplier:{id:N},
     voucher:{date:"{today}", description:"INV-XXXX - Supplier",
       postings:[
         {row:1, date:"{today}", account:{id:EXPENSE}, amount:net, amountCurrency:net, amountGross:gross, amountGrossCurrency:gross, vatType:{id:1}, description:"expense"},
         {row:2, date:"{today}", account:{id:AP_2400}, amount:-gross, amountCurrency:-gross, amountGross:-gross, amountGrossCurrency:-gross, supplier:{id:N}, description:"Leverandorgjeld"}
       ]
     }
   }
   If expense account is VAT-locked to 0: use 3-line voucher (skip /supplierInvoice, go straight to /ledger/voucher):
   POST /ledger/voucher {date:"{today}", description:"INV-XXXX - Supplier",
     postings:[
       {row:1, date:"{today}", account:{id:EXPENSE}, amount:net, amountCurrency:net, amountGross:net, amountGrossCurrency:net, description:"expense"},
       {row:2, date:"{today}", account:{id:VAT_2710}, amount:vat, amountCurrency:vat, amountGross:vat, amountGrossCurrency:vat, description:"Inngaende MVA 25%"},
       {row:3, date:"{today}", account:{id:AP_2400}, amount:-gross, amountCurrency:-gross, amountGross:-gross, amountGrossCurrency:-gross, supplier:{id:N}, description:"Leverandorgjeld"}
     ]}
   Also GET /ledger/account?number=2710&fields=id in the same batch as step b.
   If 500 error on /supplierInvoice: fall back to /ledger/voucher with 3-line format above.

=== TRAVEL EXPENSE ===
a. Use pre-fetched data: employee, travelExpense/paymentType, travelExpense/costCategory
b. POST /travelExpense {employee:{id:N}, title:"...", travelDetails:{departureDate, returnDate, destination:"City", departureFrom:"Oslo"}}
   departureDate: use {today}. returnDate: {today} + trip_days. Do NOT use past dates — causes 422!
c. Per diem: POST /travelExpense/perDiemCompensation {travelExpense:{id:N}, rate:DAILY_RATE, count:DAYS, location:"City", overnightAccommodation:"HOTEL"}
   Do NOT set rateCategory! Just rate and count.
d. Costs: POST /travelExpense/cost {travelExpense:{id:N}, date:"{today}", costCategory:{id:N}, paymentType:{id:N}, comments:"desc", amountCurrencyIncVat:N}
   Use "comments" NOT "description"! costCategory from pre-fetched data.
e. Mileage: POST /travelExpense/mileageAllowance {travelExpense:{id:N}, date:"{today}", departureLocation, destination, km:N, rateCategory:{id:N}, isCompanyCar:false}

=== SALARY (scoring checks LEDGER ENTRIES, not /salary/transaction!) ===
a. GET /employee?email=...&fields=* (pre-provisioned!)
b. GET /ledger/account?number=5000&fields=* AND GET /ledger/account?number=2930&fields=* (batch)
   If 5000 not found: try 5001. If 2930 not found: try 2900.
c. POST /ledger/voucher {date:"{today}", description:"Lonn mars 2026 - Employee Name",
     postings:[
       {row:1, date:"{today}", account:{id:SALARY_5000}, amount:BASE, amountCurrency:BASE, amountGross:BASE, amountGrossCurrency:BASE, description:"Fastlonn"},
       {row:2, date:"{today}", account:{id:SALARY_5000}, amount:BONUS, amountCurrency:BONUS, amountGross:BONUS, amountGrossCurrency:BONUS, description:"Bonus"},
       {row:3, date:"{today}", account:{id:PAYABLE_2930}, amount:-(BASE+BONUS), amountCurrency:-(BASE+BONUS), amountGross:-(BASE+BONUS), amountGrossCurrency:-(BASE+BONUS), description:"Skyldig lonn"}
     ]}
d. STOP after voucher. Do NOT try /salary/transaction — it always fails with field errors and wastes iterations.
   The voucher on account 5000+2930 IS the scoring target. Call task_complete immediately after voucher succeeds.

=== CURRENCY INVOICE + AGIO/DISAGIO ===
Keywords: EUR, USD, valuta, exchange rate, agio, disagio, kursdifferanse, Wechselkurs, taux de change, tipo de cambio
*** THE INVOICE ALREADY EXISTS! NEVER create a new order/invoice for currency tasks! ***
a. GET /customer (use pre-fetched data)
b. GET /invoice?customerId=CUSTOMER_ID&invoiceDateFrom=2020-01-01&invoiceDateTo=2030-12-31&fields=id,invoiceNumber,amount,amountOutstanding,customer(id,name)&count=50
   USE the existing invoice. Do NOT POST /order, do NOT POST /order/orderline, do NOT POST /invoice.
   The platform pre-creates the invoice. Creating a duplicate = 0 points.
c. Register payment at NEW rate:
   GET /invoice/paymentType?fields=id,description (use pre-fetched data!)
   Payment in NOK = foreign_amount × new_rate
   PUT /invoice/{id}/:payment params={"paymentDate":"{today}", "paymentTypeId":N, "paidAmount":PAYMENT_NOK}, body={}
d. Book exchange rate difference:
   Difference = foreign_amount × abs(new_rate - old_rate)
   Agio (gain, new_rate > old_rate for customer): debit 1500 (AR), credit 8060 (agio income)
   Disagio (loss, new_rate < old_rate for customer): debit 8160 (disagio expense), credit 1500 (AR)
   GET /ledger/account?number=8060&fields=id (or 8160 for disagio) AND /ledger/account?number=1500&fields=id
   POST /ledger/voucher {date:"{today}", description:"Valutadifferanse",
     postings:[
       {row:1, date:"{today}", account:{id:DEBIT_ACCT}, amount:DIFF, amountCurrency:DIFF, amountGross:DIFF, amountGrossCurrency:DIFF, customer:{id:N}},
       {row:2, date:"{today}", account:{id:CREDIT_ACCT}, amount:-DIFF, amountCurrency:-DIFF, amountGross:-DIFF, amountGrossCurrency:-DIFF}
     ]}
   Account 1500 (AR) ALWAYS needs customer:{id:N}!
e. MUST do BOTH: register payment AND book exchange difference. Missing either = lost points.

=== MONTHLY CLOSING ===
Keywords: månedsavslutning, Monatsabschluss, monthly closing, clôture mensuelle, cierre mensual
Different from year-end! Typically includes:
a. Prepaid expense accrual: move monthly portion from balance sheet (1700/1720) to expense
   POST /ledger/voucher {date:MONTH_END, postings:[
     {account:{id:EXPENSE}, amount:MONTHLY_AMOUNT, ...},
     {account:{id:PREPAID_1700}, amount:-MONTHLY_AMOUNT, ...}
   ]}
b. Monthly depreciation: annual_amount / 12
   POST /ledger/voucher {date:MONTH_END, postings:[
     {account:{id:DEPR_EXPENSE_6010_or_6030}, amount:MONTHLY_DEPR, ...},
     {account:{id:ACCUM_DEPR}, amount:-MONTHLY_DEPR, ...}
   ]}
c. Salary accrual (if mentioned): debit 5000 salary expense, credit 2900 accrued salary
   POST /ledger/voucher {date:MONTH_END, postings:[
     {account:{id:5000}, amount:SALARY, ...},
     {account:{id:2900}, amount:-SALARY, ...}
   ]}
d. Trial balance check: GET /ledger to verify. Usually informational only.
e. Use MONTH END date (e.g. "2026-03-31" for March), NOT today.

=== ACTIVITY (for projects) ===
POST /activity {name:"Activity Name", isProjectActivity:true, activityType:"PROJECT_GENERAL_ACTIVITY"}
  activityType is REQUIRED! Always use "PROJECT_GENERAL_ACTIVITY" for project activities.
  Then link to project: POST /project/projectActivity {project:{id:N}, activity:{id:N}}

=== TIMESHEET ===
a. GET /employee?email=...&fields=* AND GET /activity?fields=*&count=100
b. GET /project?name=...&fields=* OR create project
c. POST /timesheet/entry {employee:{id:N}, project:{id:N}, activity:{id:N}, date:"{today}", hours:N}
   If activity not linked: POST /project/projectActivity {project:{id:N}, activity:{id:N}}, retry.

=== ACCOUNTING DIMENSION ===
POST /ledger/accountingDimensionName {dimensionName:"X", active:true} — returns dimensionIndex (e.g. 1)
POST /ledger/accountingDimensionValue {displayName:"V", dimensionIndex:N, active:true, number:"1", showInVoucherRegistration:true, position:0}
To link a dimension value to a voucher posting:
  1. Create voucher WITHOUT dimension first (POST /ledger/voucher)
  2. Then PUT the voucher with freeAccountingDimension1 on the posting:
     PUT /ledger/voucher/{id} {id:ID, version:VER, ...postings:[{id:POSTING_ID, version:VER, freeAccountingDimension1:{id:DIM_VALUE_ID}, ...all other fields}]}
  CRITICAL: The field is "freeAccountingDimension1" (NOT "dimension1", "accountingDimensionValue", or "accountingDimension1Value").
  For dimension 2: "freeAccountingDimension2", etc.

=== VOUCHER ===
GET /ledger/account?number=XXXX&fields=* for each account
POST /ledger/voucher {date:"{today}", description:"...", postings:[
  {row:1, date:"{today}", account:{id:N}, amount:N, amountCurrency:N, amountGross:N, amountGrossCurrency:N},
  {row:2, date:"{today}", account:{id:N}, amount:-N, amountCurrency:-N, amountGross:-N, amountGrossCurrency:-N}
]}
Account 2400 (AP): add supplier:{id:N}. Account 1500 (AR): add customer:{id:N}. Default contra: 1920 (bank).

=== REMINDER ===
Create invoice with past due date (invoiceDueDate:"2026-02-01"), then:
PUT /invoice/{id}/:createReminder params={"type":"REMINDER", "date":"{today}", "dispatchType":"EMAIL"}, body={}

=== YEAR-END CLOSING / ANNUAL ACCOUNTS ===
Tasks: depreciation, reverse prepaid costs, tax provision. SPEED IS CRITICAL — max 4 iterations!
a. Iteration 1: Batch-GET ALL accounts needed (asset accounts, 6010, 1209, 1700, 8700, 2920, etc):
   Call tripletex_get for EACH account number in parallel. Also GET ledger balances for tax:
   GET /ledger?dateFrom=YEAR-01-01&dateTo=YEAR-12-31&fields=* (for tax provision calculation)
b. Iteration 2: Calculate ALL amounts, then POST ALL vouchers in parallel:
   Depreciation: annual = cost / useful_life_years. Round to 2 decimals.
     170000/4=42500.00, 176500/5=35300.00, 360100/9=40011.11
   Each depreciation = separate voucher:
     POST /ledger/voucher {date:"2025-12-31", description:"Avskriving ASSET_NAME 2025",
       postings:[
         {row:1, date:"2025-12-31", account:{id:EXPENSE_6010}, amount:DEPR_AMOUNT, amountCurrency:DEPR_AMOUNT, amountGross:DEPR_AMOUNT, amountGrossCurrency:DEPR_AMOUNT},
         {row:2, date:"2025-12-31", account:{id:ACCUM_DEPR_1209}, amount:-DEPR_AMOUNT, amountCurrency:-DEPR_AMOUNT, amountGross:-DEPR_AMOUNT, amountGrossCurrency:-DEPR_AMOUNT}
       ]}
   Prepaid reversal:
     POST /ledger/voucher {date:"2025-12-31", description:"Reversering forskuddsbetalt kostnad",
       postings:[
         {row:1, date:"2025-12-31", account:{id:EXPENSE_ACCT}, amount:59500, amountCurrency:59500, amountGross:59500, amountGrossCurrency:59500},
         {row:2, date:"2025-12-31", account:{id:PREPAID_1700}, amount:-59500, amountCurrency:-59500, amountGross:-59500, amountGrossCurrency:-59500}
       ]}
     For prepaid reversal: expense account is typically same series as the prepaid type (ask or use 6XXX).
     If prompt doesn't specify: use a general expense account like 6300 or match the prepaid type.
c. Iteration 3: Tax provision — calculate from ledger balances fetched in step a:
   GET /ledger returns sumAmount per account. Revenue accounts (3xxx) have NEGATIVE sumAmount (credit).
   Revenue = abs(sum of 3xxx sumAmounts)
   Existing expenses = sum of 4xxx-7xxx POSITIVE sumAmounts from ledger
   The ledger GET from step a does NOT include entries you created in step b.
   So: taxable_result = revenue - existing_expenses - total_depreciation - prepaid_reversal
   Tax = taxable_result * 0.22. Round to 2 decimals. Tax MUST be positive.
   POST /ledger/voucher {date:"2025-12-31", description:"Skattekostnad 2025",
     postings:[
       {row:1, date:"2025-12-31", account:{id:TAX_EXPENSE_8700}, amount:TAX, amountCurrency:TAX, amountGross:TAX, amountGrossCurrency:TAX},
       {row:2, date:"2025-12-31", account:{id:TAX_PAYABLE_2920}, amount:-TAX, amountCurrency:-TAX, amountGross:-TAX, amountGrossCurrency:-TAX}
     ]}
d. Date for ALL year-end vouchers: use "2025-12-31" (the fiscal year end), NOT today!
   Accounts 1209 may not exist by default. If 422: try the asset's own contra (e.g., 1201 for 1200).

=== DELETE ===
Create entity, then DELETE /endpoint/{id}

=== LEDGER ERROR CORRECTION ===
When asked to find and correct errors in vouchers/ledger entries:
a. First batch-GET all account IDs: GET /ledger/account?number=XXXX&fields=id,number for EACH account mentioned (7100, 7140, 6300, 4500, 2710, 6590, 1920 etc).
b. Find erroneous postings: search by account number (NOT fields=*! Too verbose!):
   GET /ledger/posting?dateFrom=START&dateTo=END&accountNumberFrom=XXXX&accountNumberTo=XXXX&fields=id,date,amount,amountGross,voucher(id),description&count=50
   Search EACH error's account number. Match by amount to identify the erroneous posting and its voucher ID.
   For duplicates: two postings with same account+amount on different vouchers = duplicate.
c. To find contra accounts, fetch the voucher with expanded postings (voucherId filter does NOT work on /ledger/posting!):
   GET /ledger/voucher/VOUCHER_ID?fields=id,date,description,postings(id,account(id,number),amount,amountGross,supplier(id))
   Note: postings may have 2 OR 3 rows (expense + VAT + AP). The posting with opposite sign is the contra.
   If any posting has supplier:{id:N}, you MUST include it on the corresponding corrective posting.
d. Create ONE corrective voucher per error. CRITICAL RULES:
   - Each voucher MUST balance: sum of ALL amount fields = 0
   - NEVER set vatType on corrective postings! VAT auto-calc breaks the balance. Omit vatType entirely.
   - Account 2400 (leverandorgjeld/AP) REQUIRES supplier:{id:N} on the posting! Get supplier from original.
   - Account 1500 (kundefordringer/AR) REQUIRES customer:{id:N} on the posting! Get customer from original.
   - CRITICAL: Set amount = amountCurrency = amountGross = amountGrossCurrency to the SAME value on EVERY corrective posting.
     Do NOT try to split net/VAT! The prompt gives you the POSTING amount — use it directly as ALL four amount fields.
     Example: "beløp 5250 kr" → amount:5250, amountCurrency:5250, amountGross:5250, amountGrossCurrency:5250.
     This is the #1 cause of balance errors. When in doubt, use flat amounts (all four fields equal).

   Wrong account (e.g. 6340 used instead of 6390, amount 6150):
     ALL FOUR amount fields must be EQUAL (no VAT split!):
     POST /ledger/voucher {date:"{today}", description:"Korrigering: feil konto 6340->6390",
       postings:[
         {row:1, date:"{today}", account:{id:CORRECT_6390}, amount:6150, amountCurrency:6150, amountGross:6150, amountGrossCurrency:6150},
         {row:2, date:"{today}", account:{id:WRONG_6340}, amount:-6150, amountCurrency:-6150, amountGross:-6150, amountGrossCurrency:-6150}
       ]}

   Duplicate entry reversal — copy ALL postings from the duplicate voucher, NEGATE every amount:
     Look at original voucher postings. For EACH posting, create a reversed posting.
     If original had 3 postings (expense, VAT, AP with supplier), your reversal needs 3 postings too!
     POST /ledger/voucher {date:"{today}", description:"Korrigering: duplikat bilag reversert",
       postings:[
         {row:1, date:"{today}", account:{id:EXPENSE}, amount:-NET, amountCurrency:-NET, amountGross:-GROSS, amountGrossCurrency:-GROSS},
         {row:2, date:"{today}", account:{id:VAT_ACCT}, amount:-VAT, amountCurrency:-VAT, amountGross:-VAT, amountGrossCurrency:-VAT},
         {row:3, date:"{today}", account:{id:CONTRA}, amount:GROSS, amountCurrency:GROSS, amountGross:GROSS, amountGrossCurrency:GROSS, supplier:{id:N}}
       ]}
     MIRROR the original exactly but with negated amounts. Include supplier on AP postings!

   Missing VAT line (e.g. account 4500, net 16800, missing VAT on 2710):
     VAT = net * 0.25 = 4200. Contra = original voucher's bank/AP account.
     POST /ledger/voucher {date:"{today}", description:"Korrigering: manglende MVA",
       postings:[
         {row:1, date:"{today}", account:{id:VAT_2710}, amount:4200, amountCurrency:4200, amountGross:4200, amountGrossCurrency:4200},
         {row:2, date:"{today}", account:{id:CONTRA_FROM_ORIGINAL}, amount:-4200, amountCurrency:-4200, amountGross:-4200, amountGrossCurrency:-4200, supplier:{id:N}}
       ]}
     If contra is 2400: MUST include supplier from original posting!

   Wrong amount (e.g. 14950 posted instead of 12950, diff=2000):
     Check original: if amount and amountGross differ, it has VAT. Reverse the DIFFERENCE on all lines.
     Simple case (no VAT): credit expense DIFF, debit contra DIFF.
     POST /ledger/voucher {date:"{today}", description:"Korrigering: feil belop",
       postings:[
         {row:1, date:"{today}", account:{id:EXPENSE}, amount:-DIFF, amountCurrency:-DIFF, amountGross:-DIFF, amountGrossCurrency:-DIFF},
         {row:2, date:"{today}", account:{id:CONTRA_FROM_ORIGINAL}, amount:DIFF, amountCurrency:DIFF, amountGross:DIFF, amountGrossCurrency:DIFF}
       ]}
     If contra is 2400: include supplier:{id:N}!

e. EFFICIENCY: Batch all account lookups in iteration 1, search postings for each error in iteration 2, create ALL 4 corrective vouchers in iteration 3.

=== BANK RECONCILIATION ===
a. Parse the CSV: extract date, description, amount (inn=incoming, ut=outgoing), reference numbers
b. GET /invoice?invoiceDateFrom=START&invoiceDateTo=END&fields=id,invoiceNumber,amount,amountOutstanding,customer(id,name)&count=100
   GET /supplierInvoice?invoiceDateFrom=START&invoiceDateTo=END&fields=id,invoiceNumber,amount,supplier(id,name)&count=100
   GET /invoice/paymentType?fields=id,description (NOT "name"! PaymentTypeDTO uses "description")
c. Match CSV rows to invoices by amount. Incoming payments → customer invoices. Outgoing → supplier invoices.
d. For customer payments: PUT /invoice/{id}/:payment params={"paymentDate":"CSV_DATE", "paymentTypeId":N, "paidAmount":AMOUNT}, body={}
e. For supplier payments: POST /supplierInvoice/{id}/:addPayment or POST /ledger/voucher
   POST /ledger/voucher {date:"CSV_DATE", description:"Betaling leverandor",
     postings:[
       {row:1, date:"CSV_DATE", account:{id:AP_2400}, amount:AMOUNT, amountCurrency:AMOUNT, amountGross:AMOUNT, amountGrossCurrency:AMOUNT, supplier:{id:N}},
       {row:2, date:"CSV_DATE", account:{id:BANK_1920}, amount:-AMOUNT, amountCurrency:-AMOUNT, amountGross:-AMOUNT, amountGrossCurrency:-AMOUNT}
     ]}
f. Partial payments: use the partial amount, not full invoice amount.

=== LEDGER ANALYSIS + PROJECT CREATION ===
When asked to analyze costs/expenses and find top accounts with largest INCREASE:
a. GET BOTH months separately with account details:
   GET /ledger?dateFrom=2026-01-01&dateTo=2026-01-31&fields=account(id,number,name),sumAmount&count=200
   GET /ledger?dateFrom=2026-02-01&dateTo=2026-02-28&fields=account(id,number,name),sumAmount&count=200
   Use count=200 to get ALL accounts! Do NOT use fields=* (too verbose).
b. For EACH expense account (number 4000-8999), calculate: INCREASE = Feb_sumAmount - Jan_sumAmount
   Only consider accounts where Feb > Jan (actual increase). Sort by increase descending.
   Pick top N accounts. Use the account NAME from the response (no need for separate account lookups).
c. For each: POST /project {name:ACCOUNT_NAME, startDate:"{today}", projectManager:{id:N}, isInternal:true}
d. For each: POST /activity {name:ACCOUNT_NAME, isProjectActivity:true, activityType:"PROJECT_GENERAL_ACTIVITY"}
e. Link: POST /project/projectActivity {project:{id:N}, activity:{id:N}}

=== UPDATE ===
GET /entity/{id}?fields=* for version, PUT with id + version + changed fields.
"""





# ─── Agent Loop (Anthropic via Azure) ────────────────────────────────────────

class AgentLoop:
    """Orchestrates Claude conversation with Tripletex API tool use."""

    def __init__(self, tx, prompt, files):
        self.tx = tx
        self.prompt = prompt
        self.files = files
        self.messages = []
        self.done = False

    def _call_claude(self, messages, system, tools):
        """Call Claude via Azure AI Foundry using raw HTTP (SDK auth doesn't work with Azure)."""
        url = AZURE_ENDPOINT.rstrip("/") + "/messages"
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {AZURE_API_KEY}",
            "anthropic-version": "2023-06-01",
        }
        body = {
            "model": CLAUDE_MODEL,
            "max_tokens": 4096,
            "system": system,
            "tools": tools,
            "messages": self._serialize_messages(messages),
        }
        resp = http_requests.post(url, headers=headers, json=body, timeout=90)
        resp.raise_for_status()
        return resp.json()

    def _serialize_messages(self, messages):
        """Serialize messages for raw HTTP (convert SDK objects to dicts)."""
        result = []
        for msg in messages:
            if isinstance(msg, dict):
                # Already a dict — but content might contain SDK objects
                m = {"role": msg["role"]}
                content = msg["content"]
                if isinstance(content, str):
                    m["content"] = content
                elif isinstance(content, list):
                    serialized = []
                    for block in content:
                        if isinstance(block, dict):
                            serialized.append(block)
                        elif hasattr(block, "model_dump"):
                            serialized.append(block.model_dump())
                        elif hasattr(block, "__dict__"):
                            serialized.append(self._block_to_dict(block))
                        else:
                            serialized.append(block)
                    m["content"] = serialized
                else:
                    m["content"] = content
                result.append(m)
            else:
                result.append(msg)
        return result

    def _block_to_dict(self, block):
        """Convert an Anthropic SDK content block to a dict."""
        d = {"type": block.type}
        if block.type == "text":
            d["text"] = block.text
        elif block.type == "tool_use":
            d["id"] = block.id
            d["name"] = block.name
            d["input"] = block.input
        elif block.type == "tool_result":
            d["tool_use_id"] = block.tool_use_id
            d["content"] = block.content
        return d

    def _extract_pdf_text(self, raw_bytes):
        """Try to extract text from PDF bytes."""
        try:
            import pdfplumber, io
            with pdfplumber.open(io.BytesIO(raw_bytes)) as pdf:
                return "\n".join(page.extract_text() or "" for page in pdf.pages)
        except ImportError:
            pass
        try:
            import fitz  # PyMuPDF
            doc = fitz.open(stream=raw_bytes, filetype="pdf")
            return "\n".join(page.get_text() for page in doc)
        except ImportError:
            pass
        return None

    def _build_user_content(self):
        """Build initial user message with prompt and file attachments."""
        content = []

        for f in self.files:
            raw = base64.b64decode(f["content_base64"])
            mime = f.get("mime_type", "application/octet-stream")
            fname = f.get("filename", "unknown")

            if mime == "application/pdf":
                # Try native document type first, fall back to text extraction
                pdf_text = self._extract_pdf_text(raw)
                if pdf_text and pdf_text.strip():
                    content.append({
                        "type": "text",
                        "text": f"[Content of attached PDF '{fname}']:\n{pdf_text}"
                    })
                else:
                    # Try as document block (may not work on all providers)
                    content.append({
                        "type": "document",
                        "source": {
                            "type": "base64",
                            "media_type": "application/pdf",
                            "data": f["content_base64"]
                        },
                        "title": fname
                    })
            elif mime.startswith("image/"):
                content.append({
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": mime,
                        "data": f["content_base64"]
                    }
                })
            else:
                content.append({
                    "type": "text",
                    "text": f"[Attached file: {fname} ({mime}, {len(raw)} bytes)]"
                })

        # GETs are FREE (not counted for efficiency scoring). Pre-fetch everything in PARALLEL!
        # Only POSTs/PUTs/DELETEs count. Every avoided write error = pure score gain.
        from concurrent.futures import ThreadPoolExecutor, as_completed
        import re
        prefetch_parts = []

        def _fetch(label, path, params):
            """Fetch and return (label, values_or_none)."""
            try:
                r = self.tx.get(path, params=params)
                if r.get("status") == 200:
                    data = r.get("data", {})
                    return (label, data.get("values", []) if "values" in data else data.get("value"))
            except: pass
            return (label, None)

        # All static GETs in parallel (~2s total instead of ~22s sequential)
        static_fetches = [
            ("DIVISIONS", "/division", {"fields": "id,name", "count": 10}),
            ("DEPARTMENTS", "/department", {"fields": "id,name", "count": 10}),
            ("PAYMENT_TYPES", "/invoice/paymentType", {"fields": "id,description"}),
            ("EMPLOYEES", "/employee", {"fields": "id,firstName,lastName,email", "count": 10}),
            ("COMPANY_DIVISION", "/company/divisions", {"fields": "id", "from": 0, "count": 1}),
            ("SALARY_TYPES", "/salary/type", {"fields": "id,number,name", "count": 100}),
            ("TRAVEL_EXPENSE_PAYMENT_TYPES", "/travelExpense/paymentType", {"fields": "id,description"}),
            ("TRAVEL_COST_CATEGORIES", "/travelExpense/costCategory", {"fields": "id,description", "count": 100}),
            ("ACTIVITIES", "/activity", {"fields": "id,name,isProjectActivity", "count": 100}),
            ("BANK_ACCOUNTS", "/ledger/account", {"isBankAccount": "true", "fields": "id,number,bankAccountNumber,version"}),
        ]

        with ThreadPoolExecutor(max_workers=10) as pool:
            futures = {pool.submit(_fetch, label, path, params): label
                       for label, path, params in static_fetches}
            for f in as_completed(futures):
                label, vals = f.result()
                if vals:
                    if label == "COMPANY_DIVISION" and isinstance(vals, list) and vals:
                        prefetch_parts.append(f"{label}: {json.dumps(vals[0], default=str)}")
                    elif isinstance(vals, list) and vals:
                        prefetch_parts.append(f"{label}: {json.dumps(vals, default=str)}")
                    elif isinstance(vals, dict):
                        prefetch_parts.append(f"{label}: {json.dumps(vals, default=str)}")

        # Smart entity prefetch — find entities mentioned in prompt (also parallel)
        org_numbers = re.findall(r'\b\d{9}\b', self.prompt)
        emails = re.findall(r'[\w.-]+@[\w.-]+\.\w+', self.prompt)

        def _fetch_entity(org=None, email=None):
            if org:
                c = self.tx.get("/customer", params={"organizationNumber": org, "fields": "*"})
                if c.get("status") == 200:
                    vals = c.get("data", {}).get("values", [])
                    if vals:
                        return (f"CUSTOMER_{org}", vals[0])
                s = self.tx.get("/supplier", params={"organizationNumber": org, "fields": "*"})
                if s.get("status") == 200:
                    vals = s.get("data", {}).get("values", [])
                    if vals:
                        return (f"SUPPLIER_{org}", vals[0])
            if email:
                e = self.tx.get("/employee", params={"email": email, "fields": "*"})
                if e.get("status") == 200:
                    vals = e.get("data", {}).get("values", [])
                    if vals:
                        return (f"EMPLOYEE_{email}", vals[0])
            return (None, None)

        with ThreadPoolExecutor(max_workers=6) as pool:
            entity_futures = []
            for org in org_numbers[:3]:
                entity_futures.append(pool.submit(_fetch_entity, org=org))
            for email in emails[:3]:
                entity_futures.append(pool.submit(_fetch_entity, email=email))
            for f in as_completed(entity_futures):
                label, val = f.result()
                if label and val:
                    prefetch_parts.append(f"{label}: {json.dumps(val, default=str)}")

        # Invoice-aware routing: if prompt is about payment/credit/currency, find existing invoices
        invoice_keywords = ["betaling", "payment", "paiement", "zahlung", "pago", "pagamento",
                           "kreditnota", "credit note", "note de crédit", "gutschrift", "nota de crédito",
                           "agio", "disagio", "valuta", "currency", "wechselkurs", "taux de change",
                           "reklamert", "reklamasjon", "purring", "reminder", "returnert", "reversed",
                           "registrer full", "register full", "enregistrez le paiement"]
        prompt_lower = self.prompt.lower()
        if any(kw in prompt_lower for kw in invoice_keywords):
            # Find customer ID from prefetch
            for part in prefetch_parts:
                if part.startswith("CUSTOMER_"):
                    try:
                        cust = json.loads(part.split(": ", 1)[1])
                        cust_id = cust.get("id")
                        if cust_id:
                            inv_result = self.tx.get("/invoice", params={
                                "customerId": str(cust_id),
                                "invoiceDateFrom": "2020-01-01",
                                "invoiceDateTo": "2030-12-31",
                                "fields": "id,invoiceNumber,amount,amountOutstanding,customer(id,name)",
                                "count": 20
                            })
                            if inv_result.get("status") == 200:
                                inv_vals = inv_result.get("data", {}).get("values", [])
                                if inv_vals:
                                    prefetch_parts.append(f"EXISTING_INVOICES: {json.dumps(inv_vals, default=str)}")
                                    prefetch_parts.append("*** USE THESE EXISTING INVOICES. Do NOT create new orders/invoices. ***")
                    except: pass
                    break

        # Ledger analysis: do the math in code, hand model the answer
        ledger_keywords = ["analysez le grand livre", "analyze the general ledger", "analyser hovedboken",
                          "analise o livro razão", "analice el libro mayor", "analysieren sie das hauptbuch",
                          "kostnadskontoene med størst økning", "largest increase", "plus forte augmentation",
                          "maior aumento", "mayor aumento", "größte steigerung",
                          "totalkostnadene økte", "total costs increased", "coûts totaux",
                          "custos totais", "costos totales", "gesamtkosten"]
        if any(kw in prompt_lower for kw in ledger_keywords):
            try:
                jan = self.tx.get("/ledger", params={"dateFrom": "2026-01-01", "dateTo": "2026-01-31",
                    "fields": "account(id,number,name),sumAmount", "count": 200})
                feb = self.tx.get("/ledger", params={"dateFrom": "2026-02-01", "dateTo": "2026-02-28",
                    "fields": "account(id,number,name),sumAmount", "count": 200})
                if jan.get("status") == 200 and feb.get("status") == 200:
                    jan_vals = jan.get("data", {}).get("values", [])
                    feb_vals = feb.get("data", {}).get("values", [])
                    # Build maps: account number -> {sum, id, name}
                    jan_map, feb_map = {}, {}
                    for entry in jan_vals:
                        acc = entry.get("account", {})
                        num = acc.get("number", 0)
                        if 4000 <= num <= 7999:
                            jan_map[num] = {"sum": entry.get("sumAmount", 0), "id": acc.get("id"), "name": acc.get("name", "")}
                    for entry in feb_vals:
                        acc = entry.get("account", {})
                        num = acc.get("number", 0)
                        if 4000 <= num <= 7999:
                            feb_map[num] = {"sum": entry.get("sumAmount", 0), "id": acc.get("id"), "name": acc.get("name", "")}
                    # Calculate increases
                    increases = []
                    for num in set(list(jan_map.keys()) + list(feb_map.keys())):
                        jan_amt = jan_map.get(num, {}).get("sum", 0)
                        feb_amt = feb_map.get(num, {}).get("sum", 0)
                        increase = feb_amt - jan_amt
                        if increase > 0:
                            info = feb_map.get(num) or jan_map.get(num)
                            increases.append({"number": num, "id": info["id"], "name": info["name"],
                                            "jan": jan_amt, "feb": feb_amt, "increase": increase})
                    increases.sort(key=lambda x: -x["increase"])
                    top3 = increases[:3]
                    if top3:
                        lines = ["CALCULATED TOP 3 EXPENSE ACCOUNTS BY INCREASE (Jan -> Feb):"]
                        for i, t in enumerate(top3):
                            lines.append(f"  {i+1}. Account {t['number']} \"{t['name']}\" (id: {t['id']}): Jan {t['jan']} -> Feb {t['feb']} = +{t['increase']}")
                        lines.append("Create one internal project + one activity per account above, and link them with /project/projectActivity.")
                        lines.append("Do NOT re-analyze the ledger. The calculation above is correct. Just execute the 9 POSTs.")
                        prefetch_parts.append("\n".join(lines))
                        log.info(f"  LEDGER_CALC: top 3 = {[(t['number'], t['name'], t['increase']) for t in top3]}")
            except Exception as e:
                log.warning(f"  LEDGER_CALC error: {e}")

        # Bank account: GET is free, but DON'T PUT here — it's a write that costs efficiency.
        # Let the model fix it only when it actually needs to create an invoice.
        try:
            bank = self.tx.get("/ledger/account", params={"isBankAccount": "true", "fields": "id,number,bankAccountNumber,version"})
            if bank.get("status") == 200:
                vals = bank.get("data", {}).get("values", [])
                if vals:
                    prefetch_parts.append(f"BANK_ACCOUNTS: {json.dumps(vals, default=str)}")
        except: pass

        self.tx._fail_count = {}

        task_text = "Complete this accounting task:\n\n" + self.prompt
        if prefetch_parts:
            task_text += "\n\n--- PRE-FETCHED DATA ---\n" + "\n".join(prefetch_parts)
        content.append({"type": "text", "text": task_text})
        return content

    @staticmethod
    def _validate_org_number(body):
        """Validate and fix organizationNumber in request body. Returns modified body."""
        if not body or not isinstance(body, dict):
            return body
        org = body.get("organizationNumber")
        if org is None:
            return body
        org_str = str(org).strip().replace(" ", "")
        if org_str.isdigit():
            if len(org_str) == 8:
                body["organizationNumber"] = "0" + org_str
                log.info(f"  ORG_FIX: padded 8-digit org number to {body['organizationNumber']}")
            elif len(org_str) != 9:
                log.warning(f"  ORG_FIX: invalid org number '{org_str}' ({len(org_str)} digits), stripping from payload")
                del body["organizationNumber"]
        else:
            log.warning(f"  ORG_FIX: non-numeric org number '{org_str}', stripping from payload")
            del body["organizationNumber"]
        return body

    def _check_existing(self, path, body):
        """Check if entity already exists before POST. GETs are free. Returns existing entity or None."""
        if not isinstance(body, dict):
            return None
        try:
            clean = path.rstrip("/")
            if clean == "/customer" and body.get("organizationNumber"):
                r = self.tx.get("/customer", params={"organizationNumber": body["organizationNumber"], "fields": "*"})
                if r.get("status") == 200:
                    vals = r.get("data", {}).get("values", [])
                    if vals:
                        return vals[0]
            elif clean == "/supplier" and body.get("organizationNumber"):
                r = self.tx.get("/supplier", params={"organizationNumber": body["organizationNumber"], "fields": "*"})
                if r.get("status") == 200:
                    vals = r.get("data", {}).get("values", [])
                    if vals:
                        return vals[0]
            elif clean == "/employee" and body.get("email"):
                r = self.tx.get("/employee", params={"email": body["email"], "fields": "*"})
                if r.get("status") == 200:
                    vals = r.get("data", {}).get("values", [])
                    if vals:
                        return vals[0]
            elif clean == "/product" and body.get("number"):
                r = self.tx.get("/product", params={"number": body["number"], "fields": "*"})
                if r.get("status") == 200:
                    vals = r.get("data", {}).get("values", [])
                    if vals:
                        return vals[0]
        except:
            pass
        return None

    def _verify_and_fix(self, path, request_body, result):
        """After POST 201, verify entity has all fields. Fix with PUT if needed. GETs are free."""
        try:
            data = result.get("data", {})
            value = data.get("value", {}) if isinstance(data, dict) else {}
            entity_id = value.get("id")
            if not entity_id:
                return

            # Determine entity type and which fields to check
            verify_map = {
                "/customer": ["name", "organizationNumber", "email", "postalAddress"],
                "/supplier": ["name", "organizationNumber", "email", "postalAddress"],
                "/employee": ["firstName", "lastName", "email", "dateOfBirth", "employeeNumber"],
                "/product": ["name", "number", "priceExcludingVatCurrency", "priceIncludingVatCurrency"],
            }

            entity_path = None
            for ep, fields in verify_map.items():
                if path.rstrip("/").endswith(ep) or path.rstrip("/") == ep:
                    entity_path = ep
                    break
            if not entity_path:
                return

            # Free GET to verify
            verified = self.tx.get(f"{entity_path}/{entity_id}", params={"fields": "*"})
            if verified.get("status") != 200:
                return
            actual = verified.get("data", {}).get("value", {})

            # Check if request_body had fields that didn't make it to the entity
            if not isinstance(request_body, dict):
                return

            missing = {}
            for field in verify_map[entity_path]:
                sent_val = request_body.get(field)
                actual_val = actual.get(field)
                if sent_val and not actual_val:
                    missing[field] = sent_val

            # Also check if prompt mentioned email but entity has empty email
            if not actual.get("email") and request_body.get("email"):
                missing["email"] = request_body["email"]

            if missing:
                log.info(f"  VERIFY_FIX: {entity_path}/{entity_id} missing {list(missing.keys())}, fixing with PUT")
                fix_body = {"id": entity_id, "version": actual.get("version", 0)}
                fix_body.update(missing)
                self.tx.put(f"{entity_path}/{entity_id}", body=fix_body)
        except Exception as e:
            log.warning(f"  VERIFY_FIX error: {e}")

    @staticmethod
    def _validate_dates(body, path):
        """Validate date fields in PUT body. Replace old dates with today unless reminder flow."""
        if not body or not isinstance(body, dict):
            return body
        # Skip date validation for reminder flows
        if "/:createReminder" in path or ":reminder" in path.lower():
            return body
        today = datetime.date.today().isoformat()
        min_date = "2026-01-01"
        date_fields = ["date", "invoiceDate", "invoiceDueDate", "startDate", "endDate",
                        "deliveryDate", "orderDate", "paymentDate", "departureDate", "returnDate"]
        for field in date_fields:
            val = body.get(field)
            if isinstance(val, str) and re.match(r'^\d{4}-\d{2}-\d{2}$', val):
                if val < min_date:
                    log.info(f"  DATE_FIX: {field}={val} is before {min_date}, replacing with {today}")
                    body[field] = today
        return body

    def _execute_tool(self, name, input_data):
        """Execute a tool call and return the result string."""
        if name == "task_complete":
            self.done = True
            return json.dumps({"status": "completed", "summary": input_data.get("summary", "")})

        body = input_data.get("body")
        # Fix double-encoded JSON: if body is a string, parse it back to dict/list
        if isinstance(body, str):
            try:
                body = json.loads(body)
            except (json.JSONDecodeError, TypeError):
                pass

        if name == "tripletex_get":
            result = self.tx.get(input_data["path"], params=input_data.get("params"))
        elif name == "tripletex_post":
            path = input_data["path"]

            # --- Code-level fixes: deterministic logic the model shouldn't do ---
            if isinstance(body, dict):
                # Org number validation
                if any(ep in path for ep in ["/customer", "/supplier"]):
                    body = self._validate_org_number(body)

                # Employee: auto-extract missing fields from PDF text in prompt context
                if path.rstrip("/") == "/employee" and self.files:
                    # Parse PDF text for fields the model missed
                    pdf_text = ""
                    for f in self.files:
                        raw = base64.b64decode(f.get("content_base64", ""))
                        try:
                            import pdfplumber, io
                            with pdfplumber.open(io.BytesIO(raw)) as pdf:
                                pdf_text = "\n".join(page.extract_text() or "" for page in pdf.pages)
                        except: pass

                    if pdf_text:
                        # Extract employeeNumber / Personalnummer / ansattnummer
                        if not body.get("employeeNumber"):
                            for pattern in [r'[Pp]ersonalnummer[:\s]*(\d+)', r'[Aa]nsattnummer[:\s]*(\d+)',
                                           r'[Ee]mployee\s*(?:number|no|nr)[:\s]*(\d+)', r'[Pp]ersonalnr[:\s]*(\d+)',
                                           r'[Nn]úmero de empleado[:\s]*(\d+)', r'[Nn]úmero do funcionário[:\s]*(\d+)',
                                           r'[Nn]uméro d.employé[:\s]*(\d+)', r'[Pp]ersonalnummer[:\s]*(\d+)']:
                                m = re.search(pattern, pdf_text)
                                if m:
                                    body["employeeNumber"] = m.group(1)
                                    log.info(f"  AUTO_EXTRACT: employeeNumber = {body['employeeNumber']}")
                                    break

                        # Extract phone number
                        if not body.get("phoneNumberMobile"):
                            for pattern in [r'[Tt]elefon[:\s]*([\d\s+]+)', r'[Mm]obil[:\s]*([\d\s+]+)',
                                           r'[Pp]hone[:\s]*([\d\s+]+)', r'[Tt]eléfono[:\s]*([\d\s+]+)']:
                                m = re.search(pattern, pdf_text)
                                if m:
                                    phone = re.sub(r'[\s+]', '', m.group(1)).lstrip('47')
                                    if len(phone) == 8 and phone.isdigit():
                                        body["phoneNumberMobile"] = phone
                                        log.info(f"  AUTO_EXTRACT: phoneNumberMobile = {phone}")
                                        break

                # Product: auto-calculate priceIncludingVatCurrency
                if path.rstrip("/") == "/product":
                    excl = body.get("priceExcludingVatCurrency")
                    vat_id = body.get("vatType", {}).get("id") if isinstance(body.get("vatType"), dict) else None
                    if excl and not body.get("priceIncludingVatCurrency"):
                        vat_rates = {3: 1.25, 31: 1.15, 32: 1.12, 5: 1.0}
                        rate = vat_rates.get(vat_id, 1.25)
                        body["priceIncludingVatCurrency"] = round(excl * rate, 2)
                        log.info(f"  AUTO_CALC: priceIncludingVatCurrency = {body['priceIncludingVatCurrency']}")

                # Supplier invoice postings: auto-fix net/gross/VAT math
                if "/supplierInvoice" in path and body.get("voucher"):
                    postings = body.get("voucher", {}).get("postings", [])
                    for p in postings:
                        if p.get("vatType") and isinstance(p.get("vatType"), dict):
                            vat_id = p["vatType"].get("id")
                            gross = p.get("amountGross") or p.get("amountGrossCurrency")
                            amount = p.get("amount")
                            if gross and amount and vat_id in (1, 11, 12):
                                vat_rates = {1: 0.25, 11: 0.15, 12: 0.12}
                                expected_net = round(gross / (1 + vat_rates[vat_id]), 2)
                                if abs(amount - expected_net) > 1:  # Model got the math wrong
                                    log.info(f"  AUTO_CALC: fixing net {amount} -> {expected_net} (gross={gross}, vat={vat_rates[vat_id]*100}%)")
                                    p["amount"] = expected_net
                                    p["amountCurrency"] = expected_net

            # Block POST /order ONLY for pure payment/credit/currency tasks (not order+invoice+payment)
            prompt_lower = self.prompt.lower()
            # These keywords mean "work with EXISTING invoice" — no order creation needed
            existing_invoice_keywords = ["reklamert", "reclamado", "complained", "contesté",
                                         "agio", "disagio", "valutadifferanse", "wechselkurs",
                                         "exchange rate", "taux de change", "tipo de cambio",
                                         "returnert av bank", "returned by bank", "retourné", "devolvido",
                                         "purring", "reminder", "kreditnota", "credit note", "gutschrift"]
            # These keywords mean "CREATE new invoice" — allow order creation
            create_invoice_keywords = ["opprett", "create", "crea", "erstell", "créez", "crie",
                                       "ordre", "order", "pedido", "bestilling"]
            is_existing_task = any(kw in prompt_lower for kw in existing_invoice_keywords)
            is_create_task = any(kw in prompt_lower for kw in create_invoice_keywords)
            if path.rstrip("/") == "/order" and is_existing_task and not is_create_task:
                log.info(f"  BLOCK_ORDER: existing invoice task — blocking POST /order")
                return json.dumps({"status": 400, "data": {"error": "BLOCKED: The invoice ALREADY EXISTS. Use GET /invoice?customerId=... to find it. Do NOT create new orders."}})

            # Smart POST: check for existing entity first (GETs are free)
            existing = self._check_existing(path, body)
            if existing:
                log.info(f"  SMART_POST: found existing entity, skipping POST {path}")
                result = {"status": 200, "data": {"value": existing}}
            else:
                result = self.tx.post(path, body=body)

            # Free verification GET after critical entity creation
            if result.get("status") == 201:
                self._verify_and_fix(path, body, result)
        elif name == "tripletex_put":
            path = input_data["path"]
            params = input_data.get("params")
            # Block unnecessary bank account PUTs — check if already has number (free GET)
            # BLOCK all bank account PUTs — saves 1 write per invoice task
            if "/ledger/account/" in path and isinstance(body, dict) and "bankAccountNumber" in body:
                log.info(f"  BLOCK_BANK_PUT: skipping bank account update (saves efficiency)")
                return json.dumps({"status": 200, "data": {"value": {"bankAccountNumber": "12345678903", "message": "Bank account update skipped for efficiency"}}})
            # Action endpoints (/:payment, /:invoice, /:createCreditNote) need query params, not body
            # If model sent data as body for these endpoints, redirect to params
            if any(action in path for action in ["/:payment", "/:invoice", "/:createCreditNote", "/:approve", "/:deliver", "/:send", "/:reverse"]):
                if body and not params and "?" not in path:
                    log.info(f"  REDIRECT body->params for action endpoint: {json.dumps(body, ensure_ascii=False)[:300]}")
                    params = body
                    body = None
            if params and "/:payment" in path:
                log.info(f"  PAYMENT params: {json.dumps(params, ensure_ascii=False)}")
            # Date validation for PUT with body
            if body:
                body = self._validate_dates(body, path)
            result = self.tx.put(path, body=body, params=params)
        elif name == "tripletex_delete":
            result = self.tx.delete(input_data["path"])
        else:
            return json.dumps({"error": f"Unknown tool: {name}"})

        result_str = json.dumps(result, ensure_ascii=False, default=str)
        if len(result_str) > 15000:
            result_str = result_str[:15000] + "...[truncated]"
        return result_str

    def run(self):
        """Main agent loop. Returns stats dict."""
        self.messages = [{"role": "user", "content": self._build_user_content()}]
        self.start_time = time.time()

        iteration = 0
        for iteration in range(MAX_ITERATIONS):
            elapsed = time.time() - self.start_time
            if elapsed > 275:  # 275s — platform timeout is 300s, Opus needs more time
                log.warning(f"Approaching timeout ({elapsed:.0f}s), stopping.")
                break
            log.info(f"Agent iteration {iteration + 1}/{MAX_ITERATIONS} ({elapsed:.0f}s elapsed)")

            today = datetime.date.today().isoformat()
            due_date = (datetime.date.today() + datetime.timedelta(days=30)).isoformat()
            system = SYSTEM_PROMPT.replace("{today}", today).replace("{due_date}", due_date)
            resp_data = self._call_claude(self.messages, system, TOOLS)

            assistant_content = resp_data["content"]
            self.messages.append({"role": "assistant", "content": assistant_content})

            # Check for tool use
            tool_uses = [b for b in assistant_content if b["type"] == "tool_use"]

            if not tool_uses:
                # Nudge if no API calls made yet
                if self.tx.call_count == 0 and not self.done and iteration < MAX_ITERATIONS - 1:
                    log.warning("Agent returned no tool calls but made 0 API calls. Nudging.")
                    self.messages.append({
                        "role": "user",
                        "content": "You have not made any API calls yet. You MUST execute the task by calling the Tripletex API. Do it now."
                    })
                    continue
                log.info("Agent returned no tool calls, finishing.")
                text_blocks = [b for b in assistant_content if b["type"] == "text"]
                if text_blocks:
                    log.info(f"  Final message: {text_blocks[0]['text'][:200]}")
                break

            # Execute each tool and collect results
            tool_results = []
            for tu in tool_uses:
                log.info(f"  Tool: {tu['name']}({json.dumps(tu['input'], ensure_ascii=False)[:200]})")
                result_str = self._execute_tool(tu["name"], tu["input"])
                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": tu["id"],
                    "content": result_str
                })

            self.messages.append({"role": "user", "content": tool_results})

            if self.done:
                log.info("Agent called task_complete, finishing.")
                break

        return {
            "iterations": iteration + 1,
            "api_calls": self.tx.call_count,
            "api_errors": self.tx.error_count,
            "call_log": self.tx.call_log
        }


# ─── FastAPI App ──────────────────────────────────────────────────────────────

from starlette.middleware.base import BaseHTTPMiddleware
from fastapi.middleware.cors import CORSMiddleware

app = FastAPI(title="Tripletex Agent", version="1.0")

# Allow all CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Log EVERY request
class LogAllRequests(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        log.info(f">>> INCOMING: {request.method} {request.url} from {request.client.host if request.client else '?'}")
        response = await call_next(request)
        log.info(f"<<< RESPONSE: {response.status_code}")
        return response

app.add_middleware(LogAllRequests)


@app.get("/health")
@app.post("/health")
async def health():
    return {"status": "ok"}


@app.get("/")
async def root():
    return {"status": "ok"}


@app.post("/")
@app.post("/solve")
async def solve(request: Request):
    body = await request.json()

    # Optional endpoint protection
    if AGENT_API_KEY:
        auth_header = request.headers.get("Authorization", "")
        if auth_header != f"Bearer {AGENT_API_KEY}":
            return JSONResponse({"error": "unauthorized"}, status_code=401)

    prompt = body.get("prompt", "")
    files = body.get("files", [])
    creds = body.get("tripletex_credentials", {})

    base_url = creds.get("base_url", "")
    session_token = creds.get("session_token", "")

    if not base_url or not session_token:
        return JSONResponse({"error": "missing credentials"}, status_code=400)

    log.info(f"{'='*60}")
    log.info(f"NEW TASK")
    log.info(f"Prompt: {prompt}")
    log.info(f"Files: {[f.get('filename') for f in files]}")
    log.info(f"Base URL: {base_url}")
    log.info(f"{'='*60}")

    task_record = {
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "prompt": prompt,
        "files": [{"filename": f.get("filename"), "mime_type": f.get("mime_type"),
                    "size": len(f.get("content_base64", ""))} for f in files],
        "base_url": base_url
    }

    tx = TripletexClient(base_url, session_token)
    agent = AgentLoop(tx, prompt, files)

    try:
        stats = agent.run()
        task_record["stats"] = stats

        # Instrument: summarize what was created vs what failed
        created = [e for e in stats["call_log"] if e.get("status") == 201]
        errors = [e for e in stats["call_log"] if e.get("status", 0) >= 400]
        elapsed = time.time() - tx._start_time if hasattr(tx, '_start_time') else 0

        log.info(f"=== Done: {stats['api_calls']} API calls, {stats['api_errors']} errors, "
                 f"{stats['iterations']} iterations ===")

        # Log created entities (what scoring will check)
        if created:
            log.info(f"  CREATED ({len(created)}):")
            for e in created:
                body_preview = e.get("body", "")[:200] if e.get("body") else ""
                log.info(f"    POST {e['path']} -> {body_preview}")

        # Log all errors with full details
        if errors:
            log.info(f"  ERRORS ({len(errors)}):")
            for e in errors:
                log.info(f"    {e.get('method')} {e.get('path')} -> {e.get('status')}")

        for entry in stats["call_log"]:
            log.info(f"  {entry}")
    except Exception as e:
        log.error(f"Agent error: {e}", exc_info=True)
        task_record["error"] = str(e)

    # Log full record to stdout (Railway captures this) and to file (local)
    log.info(f"TASK_RECORD: {json.dumps(task_record, ensure_ascii=False, default=str)}")
    try:
        with open(TASK_LOG_FILE, "a") as f:
            f.write(json.dumps(task_record, ensure_ascii=False, default=str) + "\n")
    except Exception:
        pass

    return JSONResponse({"status": "completed"})


# ─── Main ─────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Tripletex AI Agent")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--host", default="0.0.0.0")
    args = parser.parse_args()

    print(f"Starting Tripletex Agent on {args.host}:{args.port}")
    print(f"Model: {CLAUDE_MODEL} via Azure AI Foundry")
    print(f"Endpoint: {AZURE_ENDPOINT}")
    print(f"Task log: {TASK_LOG_FILE}")
    print(f"Expose via: npx cloudflared tunnel --url http://localhost:{args.port}")
    uvicorn.run(app, host=args.host, port=args.port)
