"""The two review switches both clients share, `review-settings.json` (ADR-0172).

The App writes the file and this service reads it on every request. A switch the user never touched
is absent: `auto_depth` then follows the seat table's picker and `prefer_different_family` is on.
A broken file is an error for reviews alone, never a reason to fall back to those defaults.
"""

from __future__ import annotations

from pydantic import Field

from agentnave.members import (
    MemberFileError,
    _read_app_file,  # pyright: ignore[reportPrivateUsage]
)
from agentnave.orchestration_roles import ReviewSettingsStatus, StrictModel
from agentnave.seats import read_seats

REVIEW_SETTINGS_FILE = "review-settings.json"


class ReviewSettingsFile(StrictModel):
    version: int = Field(ge=1, le=1)
    # null is refused as the App refuses it; model_fields_set tells an absent switch apart.
    auto_depth: bool = False
    prefer_different_family: bool = True


def _read() -> ReviewSettingsFile:
    return _read_app_file(
        REVIEW_SETTINGS_FILE, ReviewSettingsFile, MemberFileError
    ) or ReviewSettingsFile(version=1)


def auto_depth() -> bool:
    """Whether the decision model judges review depth, whoever picks ordinary seats."""
    saved = _read()
    if "auto_depth" in saved.model_fields_set:
        return saved.auto_depth
    return read_seats().picker == "decision"


def safe_auto_depth() -> bool:
    """For tool discovery: off when a file cannot be read; list_members reports why."""
    try:
        return auto_depth()
    except MemberFileError:
        return False


def prefer_different_family() -> bool:
    """Whether reviewers of another model family than the implementers' go first."""
    return _read().prefer_different_family


def review_settings_status() -> ReviewSettingsStatus:
    """Both switches as they apply now; one that cannot be told is absent beside the error."""
    status = ReviewSettingsStatus()
    try:
        status.prefer_different_family = prefer_different_family()
        status.auto_depth = auto_depth()
    except MemberFileError as exc:
        status.error = str(exc)
    return status
