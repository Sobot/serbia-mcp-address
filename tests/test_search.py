"""Golden queries against the fixture database (real RGZ rows)."""

from __future__ import annotations

from pathlib import Path

import jsonschema
import pytest

from serbia_address_mcp.db import AddressDB
from serbia_address_mcp.schemas import ENVELOPE
from serbia_address_mcp.search import AddressSearch, parse_query


@pytest.fixture(scope="module")
def search(fixture_db: Path) -> AddressSearch:
    return AddressSearch(AddressDB(fixture_db))


# --------------------------------------------------------------------------- parsing


@pytest.mark.parametrize(
    ("query", "street", "number", "place"),
    [
        ("knez mihailova 5 bg", ["knez", "mihailova"], "5", ["beograd"]),
        ("Кнез Михаилова 5, Београд", ["knez", "mihailova"], "5", ["beograd"]),
        ("ul. Zmaj Jovina 10, NS", ["zmaj", "jovina"], "10", ["novi", "sad"]),
        ("Đurđevdanska 5 a, Sopot", ["djurdjevdanska"], "5a", ["sopot"]),
        ("27. marta 20 Subotica", ["27", "marta"], "20", ["subotica"]),
        ("Terazije", ["terazije"], None, []),
        ("Lenjinova bb", ["lenjinova"], "bb", []),
        ("Lenjinova 1Ђ Elemir", ["lenjinova"], "1dj", ["elemir"]),
    ],
)
def test_parse_query(query, street, number, place):
    p = parse_query(query)
    assert (p.street, p.number, p.place) == (street, number, place)


# --------------------------------------------------------------------------- golden lookups

GOLDEN = [
    # query, expected street (Latin), number, settlement contains, match
    ("knez mihailova 5 bg", "Kneza Mihaila", "5", "Stari Grad", "normalised"),
    ("Кнез Михаилова 5, Београд", "Kneza Mihaila", "5", "Stari Grad", "normalised"),
    ("Kneza Mihaila 5, Beograd", "Kneza Mihaila", "5", "Stari Grad", "exact"),
    ("kneza mihaila 5, stari grad", "Kneza Mihaila", "5", "Stari Grad", "exact"),
    ("КНЕЗА МИХАИЛА 5 БЕОГРАД", "Kneza Mihaila", "5", "Stari Grad", "exact"),
    ("kralja petra prvog 1 beograd", "Kralja Petra", "1", "Stari Grad", "fuzzy"),
    ("kralja petra 1 beograd", "Kralja Petra", "1", "Stari Grad", "exact"),
    ("Terazije 3", "Terazije", "3", "Beograd", "exact"),
    ("terazije 3, uzice", "Terazije", "3", "Užice", "exact"),
    ("nemanjina 4 kragujevac", "Nemanjina", "4", "Kragujevac", "exact"),
    ("Bul. kralja Aleksandra 73, Beograd", "Bulevar Kralja Aleksandra", "73", "Palilula",
     "normalised"),
    ("Obrenovićeva 1, Niš", "Obrenovićeva", "1", "Niš", "exact"),
    ("obrenoviceva 1 nis", "Obrenovićeva", "1", "Niš", "normalised"),
    ("Đurđevdanska 5a, Sopot", "Đurđevdanska", "5A", "Sopot", "exact"),
    ("djurdjevdanska 5А sopot", "Đurđevdanska", "5A", "Sopot", "normalised"),
    ("ul. Zmaj Jovina 10, NS", "Zmaj Jovina", "10", "Novi Sad", "exact"),
    ("Kosmajski put 171", "Kosmajski Put", "171", "Koraćica", "exact"),
    ("Јурија Гагарина 14, Нови Београд", "Jurija Gagarina", "14", "Novi Beograd", "exact"),
    ("lenjinova 1đ elemir", "Lenjinova", "1Đ", "Elemir", "exact"),
    ("knez mihailova 20 subotica", "Knez Mihailova", "20", "Subotica", "exact"),
]  # fmt: skip


@pytest.mark.parametrize(("query", "street", "number", "settlement", "match"), GOLDEN)
def test_golden(search, query, street, number, settlement, match):
    env = search.lookup(query, limit=3)
    jsonschema.validate(env, ENVELOPE)
    best = env["results"][0]
    assert best["street"] == street, env["summary"]
    assert best["house_number"] == number
    assert settlement in best["settlement"]
    assert best["match"] == match


def test_cyrillic_and_latin_give_the_same_record(search):
    a = search.lookup("Кнез Михаилова 5, Београд")["results"][0]
    b = search.lookup("knez mihailova 5 bg")["results"][0]
    assert a["address_id"] == b["address_id"]
    assert a["label"]["script"] == "cyrl" and b["label"]["script"] == "latn"
    assert a["label"]["text_latin"] == b["label"]["text"]


def test_result_carries_citation_and_map_links(search):
    r = search.lookup("Kneza Mihaila 5, Beograd")["results"][0]
    assert r["citation"]["register"] == "rgz_address"
    assert r["citation"]["record_id"] == r["address_id"]
    assert r["citation"]["source"] == "rgz-address@2026-11-28"
    assert r["citation"]["live"] is False
    assert r["google_maps_url"] == (
        f"https://www.google.com/maps/search/?api=1&query={r['lat']},{r['lon']}"
    )
    assert r["osm_url"].startswith(f"https://www.openstreetmap.org/?mlat={r['lat']}&mlon=")
    assert r["cadastral_municipality"]["name"] == "Stari Grad"
    assert r["parcel"]
    assert r["postal_code"] is None


def test_unknown_number_falls_back_to_street(search):
    env = search.lookup("Terazije 9999, Beograd")
    best = env["results"][0]
    assert best["match"] == "street_only"
    assert best["address_id"].startswith("street:")
    assert any("9999" in c for c in env["caveats"])


def test_place_not_found_says_so(search):
    env = search.lookup("27. marta 20 beograd")
    assert "Subotica" in env["results"][0]["settlement"]
    assert any("beograd" in c for c in env["caveats"])


def test_repeated_name_warns_without_place(search):
    env = search.lookup("kneza mihaila 5")
    assert any("places" in c for c in env["caveats"])


def test_municipality_argument_filters(search):
    env = search.lookup("kneza mihaila 5", municipality="Kragujevac")
    assert {r["municipality"] for r in env["results"]} == {"Kragujevac"}


def test_no_match(search):
    env = search.lookup("nepostojeca ulica 12345 xyz")
    assert env["results"] == []
    assert env["summary"] == "No matching address."


def test_odd_input_does_not_crash(search):
    for q in ['"', "***", "AND OR NOT", "ulica", "5", "(", "{settlement}:x"]:
        jsonschema.validate(search.lookup(q), ENVELOPE)


def test_by_id_round_trip(search):
    best = search.lookup("Kneza Mihaila 5, Beograd")["results"][0]
    again = search.by_id(best["address_id"])["results"][0]
    assert again["address_id"] == best["address_id"]
    street = search.by_id(f"street:{best['street_id']}")["results"][0]
    assert street["match"] == "street_only"
    assert search.by_id("999999999999")["results"] == []
    assert search.by_id("street:abc")["results"] == []


def test_reverse_finds_the_nearest_address(search):
    best = search.lookup("Kneza Mihaila 5, Beograd")["results"][0]
    env = search.reverse(best["lat"], best["lon"], limit=3)
    jsonschema.validate(env, ENVELOPE)
    assert env["results"][0]["address_id"] == best["address_id"]
    assert env["results"][0]["distance_m"] < 1


def test_about(search):
    info = search.about()
    assert info["domain"] == "address"
    assert info["sources"][0]["record_date"] == "2026-11-28"
    assert info["counts"]["address"] > 500


def test_limit_is_respected(search):
    assert len(search.lookup("kneza mihaila 5", limit=1)["results"]) == 1
    assert len(search.lookup("kneza mihaila 5", limit=50)["results"]) <= 10
