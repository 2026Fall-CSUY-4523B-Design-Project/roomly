"""DTOs for Listing Administration (UC-2, R-2.3, R-2.4)."""

import datetime as dt
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from pydantic import Field, StrictBool

from roomly.dto.base import DTO
from roomly.dto.listing import ListingCardDTO, ListingSummaryDTO, ListingValues
from roomly.entity import ListingSource

if TYPE_CHECKING:
    from roomly.service.ingestion_service import IngestionRun

SourceKind = Literal["feed", "url", "manual"]


class CreateSourceRequest(DTO):
    name: str = Field(min_length=1, max_length=80)
    kind: SourceKind = "feed"
    enabled: StrictBool = True
    is_synthetic: StrictBool = True
    config: dict[str, Any] = Field(default_factory=dict)


class UpdateSourceRequest(DTO):
    """Only the fields present are changed."""

    name: str | None = Field(default=None, min_length=1, max_length=80)
    enabled: StrictBool | None = None
    config: dict[str, Any] | None = None


class SourceDTO(DTO):
    id: UUID
    name: str
    kind: str
    enabled: bool
    is_synthetic: bool
    config: dict[str, Any]
    last_run_at: dt.datetime | None
    last_error: str | None
    created_at: dt.datetime

    @classmethod
    def from_entity(cls, s: ListingSource) -> SourceDTO:
        return cls(id=s.id, name=s.name, kind=s.kind, enabled=s.enabled, is_synthetic=s.is_synthetic,
                   config=s.config, last_run_at=s.last_run_at, last_error=s.last_error, created_at=s.created_at)


class DuplicateSideDTO(DTO):
    record_id: UUID
    original_url: str | None
    collected_at: dt.datetime
    listing: ListingSummaryDTO | None
    listing_status: str | None


class DuplicateDTO(DTO):
    """A pair of records that may describe the same unit, waiting for (or after) review."""

    id: UUID
    confidence: float
    status: str
    created_at: dt.datetime
    reviewed_at: dt.datetime | None
    a: DuplicateSideDTO
    b: DuplicateSideDTO


# The listings tab's filters: "pending" is a listing waiting for an administrator (under_review).
ListingState = Literal["pending", "searchable", "excluded", "removed", "all"]


class EditListingRequest(ListingValues):
    """An administrator's correction: the listing's values become exactly these (left out = Unknown)."""


class AdminListingDTO(DTO):
    """One listing in the administrator's list, with what stands between it and search."""

    listing: ListingCardDTO
    submitted_by: list[str]          # who typed it in, for a user's submission
    queued_duplicates: int           # pairs waiting in duplicate review; approve those there first
    scope_problems: list[str]        # why it cannot be searchable as it stands (R-2.1)


class ResolveReportRequest(DTO):
    status: Literal["resolved", "dismissed"]


class IngestionRunDTO(DTO):
    """The outcome of one ingestion run of one source (UC-2). ``error`` is set when the fetch failed,
    in which case no listing changed. Counts: created (searchable), excluded (stored, out of search
    scope), held (queued for duplicate review), merged (into a confirmed duplicate), updated,
    unchanged, removed (the source reports it inactive or, in a complete fetch, no longer lists it),
    restored, skipped and failed. ``complete`` is False when the adapter stopped before reading
    everything the source lists: listings it did not return were kept, not removed."""

    source_id: UUID
    source_name: str
    started_at: dt.datetime
    fetched: int
    complete: bool = True
    created: int = 0
    excluded: int = 0
    held: int = 0
    merged: int = 0
    updated: int = 0
    unchanged: int = 0
    removed: int = 0
    restored: int = 0
    skipped: int = 0
    failed: int = 0
    error: str | None = None

    @classmethod
    def from_run(cls, run: IngestionRun) -> IngestionRunDTO:
        return cls(source_id=run.source_id, source_name=run.source_name, started_at=run.started_at,
                   fetched=run.fetched, complete=run.complete, error=run.error, **dict(run.counts))
