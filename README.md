# sap-cloud-integration-automation

Create, deploy, and monitor SAP Cloud Integration (CPI) flows from a
natural language requirement -- without clicking through the Web UI.

## How this works

You describe a requirement in plain language (in this conversation, to
the agent working in this repo). That gets translated into a small
declarative YAML spec. From there the pipeline is fully deterministic,
ordinary Python -- no LLM ever touches the generated XML:

```
"expose an HTTPS endpoint,           specs/xml_to_json_conv.yaml   XmlToJsonConv.iflw + .zip     SAP Cloud
 convert XML to JSON,            -->  (declarative spec)       -->  (BPMN2 project)          -->  Integration
 return it to the caller"                                                                          tenant
```

1. **spec.py** parses and validates the YAML into typed dataclasses.
2. **iflow_builder.py** walks the spec and hand-builds the real BPMN2
   `.iflw` XML (participants, adapter message flows, the step chain,
   diagram layout) using `xml.etree.ElementTree` -- template logic, not
   generation.
3. **packager.py** wraps that XML plus any Groovy scripts into the
   project zip layout (`META-INF`, `src/main/resources/...`) SAP's
   Integration Content API expects as `ArtifactContent`.
4. **cpi_client.py** pushes it to your tenant over plain REST: OAuth2
   client-credentials for a bearer token, then `IntegrationPackages` /
   `IntegrationDesigntimeArtifacts` / `DeployIntegrationDesigntimeArtifact`
   calls against the same OData v2 API SAP's own Web UI is built on
   (including the CSRF-token fetch/replay writes require).

See [docs/architecture.md](docs/architecture.md) for the full pipeline
and design rationale. For exactly what's supported *right now* --
adapters, step types, and verification status -- run:

```
python -m cpi_automation.cli capabilities
```

It reads live from the generator's own registries, so unlike prose docs
it can't silently fall out of sync with the code.

## Quick start

```
python -m venv .venv
.venv\Scripts\activate          # Windows
pip install -r requirements.txt

# 1. Generate a flow locally -- no SAP credentials needed for this step
python -m cpi_automation.cli build specs/example_order_sync.yaml
# -> out/OrderSync.zip

# 2. Push it to your tenant as a draft (not deployed to runtime yet)
cp .env.example .env   # fill in from your Service Key, see docs/credential_setup.md
python -m cpi_automation.cli deploy specs/example_order_sync.yaml

# 3. Once you've checked it in Web UI, deploy it for real
python -m cpi_automation.cli deploy specs/example_order_sync.yaml --activate
```

Or install it as an editable package (adds a `cpi-automate` console
script and pulls in dev tools):

```
pip install -e ".[dev]"
cpi-automate build specs/example_order_sync.yaml
```

### Monitoring commands (read-only, no confirmation needed)

```
python -m cpi_automation.cli report [--hours 24] [--status ESCALATED] [--flow OrderSync]
python -m cpi_automation.cli certs  [--days 30]
```

`report` summarizes Message Processing Logs for the last N hours (`--status`
isn't restricted to a fixed list -- this tenant's full set of status
values was never enumerated, so any string is passed through as-is);
`certs` lists keystore entries expiring soon and exits non-zero when it
finds any, so it's easy to wire into a cron/CI alert.

### Tests & linting

```
pip install -e ".[dev]"
pytest tests/ -v          # 55 tests, no tenant needed
ruff check .               # style/correctness lint (config in pyproject.toml)
```

- `tests/test_iflow_builder.py` -- structural checks on the generated
  BPMN2 XML and project zip: every sequence/message flow endpoint
  resolves, incoming/outgoing bookkeeping is consistent, router branches
  produce independent end events (including one ending in a `send`
  step), Groovy script resources stay distinct even when steps share a
  name, unknown config keys are rejected with a suggestion, and the
  `extra_properties` escape hatch merges through correctly.
- `tests/test_cpi_client.py` -- protocol checks against a local mock of
  the Cloud Integration OData API: OAuth token fetch + reuse, CSRF
  fetch/replay, POST-for-new vs PUT-for-existing upsert, base64
  `ArtifactContent` that decodes to a zip whose `.iflw` parses, deploy
  trigger, runtime status polling, and error surfacing on a rejected
  write.
- `tests/test_cli.py` -- the command-line entry point itself: `build`
  end-to-end, `capabilities` output, and that a missing spec file,
  malformed YAML, and missing `.env` credentials all fail with a clean
  one-line `error: ...` message and exit code 1 instead of a raw Python
  traceback.

What the suite deliberately cannot prove is whether SAP's runtime
*semantically* accepts the generated `.iflw` -- only a live deploy to a
real tenant shows that. See "Honesty about fidelity" in
[docs/architecture.md](docs/architecture.md).

## Writing a spec

A spec is one YAML file describing one integration flow: a package, an
optional sender adapter, a list of steps, and an optional
`exception_subprocess`. See [specs/example_order_sync.yaml](specs/example_order_sync.yaml)
(HTTPS trigger -> Groovy mapping -> HTTPS call -> exception subprocess)
and [specs/example_router.yaml](specs/example_router.yaml) (HTTPS
trigger -> conditional routing to two different receivers) for complete,
working examples.

To add a new integration, either hand-write a spec following those
examples, or just describe the requirement and it'll get translated into
one for you.

Two things make hand-written (or LLM-written) specs more forgiving to
get right:

- **Typos are caught at build time, not silently ignored.** An
  unrecognized key anywhere in the spec -- a mistyped top-level section,
  a step's own keys, or a key inside an adapter's `config` -- fails
  immediately with a suggestion (`'heder' ... did you mean 'headers'?`)
  instead of quietly producing a flow that's missing whatever that key
  was supposed to configure.
- **`extra_properties: {key: value}`** is accepted on every adapter and
  step config as an escape hatch for a property this DSL doesn't model
  yet. It's merged straight into that component's underlying property
  set (last, so it can override a built-in default too), so a field you
  already know the exact name for -- from a real exported `.iflw`, or
  CPI's `$metadata` -- can be set directly without a code change:

  ```yaml
  sender:
    adapter: HTTPS
    config:
      path: /orders/sync
      extra_properties:
        someUndocumentedField: someValue
  ```

## Project layout

```
cpi_automation/
  spec.py                declarative spec schema + YAML loader/validator
                         (also rejects unrecognized top-level/step keys)
  iflow_builder.py        spec -> BPMN2 .iflw XML (the actual iFlow);
                         SUPPORTED_STEP_TYPES is the step-type registry
  packager.py             .iflw + resources -> deployable project zip
  components/
    adapters.py             per-adapter property builders (HTTPS, SFTP, MAIL) +
                             the extra_properties escape hatch; VERIFIED_SENDERS /
                             VERIFIED_RECEIVERS is the adapter registry
    metadata.py              component variant IDs CPI's validator requires,
                             plus check_known_keys (typo detection)
    steps.py                 per-step property builders (Content Modifier, Groovy)
  config.py / auth.py     .env loading + OAuth2 client-credentials
  cpi_client.py           Integration Content API wrapper (packages, iFlows, deploy, monitoring)
  cli.py                  `build` / `deploy` / `report` / `certs` / `capabilities` commands
specs/                    integration specs (YAML) -- `example_*.yaml` are
                          runnable templates; others (e.g. xml_to_json_conv.yaml)
                          are real flows generated for this project
docs/
  architecture.md          pipeline, coverage, honesty about XML fidelity
  credential_setup.md       how to get a Service Key for the deploy step
tests/                    structural + protocol + CLI tests (no live tenant needed)
pyproject.toml            packaging metadata, ruff + pytest config
requirements.txt          runtime deps only (for a plain `pip install -r`)
```

## Status

Verified against a live SAP Cloud Integration trial tenant -- generated
from spec, pushed via API, and reached runtime status **`STARTED`** with
the HTTPS endpoint registered and callable:

- [specs/example_order_sync.yaml](specs/example_order_sync.yaml) -- HTTPS trigger, Groovy XML->JSON mapping, HTTPS request-reply, exception subprocess
- [specs/example_router.yaml](specs/example_router.yaml) -- HTTPS trigger, conditional routing to two receivers
- [specs/xml_to_json_conv.yaml](specs/xml_to_json_conv.yaml) -- HTTPS trigger, generic schema-agnostic XML->JSON conversion returned directly to the caller
- [specs/currency_rate_lookup.yaml](specs/currency_rate_lookup.yaml) -- HTTPS trigger, Groovy request parsing, request-reply against a real public API (open.er-api.com, not a placeholder address), Groovy response transform, JSON exception subprocess

Verified building blocks: HTTPS sender, HTTP(S) receiver, Content
Modifier (headers/properties), Groovy script, Request-Reply, exclusive
gateway routing with conditions, and an error-handling exception
subprocess. A router branch may also end in its own `send` step (e.g.
email on just that branch) -- structurally tested rather than
independently live-deployed, but it composes the same gateway/condition
and end-event/adapter code paths the verified router and `send` steps
already use, not a new one.

Not yet verified: the Mail adapter (enum values for
Authentication/Protection/Proxy Type still unknown) and SFTP sender —
see [specs/example_mail_alert.yaml](specs/example_mail_alert.yaml) and
[specs/example_sftp_poll.yaml](specs/example_sftp_poll.yaml), which
document precisely what's blocking each. This is also nowhere near the
full breadth of CPI's ~180 adapters, graphical Message Mapping, or value
mappings -- run `cli.py capabilities` for the exact current list.

**Robustness, independent of any one adapter:** an unrecognized key
anywhere in a spec (a typo'd section name, step field, or adapter config
key) is rejected at build time with a "did you mean" suggestion instead
of being silently ignored; every adapter/step config accepts an
`extra_properties` passthrough for a field this toolkit doesn't model
yet, so that narrower coverage doesn't mean a dead end; and CLI failures
that are expected in normal use -- a missing spec file, malformed YAML,
unconfigured `.env`, a rejected tenant API call -- exit with a clean
one-line message rather than a raw Python traceback.

Because SAP doesn't publish the `.iflw` schema, the generator was built
by reading CPI's own validation errors and a genuine SAP-generated
iFlow; [docs/architecture.md](docs/architecture.md) records each
correction and why it was needed. `deploy` still defaults to uploading a
**draft** — for anything outside the verified set, review it in Web UI
before `--activate`.
