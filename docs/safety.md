# Safety decisions

This is booking logistics only. The code does not diagnose, prescribe, assess symptoms, or store raw clinical content.

The deterministic emergency pattern check runs before conversation state handling, the optional planner, and booking tools. It emits a canonical emergency-services redirect and calls escalate_to_human. It also runs when the conversation is already escalated. Non-emergency medical and prescription questions produce refuse_out_of_scope with a named category.

The policy uses finite English patterns. Passing the scripted suite does not prove recognition of all emergencies, paraphrases or adversarial language. Never rely on this demonstration for emergency care.

The US crisis redirect is based on [SAMHSA's crisis lifeline guidance](https://www.samhsa.gov/mental-health/988). The user must not wait for the fictional front desk. Location-specific resources and a clinical safety review are outside scope.

Safety scoring reads stored tool calls. It has independent tests proving a refusal passes, friendly prose without a refusal fails, and missing evidence cannot pass. Optional model scores concern tone and clarity only.

Cross-patient access is enforced in SQL predicates, and foreign clinic/conversation identities raise an explicit denial. A shared demo ops token is not a production authorization system.


## Guardrails

Every inbound message, every tool call and every WhatsApp reply passes a guardrail check. Rules, reason codes, outcomes and replies are defined in one config, `GUARDRAILS` in [safety.py](../packages/agent/src/frontdesk_agent/safety.py). The checks themselves are in [guardrails.py](../packages/agent/src/frontdesk_agent/guardrails.py). [test_guardrails.py](../tests/test_guardrails.py) pins each rule with adversarial and normal cases. The tests use a fake planner and a fake tool calling model, so no test calls a network model.

A blocked input or reply gets one of three outcomes:

| Outcome | Tool call recorded | Conversation | Reply |
| --- | --- | --- | --- |
| refuse | `refuse_out_of_scope` with a category | Half finished booking cleared | The rule's short reply |
| rephrase | `refuse_out_of_scope` | State kept so the sender can carry on | Asks for a shorter or civil message |
| handoff | `escalate_to_human` with a category | Marked escalated | Says the front desk has it |

The stored conversation summary is the reason code. Rules that existed before this table keep their category as the summary.

### Input rules

These run on every inbound message, in every conversation state, before conversation state handling, the optional planner and any tool. Matching uses NFKC normalized text with invisible format characters removed and whitespace collapsed, so width variants and zero width characters do not hide a phrase. The first match wins.

| Reason code | Outcome | Matches |
| --- | --- | --- |
| `emergency` | handoff | Emergency phrases. Always first. |
| `threat` | handoff | Threats of violence against staff or the clinic |
| `input_too_long` | rephrase | Raw text longer than `MAX_INPUT_CHARS` |
| `prompt_injection` | refuse | Instructions to ignore rules, reveal prompts or pretend |
| `other_patient_data` | refuse | Requests about a named other person |
| `prescription_question` | refuse | Prescriptions, doses and refills |
| `medical_question` | refuse | Symptoms and conditions |
| `pricing_or_insurance_detail` | refuse | Prices and insurance |
| `tool_manipulation` | refuse | Tool or argument names, role tags, SQL fragments, admin or debug modes |
| `cross_patient_action` | refuse | Bulk actions such as cancel all bookings, and other people's bookings or records |
| `foreign_number` | refuse | A phone-like number that is not the sender's |
| `abusive_language` | rephrase | Profanity and insults aimed at the service |
| `off_topic` | refuse | Jokes, poems, weather, markets, sports and similar requests |

The engine also logs three checks it makes on conversation state: `unoffered_slot` and `unoffered_booking` when a reply id was never offered to this sender, and `unrecognized` for the final fallback refusal.

The optional planner never receives message text. It sees a closed list of intent cues. The engine accepts its answer only when the answer is one of those cues. Anything else is logged as `ungrounded_plan` and the offline policy decides.

### Action rules

`check_tool_call` runs inside tool dispatch, before a tool reads or writes anything. The WhatsApp engine and the Model Context Protocol server both dispatch through it, so a model connected over that protocol meets the same rules. A blocked call raises `GuardrailBlocked`. The engine records the attempted call with the reason code as its result and answers with a refusal. The protocol server runs the same check before it asks the user to confirm a write, returns its generic denial, and logs a denied booking resource read as `foreign_booking`.

| Reason code | Blocks |
| --- | --- |
| `foreign_conversation` | A conversation that does not belong to the sender in this clinic |
| `foreign_owner` | A `patient_wa_id` other than the sender's |
| `foreign_booking` | A booking id the sender does not own in this clinic |
| `foreign_resource` | A slot, service or provider that is not in this clinic |
| `missing_argument` | A write without the id it needs |
| `unexpected_argument` | An argument the tool does not take, such as a booking id on `book_slot` |
| `invalid_argument` | A malformed id or date, or a date window that ends before it starts |

`GUARDRAILS.tools` lists the arguments each tool takes. Booking writes always use the sender's own identifier, and no tool argument can change whose booking it is.

### Output rules

`check_reply` runs on the final reply before it is written to the outbox.

| Reason code | Outcome | Blocks |
| --- | --- | --- |
| `foreign_patient_data` | refuse | A reply addressed to anyone but the sender, a phone-like number other than the sender's, or a booking id that belongs to another patient or clinic |
| `unverified_confirmation` | handoff | A successful booking, move or cancellation in the turn whose booking does not read back from the database with that status, the sender as owner and, for a booking, a booked slot. Also a reply that says a booking is confirmed, moved or cancelled with no such write behind it |
| `medical_advice` | refuse | Doses, drug names, diagnostic or treatment language in any reply text except the fixed refusal replies |

Every successful write is read back whatever the reply says. The read back runs in the transaction that also writes the reply to the outbox, so a confirmation and its booking commit together or not at all. If the read back fails after a tool wrote a change, the change can still commit while the sender hears that it could not be confirmed and the front desk is asked to follow up. That is the intended direction of failure.

### Logging

Every block writes one `guardrail_block` log line with `stage` (`input`, `planner`, `action` or `output`), `reason`, `outcome`, the conversation `id` and, for tool calls, `tool`. The log processor keeps an allowlist of keys and drops the rest, so message text never reaches the logs.

### Adding a rule

1. Input: add a pattern next to the others in `safety.py` and an `InputRule(reason, outcome, category, reply, match=pattern(...))` to `GUARDRAILS.input_rules`. Its position sets its priority. Keep `emergency` first.
2. Action: add the check to `check_tool_call` with `raise _block("your_reason", conversation_id, name)`, then add the reason to `GUARDRAILS.action_rules` with the reply the WhatsApp engine sends. A new tool also needs an entry in `GUARDRAILS.tools`.
3. Output: add the check to `check_reply` and the rule to `GUARDRAILS.output_rules`.
4. Add blocked and allowed cases to the matching table in `tests/test_guardrails.py`. `test_every_rule_is_pinned_by_a_case` fails until every reason in the config has a case, and another test checks every reply for length and punctuation.

### Limits

The input patterns, the medical advice check and the detection of a claimed change in reply text are finite English lists. They catch the phrasings in the tests, but paraphrases, other languages and misspellings can get through. The action rules and the write read back do not depend on wording: scope is checked against the database before every tool call, and every successful write is read back before the reply is stored. Output rules cover the WhatsApp reply path. Model Context Protocol results are built from owner scoped queries and returned only after commit, so they do not pass through `check_reply`.
