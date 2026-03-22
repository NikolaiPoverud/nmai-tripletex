#!/usr/bin/env python3
"""
Evaluation script for the Tripletex AI Agent.

Sends test tasks to the deployed agent and prints results.

Usage:
    python3 run_eval.py            # Run all 14 tasks
    python3 run_eval.py 0          # Run only task index 0
    python3 run_eval.py 3 7        # Run tasks 3 through 7
"""

import json
import sys
import time

import requests

AGENT_URL = "https://pleasant-abundance-production.up.railway.app/solve"
SANDBOX_BASE_URL = "https://kkpqfuj-amager.tripletex.dev/v2"
SANDBOX_TOKEN = "eyJ0b2tlbklkIjoyMTQ3NjI4NTI2LCJ0b2tlbiI6ImZiYWIyNDU3LWMwODgtNDhjNS1hZTk0LTI1Y2E3YjE3MjUzNSJ9"

TASKS = [
    {
        "name": "Create employee (Norwegian)",
        "prompt": "Opprett en ansatt med navn Ola Nordmann, e-post ola.nordmann@example.com. Han skal ha stillingstittel konsulent og startdato 2026-03-01."
    },
    {
        "name": "Create customer (Norwegian)",
        "prompt": "Opprett en kunde med navn Testbedrift AS, organisasjonsnummer 987654321, e-post kontakt@testbedrift.no, telefon 22334455, adresse Storgata 1, 0182 Oslo."
    },
    {
        "name": "Create supplier (Norwegian)",
        "prompt": "Opprett en leverandor med navn Leveransen AS, organisasjonsnummer 123456789, e-post faktura@leveransen.no, adresse Industriveien 5, 3045 Drammen."
    },
    {
        "name": "Create product (Norwegian)",
        "prompt": "Opprett et produkt med navn Konsulenttjeneste, produktnummer 1001, pris eksklusiv mva 1500 kr, 25% mva."
    },
    {
        "name": "Create department (Norwegian)",
        "prompt": "Opprett en avdeling med navn Okonomi og avdelingsnummer 10."
    },
    {
        "name": "Create invoice (Norwegian)",
        "prompt": "Opprett en faktura til kunde Testbedrift AS (org.nr 987654321) med en linje: Konsulenttjeneste, 10 timer a 1500 kr ekskl. mva, 25% mva. Fakturadato i dag, forfall om 30 dager."
    },
    {
        "name": "Create project (Norwegian)",
        "prompt": "Opprett et prosjekt med navn IT-Modernisering for kunde Testbedrift AS (org.nr 987654321). Prosjektleder er Ola Nordmann (ola.nordmann@example.com). Startdato i dag."
    },
    {
        "name": "Create employee (English)",
        "prompt": "Create an employee named Jane Smith, email jane.smith@example.com, date of birth 1990-05-15, mobile phone 91234567. She should be a standard user."
    },
    {
        "name": "Create customer (English)",
        "prompt": "Create a customer named Global Corp, organization number 111222333, email info@globalcorp.com, phone 33445566, address Karl Johans gate 10, 0154 Oslo."
    },
    {
        "name": "Create contact (Norwegian)",
        "prompt": "Opprett en kontaktperson for kunde Testbedrift AS (org.nr 987654321): Kari Hansen, e-post kari.hansen@testbedrift.no, mobil 99887766."
    },
    {
        "name": "Create voucher (Norwegian)",
        "prompt": "Opprett et bilag datert i dag med beskrivelse 'Husleie mars 2026'. Debet konto 6300 (leiekostnad) 25000 kr, kredit konto 1920 (bank) 25000 kr."
    },
    {
        "name": "Create supplier invoice (Norwegian)",
        "prompt": "Registrer en leverandorfaktura fra Leveransen AS (org.nr 123456789), fakturanummer INV-2026-001, belop 12500 kr inkl. 25% mva. Kostnad pa konto 6300. Fakturadato i dag, forfall om 30 dager."
    },
    {
        "name": "Create employee (Spanish)",
        "prompt": "Crea un empleado con nombre Carlos Garcia, correo electronico carlos.garcia@example.com, fecha de nacimiento 1985-08-20. Debe ser un usuario estandar."
    },
    {
        "name": "Create employee (German)",
        "prompt": "Erstellen Sie einen Mitarbeiter mit dem Namen Hans Mueller, E-Mail hans.mueller@example.com, Geburtsdatum 1988-03-10. Er soll ein Standardbenutzer sein."
    },
]


def run_task(index, task):
    """Send a single task to the agent. Returns (name, status_code, elapsed, response_text)."""
    payload = {
        "prompt": task["prompt"],
        "files": task.get("files", []),
        "tripletex_credentials": {
            "base_url": SANDBOX_BASE_URL,
            "session_token": SANDBOX_TOKEN,
        }
    }
    print(f"\n{'='*70}")
    print(f"[{index}/{len(TASKS)-1}] {task['name']}")
    print(f"  Prompt: {task['prompt'][:100]}...")
    print(f"  Sending to {AGENT_URL}...")

    t0 = time.time()
    try:
        resp = requests.post(AGENT_URL, json=payload, timeout=310)
        elapsed = time.time() - t0
        status = resp.status_code
        try:
            body = resp.json()
        except Exception:
            body = resp.text
        print(f"  Status: {status} | Time: {elapsed:.1f}s | Response: {json.dumps(body, ensure_ascii=False)[:200]}")
        return (task["name"], status, elapsed, body)
    except requests.Timeout:
        elapsed = time.time() - t0
        print(f"  TIMEOUT after {elapsed:.1f}s")
        return (task["name"], 0, elapsed, "timeout")
    except Exception as e:
        elapsed = time.time() - t0
        print(f"  ERROR: {e} ({elapsed:.1f}s)")
        return (task["name"], -1, elapsed, str(e))


def main():
    # Determine which tasks to run
    if len(sys.argv) == 2:
        idx = int(sys.argv[1])
        task_indices = [idx]
    elif len(sys.argv) == 3:
        start, end = int(sys.argv[1]), int(sys.argv[2])
        task_indices = list(range(start, end + 1))
    else:
        task_indices = list(range(len(TASKS)))

    results = []
    total_start = time.time()

    for i in task_indices:
        if i < 0 or i >= len(TASKS):
            print(f"Skipping invalid index {i} (valid: 0-{len(TASKS)-1})")
            continue
        result = run_task(i, TASKS[i])
        results.append(result)

    total_elapsed = time.time() - total_start

    # Summary table
    print(f"\n{'='*70}")
    print(f"SUMMARY ({len(results)} tasks, {total_elapsed:.0f}s total)")
    print(f"{'='*70}")
    print(f"{'#':<4} {'Task':<40} {'Status':<8} {'Time':>8}")
    print(f"{'-'*4} {'-'*40} {'-'*8} {'-'*8}")

    ok_count = 0
    for i, (name, status, elapsed, _) in enumerate(results):
        status_str = str(status) if status > 0 else ("TIMEOUT" if status == 0 else "ERROR")
        marker = "OK" if status == 200 else "FAIL"
        if status == 200:
            ok_count += 1
        print(f"{task_indices[i]:<4} {name:<40} {status_str:<8} {elapsed:>7.1f}s  {marker}")

    print(f"\nPassed: {ok_count}/{len(results)} | "
          f"Avg time: {sum(r[2] for r in results)/max(len(results),1):.1f}s")


if __name__ == "__main__":
    main()
