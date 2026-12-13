"""Pydantic v2 domain models for curated Byzantine mints, periods, emperors, and coins."""

from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field, model_validator

RegionType = Literal[
    "Capital & Anatolia",
    "Balkans & Black Sea",
    "Levant & Egypt",
    "North Africa & Spain",
    "Italy & Sicily",
    "Aegean & Cyprus",
]

AuthorityGroup = Literal[
    "imperial",
    "successor_state",
    "usurper_autonomous",
    "latin_imitative",
]

PeriodStatus = Literal[
    "confirmed",
    "probable",
    "disputed",
    "mobile_emergency",
    "dismissed",
]

MetalCode = Literal["AV", "AR", "AE", "EL", "BI", "PB", "UNKNOWN"]
DatePrecision = Literal["exact", "circa", "decade", "reign"]
EventCategory = Literal[
    "monetary_reform",
    "territorial_gain",
    "territorial_loss",
    "political_shock",
]


class Mint(BaseModel):
    mint_id: str = Field(..., pattern=r"^[a-z0-9_]+$")
    name: str
    ancient_names: list[str] = Field(default_factory=list)
    aliases: list[str] = Field(default_factory=list)
    region: RegionType
    modern_country: str
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    principal: bool = False
    nomisma_uri: str | None = None
    pleiades_uri: str | None = None
    wikidata_qid: str | None = None
    mintmarks: list[str] = Field(default_factory=list)
    notes: str = ""


class MintPeriod(BaseModel):
    period_id: str = Field(..., pattern=r"^[a-z0-9_]+$")
    mint_id: str = Field(..., pattern=r"^[a-z0-9_]+$")
    start_year: int = Field(..., ge=300, le=1500)
    end_year: int = Field(..., ge=300, le=1500)
    date_precision: DatePrecision = "exact"
    authority_group: AuthorityGroup = "imperial"
    authority_label: str = "Byzantine Empire"
    metals: list[MetalCode] = Field(default_factory=list)
    officina_count: int | None = Field(default=None, ge=1, le=20)
    status: PeriodStatus = "confirmed"
    citations: list[str] = Field(default_factory=list)
    notes: str = ""

    @model_validator(mode="after")
    def check_years(self) -> "MintPeriod":
        if self.start_year > self.end_year:
            raise ValueError(
                f"Period {self.period_id}: start_year ({self.start_year}) > end_year ({self.end_year})"
            )
        return self


class Emperor(BaseModel):
    ruler_id: str = Field(..., pattern=r"^[a-z0-9_]+$")
    name: str
    dynasty: str
    reign_start: int = Field(..., ge=300, le=1500)
    reign_end: int = Field(..., ge=300, le=1500)
    authority_group: AuthorityGroup = "imperial"
    nomisma_uri: str | None = None
    notes: str = ""

    @model_validator(mode="after")
    def check_reign(self) -> "Emperor":
        if self.reign_start > self.reign_end:
            raise ValueError(
                f"Emperor {self.ruler_id}: reign_start ({self.reign_start}) > reign_end ({self.reign_end})"
            )
        return self


class HistoricalEvent(BaseModel):
    event_id: str = Field(..., pattern=r"^[a-z0-9_]+$")
    year: int = Field(..., ge=300, le=1500)
    end_year: int | None = Field(default=None, ge=300, le=1500)
    label: str
    category: EventCategory
    description: str = ""

    @model_validator(mode="after")
    def check_end_year(self) -> "HistoricalEvent":
        if self.end_year is not None and self.end_year < self.year:
            raise ValueError(
                f"Event {self.event_id}: end_year ({self.end_year}) < year ({self.year})"
            )
        return self


class CuratedMintsFile(BaseModel):
    mints: list[Mint]


class CuratedPeriodsFile(BaseModel):
    mint_periods: list[MintPeriod]


class CuratedEmperorsFile(BaseModel):
    emperors: list[Emperor]


class CuratedEventsFile(BaseModel):
    historical_events: list[HistoricalEvent]
