# ────── Module: sync_incremental.py ───────────────────────────────────────
# ─── Sync incremental HubSpot → BD local usando hs_lastmodifieddate
# ─── Solo trae leads modificados desde el último sync exitoso
# ──────────────────────────────────────────────────────────────────────────

import os
import time
import requests
from datetime import datetime, timezone, timedelta

from models import db, Lead, User, get_settings
from hubspot_maps import PIPELINE_MAP, STAGE_MAP, MARKET_MAPPING, HUBSPOT_LEAD_PROPERTIES, IGNORED_PIPELINES

HUBSPOT_TOKEN = os.getenv("HUBSPOT_TOKEN")

# Re-read the last minutes on every run: HubSpot's search index can lag behind real changes
SYNC_OVERLAP = timedelta(minutes=10)


def _parse_ts(raw):
    if not raw:
        return datetime.utcnow()
    try:
        if isinstance(raw, (int, float)) or (isinstance(raw, str) and raw.isdigit()):
            return datetime.utcfromtimestamp(int(raw) / 1000.0)
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).replace(tzinfo=None)
    except Exception:
        return datetime.utcnow()


def _parse_score(raw):
    if raw in (None, ""):
        return None
    try:
        return int(float(raw))
    except (ValueError, TypeError):
        return None


def _do_sync(since_ts, max_pages=2000):
    """
    Sincroniza leads modificados desde 'since_ts' (datetime naive UTC).
    Devuelve (imported, updated, skipped, new_last_sync, had_error).
    """
    headers = {
        "Authorization": f"Bearer {HUBSPOT_TOKEN}",
        "Content-Type": "application/json",
    }

    max_lastmodified_ms = None
    url = "https://api.hubapi.com/crm/v3/objects/leads/search"

    since_ms = int(since_ts.replace(tzinfo=timezone.utc).timestamp() * 1000) if since_ts else 0

    after = None
    imported = 0
    updated = 0
    skipped = 0
    pages = 0
    had_error = False

    user_map = {u.hubspot_user_id: u.id for u in User.query.all() if u.hubspot_user_id}

    while pages < max_pages:
        pages += 1
        body = {
            "filterGroups": [{
                "filters": [{
                    "propertyName": "hs_lastmodifieddate",
                    "operator": "GT",
                    "value": since_ms,
                }]
            }],
            "properties": HUBSPOT_LEAD_PROPERTIES,
            "limit": 100,
            "sorts": [{"propertyName": "hs_lastmodifieddate", "direction": "ASCENDING"}],
        }
        if after:
            body["after"] = after

        # Reintentos con backoff exponencial en caso de 429
        r = None
        for attempt in range(6):
            r = requests.post(url, headers=headers, json=body, timeout=30)
            if r.status_code == 429:
                wait = 2 ** attempt  # 1, 2, 4, 8, 16, 32 segundos
                print(f"⏳ Rate limit 429, esperando {wait}s (intento {attempt+1}/6)...")
                time.sleep(wait)
                continue
            break

        if r is None or r.status_code != 200:
            status = r.status_code if r is not None else "N/A"
            text = r.text[:300] if r is not None else ""
            print(f"❌ Error HubSpot search: {status} - {text}")
            had_error = True
            break

        data = r.json()
        results = data.get("results", [])

        for hs_lead in results:
            props = hs_lead.get("properties", {})

            # Capturar hs_lastmodifieddate ANTES de cualquier continue
            lm = props.get("hs_lastmodifieddate")
            if lm:
                try:
                    lm_ms = int(lm)
                    if max_lastmodified_ms is None or lm_ms > max_lastmodified_ms:
                        max_lastmodified_ms = lm_ms
                except (ValueError, TypeError):
                    pass

            raw_pipeline = props.get("hs_pipeline") or ""
            pipeline_name = PIPELINE_MAP.get(raw_pipeline, raw_pipeline or "Sin Pipeline")

            lead_id = str(hs_lead["id"])

            if raw_pipeline in IGNORED_PIPELINES:
                existing = db.session.get(Lead, lead_id)
                if existing:
                    db.session.delete(existing)
                skipped += 1
                continue

            hs_market_code = (props.get("market_hubspot") or "").strip().upper()
            assigned_market_id = MARKET_MAPPING.get(hs_market_code, None)

            sdr_who = props.get("sdr_who_manages")
            local_user_id = user_map.get(sdr_who) if sdr_who else None
            raw_owner = sdr_who or None

            raw_stage = props.get("hs_pipeline_stage") or ""
            stage_name = STAGE_MAP.get(raw_stage, raw_stage or "NEW")

            name = props.get("hs_lead_name") or f"Lead #{lead_id}"
            origin = props.get("inbound_outbound") or None
            first_source = props.get("hs_analytics_source_data_1")
            current_source = props.get("hs_analytics_source")
            vertical = props.get("vertical_negocio_lead")
            segment = props.get("segmento")
            created_at_dt = _parse_ts(props.get("hs_createdate"))
            score_value = _parse_score(props.get("lead_priority_score"))

            existing = db.session.get(Lead, lead_id)

            if existing:
                existing.name = name
                existing.user_id = local_user_id
                existing.raw_owner = raw_owner
                existing.market_id = assigned_market_id
                existing.pipeline = pipeline_name
                existing.stage = stage_name
                existing.origin = origin
                existing.first_source_hubspot = first_source
                existing.current_source_hubspot = current_source
                existing.vertical = vertical
                existing.segment = segment
                existing.score = score_value
                existing.created_at = created_at_dt
                updated += 1
            else:
                new_lead = Lead(
                    id=lead_id,
                    name=name,
                    market_id=assigned_market_id,
                    user_id=local_user_id,
                    raw_owner=raw_owner,
                    pipeline=pipeline_name,
                    stage=stage_name,
                    origin=origin,
                    first_source_hubspot=first_source,
                    current_source_hubspot=current_source,
                    vertical=vertical,
                    segment=segment,
                    score=score_value,
                    created_at=created_at_dt,
                )
                db.session.add(new_lead)
                imported += 1

        db.session.commit()

        paging = data.get("paging", {})
        after = paging.get("next", {}).get("after")
        if not after:
            break

        # Pausa entre páginas para no petar el rate limit
        time.sleep(0.3)

    if max_lastmodified_ms is not None:
        new_last_sync = datetime.utcfromtimestamp(max_lastmodified_ms / 1000.0)
    else:
        new_last_sync = datetime.utcnow()
    
    relinked = db.session.execute(db.text("""
        UPDATE leads l
        SET user_id = u.id
        FROM users u
        WHERE l.raw_owner = u.hubspot_user_id
          AND l.user_id IS DISTINCT FROM u.id
    """)).rowcount
    db.session.commit()
    if relinked:
        print(f"🔗 Re-link: {relinked} leads reasignados a usuarios existentes")

    return imported, updated, skipped, new_last_sync, had_error


def run_sync_incremental():
    """Asume que ya estás dentro de un app_context."""
    settings = get_settings()

    since = settings.last_sync_timestamp
    print(f"🔄 Sync incremental desde: {since or 'PRIMERA VEZ (todo)'}")

    imported, updated, skipped, new_ts, had_error = _do_sync(since - SYNC_OVERLAP if since else None)

    if had_error:
        print(f"⚠️  Sync falló tras {imported} nuevos, {updated} actualizados, {skipped} ignorados")
        print(f"   last_sync_timestamp NO actualizado (sigue en {since})")
    else:
        settings.last_sync_timestamp = new_ts
        db.session.commit()
        print(f"✅ Sync completado: {imported} nuevos, {updated} actualizados, {skipped} ignorados")
        print(f"   next last_sync_timestamp = {new_ts}")

    return imported + updated


if __name__ == "__main__":
    os.environ["DISABLE_SCHEDULER"] = "1"
    from app import app
    with app.app_context():
        run_sync_incremental()