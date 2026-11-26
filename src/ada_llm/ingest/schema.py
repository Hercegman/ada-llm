"""The catalogue CSV schema: one row per title, the contract every tenant file must meet.

Schema validation means each row is checked against these types and rules before it
is stored. A bad row is rejected with a precise reason instead of polluting the data
that retrieval and the model later rely on.
"""

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

GENRE_SEPARATOR = "|"


class CatalogueRow(BaseModel):
    """One title in a tenant catalogue. Field order is the CSV column order."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    source_id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=500)
    kind: Literal["movie", "series"]
    genres: list[str] = Field(default_factory=list)
    description: str = Field(min_length=1)
    language: str | None = None
    release_year: int | None = Field(default=None, ge=1870, le=2100)
    runtime_min: int | None = Field(default=None, ge=1, le=1000)
    provider: str | None = None
    package: str = Field(min_length=1, max_length=64)
    available_from: date
    available_to: date | None = None
    source_url: str = Field(pattern=r"^https?://\S+$")

    @field_validator(
        "language", "release_year", "runtime_min", "provider", "available_to", mode="before"
    )
    @classmethod
    def _empty_is_missing(cls, value: Any) -> Any:
        """CSV has no null: an empty cell in an optional column means "not set"."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("genres", mode="before")
    @classmethod
    def _split_genres(cls, value: Any) -> Any:
        if isinstance(value, str):
            return [part.strip() for part in value.split(GENRE_SEPARATOR) if part.strip()]
        return value

    @model_validator(mode="after")
    def _window_is_ordered(self) -> "CatalogueRow":
        if self.available_to is not None and self.available_to < self.available_from:
            raise ValueError("available_to is before available_from")
        return self

    def to_csv_row(self) -> dict[str, str]:
        """Serialize to CSV cells. Reading the result back gives an equal row."""
        cells: dict[str, str] = {}
        for name in CSV_COLUMNS:
            value = getattr(self, name)
            if value is None:
                cells[name] = ""
            elif isinstance(value, list):
                cells[name] = GENRE_SEPARATOR.join(value)
            elif isinstance(value, date):
                cells[name] = value.isoformat()
            else:
                cells[name] = str(value)
        return cells


CSV_COLUMNS: tuple[str, ...] = tuple(CatalogueRow.model_fields)
