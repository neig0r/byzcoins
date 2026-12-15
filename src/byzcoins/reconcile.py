"""Mint and ruler reconciliation utilities for Phase 2+ ingestion pipelines."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass

from byzcoins.seed import normalize_token


@dataclass(frozen=True)
class MintMatch:
    mint_id: str
    mint_name: str
    match_type: str  # nomisma_uri | exact_id | alias | mintmark_contextual | substring
    confidence: float
    period_match: bool | None = None


@dataclass(frozen=True)
class RulerMatch:
    ruler_id: str
    ruler_name: str
    match_type: str  # nomisma_uri | exact_name | alias | substring
    confidence: float


# Common multilingual and historical spelling variants for Byzantine emperors
_RULER_SYNONYMS: dict[str, str] = {
    "anastasius": "anastasius_i",
    "anastasios i": "anastasius_i",
    "anastasius i": "anastasius_i",
    "justinus i": "justin_i",
    "iustinus i": "justin_i",
    "justinianus i": "justinian_i",
    "iustinianus i": "justinian_i",
    "justinian": "justinian_i",
    "justinus ii": "justin_ii",
    "tiberius ii": "tiberius_ii",
    "tiberius constantine": "tiberius_ii",
    "mauricius": "maurice",
    "maurice": "maurice",
    "maurikios": "maurice",
    "mauricius tiberius": "maurice",
    "focas": "phocas",
    "phokas": "phocas",
    "herakleios": "heraclius",
    "heraklios": "heraclius",
    "konstans ii": "constans_ii",
    "constans ii": "constans_ii",
    "konstantin iv": "constantine_iv",
    "constantinus iv": "constantine_iv",
    "konstantinos iv": "constantine_iv",
    "justinian ii": "justinian_ii_1",
    "iustinianus ii": "justinian_ii_1",
    "leontios": "leontius",
    "tiberius iii": "tiberius_iii",
    "tiberios iii": "tiberius_iii",
    "philippikos": "philippicus",
    "anastasios ii": "anastasius_ii",
    "theodosios iii": "theodosius_iii",
    "leon iii": "leo_iii",
    "leo iii": "leo_iii",
    "konstantin v": "constantine_v",
    "konstantinos v": "constantine_v",
    "leon iv": "leo_iv",
    "leo iv": "leo_iv",
    "konstantin vi": "constantine_vi",
    "constantine vi": "constantine_vi",
    "eirene": "irene",
    "nicephorus i": "nikephoros_i",
    "nikephoros i": "nikephoros_i",
    "michael i": "michael_i",
    "leon v": "leo_v",
    "leo v": "leo_v",
    "theophilus": "theophilos",
    "basileios i": "basil_i",
    "basilius i": "basil_i",
    "leon vi": "leo_vi",
    "leo vi": "leo_vi",
    "konstantin vii": "constantine_vii",
    "constantine vii": "constantine_vii",
    "romanus i": "romanos_i",
    "romanos i": "romanos_i",
    "nicephorus ii": "nikephoros_ii",
    "john i": "john_i_tzimiskes",
    "john tzimiskes": "john_i_tzimiskes",
    "ioannes i": "john_i_tzimiskes",
    "johannes i": "john_i_tzimiskes",
    "basil ii": "basil_ii",
    "basileios ii": "basil_ii",
    "basilius ii": "basil_ii",
    "konstantin viii": "constantine_viii",
    "constantinus viii": "constantine_viii",
    "romanus iii": "romanos_iii",
    "konstantin ix": "constantine_ix",
    "constantine ix": "constantine_ix",
    "constantinus ix": "constantine_ix",
    "isaak i": "isaac_i",
    "isaac i": "isaac_i",
    "konstantin x": "constantine_x",
    "constantine x": "constantine_x",
    "constantinus x": "constantine_x",
    "romanus iv": "romanos_iv",
    "michael vii ducas": "michael_vii",
    "michael vii": "michael_vii",
    "nicephorus iii": "nikephoros_iii",
    "alexius i": "alexios_i",
    "alexios i": "alexios_i",
    "john ii": "john_ii",
    "john comnenus": "john_ii",
    "ioannes ii": "john_ii",
    "johannes ii": "john_ii",
    "manuel i": "manuel_i",
    "andronicus i": "andronikos_i",
    "andronikos i": "andronikos_i",
    "isaac ii": "isaac_ii",
    "isaak ii": "isaac_ii",
    "alexius iii": "alexios_iii",
    "alexios iii": "alexios_iii",
    "theodore i": "theodore_i_laskaris",
    "theodorus i": "theodore_i_laskaris",
    "john iii": "john_iii_vatatzes",
    "theodore ii": "theodore_ii_laskaris",
    "theodorus ii": "theodore_ii_laskaris",
    "michael viii": "michael_viii",
    "andronicus ii": "andronikos_ii",
    "andronikos ii": "andronikos_ii",
    "andronicus iii": "andronikos_iii",
    "andronikos iii": "andronikos_iii",
    "john v": "john_v",
    "ioannes v": "john_v",
    "john vi": "john_vi",
    "manuel ii": "manuel_ii",
    "john viii": "john_viii",
    "constantine xi": "constantine_xi",
    "konstantin xi": "constantine_xi",
    "constantinus vii": "constantine_vii",
    "constantinus vii porphyrogenitus": "constantine_vii",
    "konstantin vii porphyrogennetos": "constantine_vii",
    "heraklonas": "heraklonas",
    "heraclonas": "heraklonas",
    "heraclius constantine": "constantine_iii",
    "herakalios constantine": "constantine_iii",
    "constantine iii": "constantine_iii",
    "artabasdos": "artabasdos",
    "artabasdus": "artabasdos",
    "alexander": "alexander",
    "alexandros": "alexander",
    "zoe porphyrogenita": "zoe_porphyrogenita",
    "zoe": "zoe_porphyrogenita",
    "michael vi": "michael_vi",
    "michael vi bringas": "michael_vi",
    "michael vi stratiotikos": "michael_vi",
    "eudokia makrembolitissa": "eudokia_makrembolitissa",
    "eudocia makrembolitissa": "eudokia_makrembolitissa",
    "eudocia macrembolitissa": "eudokia_makrembolitissa",
    "isaac komnenos of cyprus": "isaac_komnenos_cyprus",
    "issac komnenos of cyprus": "isaac_komnenos_cyprus",
    "isaac of cyprus": "isaac_komnenos_cyprus",
    "isaac usurper in cyprus": "isaac_komnenos_cyprus",
    "theodore komnenos doukas": "theodore_komnenos_doukas",
    "theodore komnenos ducas": "theodore_komnenos_doukas",
    "theodore comnenus ducas": "theodore_komnenos_doukas",
    "theodoros komnenos doukas": "theodore_komnenos_doukas",
    "alexios ii of trebizond": "alexios_ii_trebizond",
    "alexius ii of trebizond": "alexios_ii_trebizond",
    "manuel iii of trebizond": "manuel_iii_trebizond",
    "manuel iii comnenus": "manuel_iii_trebizond",
    "manuel iii komnenos": "manuel_iii_trebizond",
    "manuel iii megas komnenos": "manuel_iii_trebizond",
    "alexios iv of trebizond": "alexios_iv_trebizond",
    "alexius iv of trebizond": "alexios_iv_trebizond",
    "alexios iv of": "alexios_iv_trebizond",
    "alexius ix": "alexios_iv_trebizond",
    "basil megas komnenos": "basil_trebizond",
    "latin rulers of constantinople": "latin_rulers",
    "latin rulers": "latin_rulers",
    "latin emperors": "latin_rulers",
    "latin empire": "latin_rulers",
    "latin imitative": "latin_rulers",
    "lateinisches kaiserreich": "latin_rulers",
    "theodore i comnenus lascaris": "theodore_i_laskaris",
    "john iii ducas called vatatzes": "john_iii_vatatzes",
    "john iii ducas vatatzes": "john_iii_vatatzes",
    "constantine xi dragases": "constantine_xi",
    "theodore mankaphas": "theodore_mankaphas",
    "theodore mancaphas": "theodore_mankaphas",
    "theodor von thessaloniki": "theodore_komnenos_doukas",
    "theodorus angelus comnenus ducas": "theodore_komnenos_doukas",
    "manuel komnenos doukas": "manuel_komnenos_doukas",
    "manuel comnenus ducas": "manuel_komnenos_doukas",
    "manuel doukas": "manuel_komnenos_doukas",
    "john komnenos doukas": "john_komnenos_doukas",
    "john comnenus ducas": "john_komnenos_doukas",
    "michael ii komnenos doukas": "michael_ii_epiros",
    "michael ii comnenus ducas": "michael_ii_epiros",
    "john i axouchos": "john_i_trebizond",
    "john i of trebizond": "john_i_trebizond",
    "manuel i of trebizond": "manuel_i_trebizond",
    "manuel i grand komnenos": "manuel_i_trebizond",
    "john ii of trebizond": "john_ii_trebizond",
    "john ii grand komnenos": "john_ii_trebizond",
    "alexius ii comnenus": "alexios_ii_trebizond",
    "alexios ii komnenos": "alexios_ii_trebizond",
    "basil of trebizond": "basil_trebizond",
    "alexios iii of trebizond": "alexios_iii_trebizond",
    "alexius iii of trebizond": "alexios_iii_trebizond",
    "anonymous follis": "anonymous_folles",
    "anonymous folles": "anonymous_folles",
}


def resolve_mint(
    conn: sqlite3.Connection,
    query: str,
    *,
    year: int | None = None,
) -> MintMatch | None:
    """Resolve a raw museum/dealer mint string, exergue mark, or Nomisma URI to a canonical mint_id."""
    cleaned = query.strip().strip("\"'")
    if not cleaned:
        return None

    # 1. Nomisma URI exact match
    if "nomisma.org/id/" in cleaned.lower():
        slug = cleaned.rstrip("/").split("/")[-1].lower()
        row = conn.execute(
            "SELECT mint_id, name FROM mints WHERE lower(nomisma_uri) LIKE ?",
            (f"%/{slug}",),
        ).fetchone()
        if row:
            return MintMatch(
                mint_id=row["mint_id"],
                mint_name=row["name"],
                match_type="nomisma_uri",
                confidence=1.0,
                period_match=_check_year_active(conn, row["mint_id"], year),
            )

    norm = normalize_token(cleaned)

    # 2. Exact mint_id match
    row = conn.execute(
        "SELECT mint_id, name FROM mints WHERE mint_id = ?", (norm.replace(" ", "_"),)
    ).fetchone()
    if row:
        return MintMatch(
            mint_id=row["mint_id"],
            mint_name=row["name"],
            match_type="exact_id",
            confidence=1.0,
            period_match=_check_year_active(conn, row["mint_id"], year),
        )

    # 3. Exact alias / mintmark table lookup
    row = conn.execute(
        """
        SELECT a.mint_id, a.alias_type, m.name
        FROM mint_aliases a
        JOIN mints m ON m.mint_id = a.mint_id
        WHERE a.alias = ?
        """,
        (norm,),
    ).fetchone()
    if row:
        return MintMatch(
            mint_id=row["mint_id"],
            mint_name=row["name"],
            match_type=f"alias:{row['alias_type']}",
            confidence=0.98 if row["alias_type"] != "mintmark" else 0.92,
            period_match=_check_year_active(conn, row["mint_id"], year),
        )

    # 4. Contextual mintmark match (handles single-letter marks like 'S', 'T', 'P', 'X')
    mint_rows = conn.execute(
        "SELECT mint_id, name, principal, mintmarks_json FROM mints"
    ).fetchall()
    mark_candidates: list[tuple[int, int, str, str]] = []
    for mr in mint_rows:
        marks = [normalize_token(mk) for mk in json.loads(mr["mintmarks_json"])]
        if norm in marks:
            active = _check_year_active(conn, mr["mint_id"], year)
            score = (2 if active else 0) + (1 if mr["principal"] else 0)
            mark_candidates.append((score, 1 if active else 0, mr["mint_id"], mr["name"]))
    if mark_candidates:
        mark_candidates.sort(reverse=True)
        _, active_flag, mid, mname = mark_candidates[0]
        return MintMatch(
            mint_id=mid,
            mint_name=mname,
            match_type="mintmark_contextual",
            confidence=0.88 if active_flag else 0.70,
            period_match=bool(active_flag) if year is not None else None,
        )

    # 5. Substring token match against longer aliases (e.g., "Mint of Constantinople, officina A")
    alias_rows = conn.execute(
        """
        SELECT a.alias, a.mint_id, a.alias_type, m.name, m.principal
        FROM mint_aliases a
        JOIN mints m ON m.mint_id = a.mint_id
        WHERE length(a.alias) >= 4
        ORDER BY length(a.alias) DESC, m.principal DESC
        """
    ).fetchall()
    for ar in alias_rows:
        if ar["alias"] in norm:
            return MintMatch(
                mint_id=ar["mint_id"],
                mint_name=ar["name"],
                match_type="substring",
                confidence=0.80,
                period_match=_check_year_active(conn, ar["mint_id"], year),
            )

    return None


def resolve_ruler(
    conn: sqlite3.Connection,
    query: str,
    *,
    nomisma_uri: str | None = None,
    year: int | None = None,
) -> RulerMatch | None:
    """Resolve a raw ruler name or Nomisma URI to a canonical emperor ruler_id."""
    # 1. Nomisma URI exact match (disambiguating split reigns like Justinian II by year)
    if nomisma_uri and "nomisma.org/id/" in nomisma_uri.lower():
        slug = nomisma_uri.rstrip("/").split("/")[-1].lower()
        rows = conn.execute(
            "SELECT ruler_id, name, reign_start, reign_end FROM emperors WHERE lower(nomisma_uri) LIKE ?",
            (f"%/{slug}",),
        ).fetchall()
        if rows:
            chosen = _pick_by_year(rows, year)
            return RulerMatch(
                ruler_id=chosen["ruler_id"],
                ruler_name=chosen["name"],
                match_type="nomisma_uri",
                confidence=1.0,
            )

    cleaned = query.strip()
    if not cleaned:
        return None
    # Strip trailing parenthetical dates like 'Constans II (641-668)' or 'Byzanz: Constans II.'
    cleaned = re.sub(r"^byzanz\s*:\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\([^)]*\)", "", cleaned).replace("-", " ").strip().rstrip(".")
    norm = normalize_token(cleaned)
    if not norm:
        return None

    # 1b. Contextual anonymous folles (Classes A–N, c. 970–1092 CE) & Justin II's co-depicted empress Sophia
    if norm == "anonymous" and (year is None or 960 <= year <= 1105):
        row = conn.execute(
            "SELECT ruler_id, name FROM emperors WHERE ruler_id = 'anonymous_folles'"
        ).fetchone()
        if row:
            return RulerMatch(
                ruler_id=row["ruler_id"],
                ruler_name=row["name"],
                match_type="alias",
                confidence=0.95,
            )
    if norm == "sophia" and year is not None and 565 <= year <= 578:
        row = conn.execute(
            "SELECT ruler_id, name FROM emperors WHERE ruler_id = 'justin_ii'"
        ).fetchone()
        if row:
            return RulerMatch(
                ruler_id=row["ruler_id"],
                ruler_name=row["name"],
                match_type="alias",
                confidence=0.90,
            )

    def _disambiguate_rid(rid: str) -> str:
        if year is None:
            return rid
        if rid == "justinian_ii_1" and year >= 705:
            return "justinian_ii_2"
        if rid == "isaac_i" and year >= 1180:
            return "isaac_komnenos_cyprus"
        if rid == "manuel_i" and year >= 1230:
            return "manuel_i_trebizond"
        if rid == "john_ii" and year >= 1270:
            return "john_ii_trebizond"
        if rid == "alexios_iii" and year >= 1340:
            return "alexios_iii_trebizond"
        return rid

    # 2. Exact match against emperors.name
    all_emperors = conn.execute(
        "SELECT ruler_id, name, reign_start, reign_end FROM emperors"
    ).fetchall()
    for row in all_emperors:
        if normalize_token(row["name"]) == norm:
            rid = _disambiguate_rid(row["ruler_id"])
            if rid != row["ruler_id"]:
                drow = conn.execute(
                    "SELECT ruler_id, name FROM emperors WHERE ruler_id = ?", (rid,)
                ).fetchone()
                if drow:
                    return RulerMatch(
                        ruler_id=drow["ruler_id"],
                        ruler_name=drow["name"],
                        match_type="exact_name",
                        confidence=0.98,
                    )
            return RulerMatch(
                ruler_id=row["ruler_id"],
                ruler_name=row["name"],
                match_type="exact_name",
                confidence=0.98,
            )

    # 3. Direct synonym lookup (handles German/Greek/Latin forms + split reigns / Trebizond homonyms)

    if norm in _RULER_SYNONYMS:
        rid = _disambiguate_rid(_RULER_SYNONYMS[norm])
        row = conn.execute(
            "SELECT ruler_id, name FROM emperors WHERE ruler_id = ?", (rid,)
        ).fetchone()
        if row:
            return RulerMatch(
                ruler_id=row["ruler_id"],
                ruler_name=row["name"],
                match_type="alias",
                confidence=0.95,
            )

    # 4. Longest synonym/name substring match (e.g., "Heraclius with Heraclius Constantine")
    candidates: list[tuple[int, str]] = []
    for syn, rid in _RULER_SYNONYMS.items():
        if re.search(rf"\b{re.escape(syn)}\b", norm):
            candidates.append((len(syn), _disambiguate_rid(rid)))
    for row in all_emperors:
        r_norm = normalize_token(row["name"])
        if len(r_norm) >= 5 and re.search(rf"\b{re.escape(r_norm)}\b", norm):
            candidates.append((len(r_norm), _disambiguate_rid(row["ruler_id"])))

    if candidates:
        candidates.sort(reverse=True)
        best_rid = candidates[0][1]
        row = conn.execute(
            "SELECT ruler_id, name FROM emperors WHERE ruler_id = ?", (best_rid,)
        ).fetchone()
        if row:
            return RulerMatch(
                ruler_id=row["ruler_id"],
                ruler_name=row["name"],
                match_type="substring",
                confidence=0.85,
            )

    return None


def _pick_by_year(rows: list[sqlite3.Row], year: int | None) -> sqlite3.Row:
    if len(rows) == 1 or year is None:
        return rows[0]
    for r in rows:
        if r["reign_start"] <= year <= r["reign_end"]:
            return r
    return min(rows, key=lambda r: min(abs(year - r["reign_start"]), abs(year - r["reign_end"])))


def _check_year_active(
    conn: sqlite3.Connection, mint_id: str, year: int | None
) -> bool | None:
    if year is None:
        return None
    hit = conn.execute(
        """
        SELECT 1 FROM mint_periods
        WHERE mint_id = ? AND status != 'dismissed'
          AND start_year <= ? AND end_year >= ?
        LIMIT 1
        """,
        (mint_id, year, year),
    ).fetchone()
    return hit is not None
