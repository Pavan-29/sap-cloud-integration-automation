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
and exactly what's supported today (adapters: HTTPS/SFTP sender,
HTTPS/MAIL/OData receiver; steps: content modifier, Groovy script,
request-reply, router, exception subprocess).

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
python -m cpi_automation.cli report [--hours 24] [--status ERROR] [--flow OrderSync]
python -m cpi_automation.cli certs  [--days 30]
```

`report` summarizes Message Processing Logs for the last N hours;
`certs` lists keystore entries expiring soon and exits non-zero when it
finds any, so it's easy to wire into a cron/CI alert.

### Tests & linting

```
pip install -e ".[dev]"
pytest tests/ -v          # 36 tests, no tenant needed
ruff check .               # style/correctness lint (config in pyproject.toml)
```

- `tests/test_iflow_builder.py` -- structural checks on the generated
  BPMN2 XML and project zip: every sequence/message flow endpoint
  resolves, incoming/outgoing bookkeeping is consistent, router branches
  produce independent end events, the zip layout is correct.
- `tests/test_cpi_client.py` -- protocol checks against a local mock of
  the Cloud Integration OData API: OAuth token fetch + reuse, CSRF
  fetch/replay, POST-for-new vs PUT-for-existing upsert, base64
  `ArtifactContent` that decodes to a zip whose `.iflw` parses, deploy
  trigger, runtime status polling, and error surfacing on a rejected
  write.

What the suite deliberately cannot prove is whether SAP's runtime
*semantically* accepts the generated `.iflw` -- only a live deploy to a
real tenant shows that. See "Honesty about fidelity" in
[docs/architecture.md](docs/architecture.md).

## Writing a spec

A spec is one YAML file describing one integration flow: a package, an
optional sender adapter, a list of steps, and an optional
`exception_subprocess`. See [specs/example_order_sync.yaml](specs/example_order_sync.yaml)
(SFTP poll -> Groovy mapping -> HTTPS call -> email alert on failure) and
[specs/example_router.yaml](specs/example_router.yaml) (HTTPS trigger ->
conditional routing to two different receivers) for complete, working
examples.

To add a new integration, either hand-write a spec following those
examples, or just describe the requirement and it'll get translated into
one for you.

## Project layout

```
cpi_automation/
  spec.py                declarative spec schema + YAML loader/validator
  iflow_builder.py        spec -> BPMN2 .iflw XML (the actual iFlow)
  packager.py             .iflw + resources -> deployable project zip
  components/
    adapters.py             per-adapter property builders (HTTPS, SFTP, MAIL, OData)
    metadata.py              component variant IDs CPI's validator requires
    steps.py                 per-step property builders (Content Modifier, Groovy)
  config.py / auth.py     .env loading + OAuth2 client-credentials
  cpi_client.py           Integration Content API wrapper (packages, iFlows, deploy, monitoring)
  cli.py                  `build` / `deploy` / `report` / `certs` commands
specs/                    integration specs (YAML) -- `example_*.yaml` are
                          runnable templates; others (e.g. xml_to_json_conv.yaml)
                          are real flows generated for this project
docs/
  architecture.md          pipeline, coverage, honesty about XML fidelity
  credential_setup.md       how to get a Service Key for the deploy step
tests/                    structural + protocol tests (no live tenant needed)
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

Verified building blocks: HTTPS sender, HTTP(S) receiver, Content
Modifier (headers/properties), Groovy script, Request-Reply, exclusive
gateway routing with conditions, and an error-handling exception
subprocess.

Not yet verified: the Mail adapter (enum values for
Authentication/Protection/Proxy Type still unknown) and SFTP sender —
see [specs/example_mail_alert.yaml](specs/example_mail_alert.yaml) and
[specs/example_sftp_poll.yaml](specs/example_sftp_poll.yaml), which
document precisely what's blocking each. This is also nowhere near the
full breadth of CPI's ~180 adapters, graphical Message Mapping, or value
mappings.

Because SAP doesn't publish the `.iflw` schema, the generator was built
by reading CPI's own validation errors and a genuine SAP-generated
iFlow; [docs/architecture.md](docs/architecture.md) records each
correction and why it was needed. `deploy` still defaults to uploading a
**draft** — for anything outside the verified set, review it in Web UI
before `--activate`.
