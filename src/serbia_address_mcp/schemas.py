"""JSON Schemas for tool output, following the Serbia MCP Contract (address domain).

Additions beyond the contract, proposed to it: `google_maps_url`, `osm_url`, `street_id`,
`parcel`, and `distance_m` (reverse lookup only).
"""

from __future__ import annotations

LOCAL_TEXT = {
    "type": "object",
    "required": ["text", "script"],
    "properties": {
        "text": {"type": "string"},
        "script": {"enum": ["latn", "cyrl"]},
        "text_latin": {"type": "string"},
    },
}

REGISTRY_CITATION = {
    "type": "object",
    "required": ["kind", "register", "record_id", "source", "retrieved_at", "live", "caveat"],
    "properties": {
        "kind": {"const": "registry"},
        "register": {"enum": ["apr", "rgz_address", "ekatastar"]},
        "record_id": {"type": "string"},
        "record_uri": {"type": ["string", "null"]},
        "source": {"type": "string"},
        "retrieved_at": {"type": "string", "format": "date-time"},
        "live": {"type": "boolean"},
        "cache_age_s": {"type": ["integer", "null"]},
        "caveat": {"type": "string"},
    },
}

ADDRESS_RESULT = {
    "type": "object",
    "required": [
        "address_id", "label", "lat", "lon", "municipality", "match", "citation",
        "google_maps_url", "osm_url",
    ],
    "properties": {
        "address_id": {
            "type": "string",
            "description": "RGZ address ID, or 'street:<ulica_maticni_broj>' for match "
            "street_only. Pass back as address_id.",
        },
        "label": LOCAL_TEXT,
        "street": {"type": "string"},
        "street_id": {"type": "string", "description": "ulica_maticni_broj"},
        "house_number": {"type": ["string", "null"], "description": "May hold letters ('5A')."},
        "settlement": {"type": "string", "description": "naselje"},
        "municipality": {"type": "string", "description": "opština / grad"},
        "cadastral_municipality": {
            "type": ["object", "null"],
            "properties": {
                "code": {"type": "string", "description": "KO matični broj"},
                "name": {"type": "string"},
            },
        },
        "parcel": {"type": ["string", "null"], "description": "Cadastral parcel number."},
        "postal_code": {"type": ["string", "null"]},
        "lat": {"type": "number", "minimum": 41.8, "maximum": 46.2},
        "lon": {"type": "number", "minimum": 18.8, "maximum": 23.1},
        "google_maps_url": {"type": "string", "format": "uri"},
        "osm_url": {"type": "string", "format": "uri"},
        "match": {"enum": ["exact", "normalised", "fuzzy", "street_only"]},
        "distance_m": {"type": "number", "description": "address_reverse only."},
        "citation": REGISTRY_CITATION,
    },
}  # fmt: skip

ENVELOPE = {
    "type": "object",
    "required": ["summary", "results", "caveats", "coverage_gaps"],
    "properties": {
        "summary": {"type": "string"},
        "results": {"type": "array", "items": ADDRESS_RESULT},
        "caveats": {"type": "array", "items": {"type": "string"}},
        "coverage_gaps": {"type": "array", "items": {"type": "string"}},
    },
}

BATCH = {
    "type": "object",
    "required": ["summary", "items"],
    "properties": {
        "summary": {"type": "string"},
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["index", "query", "result"],
                "properties": {
                    "index": {"type": "integer"},
                    "query": {"type": "string"},
                    "result": {"anyOf": [ADDRESS_RESULT, {"type": "null"}]},
                    "caveats": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
        "matched": {"type": "integer"},
        "unmatched": {"type": "integer"},
    },
}

ABOUT = {
    "type": "object",
    "required": ["summary", "profile", "contract_version", "domains"],
    "properties": {
        "summary": {"type": "string"},
        "profile": {"type": "string"},
        "contract_version": {"type": "string"},
        "domains": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["domain", "tools", "sources", "gaps"],
                "properties": {
                    "domain": {"type": "string"},
                    "tools": {"type": "array", "items": {"type": "string"}},
                    "sources": {"type": "array", "items": {"type": "object"}},
                    "gaps": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
    },
}
