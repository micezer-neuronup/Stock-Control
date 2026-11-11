# ────── Module: reconcile.py ───────────────────────────────────────────────
# ─── Detects active leads that no longer exist in HubSpot (deleted/archived)
# ─── Marks them with stage 'Deleted' so they drop out of every count
# ─── Usage: python reconcile.py --dry-run   (only prints, changes nothing)
# ──────────────────────────────────────────────────────────────────────────

import os
import sys
import time
import requests

from models import db, Lead
from lead_filters import active_lead, DELETED_STAGE

HUBSPOT_TOKEN = os.getenv("HUBSPOT_TOKEN")
BATCH_URL = "https://api.hubapi.com/crm/v3/objects/leads/batch/read"
BATCH_SIZE = 100


# ────── Function: _existing_ids_in_hubspot ─────────────────────────────────
# ─── Sends up to 100 lead IDs to HubSpot batch/read (retries on 429)
# ─── Returns the set of IDs HubSpot still has, or None on error
# ──────────────────────────────────────────────────────────────────────────
def _existing_ids_in_hubspot(ids, headers):
    body = {
        "inputs": [{"id": lead_id} for lead_id in ids],
        "properties": ["hs_lead_name"],
    }

    r = None
    for attempt in range(6):
        r = requests.post(BATCH_URL, headers=headers, json=body, timeout=30)
        if r.status_code == 429:
            wait = 2 ** attempt
            print(f"Rate limit 429, esperando {wait}s (intento {attempt+1}/6)...")
            time.sleep(wait)
            continue
        break

    # 207 = some IDs not found (expected when leads were deleted)
    if r is None or r.status_code not in (200, 207):
        status = r.status_code if r is not None else "N/A"
        text = r.text[:300] if r is not None else ""
        print(f"Error HubSpot batch/read: {status} - {text}")
        return None

    return {str(item["id"]) for item in r.json().get("results", [])}


# ────── Function: run_reconcile ────────────────────────────────────────────
# ─── Loads all active leads from the local DB
# ─── Checks them against HubSpot in batches of 100
# ─── Aborts without changes on any HubSpot error or fully-empty batch
# ─── Marks missing leads as 'Deleted' (only prints if dry_run)
# ─── Returns the number of missing leads
# ──────────────────────────────────────────────────────────────────────────
def run_reconcile(dry_run=False):
    """Asume que ya estás dentro de un app_context."""
    headers = {
        "Authorization": f"Bearer {HUBSPOT_TOKEN}",
        "Content-Type": "application/json",
    }

    leads = Lead.query.filter(active_lead()).all()
    print(f"Reconcile: comprobando {len(leads)} leads activos contra HubSpot...")

    missing = []
    for i in range(0, len(leads), BATCH_SIZE):
        batch = leads[i:i + BATCH_SIZE]
        found = _existing_ids_in_hubspot([l.id for l in batch], headers)

        if found is None:
            print("Reconcile abortado por error de HubSpot, no se ha marcado nada")
            return 0
        if not found:
            print("Reconcile abortado: un lote entero sin resultados (token?), no se ha marcado nada")
            return 0

        missing += [l for l in batch if l.id not in found]
        time.sleep(0.3)

    for l in missing:
        print(f"   {l.id} | {l.name} | user_id={l.user_id} | {l.stage}")
        if not dry_run:
            l.stage = DELETED_STAGE

    if dry_run:
        print(f"Dry-run: {len(missing)} leads se marcarian como '{DELETED_STAGE}'")
    else:
        db.session.commit()
        print(f"Reconcile completado: {len(missing)} leads marcados como '{DELETED_STAGE}'")

    return len(missing)


if __name__ == "__main__":
    os.environ["DISABLE_SCHEDULER"] = "1"
    from app import app
    with app.app_context():
        run_reconcile(dry_run="--dry-run" in sys.argv)
