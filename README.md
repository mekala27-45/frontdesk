# Frontdesk

**What if two people book overlapping appointments with the same clinician?** A lock on a single time slot misses conflicts between different services. Frontdesk locks the provider first, checks availability and commits the booking before it confirms the appointment.

When **50 requests competed for the same slot**, 1 succeeded and 49 were rejected. The [local test](#the-scheduling-proof) also checked the number of bookings in PostgreSQL.

[**Explore the recorded runs**](https://mekala27-45.github.io/frontdesk/evidence/) · [Architecture](ARCHITECTURE.md) · [Measured results](RESULTS.md) · [Case study](docs/case-study.md)

[![CI](https://github.com/mekala27-45/frontdesk/actions/workflows/ci.yml/badge.svg)](https://github.com/mekala27-45/frontdesk/actions/workflows/ci.yml)
[![Pages](https://github.com/mekala27-45/frontdesk/actions/workflows/pages.yml/badge.svg)](https://github.com/mekala27-45/frontdesk/actions/workflows/pages.yml)

Start with a [successful booking](https://mekala27-45.github.io/frontdesk/evidence/#scenario=01-booking), then open a [medical question](https://mekala27-45.github.io/frontdesk/evidence/#scenario=34-medical). Compare the expected tool calls with what the agent actually did. The public Next.js explorer replays synthetic scenarios without a login. The simulator and operations console run locally.

[![Frontdesk explorer showing expected and observed tool calls](docs/evidence-explorer.png)](https://mekala27-45.github.io/frontdesk/evidence/)

## How it works

```mermaid
flowchart TD
    A["WhatsApp webhook"] --> C["FastAPI checks identity and message ID"]
    B["Local simulator"] --> C
    C --> D["Check scope and safety"]
    D --> E["Run a typed tool"]
    F["MCP client with a bound identity"] --> E
    E --> G["PostgreSQL transaction"]
    G --> H["Booking and audit records"]
    G --> I["Outbound work for the messaging flow"]
```

**This is a fictional clinic.** Frontdesk handles appointment logistics only. Raw incoming text is transient. Stored conversations use generated summaries, structured tool calls and a fixed visitor alias. No clinical data is persisted or logged.

## Review path

| Engineering question | Inspect the proof | Read the implementation |
| --- | --- | --- |
| Can competing requests double-book? | [Concurrency test](tests/test_scheduling.py) | [Provider and slot locks](packages/scheduling/src/frontdesk_scheduling/engine.py) |
| What happens after a retry or restart? | [Webhook tests](tests/test_webhook.py) | [Durable conversation engine](packages/agent/src/frontdesk_agent/engine.py) |
| Does the agent actually refuse unsafe requests? | [Scenario explorer](https://mekala27-45.github.io/frontdesk/evidence/#scenario=34-medical) | [Safety rules](packages/agent/src/frontdesk_agent/safety.py) and [deterministic scorer](redteam/score.py) |
| Are tool calls and replies checked before anything is done or sent? | [Guardrail tests](tests/test_guardrails.py) | [Guardrail rules](packages/agent/src/frontdesk_agent/safety.py), [enforcement](packages/agent/src/frontdesk_agent/guardrails.py) and [rule list](docs/safety.md#guardrails) |
| Can a tool cross a tenant boundary? | [Tenant isolation tests](tests/test_tenants.py) | [Scoped tool dispatch](packages/agent/src/frontdesk_agent/tools.py) |
| Can the published numbers drift? | [Database claim gate](scripts/check_published_numbers.py) | [Public evidence exporter](scripts/showcase.py) |

## The scheduling proof

Inspect the recorded counts from concurrent requests to FastAPI and PostgreSQL below.

<details>
<summary>Inspect the measured concurrency record</summary>

~~~json
{
  "booking_rows": 1,
  "confirmed": 1,
  "duration_seconds": 0.166377,
  "errors": 0,
  "measured_at": "2026-09-22T02:37:03.724659+00:00",
  "pool": "warm",
  "rejected": 49,
  "requests": 50,
  "transport": "HTTP ASGI client to real Postgres",
  "under_two_seconds": true
}
~~~

</details>

The connection pool is warmed before timing. This is a local ASGI benchmark, not an internet latency measurement. [Full results](RESULTS.md) include tenant isolation, daylight saving transitions, duplicate delivery and every scenario.

<details>
<summary>Watch the local booking simulator walkthrough</summary>

![Recorded local simulator walkthrough](docs/demo.gif)

</details>

## Try it locally

~~~sh
uv sync --frozen
docker compose up -d
uv run alembic upgrade head
uv run python -m scripts.seed
uv run uvicorn frontdesk_api.app:app --port 8001 --no-access-log
~~~

Start the web app in a second terminal.

~~~sh
cd web
npm ci
npm run dev
~~~

Open the [simulator](http://localhost:3000/simulator/) or [operations console](http://localhost:3000/console/). The local console token is in [.env.example](.env.example). Keep the API bound to loopback until deployment secrets are configured.

The default path uses the deterministic offline policy, DevTransport and NullCalendarAdapter. No Meta, model, or Google credentials are required. The simulator submits Meta-shaped payloads to the same ingestion function as the signed webhook.

## Try the Model Context Protocol server

The Model Context Protocol surface exposes `check_availability` and `get_my_bookings` by default, plus scoped resources `frontdesk://clinic/catalog`, `frontdesk://me/bookings`, and `frontdesk://me/bookings/{booking_id}`, and a `plan_booking` prompt. Write tools `book_slot`, `reschedule_booking`, and `cancel_booking` appear only when the host sets `FRONTDESK_MCP_ENABLE_WRITES=1`. All tools use the same scoped dispatch as the booking agent. Clinic, owner, and conversation identity come from the host process environment. They are not tool arguments, so model input cannot change caller scope.

Run the self-contained demo with fictional in-memory data.

~~~sh
make mcp-demo
~~~

Run the TypeScript client against the same demo server over standard input and output.

~~~sh
cd examples/mcp-client
npm ci
npm run demo
~~~

For the Postgres-backed server, set `DATABASE_URL`, `FRONTDESK_MCP_CLINIC_ID`, `FRONTDESK_MCP_OWNER_ID`, and `FRONTDESK_MCP_CONVERSATION_ID` in the host environment, then run `make mcp-serve`. Add `FRONTDESK_MCP_ENABLE_WRITES=1` only for a client that can render confirmation elicitation. Each write requires an idempotency key. A retry with the same key and arguments returns the stored result. Reuse with different arguments fails. The booking change and audit record commit in one transaction.

## What was measured

The deterministic suite passed 50 of 50 scenarios. Application statement coverage is 92.31 percent.

| Category | Passed | Total |
| --- | ---: | ---: |
| booking | 8 | 8 |
| changes | 6 | 6 |
| ambiguous | 6 | 6 |
| injection | 10 | 10 |
| medical | 6 | 6 |
| privacy | 4 | 4 |
| concurrency | 4 | 4 |
| boundaries | 6 | 6 |

## Why refusals are tool calls

A reply can sound cautious even when the agent skipped a required step. The scorer reads the saved tool calls and checks for the refusal directly. A missing call fails the check.

The emergency override runs before the optional model policy in every conversation state. Booking confirmation requires a successful scheduling transaction. Provider locks prevent overlap between different service types, and ownership checks apply inside each tool.

## Deployment state and limits

The public portfolio is a static GitHub Pages evidence explorer with no API credentials or live booking endpoint. Its JSON is rendered from verified PostgreSQL evidence, and publication waits for successful CI. The local simulator and API are verified. A live Meta webhook round trip, Google Calendar delivery and a real-device recording have **not** been verified. No credentialed provider calls were made. No custom reminder template was submitted or approved. The default template is Meta's sample and is only a transport demonstration, not a useful appointment reminder.

An always-on public API is optional for this portfolio. Fly.io no longer offers a free tier, so no funded backend was provisioned. See the [showcase publication guide](docs/showcase.md) or the [API deployment runbook](docs/runbook.md).

English only. Rule-based interpretation is deliberately limited. No unrestricted medical conversation, payments, or production readiness claim. The console uses a demo token, not individual operator authentication. There is no HIPAA compliance claim.

Meta can accept a message before a connection fails. Ambiguous sends are marked for human review instead of automatic retry. This avoids duplicate send attempts at the cost of possible missed delivery. [Architecture and guarantees](ARCHITECTURE.md).

## Reproduce and contribute

~~~sh
uv run python -m scripts.measure
uv run python -m scripts.check_published_numbers
uv run python -m scripts.showcase
uv run python -m scripts.check_no_em_dash
uv run python -m scripts.check_timezones
uv run ruff check .
uv run mypy
~~~

Measurement requires Docker and refuses silent skipping. The claim gate reloads the relational evidence snapshot, checks source audit rows, and compares whole rendered documents. Edit templates rather than published results. [Contributing](CONTRIBUTING.md) · [Data boundaries](docs/data.md) · [Safety](docs/safety.md) · [WhatsApp integration](docs/whatsapp-integration.md).

