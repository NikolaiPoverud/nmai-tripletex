#!/usr/bin/env python3
"""10 Tier 2-3 simulations targeting our weak spots."""
import requests, json, time, sys, base64

ENDPOINT = "https://pleasant-abundance-production.up.railway.app/solve"
SANDBOX_URL = "https://kkpqfuj-amager.tripletex.dev/v2"
SANDBOX_TOKEN = "eyJ0b2tlbklkIjoyMTQ3NjI4NTI2LCJ0b2tlbiI6ImZiYWIyNDU3LWMwODgtNDhjNS1hZTk0LTI1Y2E3YjE3MjUzNSJ9"

TASKS = [
    # TIER 2: Invoice + payment (our 0/10 pattern)
    {"name": "T2: Order+Invoice+Payment (ES)",
     "prompt": "Crea un pedido para el cliente Test AS (org. nº 999888777) con el producto Consultoría (1001) a 15000 NOK. Convierte el pedido en factura y registra el pago completo."},

    # TIER 2: Credit note
    {"name": "T2: Credit note (NO)",
     "prompt": "Kunden Test AS (org.nr 999888777) har reklamert på fakturaen for 'Rådgivning' (10000 NOK ekskl. MVA). Opprett kreditnota."},

    # TIER 2: Supplier invoice
    {"name": "T2: Supplier invoice (DE)",
     "prompt": "Wir haben die Rechnung INV-2026-TEST vom Lieferanten TestLeverandør AS (Org.-Nr. 975524515) über 50000 NOK inkl. MwSt. erhalten. Der Betrag betrifft Bürobedarf (Konto 6500). Registrieren Sie die Lieferantenrechnung mit der korrekten Vorsteuer (25%)."},

    # TIER 2: Salary
    {"name": "T2: Salary (EN)",
     "prompt": "Register salary for March 2026 for employee Test User (kari.nordmann@example.org): Base salary 45000 NOK and bonus 10000 NOK."},

    # TIER 2: Travel expense
    {"name": "T2: Travel expense (NO)",
     "prompt": "Registrer reiseregning for ansatt Test User (kari.nordmann@example.org) for 'Kundebesøk Bergen'. Reisen varte 3 dager med diett (dagssats 800 NOK). Utgifter: flybillett 5000 NOK og taxi 500 NOK."},

    # TIER 3: Project lifecycle
    {"name": "T3: Project lifecycle (EN)",
     "prompt": "Execute complete project lifecycle for 'Cloud Migration' (Test AS, org no. 999888777): 1) Budget 200000 NOK. 2) Log time: Test User (PM, kari.nordmann@example.org) 40 hours. 3) Create customer invoice."},

    # TIER 3: Year-end closing
    {"name": "T3: Year-end closing (NO)",
     "prompt": "Gjør forenklet årsoppgjør for 2025: 1) Bokfør årlig avskrivning for IT-utstyr (180000 kr, 6 år lineært, konto 1210). Bruk konto 6010 for avskrivningskostnad og 1209 for akkumulerte avskrivninger. 2) Beregn og bokfør skattekostnad (22% av skattbart resultat) på konto 8700/2920."},

    # TIER 3: Ledger error correction
    {"name": "T3: Ledger errors (NO)",
     "prompt": "Vi har oppdaget feil i hovedboken for januar og februar 2026. Finn 2 feil: en postering på feil konto (konto 6300 brukt i stedet for 6500, beløp 4000 kr), og et feil beløp (konto 7100, 12000 kr bokført i stedet for 8000 kr). Korriger med riktige bilag."},

    # TIER 3: Currency + agio
    {"name": "T3: Currency agio (NO)",
     "prompt": "Send en faktura på 8000 EUR til Test AS (org.nr 999888777) da kursen var 11.50 NOK/EUR. Kunden har nå betalt, men kursen er 11.80 NOK/EUR. Registrer betalingen og bokfør valutadifferansen (agio) på rett konto."},

    # TIER 3: Ledger analysis + projects
    {"name": "T3: Ledger analysis (FR)",
     "prompt": "Les coûts totaux ont augmenté significativement de janvier à février 2026. Analysez le grand livre et identifiez les trois comptes de charges avec la plus forte augmentation. Créez un projet interne pour chacun. Créez une activité pour chaque projet."},
]

def run(task, idx):
    payload = {
        "prompt": task["prompt"],
        "files": task.get("files", []),
        "tripletex_credentials": {"base_url": SANDBOX_URL, "session_token": SANDBOX_TOKEN}
    }
    t0 = time.time()
    try:
        r = requests.post(ENDPOINT, json=payload, timeout=300)
        t = time.time() - t0
        print(f"  [{idx+1:2d}] {task['name']}: {r.status_code} in {t:.0f}s")
        return {"name": task["name"], "status": r.status_code, "time": t}
    except Exception as e:
        t = time.time() - t0
        print(f"  [{idx+1:2d}] {task['name']}: ERROR {e} in {t:.0f}s")
        return {"name": task["name"], "status": "error", "time": t}

if __name__ == "__main__":
    indices = [int(x) for x in sys.argv[1:]] if len(sys.argv) > 1 else range(len(TASKS))
    print(f"Running {len(list(indices))} Tier 2-3 tasks...")
    results = []
    for i in indices:
        results.append(run(TASKS[i], i))
    print(f"\n{'='*60}\nSUMMARY\n{'='*60}")
    for r in results:
        print(f"  {r['name']}: {r['status']} ({r['time']:.0f}s)")
