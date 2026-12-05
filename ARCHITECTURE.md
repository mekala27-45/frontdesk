# Architecture

Frontdesk schedules appointments for a fictional clinic. Raw inbound text is never placed in database rows, logs, model prompts, or calendar events. Conversation state is an allowlisted logistics frame. Patient names are a fixed demo alias.

```mermaid
flowchart LR
  Meta[Meta webhook] --> Signature[Raw-byte HMAC]
  Simulator[Browser simulator] --> Session[Signed demo identity]
  Signature --> Engine[Shared ingestion and conversation engine]
  Session --> Engine
  Engine --> Safety[Emergency and scope override]
  Safety --> Tools[Typed tools and caller scope]
  Tools --> Postgres[(Postgres)]
  Postgres --> Outbox[Durable outbound work]
  Outbox --> Delivery[Meta or DevTransport]
  Postgres --> Calendar[Idempotent calendar reconciliation]
  Cron[Signed scheduled request] --> Reminders[Due query and unique attempts]
  Reminders --> Postgres
```

## Same engine after authentication

The browser constructs the same entry/change/message JSON shape as Meta. Both routes call the same process and ingest functions. The simulator has its own HMAC identity token and can only use its assigned synthetic recipient. It cannot impersonate an arbitrary caller or change the target clinic. Simulator delivery always uses DevTransport even when a real Meta token exists.

The API uses async routes for reading webhook bodies and offloads transactional processing to a thread pool. SQLModel sessions are short-lived and never shared between threads. Every inbound event reloads its conversation from Postgres.

## Model Context Protocol boundary

The Model Context Protocol server is a second transport over the existing typed tool dispatch. It does not contain a second booking engine. The host process binds one clinic, owner, and conversation principal from environment variables before the server starts. Tool schemas contain no identity fields. Extra identity fields in a call cannot replace the bound principal.

Read tools `check_availability` and `get_my_bookings` are exposed by default. Resources expose the scoped clinic catalog and caller bookings as application loaded context. A booking resource template resolves only bookings owned by the bound principal in the bound clinic. The `plan_booking` prompt is a user invoked template that directs catalog read, availability check, slot choice, idempotency key use, and confirmation through the write tool. Write tools `book_slot`, `reschedule_booking`, and `cancel_booking` require host opt in through `FRONTDESK_MCP_ENABLE_WRITES=1`. A resolver validates scope and asks the user to confirm through elicitation before the tool body runs. Decline and cancel outcomes make no booking change. Results are structured summaries built from scoped slot and booking rows. Cross-tenant identifiers return a generic scope denial.

Each write carries a caller supplied idempotency key scoped to clinic, owner, conversation, and tool. The server stores a hash of the canonical arguments, never the raw argument set, in a `ToolInvocation` audit row. A matching retry returns the stored booking result without a second effect. Key reuse with different arguments fails. The booking mutation, calendar job, and audit row commit together. On Postgres, a transaction scoped advisory lock serializes retries with the same scoped key before the stored result check. A unique constraint remains the durable backstop, and a losing request re-reads the stored result.

The demo uses fictional in-memory SQLite data to prove protocol and scope behavior without credentials. It does not prove Postgres locking. Production-shaped local runs use the same server entry point against Postgres.

## Transactions and overlap

A transaction-level advisory lock serializes a clinic/caller conversation, including first creation. The message identifier has a unique constraint. Tools, conversation state, incoming audit row and outgoing work commit together.

Slot claims lock the provider before the slot with SKIP LOCKED. The provider lock protects overlapping rows for different service types; a slot-level lock alone would not. A partial unique booking index adds a database backstop. Rescheduling locks affected providers in sorted order, updates both slots, and moves the booking in one transaction. Cancellation locks the booking and provider before freeing its slot.

Strict scope checks cover clinic, conversation and owner inside tools. Calendar, reminder and outbox workers deliberately enumerate clinics, then scope each resource lookup. Ops access uses a shared demo operator token.

## Time

Business hours are local, stored timestamps are aware UTC. Slot generation converts opening and closing boundaries to UTC, then advances in actual elapsed time. Repeated fall hours have different UTC identities. The customer service window is a half-open interval: the closing instant requires a template. Inbound delivery timestamps do not extend the session to receipt time.

## External effects

Outbox work is committed before dispatch. A worker claims pending work with a row lock, writes sending, then calls the transport. A timeout becomes unknown and is never automatically retried. A crash while sending leaves sending for review. This is at-most-once automatic send attempts, not a false promise of exactly-once external delivery.

Google events use the booking UUID without hyphens as their stable ID. Insert conflicts become updates; repeated deletes tolerate missing events. Calendar jobs are independently retryable and never roll back a committed booking.

Reminder requests sign timestamp plus nonce. The timestamp has a bounded acceptance period and the nonce is unique in Postgres. Concurrent reminder queries are serialized, and each booking/threshold pair has a unique attempt row. Reminders always use a template.

## Optional model

The offline policy is the default. Optional LiteLLM planning only receives a closed set of logistics intent labels. It cannot receive raw input or invent tool arguments. It selects a grounded intent; the deterministic policy still drives tools and confirmations. A conservative token-cost reservation is checked before each request. API reservations persist in Postgres across restarts. No live model call was measured.

## Evidence

Tests use Postgres via testcontainers. A synthetic relational snapshot preserves the audit tables behind the measured record. Importing evidence uses conflict-aware inserts and never removes existing rows. The claim renderer queries Postgres, verifies archived scenario replays against actual message rows, computes summary tables and re-renders entire documents. Empty or incomplete evidence fails closed.

The local browser walkthrough is a recording of this system using DevTransport. It is not a recording of WhatsApp on a real device.

## Public review without a live backend

The Pages build is a static evidence explorer. Its public JSON is rendered only after the database claim gate checks the archived source rows and independently rescores the scenarios. A snapshot digest identifies the exact relational evidence behind the page. The public exporter excludes operational tables, clinic/conversation identifiers and recipient fields from tool arguments.

The explorer offers search, category filters, stepped audit replay, expected-versus-observed calls, and links from design decisions to implementation and tests. It does not execute a second booking engine or make live API calls. The normal local build retains the original API-backed simulator and operations console. This separation makes recruiter review reliable without inventing a live integration claim.
