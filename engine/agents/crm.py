"""The CRM / relationship agent: one client record in, a suggested next step and a draft out.

PROVISIONAL (S3-01): the record format and the privacy rules wait for the owner's answers.
It is built and tested with fictional profiles only.

Privacy by design, enforced in code rather than requested in a prompt:
- Pseudonymisation: the client's name is replaced by a placeholder before anything is sent
  to the model, and put back only in the local output. The model provider never sees it.
- Consent: a channel the client has not consented to is removed from the output, whatever
  the model suggests. With no consent at all there is no channel and no draft.
- No asks: a draft that asks for a review, referral, testimonial or tag is revised once,
  and dropped if it still asks.
- Drafts only: nothing here can send a message. A person reads and sends it.
- Logs: logs/usage.jsonl only ever receives token counts, never record content.
"""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

from engine.agents.base import LLMAgent
from engine.agents.brand_check import BrandChecker, BrandCheckResult
from engine.brand import Brand
from engine.contracts import Result, Task
from engine.llm import LLMProvider

Channel = Literal["email", "phone", "post", "messaging"]
NAME_TOKEN = "[CLIENT]"
CRM_GOAL = "Suggest the next step in this relationship, with a draft if appropriate."
NO_CONSENT = "No contact: this client has not consented to any contact channel."

# Requests the agent must never make, whatever the brand. (Brand-specific wording rules live
# in the brand's voice checklist; this is a relationship rule that holds for every brand.)
ASKS = re.compile(
    r"(?i)\b(reviews?|testimonials?|referr\w*|refer (a|your) friends?|recommend us|"
    r"tag us|rate us|leave (us )?feedback|spread the word)\b"
)


# --- the record (provisional: the owner decides the real format) ---
class Interaction(BaseModel):
    date: date
    kind: Literal["enquiry", "introduction", "meeting", "delivery", "after_note", "reply", "other"]
    note: str = ""


class ClientRecord(BaseModel):
    client_id: str
    name: str
    preferred_contact: Channel | None = None
    consent: list[Channel] = Field(default_factory=list)  # channels the client agreed to
    scent_history: list[str] = Field(default_factory=list)
    sensitivities: list[str] = Field(default_factory=list)
    edition: str | None = None  # e.g. the set they received, if any
    interactions: list[Interaction] = Field(default_factory=list)
    notes: str = ""

    def for_model(self) -> dict:
        """The record as the model sees it: the name replaced, everything else kept."""
        data = json.loads(self.model_dump_json())
        data["name"] = NAME_TOKEN
        replace = re.compile(re.escape(self.name), re.IGNORECASE) if self.name else None
        if replace:
            data["notes"] = replace.sub(NAME_TOKEN, data["notes"])
            for i in data["interactions"]:
                i["note"] = replace.sub(NAME_TOKEN, i["note"])
        return data


def load_record(path: Path) -> ClientRecord:
    return ClientRecord(**yaml.safe_load(path.read_text()))


# Where a brand's records live, searched in order. PROVISIONAL: real records will need an
# agreed, private store (owner questions 21-24); until then only the fictional test data.
RECORD_DIRS = ("clients", "test-data/clients")
CLIENT_ID = re.compile(r"\b[A-Z]{1,3}\d{3,}\b")


def find_record(brand_path: Path, *texts: str) -> ClientRecord | None:
    """Find a record by a client id (e.g. C001) mentioned in a request: lets Agent Zero's
    loop say "follow up with C001" without handling the record itself."""
    wanted = {m for t in texts for m in CLIENT_ID.findall(t or "")}
    if not wanted:
        return None
    for folder in RECORD_DIRS:
        for path in sorted((brand_path / folder).glob("*.yaml")):
            data = yaml.safe_load(path.read_text()) or {}
            if data.get("client_id") in wanted:
                return ClientRecord(**data)
    return None


# --- what the model returns (structured output) ---
class CRMOutput(BaseModel):
    summary: str = Field(description="The relationship so far, in two or three sentences")
    context: str = Field(description="What matters for the next step: history, preferences")
    next_action: str = Field(description="One suggested next action")
    timing: str = Field(description="When, e.g. 'in about two weeks', with the reason")
    channel: Channel | Literal["none"] = Field(description="Only a consented channel, or none")
    draft_message: str = Field(description="The draft, using [CLIENT] for the name; empty if none")
    cautions: list[str] = Field(description="Sensitivities or risks the owner should know")


class Redraft(BaseModel):
    draft_message: str


class CRMAgent(LLMAgent):
    name = "crm"
    # How the brand relates to its clients (audience) and how it presents itself.
    knowledge_areas = ("audience", "positioning")

    def __init__(
        self,
        brand: Brand,
        provider: LLMProvider,
        checker: BrandChecker | None = None,
        use_llm_check: bool = True,
    ):
        super().__init__(brand, provider)
        self.checker = checker or BrandChecker(brand, provider)
        self.use_llm_check = use_llm_check

    def _message(self, record: ClientRecord, goal: str, today: date) -> str:
        allowed = ", ".join(record.consent) or "none: do not suggest any contact or draft"
        return (
            f"<today>\n{today.isoformat()}\n</today>\n\n"
            f"<goal>\n{goal}\n</goal>\n\n"
            f"<consented_channels>\n{allowed}\n</consented_channels>\n\n"
            f"<client_record>\n{json.dumps(record.for_model(), indent=2)}\n</client_record>"
        )

    def _problems(self, text: str) -> tuple[list[str], BrandCheckResult]:
        check = self.checker.check(text, use_llm=self.use_llm_check)
        if check.llm_used and self.checker.last_usage:
            self.usages.append(self.checker.last_usage)
        problems = [f"{r.id} {r.name}: {r.reason}" for r in check.rules if not r.passed]
        problems += [f"unsupported fact: {f}" for f in check.fact_issues]
        if m := ASKS.search(text):
            problems.append(f'asks the client for something ("{m.group(0)}"): never do this')
        return problems, check

    def run(self, task: Task) -> Result:
        self.usages = []
        raw = task.context.get("client_record") or find_record(
            self.brand.path,
            task.goal,
            str(task.context.get("notes", "")),
            str(task.context.get("request", "")),
        )
        if not raw:
            return Result(
                task_id=task.task_id,
                agent="crm",
                status="needs_input",
                output={"text": "Which client? Give a client id (e.g. C001) or a record."},
                open_questions=["Which client (id) should I use?"],
            )
        record = raw if isinstance(raw, ClientRecord) else ClientRecord.model_validate(raw)
        today = task.context.get("today") or date.today()
        if isinstance(today, str):
            today = date.fromisoformat(today)

        out = self.ask_json(self._message(record, task.goal, today), CRMOutput, max_tokens=2000)
        cautions = list(out.cautions)

        # Consent, enforced in code.
        channel: str | None = None if out.channel == "none" else out.channel
        if channel and channel not in record.consent:
            cautions.append(f"Removed the suggested channel '{channel}': no consent for it.")
            channel = None
        draft = out.draft_message.strip()
        next_action = out.next_action
        if not record.consent:
            channel, draft, next_action = None, "", NO_CONSENT
        elif channel is None and draft:
            channel = (
                record.preferred_contact if record.preferred_contact in record.consent else None
            )
            if channel is None:
                channel = record.consent[0]
        if record.preferred_contact and record.preferred_contact not in record.consent:
            cautions.append(
                f"The preferred contact '{record.preferred_contact}' has no consent recorded."
            )

        # Brand check + the no-asks rule, with one revision.
        check = None
        if draft:
            problems, check = self._problems(draft)
            if problems:
                redraft = self.ask_json(self._revision(draft, problems), Redraft, max_tokens=1500)
                new_problems, new_check = self._problems(redraft.draft_message)
                if len(new_problems) < len(problems):
                    draft, problems, check = redraft.draft_message.strip(), new_problems, new_check
            if any("asks the client" in p for p in problems):
                cautions.append("The draft asked the client for something and was removed.")
                draft, check = "", None

        message = draft.replace(NAME_TOKEN, record.name)  # the name returns only here, locally
        output = {
            "summary": out.summary,
            "context": out.context,
            "next_action": next_action,
            "timing": out.timing if draft else "",
            "channel": channel if draft else None,
            "draft_message": message,
            "cautions": cautions,
            "sent": False,  # drafts only: a person reviews and sends
        }
        output["text"] = render(output)
        # None tells the orchestrator there is nothing client-facing to check (no draft).
        output["brand_check"] = check.model_dump() if check is not None else None
        return Result(
            task_id=task.task_id, agent="crm", status="ok", output=output, usages=list(self.usages)
        )

    @staticmethod
    def _revision(draft: str, problems: list[str]) -> str:
        listed = "\n".join(f"- {p}" for p in problems)
        return (
            "A draft you wrote failed review. Rewrite it so every problem below is fixed. Keep "
            f"its purpose and warmth, keep {NAME_TOKEN} for the name, add no new facts.\n\n"
            f"<draft>\n{draft}\n</draft>\n\n<problems>\n{listed}\n</problems>"
        )


def render(o: dict) -> str:
    lines = [o["summary"], "", f"Context: {o['context']}", f"Next action: {o['next_action']}"]
    if o["draft_message"]:
        lines += [
            f"Timing: {o['timing']}",
            f"Channel: {o['channel']}",
            "",
            "DRAFT (not sent, for you to review):",
            o["draft_message"],
        ]
    lines += [f"Caution: {c}" for c in o["cautions"]]
    return "\n".join(lines)
