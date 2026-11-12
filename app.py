import os
import requests
from flask import Flask, jsonify, request
from flask_cors import CORS
from sqlalchemy import func, or_

from config import Config
from models import (db, Market, User, Lead, UserMarketTarget, get_settings,
                    DistributionRun, DistributionAssignment, UserDeletion)
from lead_filters import not_academy, active_lead, pool_lead, DELETED_STAGE

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from automation import run_distribution_logged, log, compute_market_spaces

from sync_incremental import run_sync_incremental
from reconcile import run_reconcile

app = Flask(__name__)
app.config.from_object(Config)

CORS(app, 
     resources={r"/*": {"origins": "*"}},
     allow_headers=["Content-Type", "ngrok-skip-browser-warning"],
     methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"])



# ────── Initialization & Database ─────────────────────────────────────────────
db.init_app(app)

with app.app_context():
    db.create_all()
    get_settings()



def run_distribution_with_context():
    with app.app_context():
        log("INFO", "CRON", "Iniciando distribución automática programada...")
        try:
            assigned = run_distribution_logged('automatica')
            log("INFO", "CRON", f"Distribución programada completada: {assigned} leads asignados")
        except Exception as e:
            log("ERROR", "CRON", f"Error en distribución programada: {str(e)}")

# ────── Function: run_sync_incremental_with_context ───────────────────────
# ─── Wrapper que ejecuta run_sync_incremental con el contexto de Flask
# ─── Captura excepciones y las registra en el log
# ──────────────────────────────────────────────────────────────────────────
def run_sync_incremental_with_context():
    with app.app_context():
        log("INFO", "CRON", "Iniciando sync incremental desde HubSpot...")
        try:
            total = run_sync_incremental()
            log("INFO", "CRON", f"Sync incremental completado: {total} leads procesados")
        except Exception as e:
            log("ERROR", "CRON", f"Error en sync incremental: {str(e)}")


# ────── Function: run_reconcile_with_context ──────────────────────────────
# ─── Wrapper that runs run_reconcile inside the Flask app context
# ─── Catches exceptions and writes them to the log
# ──────────────────────────────────────────────────────────────────────────
def run_reconcile_with_context():
    with app.app_context():
        log("INFO", "CRON", "Iniciando reconcile contra HubSpot...")
        try:
            missing = run_reconcile()
            log("INFO", "CRON", f"Reconcile completado: {missing} leads marcados como Deleted")
        except Exception as e:
            log("ERROR", "CRON", f"Error en reconcile: {str(e)}")


# Scheduler: runs only in the web server process.
# Scripts (sync_incremental.py, automation.py, reconcile.py) set DISABLE_SCHEDULER=1
# so they don't start a second one.
# Gunicorn must run with 1 worker, otherwise every job runs once per worker.
scheduler = BackgroundScheduler(timezone="Europe/Madrid")

if os.getenv("DISABLE_SCHEDULER") != "1":
    scheduler.add_job(
        run_distribution_with_context,
        CronTrigger(minute=30),
        id="daily_distribution",
        replace_existing=True
    )
    scheduler.add_job(
        run_sync_incremental_with_context,
        CronTrigger(minute=0),
        id="hourly_sync",
        replace_existing=True
    )
    scheduler.add_job(
        run_reconcile_with_context,
        CronTrigger(hour=6, minute=15),
        id="daily_reconcile",
        replace_existing=True
    )
    scheduler.start()
    log("INFO", "CRON", "Scheduler iniciado: sync cada hora (:00) + distribución cada hora (:30) + reconcile diario 06:15 (Europe/Madrid)")


# ────── Routes ────────────────────────────────────────────────────────────────

@app.route('/api/leads/', methods=['GET'])
def get_leads():
    market_id = request.args.get('market_id', type=int)
    query = Lead.query

    if market_id:
        query = query.filter_by(market_id=market_id)

    leads = query.all()
    market_names = {m.id: m.name for m in Market.query.all()}
    user_names = {u.id: u.name for u in User.query.all()}

    results = []
    for lead in leads:
        results.append({
            "id": lead.id,
            "name": lead.name,
            "market_id": lead.market_id,
            "market_name": market_names.get(lead.market_id, "Sin Mercado"),
            "user_id": lead.user_id,
            "owner_name": user_names.get(lead.user_id, "Lead Pool"),
            "pipeline": lead.pipeline,
            "stage": lead.stage,
            "origin": lead.origin,
            "first_source_hubspot": lead.first_source_hubspot,
            "current_source_hubspot": lead.current_source_hubspot,
            "vertical": lead.vertical,
            "score": lead.score,
            "last_updated": lead.last_updated.isoformat() if lead.last_updated else None,
            "created_at": lead.created_at.isoformat() if lead.created_at else None
        })

    return jsonify(results), 200


@app.route('/api/users/', methods=['GET'])
def get_users():
    users = User.query.all()
    targets_by_user = {}
    for t in UserMarketTarget.query.all():
        targets_by_user.setdefault(t.user_id, {})[t.market_id] = t.target_percent

    result = []
    for u in users:
        current_stock = db.session.query(func.count(Lead.id)).filter(
            Lead.user_id == u.id,
            active_lead()
        ).scalar() or 0

        inbound_count = db.session.query(func.count(Lead.id)).filter(
            Lead.user_id == u.id,
            active_lead(),
            Lead.origin.ilike('%inbound%')
        ).scalar() or 0

        outbound_count = db.session.query(func.count(Lead.id)).filter(
            Lead.user_id == u.id,
            active_lead(),
            (Lead.origin.notilike('%inbound%')) | (Lead.origin.is_(None))
        ).scalar() or 0

        mm_count = db.session.query(func.count(Lead.id)).filter(
            Lead.user_id == u.id,
            active_lead(),
            Lead.pipeline.ilike('%Mid-Market%')
        ).scalar() or 0

        ent_count = db.session.query(func.count(Lead.id)).filter(
            Lead.user_id == u.id,
            active_lead(),
            Lead.pipeline.ilike('%Enterprise%')
        ).scalar() or 0

        mm_percent = round((mm_count / current_stock * 100)) if current_stock > 0 else 0
        e_percent = round((ent_count / current_stock * 100)) if current_stock > 0 else 0

        target_e_percent = u.target_e_percent if u.target_e_percent is not None else None

        # ─── market_breakdown: TODOS los mercados donde el user tiene leads ───
        rows = db.session.query(
            Lead.market_id,
            func.count(Lead.id)
        ).filter(
            Lead.user_id == u.id,
            Lead.market_id.isnot(None),
            active_lead()
        ).group_by(Lead.market_id).all()

        market_breakdown = {}
        for mid, _ in rows:
            base_q = db.session.query(func.count(Lead.id)).filter(
                Lead.user_id == u.id,
                Lead.market_id == mid,
                active_lead()
            )
            total_m = base_q.scalar() or 0
            inbound_m = base_q.filter(Lead.origin.ilike('%inbound%')).scalar() or 0
            outbound_m = total_m - inbound_m
            ent_m = base_q.filter(Lead.pipeline.ilike('%Enterprise%')).scalar() or 0
            mm_m = total_m - ent_m

            market_breakdown[mid] = {
                "total": total_m,
                "inbound": inbound_m,
                "outbound": outbound_m,
                "ent": ent_m,
                "mm": mm_m,
            }

        result.append({
            "id": u.id,
            "owner_name": u.name,
            "hubspot_user_id": u.hubspot_user_id,
            "email": u.email or "",
            "market_ids": [m.id for m in u.markets],
            "market_names": [m.name for m in u.markets],
            "max_stock": u.max_stock or 10,
            "restock_threshold": u.restock_threshold or 3,
            "automation_enabled": u.automation_enabled,
            "current_stock": current_stock,
            "role": u.role or "BDR",
            "pipelines": u.allowed_pipelines or [],
            "inbound_count": inbound_count,
            "outbound_count": outbound_count,
            "mm_count": mm_count,
            "ent_count": ent_count,
            "mm_percent": mm_percent,
            "e_percent": e_percent,
            "target_e_percent": target_e_percent,
            "market_breakdown": market_breakdown,
            "market_targets": targets_by_user.get(u.id),
        })
    return jsonify(result), 200


@app.route('/api/users/<int:user_id>', methods=['PUT'])
def update_user(user_id):
    user = db.session.get(User, user_id)
    if not user:
        return jsonify({"error": "Usuario no encontrado"}), 404

    data = request.json or {}
    
    if "market_ids" in data:
        user.markets = []
        for market_id in data["market_ids"]:
            market = db.session.get(Market, market_id)
            if market:
                user.markets.append(market)
    
    if "max_stock" in data:
        user.max_stock = data["max_stock"]
    if "restock_threshold" in data:
        user.restock_threshold = data["restock_threshold"]
    if "role" in data:
        user.role = data["role"]
    if "pipelines" in data:
        user.allowed_pipelines = data["pipelines"]
    if "automation_enabled" in data:
        user.automation_enabled = data["automation_enabled"]
    if "target_e_percent" in data:
        user.target_e_percent = data["target_e_percent"]

    db.session.commit()
    return jsonify({"message": "Usuario actualizado correctamente"}), 200


# Only these people can delete users (they pick their name; every deletion is audited)
ADMINS = ["Michael Ezeh", "Lucas Jimenez"]


@app.route('/api/admins', methods=['GET'])
def get_admins():
    return jsonify(ADMINS), 200


# ────── Function: delete_user ─────────────────────────────────────────────
# ─── Requires an admin name from ADMINS (who is deleting)
# ─── Refuses if the user still has active leads (stock must be empty)
# ─── Closed leads are unlinked (raw_owner kept), the deletion is audited
# ──────────────────────────────────────────────────────────────────────────
@app.route('/api/users/<int:user_id>', methods=['DELETE'])
def delete_user(user_id):
    user = db.session.get(User, user_id)
    if not user:
        return jsonify({"error": "Usuario no encontrado"}), 404

    data = request.json or {}
    deleted_by = data.get("deleted_by")
    if deleted_by not in ADMINS:
        return jsonify({"error": "Solo los administradores pueden eliminar usuarios"}), 403

    active = db.session.query(func.count(Lead.id)).filter(Lead.user_id == user.id, active_lead()).scalar() or 0
    if active > 0:
        return jsonify({"error": f"No se puede eliminar: tiene {active} leads activos"}), 409

    unlinked = Lead.query.filter(Lead.user_id == user.id).update({Lead.user_id: None}, synchronize_session=False)
    db.session.add(UserDeletion(
        user_id=user.id,
        user_name=user.name,
        hubspot_user_id=user.hubspot_user_id,
        deleted_by=deleted_by,
        unlinked_leads=unlinked,
    ))
    db.session.delete(user)
    db.session.commit()

    log("WARN", "users", "Usuario eliminado", {
        "id": user_id, "name": user.name, "hubspot_id": user.hubspot_user_id,
        "deleted_by": deleted_by, "unlinked_leads": unlinked,
    })
    return jsonify({"message": "Usuario eliminado", "unlinkedLeads": unlinked}), 200


# ────── HubSpot owners ────────────────────────────────────────────────────
HUBSPOT_OWNERS_URL = "https://api.hubapi.com/crm/v3/owners"


def _hubspot_headers():
    return {"Authorization": f"Bearer {os.getenv('HUBSPOT_TOKEN')}"}


def _owner_name(owner):
    full = f"{owner.get('firstName') or ''} {owner.get('lastName') or ''}".strip()
    return full or owner.get("email") or str(owner.get("id"))


@app.route('/api/hubspot/owners', methods=['GET'])
def get_hubspot_owners():
    """Owners activos de HubSpot que todavía no son usuarios del dashboard."""
    existing = {u.hubspot_user_id for u in User.query.all() if u.hubspot_user_id}
    owners, after = [], None
    try:
        while True:
            params = {"limit": 100, "archived": "false"}
            if after:
                params["after"] = after
            r = requests.get(HUBSPOT_OWNERS_URL, headers=_hubspot_headers(), params=params, timeout=30)
            r.raise_for_status()
            data = r.json()
            owners += data.get("results", [])
            after = data.get("paging", {}).get("next", {}).get("after")
            if not after:
                break
    except requests.RequestException as e:
        log("ERROR", "hubspot", "Error al obtener owners", {"error": str(e)})
        return jsonify({"error": "No se pudo obtener la lista de usuarios de HubSpot"}), 502

    result = [
        {"id": str(o["id"]), "name": _owner_name(o), "email": o.get("email") or ""}
        for o in owners
        if str(o["id"]) not in existing
    ]
    result.sort(key=lambda o: o["name"].lower())
    return jsonify(result), 200


# ────── Function: create_user ─────────────────────────────────────────────
# ─── Requires a HubSpot owner ID that exists, is active and isn't used yet
# ─── Name and email come from HubSpot; the user starts with automation OFF
# ──────────────────────────────────────────────────────────────────────────
@app.route('/api/users/', methods=['POST'])
def create_user():
    data = request.json or {}

    hubspot_id = str(data.get("hubspot_user_id") or "").strip()
    if not hubspot_id:
        return jsonify({"error": "El usuario debe tener un ID de HubSpot"}), 400
    if User.query.filter_by(hubspot_user_id=hubspot_id).first():
        return jsonify({"error": "Ya existe un usuario con ese ID de HubSpot"}), 409

    market_ids = data.get("market_ids") or []
    pipelines = data.get("pipelines") or []
    max_stock = data.get("max_stock")
    restock_threshold = data.get("restock_threshold")
    if not market_ids:
        return jsonify({"error": "El usuario debe tener al menos un mercado"}), 400
    if not pipelines:
        return jsonify({"error": "El usuario debe tener al menos un pipeline"}), 400
    if not isinstance(max_stock, int) or max_stock <= 0:
        return jsonify({"error": "Max stock debe ser mayor que 0"}), 400
    if not isinstance(restock_threshold, int) or not 0 <= restock_threshold < max_stock:
        return jsonify({"error": "El umbral de recarga debe estar entre 0 y max stock"}), 400

    markets = [db.session.get(Market, mid) for mid in market_ids]
    if any(m is None for m in markets):
        return jsonify({"error": "Mercado no válido"}), 400

    # The ID must exist in HubSpot as an active owner; if HubSpot can't confirm it, nothing is created
    try:
        r = requests.get(f"{HUBSPOT_OWNERS_URL}/{hubspot_id}", headers=_hubspot_headers(),
                         params={"archived": "false"}, timeout=30)
    except requests.RequestException as e:
        log("ERROR", "hubspot", "Error al validar owner", {"hubspot_id": hubspot_id, "error": str(e)})
        return jsonify({"error": "No se pudo validar el ID en HubSpot"}), 502
    if r.status_code == 404:
        return jsonify({"error": "El ID no corresponde a ningún usuario activo de HubSpot"}), 400
    if r.status_code != 200:
        return jsonify({"error": "No se pudo validar el ID en HubSpot"}), 502

    owner = r.json()
    email = owner.get("email") or None
    if email and User.query.filter_by(email=email).first():
        return jsonify({"error": "Ya existe un usuario con ese email"}), 409

    user = User(
        name=_owner_name(owner),
        email=email,
        hubspot_user_id=hubspot_id,
        role=data.get("role") or "BDR",
        max_stock=max_stock,
        restock_threshold=restock_threshold,
        allowed_pipelines=pipelines,
        target_e_percent=data.get("target_e_percent"),
        automation_enabled=False,
    )
    user.markets = markets
    db.session.add(user)
    db.session.commit()

    log("INFO", "users", "Usuario creado", {"id": user.id, "name": user.name, "hubspot_id": hubspot_id})
    return jsonify({"id": user.id, "message": "Usuario creado"}), 201


@app.route('/api/users/<int:user_id>/leads', methods=['GET'])
def get_user_leads(user_id):
    user = db.session.get(User, user_id)
    if not user:
        return jsonify({"error": "Usuario no encontrado"}), 404

    leads = Lead.query.filter(
        Lead.user_id == user_id,
        active_lead()
    ).all()
    market_names = {m.id: m.name for m in Market.query.all()}

    result = [{
        "id": l.id,
        "market_name": market_names.get(l.market_id, "Sin mercado"),
        "status": l.stage,
        "score": l.score,
        "owner_name": user.name,
        "lead_type": l.origin
    } for l in leads]

    return jsonify(result), 200


@app.route('/api/stock-control', methods=['GET'])
def get_dashboard_stats():
    # Alive = still being worked (same definition as SDR stock and distribution)
    ALIVE_FILTER = active_lead()
    POOL_FILTER = pool_lead()
    QUALIFIED_FILTER = not_academy() & Lead.stage.ilike('%Qualified%') & ~Lead.stage.ilike('%Disqualified%')
    DISQUALIFIED_FILTER = not_academy() & Lead.stage.ilike('%Disqualified%')

    # ─── 1. HERO METRICS ────────────────────────────────────
    total_vivos = db.session.query(func.count(Lead.id)).filter(ALIVE_FILTER).scalar() or 0

    leads_en_pool = db.session.query(func.count(Lead.id)).filter(
        POOL_FILTER, Lead.user_id.is_(None)
    ).scalar() or 0

    asignados_reales = db.session.query(func.count(Lead.id)).filter(
        ALIVE_FILTER, Lead.user_id.isnot(None)
    ).scalar() or 0

    avg_score_raw = db.session.query(func.avg(Lead.score)).filter(
        POOL_FILTER, Lead.user_id.is_(None)
    ).scalar()
    score_promedio = round(avg_score_raw) if avg_score_raw is not None else 0

    total_calificados = db.session.query(func.count(Lead.id)).filter(QUALIFIED_FILTER).scalar() or 0
    total_descalificados = db.session.query(func.count(Lead.id)).filter(DISQUALIFIED_FILTER).scalar() or 0

    decididos = total_calificados + total_descalificados

    porcentaje_calificados = (
        round((total_calificados / decididos * 100), 1) if decididos > 0 else 0.0
    )
    porcentaje_descalificados = (
        round((total_descalificados / decididos * 100), 1) if decididos > 0 else 0.0
    )

    inbound_vivos = db.session.query(func.count(Lead.id)).filter(
        ALIVE_FILTER, Lead.origin.ilike('%inbound%')
    ).scalar() or 0

    outbound_vivos = db.session.query(func.count(Lead.id)).filter(
        ALIVE_FILTER,
        (Lead.origin.notilike('%inbound%')) | (Lead.origin.is_(None))
    ).scalar() or 0

    pct_inbound = round((inbound_vivos / total_vivos * 100), 1) if total_vivos > 0 else 0.0
    pct_outbound = round((outbound_vivos / total_vivos * 100), 1) if total_vivos > 0 else 0.0

    # Scores por bucket
    score_over_80 = db.session.query(func.count(Lead.id)).filter(
        ALIVE_FILTER, Lead.score > 80
    ).scalar() or 0
    score_60_80 = db.session.query(func.count(Lead.id)).filter(
        ALIVE_FILTER, Lead.score >= 60, Lead.score <= 80
    ).scalar() or 0
    score_under_60 = db.session.query(func.count(Lead.id)).filter(
        ALIVE_FILTER, Lead.score < 60, Lead.score.isnot(None)
    ).scalar() or 0

    # ─── 2. PIPELINE ───────────────────────────────────────
    pipeline_counts = db.session.query(
        Lead.pipeline, func.count(Lead.id)
    ).filter(ALIVE_FILTER).group_by(Lead.pipeline).all()

    pipeline_raw = {name: count for name, count in pipeline_counts}
    pipeline_mm = pipeline_raw.get("Mid-Market Leads", 0)
    pipeline_ent = pipeline_raw.get("Enterprise Leads", 0)
    pipeline_total = pipeline_mm + pipeline_ent

    pipeline_data = []
    for raw_name, count in pipeline_counts:
        config = {
            "Mid-Market Leads":    {"name": "Mid-Market", "color": "#6366f1"},
            "Enterprise Leads":    {"name": "Enterprise", "color": "#10b981"},
        }.get(raw_name, {"name": raw_name or "Otro", "color": "#94a3b8"})
        pipeline_data.append({
            "name": config["name"],
            "value": count,
            "color": config["color"],
        })

    def pct_of_pipeline(v):
        return round((v / pipeline_total * 100), 1) if pipeline_total > 0 else 0.0

    ratio_mm_ent = round(pipeline_mm / pipeline_ent, 1) if pipeline_ent > 0 else 0.0

    # ─── 3. LEADS POR MERCADO ──────────────────────────────
    MARKET_FLAG_CODES = {1: "es", 2: "br", 3: "fr", 4: "mx", 5: "it", 6: "us"}

    # Free slots per market of active SDRs (same split distribution uses)
    huecos_by_market = {}
    for sdr in User.query.filter(User.automation_enabled == True).all():
        for mid, space in compute_market_spaces(sdr).items():
            huecos_by_market[mid] = huecos_by_market.get(mid, 0) + space

    def count_for(market_id, user_assigned, extra_filters=None, pipeline_like=None):
        base = ALIVE_FILTER if user_assigned is True else POOL_FILTER
        q = db.session.query(func.count(Lead.id)).filter(
            Lead.market_id == market_id,
            base,
        )
        if user_assigned is True:
            q = q.filter(Lead.user_id.isnot(None))
        else:
            q = q.filter(Lead.user_id.is_(None))
        if pipeline_like:
            q = q.filter(Lead.pipeline.ilike(pipeline_like))
        if extra_filters:
            for f in extra_filters:
                q = q.filter(f)
        return q.scalar() or 0

    
    market_alive_counts = dict(
        db.session.query(Lead.market_id, func.count(Lead.id))
        .filter(ALIVE_FILTER, Lead.market_id.isnot(None))
        .group_by(Lead.market_id)
        .all()
    )
    total_alive_with_market = sum(market_alive_counts.values()) or 1

    market_stacked_data = []

    for market in Market.query.order_by(Market.id).all():
        market_id = market.id
        asignados = count_for(market_id, True)
        en_pool = count_for(market_id, False)

        # Pool por pipeline
        pool_mm = count_for(market_id, False, pipeline_like='%Mid-Market%')
        pool_ent = count_for(market_id, False, pipeline_like='%Enterprise%')

        # Pool por origen
        pool_in = count_for(market_id, False, extra_filters=[Lead.origin.ilike('%inbound%')])
        pool_out = count_for(market_id, False, extra_filters=[
            (Lead.origin.notilike('%inbound%')) | (Lead.origin.is_(None))
        ])

        # Asignados por pipeline
        asig_mm = count_for(market_id, True, pipeline_like='%Mid-Market%')
        asig_ent = count_for(market_id, True, pipeline_like='%Enterprise%')

        # Asignados por origen
        asig_in = count_for(market_id, True, extra_filters=[Lead.origin.ilike('%inbound%')])
        asig_out = count_for(market_id, True, extra_filters=[
            (Lead.origin.notilike('%inbound%')) | (Lead.origin.is_(None))
        ])

        alive_in_market = market_alive_counts.get(market_id, 0)
        raw_pct = (alive_in_market  / total_alive_with_market) * 100
        pct = round(raw_pct, 1)

        market_stacked_data.append({
            "name": market.name,
            "flag": market.flag,
            "flagCode": MARKET_FLAG_CODES.get(market_id, ""),
            "asignados": asignados,
            "enPool": en_pool,
            "poolMM": pool_mm,
            "poolENT": pool_ent,
            "poolIN": pool_in,
            "poolOUT": pool_out,
            "asigMM": asig_mm,
            "asigENT": asig_ent,
            "asigIN": asig_in,
            "asigOUT": asig_out,
            "pct": pct,
            "huecos": huecos_by_market.get(market_id, 0),
        })

    # Sin mercado
    sin_mercado_asignados = db.session.query(func.count(Lead.id)).filter(
        Lead.market_id.is_(None), Lead.user_id.isnot(None), ALIVE_FILTER
    ).scalar() or 0

    sin_mercado_en_pool = db.session.query(func.count(Lead.id)).filter(
        Lead.market_id.is_(None), Lead.user_id.is_(None), POOL_FILTER
    ).scalar() or 0

    if sin_mercado_asignados > 0 or sin_mercado_en_pool > 0:
        sin_mercado_alive = db.session.query(func.count(Lead.id)).filter(
            ALIVE_FILTER, Lead.market_id.is_(None)
        ).scalar() or 0
        raw_pct = (sin_mercado_alive / (total_alive_with_market + sin_mercado_alive)) * 100
        market_stacked_data.append({
            "name": "Sin mercado",
            "flag": "❓",
            "flagCode": "",
            "asignados": sin_mercado_asignados,
            "enPool": sin_mercado_en_pool,
            "poolMM": 0, "poolENT": 0, "poolIN": 0, "poolOUT": 0,
            "asigMM": 0, "asigENT": 0, "asigIN": 0, "asigOUT": 0,
            "pct": round(raw_pct, 1),
            "huecos": 0,
        })

    # ─── 4. ESTADOS ────────────────────────────────────────
    BASE_FILTER = not_academy()

    new_count = db.session.query(func.count(Lead.id)).filter(
        BASE_FILTER, Lead.stage.ilike('%New%')
    ).scalar() or 0
    att_count = db.session.query(func.count(Lead.id)).filter(
        BASE_FILTER, Lead.stage.ilike('%Attempting%')
    ).scalar() or 0
    cont_count = db.session.query(func.count(Lead.id)).filter(
        BASE_FILTER,
        (Lead.stage.ilike('%Connected%')) |
        (Lead.stage.ilike('%Conversation%')) |
        (Lead.stage.ilike('%Contacto%')) |
        (Lead.stage.ilike('%Hot%'))
    ).scalar() or 0
    state_data = [
        {"name": "New",   "value": new_count},
        {"name": "Att.",  "value": att_count},
        {"name": "Cont.", "value": cont_count},
        {"name": "Qual.", "value": total_calificados},
        {"name": "Disq.", "value": total_descalificados},
    ]

    # ─── 5. CARGA POR SDR ──────────────────────────────────
    users = User.query.all()
    sdr_workload_data = []
    for u in users:
        current_stock = db.session.query(func.count(Lead.id)).filter(
            Lead.user_id == u.id, ALIVE_FILTER
        ).scalar() or 0
        max_stock = u.max_stock if (u.max_stock and u.max_stock > 0) else 10
        sdr_workload_data.append({
            "id": u.id,
            "name": u.name or "SDR",
            "marketIds": [m.id for m in u.markets],
            "cargaNormal": min(current_stock, max_stock),
            "sobrecarga": max(0, current_stock - max_stock),
            "maxStock": max_stock,
            "automation_enabled": u.automation_enabled,
        })

    # ─── 6. LEADS FUERA DEL POOL ───────────────────────────
    # Active leads without owner that can't enter the pool, by reason (a lead can have several)
    UNOWNED = ALIVE_FILTER & ((Lead.raw_owner.is_(None)) | (Lead.raw_owner == '')) & Lead.user_id.is_(None)
    BLOCK_REASONS = {
        "noMarket":    Lead.market_id.is_(None),
        "noScore":     Lead.score.is_(None),
        "noSegment":   Lead.segment.is_(None),
        "notNeuronUP": ~func.coalesce(Lead.vertical, '').ilike('%NeuronUP%'),
    }
    pool_blocked = {
        key: db.session.query(func.count(Lead.id)).filter(UNOWNED, cond).scalar() or 0
        for key, cond in BLOCK_REASONS.items()
    }
    pool_blocked["total"] = db.session.query(func.count(Lead.id)).filter(
        UNOWNED, or_(*BLOCK_REASONS.values())
    ).scalar() or 0

    # Active leads owned in HubSpot by someone who is not a local user
    external_rows = db.session.query(Lead.raw_owner, func.count(Lead.id)).filter(
        ALIVE_FILTER, Lead.raw_owner.isnot(None), Lead.raw_owner != '', Lead.user_id.is_(None)
    ).group_by(Lead.raw_owner).order_by(func.count(Lead.id).desc()).all()
    external_owner = {
        "total": sum(count for _, count in external_rows),
        "byOwner": [{"ownerId": owner, "count": count} for owner, count in external_rows],
    }

    # ─── RESPONSE ──────────────────────────────────────────
    last_sync = get_settings().last_sync_timestamp
    return jsonify({
        "stats": {
            # Last HubSpot change imported by the sync (UTC)
            "lastSync": last_sync.isoformat() + "Z" if last_sync else None,
            # Hero
            "totalLeadsVivos": total_vivos,
            "leadsEnPool": leads_en_pool,
            "asignadosReales": asignados_reales,
            "scorePromedio": score_promedio,
            "porcentajeCalificados": porcentaje_calificados,
            "porcentajeDescalificados": porcentaje_descalificados,
            "totalCalificados": total_calificados,
            "totalDescalificados": total_descalificados,
            "inboundVivos": inbound_vivos,
            "outboundVivos": outbound_vivos,
            "pctInbound": pct_inbound,
            "pctOutbound": pct_outbound,
            # Score buckets
            "scoreOver80": score_over_80,
            "score60to80": score_60_80,
            "scoreUnder60": score_under_60,
            # Pipeline
            "pipelineData": pipeline_data,
            "pipelineMM": pipeline_mm,
            "pipelineENT": pipeline_ent,
            "pipelineMMPct": pct_of_pipeline(pipeline_mm),
            "pipelineENTPct": pct_of_pipeline(pipeline_ent),
            "ratioMMENT": ratio_mm_ent,
            # Mercados
            "marketStackedData": market_stacked_data,
            # Estados
            "stateData": state_data,
            # SDRs
            "sdrWorkloadData": sdr_workload_data,
            # Leads fuera del pool
            "poolBlocked": pool_blocked,
            "externalOwner": external_owner,
        }
    }), 200

def _iso_utc(dt):
    return dt.isoformat() + "Z" if dt else None


@app.route('/api/distribution-runs', methods=['GET'])
def get_distribution_runs():
    """Últimas ejecuciones de la distribución, con resumen por usuario."""
    limit = min(request.args.get('limit', 30, type=int), 200)
    include_empty = request.args.get('include_empty', '0') == '1'

    q = DistributionRun.query
    if not include_empty:
        q = q.filter(or_(DistributionRun.total_assigned > 0, DistributionRun.status != 'ok'))
    runs = q.order_by(DistributionRun.started_at.desc()).limit(limit).all()

    # Leads per user and run, in one query
    by_user = {}
    if runs:
        rows = db.session.query(
            DistributionAssignment.run_id, DistributionAssignment.user_name, func.count(DistributionAssignment.id)
        ).filter(
            DistributionAssignment.run_id.in_([r.id for r in runs])
        ).group_by(DistributionAssignment.run_id, DistributionAssignment.user_name).all()
        for run_id, user_name, count in rows:
            by_user.setdefault(run_id, []).append({"name": user_name, "count": count})

    return jsonify([{
        "id": r.id,
        "startedAt": _iso_utc(r.started_at),
        "finishedAt": _iso_utc(r.finished_at),
        "trigger": r.trigger,
        "status": r.status,
        "totalAssigned": r.total_assigned,
        "restarts": r.restarts,
        "note": r.note,
        "error": r.error,
        "byUser": sorted(by_user.get(r.id, []), key=lambda u: -u["count"]),
    } for r in runs]), 200


@app.route('/api/distribution-runs/<int:run_id>', methods=['GET'])
def get_distribution_run(run_id):
    """Leads asignados en una ejecución concreta."""
    run = db.session.get(DistributionRun, run_id)
    if not run:
        return jsonify({"error": "Ejecución no encontrada"}), 404

    assignments = sorted(run.assignments, key=lambda a: (a.user_name or "", a.assigned_at))
    return jsonify([{
        "leadId": a.lead_id,
        "leadName": a.lead_name,
        "userName": a.user_name,
        "marketId": a.market_id,
        "pipeline": a.pipeline,
        "score": a.score,
        "assignedAt": _iso_utc(a.assigned_at),
    } for a in assignments]), 200


@app.route('/api/distribute', methods=['POST'])
def distribute_leads():
    """Dispara la distribución automática de leads."""
    try:
        assigned = run_distribution_logged('manual')
        return jsonify({
            "message": "Distribución completada",
            "assigned": assigned
        }), 200
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route('/api/global-automation', methods=['GET'])
def get_global_automation():
    """Obtiene el estado de automatización global."""
    return jsonify({"automation_enabled": get_settings().automation_enabled}), 200


@app.route('/api/markets', methods=['GET'])
def get_markets():
    """Obtiene todos los mercados con su estado de automatización."""
    markets = Market.query.all()
    result = [{
        "id": m.id,
        "name": m.name,
        "flag": m.flag,
        "automation_enabled": m.automation_enabled
    } for m in markets]
    return jsonify(result), 200


@app.route('/api/global-automation', methods=['PUT'])
def update_global_automation():
    """Actualiza el estado de automatización global."""
    data = request.json or {}
    enabled = data.get("enabled", True)
    
    get_settings().automation_enabled = enabled
    db.session.commit()
    return jsonify({"message": "Automatización global actualizada"}), 200


@app.route('/api/markets/<int:market_id>', methods=['PUT'])
def update_market_automation(market_id):
    """Actualiza el estado de automatización de un mercado."""
    market = db.session.get(Market, market_id)
    if not market:
        return jsonify({"error": "Mercado no encontrado"}), 404
    
    data = request.json or {}
    if "automation_enabled" in data:
        market.automation_enabled = data["automation_enabled"]
    
    db.session.commit()
    return jsonify({"message": "Mercado actualizado"}), 200


@app.route('/api/users/<int:user_id>/market-targets', methods=['PUT'])
def update_user_market_targets(user_id):
    user = db.session.get(User, user_id)
    if not user:
        return jsonify({"error": "Usuario no encontrado"}), 404
    
    data = request.json or {}
    targets = data.get("targets", [])
    
    # Mercados asignados al SDR
    assigned_market_ids = {m.id for m in user.markets}
    
    # Validaciones
    if not isinstance(targets, list):
        return jsonify({"error": "Formato inválido"}), 400
    
    # Si la lista está vacía → borrar config (equitativo)
    if len(targets) == 0:
        UserMarketTarget.query.filter_by(user_id=user_id).delete()
        db.session.commit()
        return jsonify({"message": "Config eliminada, reparto equitativo"}), 200
    
    # Validar cada target
    seen_markets = set()
    total = 0
    for t in targets:
        mid = t.get("market_id")
        pct = t.get("target_percent", 0)
        
        if mid not in assigned_market_ids:
            return jsonify({"error": f"Mercado {mid} no asignado al SDR"}), 400
        if mid in seen_markets:
            return jsonify({"error": f"Mercado {mid} duplicado"}), 400
        if not isinstance(pct, int) or pct < 0 or pct > 100:
            return jsonify({"error": f"Porcentaje inválido para mercado {mid}"}), 400
        
        seen_markets.add(mid)
        total += pct
    
    # Debe sumar exactamente 100
    if total != 100:
        return jsonify({"error": f"La suma debe ser 100, actual: {total}"}), 400
    
    # Guardar: borrar los existentes y crear nuevos
    UserMarketTarget.query.filter_by(user_id=user_id).delete()
    for t in targets:
        db.session.add(UserMarketTarget(
            user_id=user_id,
            market_id=t["market_id"],
            target_percent=t["target_percent"]
        ))
    
    db.session.commit()
    return jsonify({"message": "Config actualizada"}), 200


@app.route('/api/users/<int:user_id>/market-targets', methods=['DELETE'])
def delete_user_market_targets(user_id):
    user = db.session.get(User, user_id)
    if not user:
        return jsonify({"error": "Usuario no encontrado"}), 404
    
    UserMarketTarget.query.filter_by(user_id=user_id).delete()
    db.session.commit()
    return jsonify({"message": "Config eliminada"}), 200


@app.route('/api/dashboard-settings', methods=['GET'])
def get_dashboard_settings():
    setting = get_settings()
    return jsonify({
        "pool_auto_rotate": setting.pool_auto_rotate or False,
        "assigned_auto_rotate": setting.assigned_auto_rotate or False,
        "metrics_auto_rotate": setting.metrics_auto_rotate or False,   # ← nuevo
    }), 200



@app.route('/api/dashboard-settings', methods=['PUT'])
def update_dashboard_settings():
    data = request.json or {}
    setting = get_settings()

    if "pool_auto_rotate" in data:
        setting.pool_auto_rotate = bool(data["pool_auto_rotate"])
    if "assigned_auto_rotate" in data:
        setting.assigned_auto_rotate = bool(data["assigned_auto_rotate"])
    if "metrics_auto_rotate" in data:                                   # ← nuevo
        setting.metrics_auto_rotate = bool(data["metrics_auto_rotate"])

    db.session.commit()
    return jsonify({
        "pool_auto_rotate": setting.pool_auto_rotate or False,
        "assigned_auto_rotate": setting.assigned_auto_rotate or False,
        "metrics_auto_rotate": setting.metrics_auto_rotate or False,   # ← nuevo
    }), 200




@app.route('/health', methods=['GET'])
def health_check():
    return jsonify({
        "status": "ok",
        "message": "Backend y Base de Datos conectados correctamente"
    }), 200


if __name__ == '__main__':
    port = int(os.getenv('PORT', 5000))
    app.run(host='0.0.0.0', port=port, debug=False)