"""Config model for the `google_sheets` adapter (`type: google_sheets` in config.yaml).

Re-exported from `legacy2mcp.config`, so `from legacy2mcp.config import ...` keeps working."""

from __future__ import annotations

import re

from pydantic import BaseModel, Field, field_validator

from legacy2mcp.config_base import PositiveFiniteFloat, _resolve_file_from_env

_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_SPREADSHEET_NAME = re.compile(r"[A-Za-z0-9]+(_[A-Za-z0-9]+)*")
_SPREADSHEET_ID = re.compile(r"[A-Za-z0-9_-]+")


class GoogleSpreadsheetSettings(BaseModel):
    """One spreadsheet the adapter may read."""

    model_config = {"extra": "forbid"}

    # Part of every tool name (`<adapter id>_<name>_<sheet>_rows`), so tools keep
    # their names when the list is reordered.
    name: str = Field(min_length=1, max_length=32)
    # The part of the spreadsheet's URL between /d/ and the next slash.
    spreadsheet_id: str
    # The sheets (tabs) to expose. Empty means every sheet.
    sheets: list[str] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def _usable_in_a_tool_name(cls, value: str) -> str:
        if not _SPREADSHEET_NAME.fullmatch(value):
            raise ValueError("name may only use letters, digits and single underscores between them.")
        return value

    @field_validator("spreadsheet_id")
    @classmethod
    def _an_id_not_a_url(cls, value: str) -> str:
        value = value.strip()
        if not _SPREADSHEET_ID.fullmatch(value):
            raise ValueError(
                "spreadsheet_id must be the ID alone: the part of the spreadsheet's URL between /d/ and the next slash."
            )
        return value

    @field_validator("sheets")
    @classmethod
    def _non_blank_sheets(cls, values: list[str]) -> list[str]:
        if any(not v.strip() for v in values):
            raise ValueError("sheets entries must not be blank.")
        if len(set(values)) != len(values):
            raise ValueError("sheets entries must be unique.")
        return values


class GoogleSheetsAdapterSettings(BaseModel):
    """An explicit list of Google Sheets spreadsheets, read-only.

    Each allowlisted sheet becomes a `<id>_<name>_<sheet>_rows` tool; `<id>_describe`
    lists the spreadsheets, their sheets and the columns."""

    # Pydantic repeats a rejected value by default; here it could be a pasted key.
    model_config = {"extra": "forbid", "hide_input_in_errors": True}

    # The name of an environment variable holding the *path* of a service-account key file.
    credentials_env: str
    spreadsheets: list[GoogleSpreadsheetSettings] = Field(min_length=1)
    # How long a sheet that was read is reused before asking Google again. 0 turns caching off.
    cache_seconds: float = Field(default=60.0, ge=0, allow_inf_nan=False)
    max_rows_per_call: int = Field(default=200, gt=0, le=5000)
    # Rows read per sheet; a bigger sheet is cut here and `describe` says so.
    max_rows_loaded: int = Field(default=100_000, gt=0)
    max_response_bytes: int = Field(default=50 * 1024 * 1024, gt=0)
    timeout_seconds: PositiveFiniteFloat = 30.0

    @field_validator("credentials_env")
    @classmethod
    def _an_env_var_name(cls, value: str) -> str:
        if not _ENV_NAME.fullmatch(value):
            raise ValueError(
                "credentials_env must be the name of an environment variable (which holds the path of the key "
                "file), not the path or the key itself."
            )
        return value

    @field_validator("spreadsheets")
    @classmethod
    def _unique_names(cls, values: list[GoogleSpreadsheetSettings]) -> list[GoogleSpreadsheetSettings]:
        names = [v.name.lower() for v in values]
        if len(set(names)) != len(names):
            raise ValueError("each spreadsheet needs its own name (upper and lower case count as the same).")
        return values

    def resolve_credentials_path(self) -> str:
        return _resolve_file_from_env(self.credentials_env, "the Google service-account key")
