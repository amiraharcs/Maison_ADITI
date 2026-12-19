"""Response shapes for the control panel API.

Why declare them: FastAPI validates every response against its model (a missing or
misspelt field fails loudly in tests instead of silently in the browser), and the models
appear in /openapi.json, so the frontend's contract is written down in one place.

`None` always means "no data yet". The panel shows that as an empty state; it never
fills the gap with a made-up number.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field

from engine.agents.crm import CRM_GOAL, ClientRecord, CRMOutput


class BrandOut(BaseModel):
    id: str
    name: str
    is_demo: bool


class AgentOut(BaseModel):
    name: str
    role: str
    model: str
    status: Literal["ready", "provisional"]
    last_run: str | None  # ISO time of the latest logged call
    cost_month_usd: float | None  # None: no calls logged this month


class UsageSummary(BaseModel):
    """With ?brand=: that brand's numbers. Without: the whole account (the billing tab).
    The limit fields are always account-wide: one monthly limit covers every brand."""

    month_spend_usd: float | None
    budget_usd: float  # the monthly limit (same as limit_usd; kept for the Overview)
    requests: int | None
    brand_check_pass_rate: float | None  # 0..1
    avg_cost_usd: float | None
    limit_usd: float
    warn_at_percent: int
    hard_stop: bool
    percent_used: float | None  # of the limit, by the whole account's spend
    status: Literal["ok", "warning", "stopped"]


class ActivityOut(BaseModel):
    agent: str
    what: str
    time: str


# --- Part 3: knowledge ---
class KnowledgeFileOut(BaseModel):
    file: str
    title: str
    entries: int
    valid: bool
    error: str | None


class DraftIn(BaseModel):
    brand: str
    text: str = Field(min_length=1, max_length=8000)


class DraftOut(BaseModel):
    file: str  # where it would go, e.g. audience.yaml
    entry: dict[str, Any]  # the proposed entry: review it, then save the file with PUT
    valid: bool  # would the file still validate with this entry added?
    errors: list[str]
    saved: Literal[False] = False  # a draft is never saved


# --- Part 3: reports ---
class ReportOut(BaseModel):
    id: str
    title: str
    agent: str
    status: Literal["new", "reviewed"]
    created: str
    cost_usd: float | None


class ReportSection(BaseModel):
    title: str
    items: list[str]


class ReportDetail(ReportOut):
    summary: str
    recommendations: list[str]
    sections: list[ReportSection]
    markdown: str


class ReportPatch(BaseModel):
    status: Literal["new", "reviewed"]


# --- Part 3: clients (PROVISIONAL, like the CRM agent) ---
class ClientOut(ClientRecord):
    last_interaction: date | None


class SuggestIn(BaseModel):
    goal: str = Field(default=CRM_GOAL, min_length=1, max_length=1000)
    today: date | None = None  # pretend today is this day (for fictional test records)


class SuggestOut(CRMOutput):
    """CRMOutput after the agent's code-enforced rules (consent, no asks), plus the check."""

    sent: Literal[False] = False  # drafts only: a person reviews and sends
    brand_score: int | None  # None when there is no draft to check
    brand_passed: bool | None
