# ────── Module: hubspot_maps.py ───────────────────────────────────────────
# ─── HubSpot → local DB mappings (pipeline, stage and market IDs)
# ─── Single source of truth: import from here, don't copy
# ──────────────────────────────────────────────────────────────────────────

PIPELINE_MAP = {
    "3784347861": "Leads Academy",
    "3837981938": "Mid-Market Leads",
    "3856712901": "Enterprise Leads",
}

IGNORED_PIPELINES = [
    "3784347861",        
    "lead-pipeline-id", 
]

STAGE_MAP = {
    "5300017355": "New (Leads Academy)",
    "5300017356": "Attempting (Leads Academy)",
    "5771994358": "Attempting 2 (Leads Academy)",
    "5771994359": "Attempting 3 (Leads Academy)",
    "5300017357": "Connected (Leads Academy)",
    "5433748684": "Contacto a Futuro (Leads Academy)",
    "5300017358": "Qualified (Leads Academy)",
    "5300017359": "Disqualified (Leads Academy)",
    "5404680415": "New (Mid-Market Leads)",
    "5404680416": "Attempting (Mid-Market Leads)",
    "5404720329": "Conversation (Mid-Market Leads)",
    "5476531421": "Hot (Mid-Market Leads)",
    "5404680418": "Qualified (Mid-Market Leads)",
    "5404680419": "Disqualified (Mid-Market Leads)",
    "5459584220": "New (Enterprise Leads)",
    "5459584221": "Attempting (Enterprise Leads)",
    "5459584223": "Conversation (Enterprise Leads)",
    "5490053342": "Hot (Enterprise Leads)",
    "5459584224": "Qualified (Enterprise Leads)",
    "5459584225": "Disqualified (Enterprise Leads)",
}

MARKET_MAPPING = {
    "ES": 1, "BR": 2, "PT": 2, "BRPT": 2,
    "FR": 3, "MX": 4, "LATAM": 4, "IT": 5,
    "US": 6,
}

HUBSPOT_LEAD_PROPERTIES = [
    "hs_lead_name", "sdr_who_manages", "hs_pipeline", "hs_pipeline_stage",
    "inbound_outbound", "hs_analytics_source_data_1", "hs_analytics_source",
    "industry", "market_hubspot", "hs_createdate", "hs_lastmodifieddate",
    "lead_priority_score", "vertical_negocio_lead", "segmento",
]
