# Search: Serbian normalisation and ranking

## One normaliser for build and query

`normalize.py` is applied to names at build time (the `norm` shadow columns and the FTS index)
and to queries at run time. As a result `КРАЉА ПЕТРА`, `KRALjA PETRA` and `kralja petra`
produce the same tokens.

1. NFC, then lowercase.
2. Cyrillic → Serbian Latin (љ→lj, њ→nj, џ→dž, ђ→đ …). This also fixes mixed scripts and
   Cyrillic look-alikes such as the А in `5А`.
3. Fold to bald Latin: č/ć→c, š→s, ž→z, đ→dj, dž→dz, plus other Latin diacritics such as
   Hungarian ő. FTS5's `remove_diacritics` does not fold đ, so the normaliser does.
4. Split on anything that is not a letter or digit.
5. House numbers: `5 a`, `5-a`, `5А` → `5a`; `2Ђ` → `2dj`; `12/3` is kept; `b.b.` / `ББ` → `bb`.

Any change here must bump `NORMALIZER_VERSION`.

Why a shadow column **and** FTS5 **and** bm25:

- FTS5 cannot transliterate or fold đ, so the text must be normalised before indexing. The
  `norm` column holds that text.
- FTS5 indexes it for any-order and prefix token matching.
- bm25 is FTS5's ranking function.

## Query → result

```
"Кнез Михаилова 5, Београд"
  parse   street [knez, mihailova] · number 5 · place [beograd]
  FTS5    stage 1: street:(knez* AND mihailova* | alias kneza* AND mihaila*) AND place:(beograd*)
  rerank  bm25 + exact-name, place, leading-word and missing-word adjustments
  number  address(street_rowid, number_norm='5')
  result  Kneza Mihaila 5, Beograd (Stari Grad) · match normalised
```

**Parsing.**
- Text after a comma is the place.
- Without commas, the house number is the last number-like token that has street words
  before it, and anything after it is the place. "27. marta 20 beograd" →
  street `27 marta`, number `20`, place `beograd`.
- `ul.` and `ulica` are dropped.
- Place aliases are expanded: bg → beograd, ns → novi sad, ni → nis, kg → kragujevac, and a few more.

**Candidate stages.** The search tries these stages in order and stops at the first that
returns any rows. The place filter is kept as long as possible, because the same street names
exist in many towns:

1. Street words as prefixes, with token aliases (`dr`/`doktora`, `i`/`prvog`, `bul`/`bulevar`)
   and phrase aliases for popular names (`knez mihailova` → `kneza mihaila`), plus the place.
2. Stemmed street words (`mihailova` → `mihail*`) + place.
3. For names of 3 or more words: the same with one non-numeric word missing + place
   (`kralja petra prvog` → `kralja petra`).
4. Stages 1 and 2 without the place. When this happens, a caveat says the place did not match.

Each stage takes up to 200 streets, ordered by bm25 (street column weight 10, place columns 2)
with ties broken by settlement size.

**Re-ranking.** Lower is better:
- −20 when the name equals the query, −15 when it is equal with the spaces removed, −5 when it
  contains all query words.
- −2 per leading query word matched in order.
- +6 per query word the name lacks; +1 if that word is an ordinal often omitted ("prvog", "I").
- With a place: −8 for a settlement match (−2 more if it starts with it), −6 for a
  municipality match.
- Without a place: bigger cities first (−1.5 × log10 of the city's address count).
- −10 when the house number exists on the street.

**Match level.**
- `exact`: the query's Latin words with diacritics equal the registered name.
- `normalised`: equal after folding or aliasing.
- `fuzzy`: matched any other way, house number found.
- `street_only`: street found, number not.

## Measured on the full database (2026-11-28 data)

The test took 2,000 random registered addresses and turned each into a query:

| Query form | Top 1 correct | In top 5 |
| --- | --- | --- |
| `Name Number, Town` (Latin) | 99.7% | 100% |
| `Име Број, Место` (Cyrillic) | 99.7% | 100% |
| `name number` (no town) | 53% | 71% |

Without a town, the street name is often shared by many places: there are 50 Nemanjina
streets. The response then carries a caveat asking for the town.

Latency over 1,000 random queries: p50 0.7 ms, p95 6 ms (target 300 ms).

## Known limits

- No typo tolerance beyond prefixes and stems: "mihajlova" does not find "mihailova". A
  trigram index can be added later behind a schema bump.
- Popular names that differ from registered names need entries in `STREET_ALIASES`.
- Renamed streets are not found under their old names, because the register has no history.
