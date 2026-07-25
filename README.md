# sap-cloud-integration-automation

Create SAP Cloud Integration (CPI) integration flows from a natural
language requirement -- without clicking through the Web UI.

## How this works

You describe a requirement in plain language (in this conversation, to
the agent working in this repo). That gets translated into a small
declarative YAML spec, which a generator turns into a real BPMN2 `.iflw`
file plus the project structure Cloud Integration expects, which then
gets pushed straight into your tenant through SAP's own Integration
Content API -- the same API the Web UI is built on.

```
"poll SFTP for orders every 5 min,      specs/order_sync.yaml      OrderSync.iflw + .zip      SAP Cloud
 convert to JSON, POST to our API,  -->  (declarative spec)   -->  (BPMN2 project)       -->  Integration
 email the team if it fails"                                                                  tenant
```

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

Run the test suite (25 tests, no tenant needed):

```
pip install pytest
pytest tests/ -v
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
  spec.py            declarative spec schema + YAML loader/validator
  iflow_builder.py    spec -> BPMN2 .iflw XML (the actual iFlow)
  packager.py          .iflw + resources -> deployable project zip
  components/
    adapters.py         per-adapter property builders (HTTPS, SFTP, MAIL, OData)
    steps.py             per-step property builders (Content Modifier, Groovy)
  config.py / auth.py    .env loading + OAuth2 client-credentials
  cpi_client.py           Integration Content API wrapper (packages, iFlows, deploy)
  cli.py                  `build` / `deploy` commands
specs/                    your integration specs (YAML)
docs/
  architecture.md          pipeline, coverage, honesty about XML fidelity
  credential_setup.md       how to get a Service Key for the deploy step
tests/                    structural tests (no live tenant needed)
```

## Status

Verified against a live SAP Cloud Integration trial tenant: both
[specs/example_order_sync.yaml](specs/example_order_sync.yaml) and
[specs/example_router.yaml](specs/example_router.yaml) were generated
from spec, pushed via API, and reached runtime status **`STARTED`**,
with the HTTPS endpoint registered and callable.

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
