#!/usr/bin/env python3
"""Test 10 task prompts against the running Tripletex agent."""
import requests
import json
import time
import base64
import sys

ENDPOINT = "https://pleasant-abundance-production.up.railway.app/solve"
SANDBOX_URL = "https://kkpqfuj-amager.tripletex.dev/v2"
SANDBOX_TOKEN = "eyJ0b2tlbklkIjoyMTQ3NjI4NTI2LCJ0b2tlbiI6ImZiYWIyNDU3LWMwODgtNDhjNS1hZTk0LTI1Y2E3YjE3MjUzNSJ9"

# Simple CSV for bank reconciliation test
BANK_CSV = """Dato;Beskrivelse;Inn;Ut;Saldo
2026-01-15;Betaling fra Kunde AS;12500;;512500
2026-01-20;Husleie;;8000;504500
2026-01-25;Betaling fra Test Corp;25000;;529500
2026-02-01;Strom;;3500;526000
2026-02-10;Betaling fra Kunde AS;12500;;538500
"""

TASKS = [
    # --- YEAR-END CLOSING (3 tasks) ---
    {
        "name": "Year-end closing (NO) - depreciation + tax",
        "prompt": "Gjør forenklet årsoppgjør for 2025: 1) Beregn og bokfør årlige avskrivninger for to eiendeler: Kontormaskiner (120000 kr, 5 år lineært, konto 1200) og IT-utstyr (90000 kr, 3 år, konto 1210). Bruk konto 6010 for avskrivningskostnad og 1209 for akkumulerte avskrivninger. 2) Reverser forskuddsbetalt kostnad (totalt 24000 kr på konto 1700). 3) Beregn og bokfør skattekostnad (22% av skattbart resultat) på konto 8700/2920. Bokfør hver avskriving som eget bilag.",
    },
    {
        "name": "Year-end closing (DE) - depreciation only",
        "prompt": "Buchen Sie die jährlichen Abschreibungen für 2025: Büromöbel (80000 NOK, 4 Jahre linear, Konto 1240), Konto 6010 für Abschreibungsaufwand und 1249 für kumulierte Abschreibungen. Buchen Sie als eigenen Beleg.",
    },
    {
        "name": "Year-end closing (EN) - full",
        "prompt": "Perform simplified year-end closing for 2025: 1) Calculate and post annual depreciation for: Office equipment (150000 NOK, 5 years straight-line, account 1200). Use account 6010 for depreciation expense and 1209 for accumulated depreciation. 2) Reverse prepaid rent of 36000 NOK on account 1700. 3) Calculate and post tax provision (22% of taxable result) on accounts 8700/2920.",
    },
    # --- SALARY (2 tasks) ---
    {
        "name": "Salary (NO) - basic + bonus",
        "prompt": "Registrer lønn for mars 2026 for ansatt Kari Nordmann (kari.nordmann@example.org): Fastlønn 45000 kr og bonus 8000 kr. Bruk konto 5000 for lønnskostnad og 2930 for skyldig lønn.",
    },
    {
        "name": "Salary (ES) - basic",
        "prompt": "Registre el salario de marzo 2026 para el empleado Lars Hansen (lars.hansen@example.org): Salario base 52000 NOK. Use la cuenta 5000 para costes salariales y 2930 para salarios por pagar.",
    },
    # --- VAT-LOCKED ACCOUNTS (2 tasks) ---
    {
        "name": "Supplier invoice - VAT-locked account 7100",
        "prompt": "Registrer leverandørfaktura INV-TEST-001 fra TestLeverandør AS (org.nr 987654321) på 25000 kr inkl. MVA. Beløpet gjelder bilgodtgjørelse (konto 7100). Registrer med korrekt inngående MVA (25%).",
    },
    {
        "name": "Supplier invoice - normal account 6500",
        "prompt": "Registrer leverandørfaktura INV-TEST-002 fra AnnenLeverandør AS (org.nr 123456789) på 18750 kr inkl. MVA. Beløpet gjelder kontorutstyr (konto 6500). Registrer med korrekt inngående MVA (25%).",
    },
    # --- BANK RECONCILIATION (3 tasks) ---
    {
        "name": "Bank reconciliation - with CSV",
        "prompt": "Avstem bankutskriften (CSV vedlagt) mot fakturaer i Tripletex. Match innbetalinger mot kundefakturaer og utbetalinger mot leverandørfakturaer. Håndter delbetalinger korrekt.",
        "files": [{
            "filename": "bankutskrift.csv",
            "content_base64": base64.b64encode(BANK_CSV.encode()).decode(),
            "mime_type": "text/csv"
        }]
    },
    {
        "name": "Currency invoice + agio (NN)",
        "prompt": "Send ein faktura på 5000 EUR til Fjord AS (org.nr 912345678) då kursen var 11.50 NOK/EUR. Kunden har no betalt, men kursen er 11.80 NOK/EUR. Registrer betalinga og bokfør valutadifferansen (agio) på rett konto.",
    },
    {
        "name": "Ledger error correction (NO)",
        "prompt": "Vi har oppdaget feil i hovedboken for januar og februar 2026. Gå gjennom alle bilag og finn de 2 feilene: en postering på feil konto (konto 7100 brukt i stedet for 7140, beløp 3500 kr), og et feil beløp (konto 6300, 8000 kr bokført i stedet for 5500 kr). Korriger alle feil med riktige bilag.",
    },
]


def run_task(task, idx):
    print(f"\n{'='*70}")
    print(f"TASK {idx+1}/10: {task['name']}")
    print(f"{'='*70}")

    payload = {
        "prompt": task["prompt"],
        "files": task.get("files", []),
        "tripletex_credentials": {
            "base_url": SANDBOX_URL,
            "session_token": SANDBOX_TOKEN,
        }
    }

    t0 = time.time()
    try:
        resp = requests.post(ENDPOINT, json=payload, timeout=310)
        elapsed = time.time() - t0
        print(f"  Status: {resp.status_code} | Time: {elapsed:.1f}s")
        print(f"  Response: {resp.text[:200]}")
        return {"name": task["name"], "status": resp.status_code, "time": elapsed}
    except requests.Timeout:
        elapsed = time.time() - t0
        print(f"  TIMEOUT after {elapsed:.1f}s")
        return {"name": task["name"], "status": "timeout", "time": elapsed}
    except Exception as e:
        elapsed = time.time() - t0
        print(f"  ERROR: {e} ({elapsed:.1f}s)")
        return {"name": task["name"], "status": "error", "time": elapsed, "error": str(e)}


if __name__ == "__main__":
    # Run specific task by index, or all
    if len(sys.argv) > 1:
        indices = [int(x) for x in sys.argv[1:]]
    else:
        indices = range(len(TASKS))

    results = []
    for i in indices:
        r = run_task(TASKS[i], i)
        results.append(r)

    print(f"\n{'='*70}")
    print("SUMMARY")
    print(f"{'='*70}")
    for r in results:
        print(f"  {r['name']}: {r['status']} in {r['time']:.1f}s")
