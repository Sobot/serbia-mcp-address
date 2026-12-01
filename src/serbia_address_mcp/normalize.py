"""Serbian text normalisation shared by the database build and the query path.

Both sides must produce identical tokens, so any change here must bump
config.NORMALIZER_VERSION (which forces a rebuild).

    to_latin("КРАЉА ПЕТРА")   -> "kralja petra"      script only, diacritics kept
    fold("Đurđevdanska")      -> "djurdjevdanska"    bald Latin, used for matching
    norm_name("KRALjA  PETRA I") -> "kralja petra i"
    norm_house_number("5А")   -> "5a"   (Cyrillic А)
"""

from __future__ import annotations

import re
import unicodedata

_CYR = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "ђ": "đ", "е": "e", "ж": "ž",
    "з": "z", "и": "i", "ј": "j", "к": "k", "л": "l", "љ": "lj", "м": "m", "н": "n",
    "њ": "nj", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "ћ": "ć", "у": "u",
    "ф": "f", "х": "h", "ц": "c", "ч": "č", "џ": "dž", "ш": "š",
}  # fmt: skip
_CYR_TABLE = str.maketrans(_CYR)

# Letters NFKD does not decompose, folded by hand. ž/č/ć/š decompose and lose the caron.
_FOLD_TABLE = str.maketrans({"đ": "dj", "ł": "l", "ø": "o", "ß": "ss", "æ": "ae", "œ": "oe"})

_NON_WORD = re.compile(r"[^0-9a-z]+")
_CYRILLIC = re.compile(r"[Ѐ-ӿ]")


def is_cyrillic(text: str) -> bool:
    return bool(_CYRILLIC.search(text))


def to_latin(text: str) -> str:
    """NFC, lowercase, Cyrillic -> Serbian Latin. Keeps č ć š ž đ."""
    return unicodedata.normalize("NFC", text).lower().translate(_CYR_TABLE)


def fold(text: str) -> str:
    """to_latin, then strip every diacritic: č/ć->c, š->s, ž->z, đ->dj, dž->dz."""
    latin = to_latin(text).translate(_FOLD_TABLE)
    decomposed = unicodedata.normalize("NFKD", latin)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def tokens(text: str) -> list[str]:
    """Folded words: punctuation and whitespace separate tokens."""
    return [t for t in _NON_WORD.split(fold(text)) if t]


def norm_name(text: str) -> str:
    """The shadow-column form of a name: folded tokens joined by single spaces."""
    return " ".join(tokens(text))


def compact(text: str) -> str:
    """norm_name without spaces: 'knez mihailova' and 'knezmihailova' meet here."""
    return "".join(tokens(text))


def _cap(word: str) -> str:
    for i, ch in enumerate(word):
        if ch.isalpha():
            return word[:i] + ch.upper() + word[i + 1 :]
    return word


def latin_title(text: str) -> str:
    """Display form: Serbian Latin with diacritics, title-cased.

    'KRALjA PETRA' -> 'Kralja Petra', 'BEOGRAD (STARI GRAD)' -> 'Beograd (Stari Grad)'.
    """
    return " ".join(_cap(w) for w in to_latin(text).split())


def latin_tokens(text: str) -> list[str]:
    """Words in Serbian Latin with diacritics kept: the basis of an 'exact' match."""
    return [t for t in re.split(r"[^0-9a-zčćšžđ]+", to_latin(text)) if t]


# --------------------------------------------------------------------------- house numbers

# Letter suffixes seen in the register: a..z plus Serbian letters that fold to two characters
# (2Đ -> 2dj, 1Ž -> 1z, 3Љ -> 3lj).
_SUFFIX = r"(?:dj|dz|lj|nj|[a-z])"
HOUSE_NUMBER_RE = re.compile(rf"^(\d+){_SUFFIX}?$|^\d+/\d+[a-z]?$")
_HOUSE_NUMBER_PARTS = re.compile(rf"^(\d+)\s*[-.]?\s*({_SUFFIX})?$")
NO_NUMBER = {"bb", "bbr", "bezbroja"}


def norm_house_number(text: str) -> str:
    """'5 a', '5-a', '5А', '5a' -> '5a'; '12/3' stays; 'b.b.' -> 'bb'."""
    folded = fold(text).strip()
    squeezed = re.sub(r"[\s.]+", "", folded)
    if squeezed in NO_NUMBER:
        return "bb"
    match = _HOUSE_NUMBER_PARTS.match(folded.replace(" ", ""))
    if match:
        return match.group(1).lstrip("0") + (match.group(2) or "") or "0"
    return squeezed.replace("-", "")


def is_house_number(token: str) -> bool:
    return bool(HOUSE_NUMBER_RE.match(token)) or token in NO_NUMBER


# --------------------------------------------------------------------------- query aliases

# Words that mean "street" carry no information: the register stores names without them.
STREET_NOISE = {"ul", "ulica", "ulici", "u"}

# Token -> alternatives. Prefix search already covers most abbreviations (bul -> bulevar,
# sv -> svetog, kr -> kralja); these are the ones a prefix can't reach.
TOKEN_ALIASES: dict[str, tuple[str, ...]] = {
    "dr": ("dr", "doktora"),
    "doktora": ("doktora", "dr"),
    "bul": ("bulevar",),
    "bulev": ("bulevar",),
    "blvd": ("bulevar",),
    "bulevard": ("bulevar",),
    "i": ("i", "prvog", "prvi"),
    "prvog": ("prvog", "i"),
    "ii": ("ii", "drugog", "drugi"),
    "drugog": ("drugog", "ii"),
    "iii": ("iii", "treceg", "treci"),
    "treceg": ("treceg", "iii"),
    "jna": ("jna", "jugoslovenske", "narodne", "armije"),
}

# Short names people use for places.
PLACE_ALIASES: dict[str, str] = {
    "bg": "beograd",
    "bgd": "beograd",
    "blgd": "beograd",
    "ns": "novi sad",
    "ni": "nis",
    "kg": "kragujevac",
    "su": "subotica",
    "zr": "zrenjanin",
    "pa": "pancevo",
    "ca": "cacak",
    "ks": "krusevac",
    "kv": "kraljevo",
    "nbgd": "novi beograd",
    "nbg": "novi beograd",
}


# Popular names that differ from the registered name (folded, whole phrase).
STREET_ALIASES: dict[str, str] = {
    "knez mihailova": "kneza mihaila",
    "kneza mihailova": "kneza mihaila",
}

_SUFFIXES = (
    "ovoj", "evoj", "inoj", "skoj", "ova", "eva", "ina", "ska", "ski", "sko", "ove", "eve",
    "ovu", "evu", "ovi", "evi", "ine", "inu", "og", "oj", "om", "a", "e", "i", "u", "o",
)  # fmt: skip


def stem(token: str) -> str:
    """Strip one common Serbian ending, keeping at least 4 letters: 'mihailova' -> 'mihail'.

    Used only as a fallback with prefix matching, so 'mihail*' also finds 'mihaila'.
    """
    if token.isdigit():
        return token
    for suffix in _SUFFIXES:
        if token.endswith(suffix) and len(token) - len(suffix) >= 4:
            return token[: -len(suffix)]
    return token


def expand_place(words: list[str]) -> list[str]:
    out: list[str] = []
    for word in words:
        out.extend(PLACE_ALIASES.get(word, word).split())
    return out
