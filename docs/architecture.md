# Architecture (S1-06)

How the multi-agent system works: who talks to whom, what each agent takes in and gives back, and why it's built this way.

## 1. The pattern: orchestrator and workers

We use the **orchestrator–worker** pattern (also called *supervisor*). One manager agent receives every request, plans it, hands the pieces to specialists, and checks the result before replying.

| Pattern | How it works | Fit for us |
|---|---|---|
| **Orchestrator–worker** | A manager plans and delegates; workers do one job each | **Chosen.** The owner should talk to one agent, and every output must pass one brand gate. |
| Hand-offs (peer to peer) | Agents pass the conversation to each other directly | Harder to guarantee every output gets a brand check |
| Single agent with many tools | One prompt does everything | Simple, but one giant prompt gets expensive and loses focus as agents grow |
| Pipeline (fixed chain) | A → B → C, always in that order | Too rigid: a research question and a caption need different routes |

Inside the orchestrator, specialists are reached through **tool calling**. Agent Zero sees each specialist as a tool (`content_agent`, `research_agent`, ...) with a typed input schema. The model decides which to call, and our code runs the call. This is the same mechanism as any LLM tool, just with another agent behind it.

**Sprint 1 implementation note (S1-09):** the v0 router asks the model for a `RoutePlan` with structured output (answer, route with ordered steps, or clarify) instead of native tool calls. It's the same decision, but it works identically on Claude and on a local Ollama model, and the whole plan can be checked before anything runs. Native tool calling becomes worth it once specialists run in a loop (call, read the result, decide the next call), in Sprint 2.

## 2. System diagram

```mermaid
flowchart TB
    Owner([Owner]) <--> A0

    subgraph Engine["engine/  (no brand content)"]
        A0["Agent Zero<br/>manager + brand guardian"]
        BC["Brand check<br/>(Agent Zero skill)"]
        CA[Content agent]
        RA[Research agent]
        SA[SEO agent]
        CO[Competitor agent]
        CR[CRM agent]
        LLM["LLM provider layer<br/>Claude · Ollama · Fake"]
        LOG[(Usage log<br/>tokens + cost)]
    end

    subgraph Brand["brands/&lt;BRAND&gt;/  (swappable, git-ignored while public)"]
        K[(knowledge/*.yaml)]
        V[(voice.md +<br/>voice-checklist.yaml)]
        P[(prompts/*.md)]
        M[(lessons / memory<br/>later sprint)]
    end

    A0 -->|task| CA & RA & SA & CO & CR
    CA & RA & SA & CO & CR -->|result| A0
    RA -.->|findings feed| CA
    CO -.->|insights feed| SA
    RA -.->|person context| CR
    A0 --> BC
    BC -->|score + fixes| A0

    A0 & CA & RA & SA & CO & CR & BC --> LLM
    LLM --> LOG
    K & V & P -.->|loaded at start| A0
    K & V -.->|relevant slice| CA & RA & SA & CO & CR
    M -.-> A0
```

**Agent-to-agent links** (the dotted lines between specialists) never go direct. Agent Zero passes one agent's result into the next agent's task as `context`. This keeps one place that sees everything and one place to brand-check.

**Engine/brand separation (from S1-05):** everything in the `Engine` box is generic Python. Everything in the `Brand` box is data, selected with `BRAND=<name>`. Adding a brand means adding a folder, with no code changes.

## 3. Agent Zero's loop

1. **Understand.** Classify the request: a brand question, a task for one specialist, a multi-step task, or out of scope.
2. **Plan.** For multi-step tasks, decide the order (e.g. research → content).
3. **Route.** Call specialists as tools, each with a `Task` (below).
4. **Combine.** Merge the results into one answer.
5. **Brand check.** Score any client-facing text with the brand check. If a *block* rule fails, send it back to the specialist once with the reasons. If it fails again, return it to the owner flagged.
6. **Reply.** Answer the owner, with the brand score and token cost.

Sprint 1 builds steps 1 and 6 for brand questions (S1-07) and step 5 (S1-08). Routing to specialists comes in Sprint 2.

## 4. Agent contracts

| Agent | Purpose | Input | Output | Tools | Model tier (S1-01) |
|---|---|---|---|---|---|
| **Agent Zero** | Talk to the owner, plan, route, guard the brand | Owner message + history | Reply, brand score, token cost | All specialists as tools, brand check | Opus (Haiku during week 1) |
| **Brand check** | Score text for voice and facts | Text, optional purpose | `BrandCheckResult` JSON | Regex rules + LLM judge | Haiku |
| **Content** | Captions, hooks, concepts, platform versions | Idea / subject, platform, archetype (internal) | Drafts with rationale | none | Sonnet |
| **Research** | Profile a person, organisation, brand or topic | Name or topic | Who/what, relevance, connection, next step | Web search | Sonnet |
| **SEO** | Search intent and content briefs | Topic or keyword | Intent, angle, titles, meta, brief | Web search | Haiku |
| **Competitor** | Positioning and digital activity of a house | Competitor or category | Positioning, messaging, patterns, implications | Web search | Sonnet |
| **CRM** | Relationship summaries and next steps | Structured client record (test data only) | Summary, next action, draft message (never sent) | none | Haiku |

## 5. Message format between agents

Every hand-off uses the same two objects, defined with Pydantic so they're validated in code:

```python
class Task(BaseModel):
    task_id: str
    agent: str  # "content", "research", ...
    goal: str  # what to produce, in one sentence
    context: dict  # owner's request, earlier agents' results
    constraints: list[str]  # e.g. "Instagram, under 40 words"
    output_schema: str  # name of the Pydantic model expected back


class Result(BaseModel):
    task_id: str
    agent: str
    status: Literal["ok", "needs_input", "failed"]
    output: dict  # matches output_schema
    open_questions: list[str]  # facts the agent didn't have
    usage: Usage  # tokens + cost of this step
```

Why a fixed shape: the orchestrator can treat every agent the same, results can be logged and replayed in tests, and `open_questions` makes missing knowledge visible instead of invented.

## 6. Sharing context without wasting tokens

- **Stable brand context goes first and is cached.** The brand knowledge and voice are the same on every call, so they sit at the start of the system prompt with prompt caching on (about 90% cheaper on repeat reads with Claude).
- **Specialists get a slice, not everything.** The content agent needs voice and archetypes, and the SEO agent needs positioning and audience. Each agent's config lists the knowledge areas it loads.
- **Results are passed, not conversations.** Agent Zero passes a specialist's `Result.output`, not its whole chat history.
- **Retrieval (RAG) only when needed.** The full Maison knowledge base is about 6–8k tokens, small enough to send whole. Add retrieval once the knowledge (lessons, competitor notes, CRM history) outgrows roughly 50k tokens, or when cost per call matters more. Entries already have ids and are one fact each, so they're ready to be chunks.
- **Memory (later sprint).** Owner corrections become saved "lessons" in `brands/<brand>/lessons/` and are loaded like knowledge.

## 7. Framework decision: hand-rolled on the SDK

| Option | Pros | Cons |
|---|---|---|
| **Plain SDK, our own loop** | You see and understand every step (the learning goal). Minimal dependencies. Easy to swap providers (Claude, local Ollama). | We write the orchestration loop ourselves (about 100 lines). |
| LangGraph | Graph-based state machines, checkpoints | Big abstraction to learn on top of the basics; hides the LLM calls |
| CrewAI | Fast "crew" setup | Opinionated, magic prompts we don't control (risky for strict brand voice) |
| Claude Agent SDK | Full agent harness with built-in tools | Built for coding/file agents; more than we need |
| Claude Managed Agents | Anthropic hosts the loop and sandbox | Beta, billed per session on top of tokens, Claude-only (no free local model in week 1) |

**Decision:** build on the plain Anthropic SDK behind our own small `LLMProvider` interface. It's the best fit for learning, it keeps the free local option for week 1, and the brand rules stay fully under our control. Revisit in Sprint 3: if orchestration grows complex (many parallel steps, retries, long-running jobs), moving to Managed Agents or LangGraph is a contained change, because agents already speak `Task` and `Result`.

## 8. Example request: sequence diagram

"Write an Instagram caption for the Harmony composition."

```mermaid
sequenceDiagram
    actor Owner
    participant A0 as Agent Zero
    participant CA as Content agent
    participant BC as Brand check
    participant LLM as LLM provider
    participant Log as Usage log

    Owner->>A0: "Write an Instagram caption for Harmony"
    A0->>LLM: classify + plan (brand context cached)
    LLM-->>A0: route to content agent
    A0->>CA: Task{goal: caption, context: Harmony archetype + voice,<br/>constraints: Instagram, public language only}
    CA->>LLM: draft 3 captions
    LLM-->>CA: drafts
    CA-->>A0: Result{output: 3 drafts}
    A0->>BC: check each draft
    BC->>BC: regex rules (free)
    BC->>LLM: judge rules (yes/no + reasons)
    LLM-->>BC: rule results
    BC-->>A0: scores, draft 2 fails "no superlatives"
    A0->>CA: revise draft 2 with reasons
    CA-->>A0: revised draft
    A0->>BC: re-check
    BC-->>A0: pass
    A0->>Log: tokens + cost for all steps
    A0-->>Owner: 3 captions, brand scores, cost
```

Note that Agent Zero sends the archetype only as internal guidance. The caption itself uses the public word ("grace"), never the internal aspect name. The brand check enforces this.
