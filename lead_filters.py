# ────── Module: lead_filters.py ───────────────────────────────────────────
# ─── Reusable SQLAlchemy conditions on Lead
# ─── Single definition of "active" and "pool" leads for app.py and automation.py
# ──────────────────────────────────────────────────────────────────────────

from models import Lead

EXCLUDED_PIPELINES = ['Leads Academy']
DELETED_STAGE = 'Deleted'


# ────── Function: not_academy ─────────────────────────────────────────────
# ─── Excludes leads whose pipeline is in EXCLUDED_PIPELINES
# ──────────────────────────────────────────────────────────────────────────
def not_academy():
    return ~Lead.pipeline.in_(EXCLUDED_PIPELINES)


# ────── Function: active_lead ─────────────────────────────────────────────
# ─── Excludes Qualified and Disqualified stages
# ─── Excludes leads marked as deleted in HubSpot (see reconcile.py)
# ─── Excludes pipelines in EXCLUDED_PIPELINES
# ─── Result: leads that count toward an SDR's stock
# ──────────────────────────────────────────────────────────────────────────
def active_lead():
    return (
        ~Lead.stage.ilike('%Qualified%') &
        ~Lead.stage.ilike('%Disqualified%') &
        (Lead.stage != DELETED_STAGE) &
        not_academy()
    )


# ────── Function: pool_lead ───────────────────────────────────────────────
# ─── Requires no HubSpot owner (raw_owner empty)
# ─── Requires market, score and segment
# ─── Requires NeuronUP vertical
# ─── Requires the lead to be active (see active_lead)
# ─── Result: leads available for distribution
# ──────────────────────────────────────────────────────────────────────────
def pool_lead():
    return (
        ((Lead.raw_owner.is_(None)) | (Lead.raw_owner == '')) &
        Lead.market_id.isnot(None) &
        Lead.score.isnot(None) &
        Lead.segment.isnot(None) &
        Lead.vertical.ilike('%NeuronUP%') &
        active_lead()
    )
