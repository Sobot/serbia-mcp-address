"""Address search: parse a free-text query, find the street with FTS5, then the house number.

    "Кнез Михаилова 5, Београд" / "knez mihailova 5 bg"
        street tokens ["knez", "mihailova"], number "5", place ["beograd"]

Street candidates come from FTS5 in stages, keeping the place filter as long as possible:
    1. street tokens (with aliases) as prefixes + place
    2. stemmed street tokens as prefixes + place     ("mihailova" -> "mihail*" finds "mihaila")
    3. stage 1 without place, 4. stage 2 without place
Candidates are re-ranked in Python (exact name, place match), then the house number is an
exact lookup on (street, number). Results use the MCP Contract's address_lookup shape.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime

from .db import AddressDB, AddressRow, StreetRow
from .normalize import (
    STREET_ALIASES,
    STREET_NOISE,
    TOKEN_ALIASES,
    expand_place,
    is_cyrillic,
    is_house_number,
    latin_title,
    latin_tokens,
    norm_house_number,
    stem,
    tokens,
)

MatchLevel = str  # "exact" | "normalised" | "fuzzy" | "street_only"
STREET_ID_PREFIX = "street:"
CANDIDATES = 200
# Words that registered names often omit: missing them costs little.
WEAK_TOKENS = {"i", "ii", "iii", "prvog", "drugog", "treceg", "prvi", "drugi", "treci", "bulevar"}
_SINGLE_SUFFIX = re.compile(r"^(?:dj|dz|lj|nj|[a-z])$")


# --------------------------------------------------------------------------- parsing


@dataclass
class ParsedQuery:
    street: list[str]
    """Folded street tokens, noise words removed."""
    street_latin: list[str]
    """Street words in Latin with diacritics (for 'exact')."""
    number: str | None
    """Normalised house number, 'bb' for none, None when not given."""
    place: list[str] = field(default_factory=list)
    """Folded place tokens (settlement / municipality), aliases expanded."""


def parse_query(query: str) -> ParsedQuery:
    segments = [s for s in query.split(",") if s.strip()] or [""]
    first = tokens(segments[0])
    first_latin = latin_tokens(segments[0])
    rest = [t for seg in segments[1:] for t in tokens(seg)]

    # "5 a" -> "5a"
    merged: list[str] = []
    for tok in first:
        if merged and merged[-1].isdigit() and _SINGLE_SUFFIX.match(tok):
            merged[-1] += tok
        else:
            merged.append(tok)
    first = merged

    # The house number is the last number-like token with at least one street word before it.
    idx = next(
        (i for i in range(len(first) - 1, 0, -1) if is_house_number(first[i])),
        None,
    )
    if idx is not None:
        street, number, place = first[:idx], norm_house_number(first[idx]), first[idx + 1 :]
    else:
        street, number, place = first, None, []
    place = expand_place(place + rest)

    skip = 0
    while skip < len(street) - 1 and street[skip] in STREET_NOISE:
        skip += 1
    street = street[skip:]
    # latin_tokens splits like tokens(), so positions line up with the street words
    street_latin = first_latin[skip : skip + len(street)]
    return ParsedQuery(street=street, street_latin=street_latin, number=number, place=place)


# --------------------------------------------------------------------------- FTS queries


def _term(token: str) -> str:
    return '"' + token.replace('"', "") + '"*'


def _street_expr(street: list[str], stemmed: bool, alias: bool = True) -> str:
    phrase = " ".join(street)
    parts = []
    for tok in street:
        alts = TOKEN_ALIASES.get(tok, (tok,))
        if stemmed:
            alts = tuple(dict.fromkeys(stem(a) for a in alts))
        parts.append("(" + " OR ".join(_term(a) for a in alts) + ")")
    expr = " AND ".join(parts)
    alias_phrase = STREET_ALIASES.get(phrase) if alias else None
    if alias_phrase:
        expr = f"({expr}) OR ({' AND '.join(_term(t) for t in alias_phrase.split())})"
    return f"street : ({expr})"


def _drop_one(street: list[str]) -> list[list[str]]:
    """For names of 3+ words: every variant missing one non-numeric word.

    'kralja petra prvog' -> 'kralja petra' (Belgrade registers it without 'prvog').
    """
    if len(street) < 3:
        return []
    return [street[:i] + street[i + 1 :] for i, t in enumerate(street) if not t.isdigit()]


def _place_expr(place: list[str]) -> str:
    return "{settlement municipality} : (" + " AND ".join(_term(t) for t in place) + ")"


def fts_stages(parsed: ParsedQuery, municipality: list[str]) -> list[tuple[str, bool]]:
    """(FTS5 query, place_applied) in the order they are tried."""
    if not parsed.street:
        return []
    stages = []
    for use_place in (True, False):
        if use_place and not parsed.place:
            continue
        filters = (parsed.place if use_place else []) + municipality
        suffix = (" AND " + _place_expr(filters)) if filters else ""
        exprs = [_street_expr(parsed.street, stemmed) for stemmed in (False, True)]
        if use_place or municipality:
            reduced = _drop_one(parsed.street)
            if reduced:
                exprs.append(
                    " OR ".join(f"({_street_expr(r, False, alias=False)})" for r in reduced)
                )
        stages += [(f"({e}){suffix}", use_place) for e in exprs]
    return list(dict.fromkeys(stages))


# --------------------------------------------------------------------------- ranking


@dataclass
class Candidate:
    street: StreetRow
    score: float
    address: AddressRow | None = None
    match: MatchLevel = "street_only"
    place_applied: bool = True


def _rerank(parsed: ParsedQuery, street: StreetRow, bm25: float) -> float:
    score = bm25
    query_phrase = " ".join(parsed.street)
    alias = STREET_ALIASES.get(query_phrase)
    name_tokens = street.norm.split()
    if street.norm in (query_phrase, alias):
        score -= 20
    elif street.norm.replace(" ", "") == query_phrase.replace(" ", ""):
        score -= 15
    elif set(parsed.street) <= set(name_tokens):
        score -= 5
    score += 0.5 * max(0, len(name_tokens) - len(parsed.street))
    # leading words in order count most: 'kralja petra' beats 'kralja uroša prvog'
    lead = 0
    for q, n in zip(parsed.street, name_tokens, strict=False):
        if not n.startswith(q) and not n.startswith(stem(q)):
            break
        lead += 1
    score -= 2 * lead
    # a query word the name lacks: cheap for ordinals often left out ("prvog", "i"),
    # expensive for real name words ("petra")
    for q in parsed.street:
        if not any(n.startswith(q) or n.startswith(stem(q)) for n in name_tokens):
            alts = TOKEN_ALIASES.get(q, ())
            if any(n in alts for n in name_tokens):
                continue
            score += 1 if q in WEAK_TOKENS else 6
    if parsed.place:
        settlement = set(street.settlement_norm.split())
        if set(parsed.place) <= settlement:
            score -= 8
            if street.settlement_norm.split()[: len(parsed.place)] == parsed.place:
                score -= 2  # "beograd" matches "beograd (stari grad)" from the start
        elif set(parsed.place) <= set(street.municipality_norm.split()):
            score -= 6
    else:
        # no place given: prefer bigger settlements (Beograd over a village of the same street)
        score -= 1.5 * math.log10(1 + street.settlement_size)
    if street.n_addresses:
        score -= 1
    return score


def _match_level(parsed: ParsedQuery, street: StreetRow) -> MatchLevel:
    if parsed.street_latin and parsed.street_latin == latin_tokens(street.name_lat):
        return "exact"
    phrase = " ".join(parsed.street)
    expanded = " ".join(TOKEN_ALIASES.get(t, (t,))[0] for t in parsed.street)
    if street.norm in (phrase, expanded, STREET_ALIASES.get(phrase)):
        return "normalised"
    return "fuzzy"


# --------------------------------------------------------------------------- results


def maps_urls(lat: float, lon: float) -> dict[str, str]:
    return {
        "google_maps_url": f"https://www.google.com/maps/search/?api=1&query={lat},{lon}",
        "osm_url": f"https://www.openstreetmap.org/?mlat={lat}&mlon={lon}#map=18/{lat}/{lon}",
    }


class Formatter:
    """Builds contract-shaped results from database rows."""

    def __init__(self, db: AddressDB) -> None:
        self.db = db
        meta = db.meta
        self.import_date = meta.get("import_date", "")
        self.downloaded_at = meta.get("downloaded_at", "")

    @property
    def caveat(self) -> str:
        return (
            f"From the RGZ address register as imported on {self.import_date}; "
            "not an official extract. Coordinates are WGS84."
        )

    def citation(self, record_id: str) -> dict:
        now = datetime.now(UTC)
        age = None
        if self.downloaded_at:
            age = int((now - datetime.fromisoformat(self.downloaded_at)).total_seconds())
        return {
            "kind": "registry",
            "register": "rgz_address",
            "record_id": record_id,
            "record_uri": None,
            "source": f"rgz-address@{self.import_date}",
            "retrieved_at": now.isoformat(timespec="seconds"),
            "live": False,
            "cache_age_s": age,
            "caveat": self.caveat,
        }

    def _label(self, street: StreetRow, number: tuple[str, str] | None, cyr: bool) -> dict:
        num_cyr, num_lat = number or ("", "")
        lat_text = latin_title(street.name_lat) + (f" {num_lat}" if num_lat else "")
        lat_text += f", {latin_title(street.settlement_lat)}"
        cyr_text = street.name_cyr.title() + (f" {num_cyr}" if num_cyr else "")
        cyr_text += f", {street.settlement_cyr.title()}"
        if cyr:
            return {"text": cyr_text, "script": "cyrl", "text_latin": lat_text}
        return {"text": lat_text, "script": "latn", "text_latin": lat_text}

    def address(self, a: AddressRow, match: MatchLevel, cyr: bool = False) -> dict:
        s = a.street
        return {
            "address_id": str(a.id),
            "label": self._label(s, (a.number_cyr, a.number_lat), cyr),
            "street": latin_title(s.name_lat),
            "street_id": str(s.id),
            "house_number": a.number_lat,
            "settlement": latin_title(s.settlement_lat),
            "municipality": latin_title(s.municipality_lat),
            "cadastral_municipality": (
                {"code": str(a.ko_id), "name": latin_title(a.ko_lat or "")}
                if a.ko_id is not None
                else None
            ),
            "parcel": a.parcel + (f" (deo {a.parcel_part})" if a.parcel_part else "")
            if a.parcel
            else None,
            "postal_code": None,
            "lat": a.lat,
            "lon": a.lon,
            **maps_urls(a.lat, a.lon),
            "match": match,
            "citation": self.citation(str(a.id)),
        }

    def street(self, s: StreetRow, cyr: bool = False) -> dict | None:
        if s.lat is None or s.lon is None:
            return None
        record = f"{STREET_ID_PREFIX}{s.id}"
        return {
            "address_id": record,
            "label": self._label(s, None, cyr),
            "street": latin_title(s.name_lat),
            "street_id": str(s.id),
            "house_number": None,
            "settlement": latin_title(s.settlement_lat),
            "municipality": latin_title(s.municipality_lat),
            "cadastral_municipality": None,
            "parcel": None,
            "postal_code": None,
            "lat": s.lat,
            "lon": s.lon,
            **maps_urls(s.lat, s.lon),
            "match": "street_only",
            "citation": self.citation(record),
        }


def _summary(results: list[dict]) -> str:
    if not results:
        return "No matching address."
    best = results[0]
    head = f"{len(results)} match{'es' if len(results) != 1 else ''}"
    where = best["label"]["text_latin"]
    muni = best["municipality"]
    return (
        f"{head}: {where} ({muni}), match {best['match']}. "
        f"Coordinates {best['lat']:.5f}, {best['lon']:.5f}."
    )


def envelope(results: list[dict], caveats: list[str], gaps: list[str] | None = None) -> dict:
    return {
        "summary": _summary(results),
        "results": results,
        "caveats": list(dict.fromkeys(caveats)),
        "coverage_gaps": gaps or ["Postal codes are not in the RGZ address register."],
    }


# --------------------------------------------------------------------------- entry points


class AddressSearch:
    def __init__(self, db: AddressDB) -> None:
        self.db = db
        self.fmt = Formatter(db)

    def lookup(
        self,
        query: str | None = None,
        address_id: str | None = None,
        municipality: str | None = None,
        limit: int = 5,
    ) -> dict:
        limit = max(1, min(limit, 10))
        if address_id:
            return self.by_id(address_id)
        if not query or not query.strip():
            raise ValueError("Give either `query` or `address_id`.")
        cyr = is_cyrillic(query)
        parsed = parse_query(query)
        muni_tokens = tokens(municipality) if municipality else []
        caveats = [self.fmt.caveat]

        candidates = self._candidates(parsed, muni_tokens)
        if not candidates:
            return envelope([], caveats)

        if parsed.place and not any(c.place_applied for c in candidates):
            caveats.append(
                f"No street matched in '{' '.join(parsed.place)}'; showing matches elsewhere."
            )

        for c in candidates:
            if parsed.number and parsed.number != "bb":
                c.address = self.db.address_on_street(c.street, parsed.number)
            if c.address:
                c.match = _match_level(parsed, c.street)
                c.score -= 10
        candidates.sort(key=lambda c: c.score)

        if parsed.number and parsed.number != "bb" and not any(c.address for c in candidates):
            caveats.append(
                f"House number {parsed.number} was not found; showing the street's position."
            )
        if parsed.number is None:
            caveats.append("No house number given; showing street positions.")
        if not parsed.place and not municipality:
            places = {
                c.street.settlement_id
                for c in candidates
                if c.street.norm == candidates[0].street.norm
            }
            if len(places) > 1:
                caveats.append(
                    f"A street with this name exists in {len(places)} places; "
                    "add the town or municipality to narrow it."
                )

        results: list[dict] = []
        seen: set[str] = set()
        for c in candidates:
            item = (
                self.fmt.address(c.address, c.match, cyr)
                if c.address
                else self.fmt.street(c.street, cyr)
            )
            if item and item["address_id"] not in seen:
                seen.add(item["address_id"])
                results.append(item)
            if len(results) >= limit:
                break
        return envelope(results, caveats)

    def _candidates(self, parsed: ParsedQuery, muni: list[str]) -> list[Candidate]:
        for expr, place_applied in fts_stages(parsed, muni):
            rows = self.db.street_candidates(expr, CANDIDATES)
            if rows:
                cands = [
                    Candidate(s, _rerank(parsed, s, bm25), place_applied=place_applied)
                    for s, bm25 in rows
                ]
                cands.sort(key=lambda c: c.score)
                return cands
        return []

    def by_id(self, address_id: str) -> dict:
        caveats = [self.fmt.caveat]
        address_id = address_id.strip()
        if address_id.startswith(STREET_ID_PREFIX):
            sid = address_id.removeprefix(STREET_ID_PREFIX)
            street = self.db.street_by_id(int(sid)) if sid.isdigit() else None
            item = self.fmt.street(street) if street else None
        else:
            a = self.db.address_by_id(int(address_id)) if address_id.isdigit() else None
            item = self.fmt.address(a, "exact") if a else None
        return envelope([item] if item else [], caveats)

    def reverse(self, lat: float, lon: float, limit: int = 5) -> dict:
        limit = max(1, min(limit, 10))
        results = []
        for a, dist in self.db.nearest(lat, lon, limit):
            item = self.fmt.address(a, "exact")
            item["distance_m"] = round(dist, 1)
            results.append(item)
        env = envelope(results, [self.fmt.caveat])
        if results:
            env["summary"] = (
                f"Nearest address: {results[0]['label']['text_latin']} "
                f"({results[0]['distance_m']:.0f} m away)."
            )
        return env

    def about(self) -> dict:
        meta = self.db.meta
        import_date = meta.get("import_date")
        stale = False
        if meta.get("downloaded_at"):
            age = datetime.now(UTC) - datetime.fromisoformat(meta["downloaded_at"])
            stale = age.days > 14 + 31  # monthly refresh plus the contract's 14-day margin
        return {
            "domain": "address",
            "tools": ["address_lookup", "address_lookup_batch", "address_reverse"],
            "sources": [
                {
                    "name": "rgz-address",
                    "mode": "indexed",
                    "enabled": True,
                    "backend": None,
                    "record_date": import_date,
                    "stale": stale,
                }
            ],
            "gaps": [
                "Postal codes are not in the RGZ address register.",
                "Only active addresses; no history of renamed streets.",
            ],
            "counts": self.db.counts,
            "dataset_last_update": meta.get("dataset_last_update") or None,
            "source_sha256": meta.get("source_sha256"),
        }
