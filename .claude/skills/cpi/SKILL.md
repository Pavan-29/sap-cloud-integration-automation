---
name: cpi
description: Create, deploy, and monitor SAP Cloud Integration (CPI) artifacts from natural-language requirements, using the cpi_automation toolkit in this repo. Use when the user describes an integration requirement ("when X happens, do Y, call Z"), asks to create/build/deploy an integration flow or iFlow, asks about CPI monitoring / message processing logs / failed messages / "last 24 hours", asks about certificate expiry or keystore entries, or wants the status of a deployed artifact.
---

# SAP Cloud Integration (CPI) automation

This skill drives `cpi_automation/`, a deterministic Python toolkit that
talks directly to SAP Cloud Integration's OData v2 Integration Content
API. **You never write `.iflw` XML by hand and never generate it inline
in a message.** Your job is: turn a requirement into a spec YAML, run
the toolkit, read what the tenant says back, and fix the spec if it
rejects it. The XML generation itself is code, not you — that's what
makes the output reproducible and reviewable instead of a one-off guess.

Full technical background: [docs/architecture.md](../../docs/architecture.md)
(what's verified, what a live deploy taught us, and why). Read it once;
don't restate it to the user unless asked.

## 1. Requirement → spec (the judgment step)

Before writing YAML, resolve ambiguity — a spec built on a guess is worse
than a clarifying question, because it produces a plausible-looking
artifact that's wrong. Ask (batched, via AskUserQuestion where the
choice is genuinely the user's to make):

- **Trigger**: what calls this flow, and how is the caller authenticated?
  (HTTPS is the only verified sender today — see the adapter table below)
- **Target(s)**: exact URL(s) and HTTP method for each downstream call
- **Transformation**: what does the payload need to become? If it's
  non-trivial, ask for a sample input/output rather than inventing field
  mappings
- **Branching**: does routing depend on a header, a field, a message
  type? Get the exact condition, don't guess a field name
- **Failure handling**: what should happen on error — just log it (the
  default), or something else? (Email alerting is spec'd but unverified
  — see §4)
- **Credential names**: don't invent Security Material aliases. Ask
  what's already deployed, or tell the user what alias name you're
  assuming so they can create it to match

Only write the spec once these are answered or the user says to use
sensible defaults.

## 2. Spec DSL (condensed reference)

Full schema: [cpi_automation/spec.py](../../cpi_automation/spec.py).
Working examples: [specs/](../../specs/) — `example_order_sync.yaml` is
the fully-verified reference to imitate; `example_router.yaml` shows
branching; `example_mail_alert.yaml` and `example_sftp_poll.yaml` are
intentionally-unverified templates (read their header comments before
using).

```yaml
id: <PascalCase, letters/digits/underscore only>
name: <display name>
description: <one paragraph>
package: {id: <PascalCase>, name: <display name>}

sender:                          # optional; omit for a flow with no trigger adapter
  adapter: HTTPS                 # verified. SFTP generates but is unverified.
  config: {system: <NoSpaces>, path: /some/path, auth: RoleBased}

steps:
  - type: content_modifier       # sets headers/properties (not body -- see adapters.py docstring)
  - type: groovy_script | mapping   # config.groovy: inline script text
  - type: request_reply          # calls a receiver adapter, waits for response
    config: {receiver: {adapter: HTTPS, config: {address: ..., method: POST}}}
  - type: send                   # fire-and-forget to a send-only adapter (e.g. MAIL)
    config: {receiver: {adapter: MAIL, config: {...}}}
  - type: router                 # MUST be the last step in its list
    config:
      branches:
        - {name: X, condition: "${header.Foo} = 'bar'", steps: [...]}   # a branch may end in `send` too
        - {name: Y, default: true, steps: [...]}   # branches cannot nest another router

exception_subprocess:            # optional global error handler
  - type: mapping                # build an alert body from ${property.CamelExceptionCaught}
  - type: send                   # MAIL is unverified -- see §4 before promising this works
```

Run `python -m cpi_automation.cli capabilities` any time for the live,
authoritative list of supported adapters/step types and their
verification status — it reads straight from the same registries the
builder uses, so it can't go stale the way this doc can.

**Verified adapters** (reached `STARTED` on a live tenant):
HTTPS sender, HTTP/HTTPS receiver.
**Unverified** (generate correctly-structured XML, but exact property
enums are unconfirmed): SFTP sender, MAIL receiver. If a requirement
needs one of these, tell the user up front it may take one extra
deploy-diagnose cycle, per §4.

**Unrecognized config keys are rejected at build time**, not silently
ignored — a typo like `heder:` for `headers:` fails immediately with a
"did you mean" suggestion rather than producing a flow that's quietly
missing that field. If a real requirement needs a property this DSL
doesn't model yet (something you've confirmed via `$metadata` or a real
exported `.iflw`, per §4), don't guess new code for it first — every
adapter and step config accepts an `extra_properties: {key: value}`
passthrough that merges straight into that component's `ifl:property`
set, applied last so it can also override a computed default. Reach for
new code in `components/adapters.py` / `components/steps.py` only once
the same property is needed repeatedly.

## 3. Build → deploy → verify

```
python -m cpi_automation.cli build  specs/<id>.yaml            # no credentials needed; sanity check
python -m cpi_automation.cli deploy specs/<id>.yaml             # pushes as a DRAFT, does not run it
python -m cpi_automation.cli deploy specs/<id>.yaml --activate  # deploys to runtime
```

Rules:
- **Always `build` first.** It's free and catches spec errors before
  touching the tenant.
- **Default to draft-only deploy** (no `--activate`) for anything using
  an unverified adapter, or anything you're not confident about. Tell
  the user it's a draft and let them decide to activate.
- **`--activate` is fine to run directly** once a spec only uses
  verified adapters and you're confident in it — don't manufacture
  ceremony around routine, reversible actions. It's namespaced to one
  package/artifact and trivially undeployable.
- After `--activate`, the command polls and reports the terminal status
  itself. If it's not `STARTED`, go to §4 — don't just report failure,
  fix it.

## 4. When deployment fails: diagnose, don't guess

A `GenerationFailed` or `InstanceError` response is normal on a first
attempt with a not-yet-verified adapter — it is SAP's validator telling
you exactly what's wrong. Read `ErrorInformation`, fix the one thing it
names, redeploy. Known fixes already applied in this codebase (don't
reintroduce these):

| Tenant error text | Cause | Fix |
|---|---|---|
| "component X ... not supported in Cloud Integration profile" | missing/wrong `cmdVariantUri` | see `components/metadata.py` |
| "sequence flow between incompatible components" | a `callActivity` owns an adapter message flow | Request-Reply must render as `bpmn2:serviceTask` |
| "Start event should have an outgoing sequence flow" (paired with the above, inside a subprocess) | subprocess-internal sequence flows emitted at process level | nest them inside the `subProcess` element |
| "\<name\> is not supported for the adapter" | a send-only adapter (Mail) used as Request-Reply | use a `send` step, which attaches to an end event |
| "Enter a condition expression for the sequence flow" | condition stored as an `ifl:property` | must be a `bpmn2:conditionExpression` child element |
| "multiple occurrences of ID value 'clientConfig_...'" | two receivers share a system name | system names are auto-uniqued; only happens if this logic regresses |
| "Invalid value '...' entered in '...' field" | wrong enum spelling for that adapter field | **stop guessing after 2 tries** — say so, and follow the "resolve it properly" steps below |

If a fix isn't in that table (a genuinely new adapter/field), don't keep
guessing spellings against the live tenant — each attempt is a real
deploy cycle. Instead: pull the tenant's own ground truth.
1. `GET /api/v1/$metadata` — the entity's exact property names and
   whether an enum-valued property is even documented there (usually
   isn't; CPI's field-level enums aren't in the EDMX)
2. If a real example is needed: check whether the org already has a
   similar adapter deployed anywhere (`cpi_automation/cpi_client.py` can
   be pointed at any package/artifact) and download it as ground truth —
   this is exactly how the SFTP/HTTPS/Mail property sets in this
   codebase were derived originally
3. If neither resolves it, tell the user directly: build it once by hand
   in Web UI, export it, and the two of you can read the literal values
   SAP writes. This is not a failure of the approach — SAP does not
   publish this schema, so ground-truth-by-example is the correct method,
   not a fallback.

## 5. Monitoring (read-only, no confirmation needed)

```
python -m cpi_automation.cli report [--hours 24] [--status ESCALATED] [--flow <id>] [--limit 20]
python -m cpi_automation.cli certs  [--days 30]
python -m cpi_automation.cli capabilities
```

All three are safe to run any time — they only GET data (or, for
`capabilities`, read static registries), never confirm before running
them the way you would `--activate`. `certs` exits 1 when it finds
anything (useful for a scheduled check), 0 when clear. `--status` isn't
validated client-side — this tenant's full set of Message Processing Log
status values was never enumerated against a live tenant, so pass
whatever the user asks for (COMPLETED, FAILED, PROCESSING, RETRY,
ESCALATED, ...) rather than assuming only a fixed short list is valid.

**Trace / debug log level is not available.** This tenant's own
`$metadata` was checked for a settable log-level property or relevant
`FunctionImport`; neither exists on the public Content API. Enabling
trace is a Web UI-only action (Monitor > Integrations > flow > Trace).
Don't imply a `cpi` command can do this — tell the user to use Web UI,
and mention trace auto-expires (~10 min capture window, ~1hr retention)
and captures full message payloads including PII, so it shouldn't be
left on.

## 6. Extending this toolkit

The architecture is deliberately layered so new capability doesn't
require new plumbing:

- **A one-off property on an existing adapter/step** → don't touch code
  at all — use the `extra_properties` escape hatch described in §2.
- **New adapter** → add a property-builder function in
  `components/adapters.py`, using ground truth per §4, not invention.
  Give it its own recognized-keys set (`metadata.check_known_keys(...)`,
  including `_COMMON_KEYS` and `extra_properties`) and register it in
  `_SENDER_BUILDERS`/`_RECEIVER_BUILDERS` and `VERIFIED_SENDERS`/
  `VERIFIED_RECEIVERS` — `capabilities` and this doc both read from those,
  so registering it there is what keeps them accurate for free.
- **New step type** → add a branch in
  `iflow_builder.py::_build_activity_node`, plus an entry in
  `SUPPORTED_STEP_TYPES` (same file) for the same reason.
- **New read-only CPI capability** (e.g. a different monitoring entity)
  → add a method to `CpiClient`, verify it against the live tenant
  exactly like `get_message_processing_logs`/`get_expiring_certificates`
  were verified, then add a `cli.py` subcommand and a mock-based
  regression test in `tests/test_cpi_client.py`.
- **New write/state-changing capability** (undeploy, retry a failed
  message, rotate a credential) → same as above, but default its CLI
  command to require an explicit confirmation-style flag the way
  `deploy` requires `--activate`, since these change tenant state.

Whatever the client surface (this CLI today, an MCP server later), it
should be a thin wrapper over `cpi_automation` — never duplicate logic
in a second place. Two implementations of "how to talk to CPI" is how
they drift and one silently goes stale.

## 7. Credentials & safety

- Tenant credentials live in `.env` (gitignored — verify this holds if
  you ever touch `.gitignore`). Never print `CPI_OAUTH_CLIENT_SECRET`
  back into chat, logs, or a committed file.
- The current service key's roles (`WorkspacePackagesEdit`,
  `WorkspaceArtifactsDeploy`, etc.) are scoped for **content
  management** — creating/deploying flows. They are *not* authorized to
  **invoke** deployed flow endpoints (that needs a separate
  `ESBMessaging.send`-scoped credential). Don't conflate the two when
  troubleshooting a 401 on a flow's own HTTP endpoint.
- Report tenant responses faithfully — status codes, error text,
  runtime status — rather than summarizing success before confirming
  the terminal state.
