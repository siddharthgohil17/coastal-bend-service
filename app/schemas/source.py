"""Validation for records coming from the Northstar export and the claims feed."""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

RiskLevel = Literal["Low", "Moderate", "High", "Very High"]
Outcome = Literal["reached", "voicemail", "no_answer", "wrong_number"]


class ContactPrefsIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    phone: bool | None = None
    sms: bool | None = None
    do_not_contact: bool | None = None


class MemberIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    member_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9\-]{2,63}$")
    first_name: str | None = None
    last_name: str | None = None
    sex: str | None = None
    birth_year: int | None = Field(default=None, ge=1890, le=2030)
    preferred_language: str | None = None
    phone: str | None = None
    care_manager: str | None = None
    risk_level: RiskLevel | None = None
    open_gaps: list[str] = Field(default_factory=list)
    last_contact_at: datetime | None = None
    last_contact_outcome: Outcome | None = None
    contact_prefs: ContactPrefsIn | None = None
    deceased_date: date | None = None
    # Not in today's export; used as the event time when a source provides it.
    updated_at: datetime | None = None


class MembersPageIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    snapshot_date: date
    page: int | None = None
    data: list[dict]


class ClaimIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    member_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9\-]{2,63}$")
    code: str = Field(min_length=1, max_length=30)
    service_date: date
    received_date: date | None = None
    note: str | None = None
