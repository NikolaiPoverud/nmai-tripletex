#!/usr/bin/env python3
"""20 Tier-3 task simulations to stress-test the agent on the hardest categories."""
import requests
import json
import time
import base64
import sys
import concurrent.futures

ENDPOINT = "https://pleasant-abundance-production.up.railway.app/solve"
SANDBOX_URL = "https://kkpqfuj-amager.tripletex.dev/v2"
SANDBOX_TOKEN = "eyJ0b2tlbklkIjoyMTQ3NjI4NTI2LCJ0b2tlbiI6ImZiYWIyNDU3LWMwODgtNDhjNS1hZTk0LTI1Y2E3YjE3MjUzNSJ9"

BANK_CSV_1 = """Dato;Beskrivelse;Inn;Ut;Saldo
2026-01-10;Kundeinnbetaling ref 283;12500;;512500
2026-01-15;Husleie jan;;15000;497500
2026-01-22;Kundeinnbetaling ref 285;43750;;541250
2026-02-01;Strom feb;;4200;537050
2026-02-12;Kundeinnbetaling;24562.5;;561612.5
2026-02-15;Forsikring;;8500;553112.5
"""

BANK_CSV_2 = """Date;Description;Credit;Debit;Balance
2026-02-05;Customer payment Santos;5062.50;;505062.50
2026-02-10;Rent payment;;12000;493062.50
2026-02-14;Customer payment Nordic;29062.50;;522125.00
2026-02-20;Supplier payment Luna;;18750;503375.00
"""

TASKS = [
    # --- 1-4: YEAR-END CLOSING variants ---
    {
        "name": "T3-01: Year-end NO - 3 assets + prepaid + tax",
        "prompt": "Gjør forenklet årsoppgjør for 2025: 1) Beregn og bokfør årlige avskrivninger for tre eiendeler: Inventar (200000 kr, 5 år lineært, konto 1240), Kontormaskiner (150000 kr, 3 år, konto 1200), IT-utstyr (270000 kr, 9 år, konto 1210). Bruk konto 6010 for avskrivningskostnad og 1209 for akkumulerte avskrivninger. 2) Reverser forskuddsbetalt kostnad (totalt 48000 kr på konto 1700). 3) Beregn og bokfør skattekostnad (22% av skattbart resultat) på konto 8700/2920. Bokfør hver avskriving som eget bilag.",
    },
    {
        "name": "T3-02: Year-end FR - depreciation + tax",
        "prompt": "Effectuez la clôture annuelle simplifiée pour 2025 : 1) Calculez et comptabilisez les amortissements annuels pour : Équipement informatique (180000 NOK, 6 ans linéaire, compte 1210). Utilisez le compte 6010 pour la charge d'amortissement et 1209 pour les amortissements cumulés. 2) Calculez et comptabilisez la charge d'impôt (22% du résultat imposable) sur les comptes 8700/2920.",
    },
    {
        "name": "T3-03: Year-end ES - full with prepaid",
        "prompt": "Realice el cierre anual simplificado de 2025: 1) Calcule y registre la depreciación anual de: Mobiliario (160000 NOK, 4 años, cuenta 1240), Maquinaria (100000 NOK, 5 años, cuenta 1200). Cuenta de gasto 6010 y depreciación acumulada 1209. 2) Reverse el gasto prepagado de 30000 NOK en la cuenta 1700. 3) Calcule el impuesto (22% del resultado fiscal) en cuentas 8700/2920. Cada depreciación como asiento separado.",
    },
    {
        "name": "T3-04: Year-end NN - single asset + tax",
        "prompt": "Gjer forenkla årsoppgjer for 2025: 1) Rekn ut og bokfør årlege avskrivingar for: IT-utstyr (360000 kr, 8 år lineært, konto 1210). Bruk konto 6010 for avskrivingskostnad og 1209 for akkumulerte avskrivingar. 2) Rekn ut og bokfør skattekostnad (22% av skattbart resultat) på konto 8700/2920.",
    },
    # --- 5-7: PROJECT LIFECYCLE ---
    {
        "name": "T3-05: Full project lifecycle EN",
        "prompt": "Execute the complete project lifecycle for 'Digital Transformation Alpha' (Alpha Corp, org no. 887439559): 1) Fixed price budget 385000 NOK. 2) Log time: Emma Wilson (PM, leonie.schneider@example.org) 45 hours and James Brown (consultant, finn.muller@example.org) 120 hours. 3) Register supplier cost of 55000 NOK from TechSupply Ltd (org no. 975524515). 4) Create a customer invoice for the project.",
    },
    {
        "name": "T3-06: Project with milestone invoice FR",
        "prompt": "Fixez un prix forfaitaire de 450000 NOK sur le projet 'Modernisation ERP' pour la société Client SA (nº org. 887439559). Le chef de projet est Marie Dupont (leonie.schneider@example.org). Facturez au client 30% du prix fixe comme paiement d'étape.",
    },
    {
        "name": "T3-07: Project lifecycle DE",
        "prompt": "Führen Sie den vollständigen Projektzyklus für 'Cloud-Migration Beta' (Beta GmbH, Org.-Nr. 887439559) durch: 1) Budget: 290000 NOK. 2) Erfassen Sie Stunden: Anna Schmidt (PM, leonie.schneider@example.org) 60 Stunden und Max Weber (Berater, finn.muller@example.org) 90 Stunden. 3) Erstellen Sie eine Kundenrechnung für das Projekt.",
    },
    # --- 8-10: SALARY ---
    {
        "name": "T3-08: Salary with bonus + overtime NO",
        "prompt": "Registrer lønn for mars 2026 for Ola Nordmann (kari.nordmann@example.org): Fastlønn 55000 kr, bonus 12000 kr og overtid 8500 kr. Bruk konto 5000 for lønnskostnad og 2930 for skyldig lønn.",
    },
    {
        "name": "T3-09: Salary PT",
        "prompt": "Registre o salário de março 2026 para o funcionário Erik Berg (lars.hansen@example.org): Salário base 48000 NOK e bônus 6000 NOK. Use a conta 5000 para custos salariais e 2930 para salários a pagar.",
    },
    {
        "name": "T3-10: Salary EN with employment",
        "prompt": "Register salary for March 2026 for employee Maria Jensen (kari.nordmann@example.org): Base salary 42000 NOK and holiday pay supplement 5040 NOK. Use account 5000 for salary expense and 2930 for salary payable.",
    },
    # --- 11-13: SUPPLIER INVOICES (various accounts) ---
    {
        "name": "T3-11: Supplier invoice VAT-locked 7100",
        "prompt": "Registrer leverandørfaktura INV-2026-555 fra Kontor AS (org.nr 975524515) på 37500 kr inkl. MVA (25%). Beløpet gjelder bilgodtgjørelse (konto 7100).",
    },
    {
        "name": "T3-12: Supplier invoice normal 6500",
        "prompt": "Enregistrez la facture fournisseur FAC-2026-100 de Bureau SARL (nº org. 975524515) pour 62500 NOK TTC (TVA 25%). Le montant concerne des fournitures de bureau (compte 6500).",
    },
    {
        "name": "T3-13: Supplier invoice with specific postings",
        "prompt": "Registrer leverandørfaktura INV-2026-789 fra IT-Partner AS (org.nr 975524515) på 125000 kr inkl. MVA (25%). Fordel beløpet: 60% på konto 6500 (kontorutgifter) og 40% på konto 6800 (kontorrekvisita).",
    },
    # --- 14-16: CURRENCY / AGIO ---
    {
        "name": "T3-14: EUR invoice + agio NO",
        "prompt": "Send en faktura på 8000 EUR til Eksport AS (org.nr 887439559) da kursen var 11.20 NOK/EUR. Kunden har nå betalt, men kursen er 11.55 NOK/EUR. Registrer betalingen og bokfør valutadifferansen (agio) på rett konto.",
    },
    {
        "name": "T3-15: USD invoice + disagio DE",
        "prompt": "Senden Sie eine Rechnung über 12000 USD an Global GmbH (Org.-Nr. 887439559) zum Kurs von 10.50 NOK/USD. Der Kunde hat bezahlt, der aktuelle Kurs ist 10.20 NOK/USD. Registrieren Sie die Zahlung und buchen Sie die Kursdifferenz (Disagio) auf das richtige Konto.",
    },
    # --- 16-18: LEDGER ERROR CORRECTION ---
    {
        "name": "T3-16: 4 ledger errors NO",
        "prompt": "Vi har oppdaget feil i hovedboken for januar og februar 2026. Gå gjennom alle bilag og finn de 4 feilene: en postering på feil konto (konto 7100 brukt i stedet for 7140, beløp 5850 kr), et duplisert bilag (konto 7300, beløp 1200 kr), en manglende MVA-linje (konto 6540, beløp ekskl. 13000 kr mangler MVA på konto 2710), og et feil beløp (konto 7100, 19050 kr bokført i stedet for 7100 kr). Korriger alle feil med riktige bilag.",
    },
    {
        "name": "T3-17: 2 ledger errors EN",
        "prompt": "We have found errors in the general ledger for January-February 2026. Find and correct: 1) Wrong account: account 6300 used instead of 6500, amount 4200 NOK. 2) Wrong amount: account 7100 shows 15000 NOK, should be 9500 NOK. Create corrective journal entries.",
    },
    # --- 18-20: BANK RECONCILIATION ---
    {
        "name": "T3-18: Bank recon NO with CSV",
        "prompt": "Avstem bankutskriften (CSV vedlagt) mot fakturaer i Tripletex. Match innbetalinger mot kundefakturaer og utbetalinger mot leverandørfakturaer.",
        "files": [{"filename": "bankutskrift.csv", "content_base64": base64.b64encode(BANK_CSV_1.encode()).decode(), "mime_type": "text/csv"}]
    },
    {
        "name": "T3-19: Bank recon EN with CSV",
        "prompt": "Reconcile the attached bank statement (CSV) with invoices in Tripletex. Match incoming payments to customer invoices and outgoing payments to supplier invoices. Handle partial payments correctly.",
        "files": [{"filename": "bank_statement.csv", "content_base64": base64.b64encode(BANK_CSV_2.encode()).decode(), "mime_type": "text/csv"}]
    },
    {
        "name": "T3-20: Ledger analysis + projects FR",
        "prompt": "Les coûts totaux ont augmenté de manière significative de janvier à février 2026. Analysez le grand livre et identifiez les trois comptes de charges avec la plus forte augmentation. Créez un projet interne pour chacun des trois comptes avec le nom du compte. Créez également une activité pour chaque projet.",
    },
]


def run_task(task, idx):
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
        status = resp.status_code
        print(f"  [{idx+1:2d}] {task['name']}: HTTP {status} in {elapsed:.0f}s")
        return {"idx": idx+1, "name": task["name"], "status": status, "time": elapsed}
    except requests.Timeout:
        elapsed = time.time() - t0
        print(f"  [{idx+1:2d}] {task['name']}: TIMEOUT {elapsed:.0f}s")
        return {"idx": idx+1, "name": task["name"], "status": "timeout", "time": elapsed}
    except Exception as e:
        elapsed = time.time() - t0
        print(f"  [{idx+1:2d}] {task['name']}: ERROR {e} {elapsed:.0f}s")
        return {"idx": idx+1, "name": task["name"], "status": "error", "time": elapsed}


if __name__ == "__main__":
    if len(sys.argv) > 1:
        indices = [int(x) for x in sys.argv[1:]]
    else:
        indices = list(range(len(TASKS)))

    print(f"Running {len(indices)} Tier-3 tasks sequentially...")
    print(f"Endpoint: {ENDPOINT}")
    print()

    results = []
    for i in indices:
        r = run_task(TASKS[i], i)
        results.append(r)

    print(f"\n{'='*70}")
    print("SUMMARY")
    print(f"{'='*70}")
    for r in results:
        t = f"{r['time']:.0f}s"
        print(f"  [{r['idx']:2d}] {r['name']}: {r['status']} ({t})")
    avg_time = sum(r['time'] for r in results) / len(results)
    print(f"\n  Average: {avg_time:.0f}s per task")
