"""Numismatic field parsers: metals, metrology, die axis, dates, and catalog references."""

from __future__ import annotations

import re
from dataclasses import dataclass

from byzcoins.seed import normalize_token

# Mapping from Nomisma URI slugs or raw text tokens to canonical MetalCode.
_METAL_MAP: dict[str, str] = {
    "av": "AV",
    "gold": "AV",
    "au": "AV",
    "or": "AV",
    "oro": "AV",
    "ar": "AR",
    "silver": "AR",
    "silber": "AR",
    "ag": "AR",
    "argent": "AR",
    "argento": "AR",
    "ae": "AE",
    "æ": "AE",
    "bronze": "AE",
    "copper": "AE",
    "kupfer": "AE",
    "cu": "AE",
    "brass": "AE",
    "orichalcum": "AE",
    "cuivre": "AE",
    "rame": "AE",
    "el": "EL",
    "electrum": "EL",
    "elektron": "EL",
    "bi": "BI",
    "billon": "BI",
    "potin": "BI",
    "pb": "PB",
    "lead": "PB",
    "blei": "PB",
    "plomb": "PB",
}


def normalize_metal(raw_metal: str | None, nomisma_uri: str | None = None) -> str | None:
    """Normalize a Nomisma material URI or multilingual metal string to AV/AR/AE/EL/BI/PB."""
    if nomisma_uri:
        slug = nomisma_uri.rstrip("/").split("/")[-1].lower()
        if slug in _METAL_MAP:
            return _METAL_MAP[slug]
    if not raw_metal:
        return None
    norm = normalize_token(raw_metal)
    if norm in _METAL_MAP:
        return _METAL_MAP[norm]
    for token in re.split(r"[\s,;/()+-]+", norm):
        if token in _METAL_MAP:
            return _METAL_MAP[token]
    return "UNKNOWN"


def parse_float_measure(raw: str | float | int | None) -> float | None:
    """Parse numeric weights/diameters like '4.48 g', '21,5 mm', or 3.07."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    cleaned = str(raw).strip().replace(",", ".")
    m = re.search(r"(-?\d+(?:\.\d+)?)", cleaned)
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


def parse_die_axis_deg(raw: str | int | float | None) -> int | None:
    """Convert clock-hour die axis ('6', '6 h', '12') or degrees ('180°') into 0..359 degrees."""
    if raw is None:
        return None
    text = str(raw).strip().lower()
    if not text:
        return None
    # Explicit degree notation
    deg_match = re.search(r"(\d+)\s*(?:°|deg)", text)
    if deg_match:
        return int(deg_match.group(1)) % 360
    # Clock hours (1..12) — standard in MANTIS (<axis>6</axis>) and IKMK ('6 h')
    num_match = re.search(r"(\d+)", text)
    if not num_match:
        return None
    val = int(num_match.group(1))
    if 1 <= val <= 12:
        return (val % 12) * 30
    if 0 <= val <= 360:
        return val % 360
    return None


def parse_year_int(raw: str | int | None) -> int | None:
    """Parse standardDate or year text like '0610', '641', 'c. 582', '-0450' into integer year."""
    if raw is None:
        return None
    if isinstance(raw, int):
        return raw
    text = str(raw).strip()
    if not text:
        return None
    m = re.search(r"(-?\d{1,4})", text)
    if not m:
        return None
    try:
        return int(m.group(1))
    except ValueError:
        return None


@dataclass(frozen=True)
class ParsedCatalogRef:
    catalog: str
    reference_no: str
    raw_citation: str


# Patterns for extracting Byzantine standard numismatic catalog citations from structured or prose refs.
_CATALOG_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "DOC",
        re.compile(
            r"(?:DOC|Dumbarton\s+Oaks\s+Collection(?:\s+and\s+in\s+the\s+Whittemore\s+Collection)?)"
            r"[\s.,:;]*([IVX]+(?:[-/]\d+)?\s*(?:\(\d{4}\))?\s*(?:\d+\s*)?(?:Nr\.|No\.|p\.|pl\.)?\s*[A-Za-z0-9./-]+(?:\s+[a-z0-9]{1,3})?)",
            re.IGNORECASE,
        ),
    ),
    (
        "DOC",
        re.compile(r"\bDOC[\s.:#-]*([A-Za-z0-9./-]+)", re.IGNORECASE),
    ),
    (
        "SB",
        re.compile(
            r"(?:\bSBCV|\bSB|\bSear(?:\s*,?\s*Byzantine\s+coins\s+and\s+their\s+values[^;.]*)?)"
            r"[\s.,:;²()0-9]*?(?:Nr\.|No\.|#|\s)(\d{1,4}[A-Za-z]?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "MIB",
        re.compile(
            r"(?:\bMIBEC|\bMIBE|\bMIB|Moneta\s+Imperii\s+Byzantini)"
            r"[\s.,:;]*([IVX]*(?:\s*\(\d{4}\))?\s*(?:Nr\.|No\.|#)?\s*[A-Za-z]?\d+[A-Za-z0-9./-]*)",
            re.IGNORECASE,
        ),
    ),
    (
        "BMC",
        re.compile(r"\b(?:BMC|BMC\s*Byz)[\s.,:#-]*([IVX]*\s*(?:Nr\.|No\.)?\s*\d+[A-Za-z0-9./-]*)", re.IGNORECASE),
    ),
    (
        "BN",
        re.compile(r"\b(?:BN|BN\s*Byz|Morrisson)[\s.,:#-]*([IVX]*\s*(?:Nr\.|No\.)?\s*\d+[A-Za-z0-9./-]*)", re.IGNORECASE),
    ),
    (
        "CLBC",
        re.compile(r"\bCLBC[\s.,:#-]*([A-Za-z0-9./-]+)", re.IGNORECASE),
    ),
    (
        "Bates",
        re.compile(r"\bBates[\s.,:#-]*(\d+[A-Za-z0-9./-]*)", re.IGNORECASE),
    ),
    (
        "Ratto",
        re.compile(r"\bRatto[\s.,:#-]*(\d+[A-Za-z0-9./-]*)", re.IGNORECASE),
    ),
]


def extract_catalog_refs(texts: list[str]) -> list[ParsedCatalogRef]:
    """Extract normalized (catalog, reference_no) citations from structured refs or prose literature."""
    results: list[ParsedCatalogRef] = []
    seen: set[tuple[str, str]] = set()

    for raw in texts:
        if not raw or not raw.strip():
            continue
        # Split long bibliographies on semicolons while keeping raw clause
        clauses = [c.strip() for c in re.split(r"[;\n]+", raw) if c.strip()]
        for clause in clauses:
            matched_in_clause = False
            for cat, pat in _CATALOG_PATTERNS:
                for m in pat.finditer(clause):
                    ref_no = " ".join(m.group(1).strip().rstrip(".,").split())
                    if not ref_no:
                        continue
                    key = (cat, ref_no)
                    if key not in seen:
                        seen.add(key)
                        results.append(
                            ParsedCatalogRef(
                                catalog=cat,
                                reference_no=ref_no,
                                raw_citation=clause[:240],
                            )
                        )
                        matched_in_clause = True
                if matched_in_clause and cat == "DOC":
                    # Avoid double-matching the same DOC string with the fallback DOC regex
                    break
    return results


# Canonical Byzantine officina letters (1..10: A, B, Γ, Δ, Ε, S, Z, H, Θ, I)
_OFFICINA_MAP: dict[str, str] = {
    "a": "A",
    "α": "A",
    "alpha": "A",
    "1": "A",
    "b": "B",
    "β": "B",
    "beta": "B",
    "2": "B",
    "g": "Γ",
    "γ": "Γ",
    "gamma": "Γ",
    "3": "Γ",
    "d": "Δ",
    "δ": "Δ",
    "delta": "Δ",
    "4": "Δ",
    "e": "Ε",
    "ε": "Ε",
    "epsilon": "Ε",
    "5": "Ε",
    "s": "S",
    "ς": "S",
    "ϛ": "S",
    "stigma": "S",
    "6": "S",
    "z": "Z",
    "ζ": "Z",
    "zeta": "Z",
    "7": "Z",
    "h": "H",
    "η": "H",
    "eta": "H",
    "8": "H",
    "th": "Θ",
    "θ": "Θ",
    "theta": "Θ",
    "9": "Θ",
    "i": "I",
    "ι": "I",
    "iota": "I",
    "10": "I",
}

_OFF_PROSE_RE = re.compile(
    r"\b(?:officina|off\.?)\s*(alpha|beta|gamma|delta|epsilon|stigma|zeta|eta|theta|iota|[A-EHIISZΑΒΓΔΕΖΗΘΙϛ]|10|[1-9])\b",
    re.IGNORECASE,
)
_OFF_MANTIS_PREFIX_RE = re.compile(
    r"(?:^|[;\s])(alpha|beta|gamma|delta|epsilon|stigma|zeta|eta|theta|iota|[ABΓΔΕSZHΘI])\s*:\s*(?:CON|NIK|KYZ|THEUP|ANT|TES|CAR|ALE|RAV|ROM|CAT|SYR|SEL|ISA|SEIISU|CH)",
    re.IGNORECASE,
)
_OFF_EXERGUE_SUFFIX_RE = re.compile(
    r"\b(?:CON|NIKO|NIK|KYZ|THEUP|THEUPO|ANT|TES|CAR|ALE)([ABΓΔΕSZHΘI])\b"
)
_OFF_REV_LEGEND_RE = re.compile(
    r"\bVICTORIA\s+AVG[GVU]{1,3}\s+(alpha|beta|gamma|delta|epsilon|stigma|zeta|eta|theta|iota|[ABΓΔΕSZHΘI])(?:\s|$)",
    re.IGNORECASE,
)


def extract_officina(
    mintmark_raw: str | None = None,
    reverse_legend: str | None = None,
    prose: str | None = None,
) -> str | None:
    """Extract canonical Byzantine officina letter (A, B, Γ, Δ, Ε, S, Z, H, Θ, I) if present."""
    for text in (prose, mintmark_raw):
        if not text:
            continue
        if m := _OFF_PROSE_RE.search(text):
            if canon := _OFFICINA_MAP.get(m.group(1).lower()):
                return canon

    if mintmark_raw:
        if m := _OFF_MANTIS_PREFIX_RE.search(mintmark_raw):
            if canon := _OFFICINA_MAP.get(m.group(1).lower()):
                return canon
        if m := _OFF_EXERGUE_SUFFIX_RE.search(mintmark_raw):
            if canon := _OFFICINA_MAP.get(m.group(1).lower()):
                return canon

    if reverse_legend:
        if m := _OFF_REV_LEGEND_RE.search(reverse_legend):
            if canon := _OFFICINA_MAP.get(m.group(1).lower()):
                return canon

    return None

