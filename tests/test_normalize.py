from __future__ import annotations

import pytest

from serbia_address_mcp.normalize import (
    compact,
    expand_place,
    fold,
    is_cyrillic,
    is_house_number,
    latin_title,
    norm_house_number,
    norm_name,
    to_latin,
    tokens,
)


@pytest.mark.parametrize(
    ("text", "latin"),
    [
        ("КРАЉА ПЕТРА", "kralja petra"),
        ("ЊЕГОШЕВА", "njegoševa"),
        ("ЏОРЏА ВАШИНГТОНА", "džordža vašingtona"),
        ("ЂУРЂЕВДАНСКА", "đurđevdanska"),
        ("ЋИРИЛА И МЕТОДИЈА", "ćirila i metodija"),
        ("KRALjA PETRA", "kralja petra"),  # the register's mixed-case Latin digraph
        ("Knez Михаилова", "knez mihailova"),  # mixed scripts
    ],
)
def test_to_latin(text, latin):
    assert to_latin(text) == latin


@pytest.mark.parametrize(
    ("text", "folded"),
    [
        ("Đurđevdanska", "djurdjevdanska"),
        ("ЂУРЂЕВДАНСКА", "djurdjevdanska"),
        ("Čačak", "cacak"),
        ("Ćuprija", "cuprija"),
        ("Šabac", "sabac"),
        ("Žabalj", "zabalj"),
        ("ЏЕП", "dzep"),
        ("Petőfi Sándor", "petofi sandor"),  # Hungarian names in Vojvodina
        ("djurdjevdanska", "djurdjevdanska"),  # already bald: unchanged
    ],
)
def test_fold(text, folded):
    assert fold(text) == folded


def test_cyrillic_and_latin_meet():
    assert norm_name("КРАЉА ПЕТРА ПРВОГ") == norm_name("KRALjA PETRA PRVOG")
    assert norm_name("Краља Петра Првог") == norm_name("kralja petra prvog")
    assert norm_name("ЂУРЂЕВДАНСКА") == norm_name("Djurdjevdanska") == norm_name("Đurđevdanska")


def test_tokens_split_punctuation():
    assert tokens("Bul. kralja Aleksandra 73/II, Beograd") == [
        "bul", "kralja", "aleksandra", "73", "ii", "beograd",
    ]  # fmt: skip
    assert norm_name("  BEOGRAD (STARI GRAD) ") == "beograd stari grad"


def test_compact():
    assert compact("Knez Mihailova") == compact("knezmihailova") == "knezmihailova"


@pytest.mark.parametrize(
    ("raw", "norm"),
    [
        ("5", "5"),
        ("5А", "5a"),  # Cyrillic А
        ("5A", "5a"),
        ("5 a", "5a"),
        ("5-a", "5a"),
        ("2Đ", "2dj"),
        ("2Ђ", "2dj"),
        ("1Ж", "1z"),
        ("12/3", "12/3"),
        ("007", "7"),
        ("bb", "bb"),
        ("b.b.", "bb"),
        ("ББ", "bb"),
    ],
)
def test_norm_house_number(raw, norm):
    assert norm_house_number(raw) == norm


@pytest.mark.parametrize("token", ["5", "5a", "2dj", "12/3", "bb", "171"])
def test_is_house_number(token):
    assert is_house_number(token)


@pytest.mark.parametrize("token", ["maja", "a5", "5abc", ""])
def test_is_not_house_number(token):
    assert not is_house_number(token)


def test_expand_place():
    assert expand_place(["bg"]) == ["beograd"]
    assert expand_place(["ns"]) == ["novi", "sad"]
    assert expand_place(["valjevo"]) == ["valjevo"]


def test_latin_title():
    assert latin_title("KRALjA PETRA") == "Kralja Petra"
    assert latin_title("ЂУРЂЕВДАНСКА") == "Đurđevdanska"
    assert latin_title("27. MARTA") == "27. Marta"


def test_is_cyrillic():
    assert is_cyrillic("Београд")
    assert not is_cyrillic("Beograd")


def test_latin_title_parentheses():
    assert latin_title("BEOGRAD (STARI GRAD)") == "Beograd (Stari Grad)"


def test_stem():
    from serbia_address_mcp.normalize import stem

    assert stem("mihailova") == "mihail"
    assert stem("kneza") == "knez"
    assert stem("nis") == "nis"  # too short to strip
    assert stem("27") == "27"


def test_latin_tokens_keep_diacritics():
    from serbia_address_mcp.normalize import latin_tokens

    assert latin_tokens("ĐURĐEVDANSKA 5") == ["đurđevdanska", "5"]
    assert latin_tokens("Ђурђевданска") == ["đurđevdanska"]
