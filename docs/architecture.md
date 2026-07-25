# Architecture

## Why not browser automation

The obvious way to read "create an integration flow from a natural
language description" is to script the Cloud Integration Web UI directly.
That wasn't available in this session (no browser-control tool), but it
also isn't the right foundation even when it is available: the Web UI's
DOM/flow changes across releases, and clicking through a graphical editor
to place BPMN shapes is inherently slower and more brittle than calling
SAP's own content API. This project instead targets the API the Web UI
itself is built on.

## Pipeline

```
natural language requirement
        |
        v   (translation step -- see "Where the NLP happens" below)
specs/*.yaml            <-- declarative spec, see spec.py
        |
        v   IFlowBuilder (iflow_builder.py)
<id>.iflw               <-- BPMN2 XML, SAP's ifl: extensions
        |
        v   build_project_zip (packager.py)
<id>.zip                <-- design-time artifact project structure
        |
        v   CpiClient (cpi_client.py) -- OAuth2 + OData v2 Integration Content API
SAP Cloud Integration tenant
   - IntegrationPackages
   - IntegrationDesigntimeArtifacts   (created/updated as a draft)
   - DeployIntegrationDesigntimeArtifact  (only with --activate)
```

## Where the NLP happens

There's deliberately no LLM call embedded in this codebase. The natural
language -> spec translation is done by whoever (or whatever) is
describing the requirement -- in practice, that's this conversation: you
describe a requirement in plain language, and the translation into a
`specs/*.yaml` file happens right here, with full context of what
adapters/steps the generator actually supports (see below). That keeps
the tool free of a hard dependency on a specific LLM/API key, and keeps a
human (or an agent that already has the full requirement in context) in
the loop on the structured spec before anything touches your tenant.

If you later want a standalone CLI that takes raw text and calls an LLM
itself, `spec.py`'s `Spec.from_dict` is the seam to hang that on: any
translator just needs to produce the dict shape it validates.

## Coverage (v1)

Adapters — "verified" means an artifact using it reached `STARTED` on a
real tenant, not merely that it generates:

| Adapter | Direction | Status |
|---|---|---|
| `HTTPS` | Sender | Verified |
| `HTTPS` / `HTTP` | Receiver | Verified |
| `MAIL` | Receiver (send-only) | Generates; enum values unverified |
| `SFTP` | Sender | Generates; metadata unverified |

The Mail adapter's `Authentication`, `Protection` and `Proxy Type`
fields are validated against fixed enums whose accepted spellings are
not yet known — CPI rejected both `plain`/`starttls` and
`Plain`/`STARTTLS`. SFTP's component version and property names were
never confirmed against a live deploy.

Steps:
- `content_modifier` -- sets the message body
- `groovy_script` / `mapping` -- inline Groovy via
  `com.sap.gateway.ip.core.customdev.util.Message` (also the recommended
  way to set headers/properties -- see components/steps.py)
- `request_reply` -- calls a receiver adapter and waits for the response
- `router` -- an exclusive gateway with named branches, each branch a
  self-contained sub-chain that ends the flow independently
- `exception_subprocess` (top-level spec key, not a step type) -- a
  global error handler subprocess; typically a `mapping` step to build an
  alert body plus a `request_reply` step with a `MAIL` receiver

This is not full parity with the ~180 adapters CPI ships (IDoc, SOAP,
OData v4, SuccessFactors, Ariba, JMS, AS2, etc.) or with graphical
Message Mapping / value mapping. It's architected so adding one is
localized:
- new adapter: add a property-builder function in
  `components/adapters.py` and register it in `_SENDER_BUILDERS` /
  `_RECEIVER_BUILDERS`
- new step type: add a branch in
  `IFlowBuilder._build_activity_node`

## What the live deploy taught us

SAP does not publish the `.iflw` schema, so v1 was written from
inference and **failed to deploy**. The fixes below came from reading
CPI's own validation errors against a real tenant and comparing with a
genuine SAP-generated `.iflw`. Each is now covered by a regression test
in `tests/test_iflow_builder.py`.

1. **Every component needs a `cmdVariantUri` + `componentVersion`.**
   Without them: *"This component SFTP with version 1.0 is not supported
   in Cloud Integration profile."* These identify which component
   implementation to build against and are not cosmetic. See
   `components/metadata.py`.
2. **Request-Reply is a `bpmn2:serviceTask`, not a `callActivity`.** A
   `callActivity` owning an adapter message flow yields *"You must not
   connect a sequence flow between incompatible components."*
3. **A subprocess's internal sequence flows must be nested inside the
   `subProcess`.** Emitting them at process level produced exactly one
   "incompatible components" error per subprocess flow, plus *"Start
   event should have an outgoing sequence flow"*.
4. **Send-only adapters (Mail) attach to an end event, not a
   Request-Reply** — hence the `send` step type. Otherwise: *"<name> is
   not supported for the adapter."*
5. **Router conditions live in a `bpmn2:conditionExpression` child
   element**, not an `ifl:property`. As a property: *"Enter a condition
   expression for the sequence flow <name>."*
6. **Participant/system names must be unique and whitespace-free.**
   Duplicates collide at build time with *"multiple occurrences of ID
   value 'clientConfig_...'"*.
7. **Some fields are strict enums.** `httpSessionHandling` rejects
   `none` (use `onIntegrationFlow`); the script property must be a bare
   filename, not a `script/` path.

## Remaining fidelity gaps

The verified path is real, but it is not full parity with the Web UI.
Known gaps: the Mail adapter enums above; SFTP metadata; Content
Modifier body (the reference had no example, so `content_modifier`
deliberately supports only headers/properties and directs body changes
to a Groovy step). This is why `deploy` still defaults to uploading a
**draft** — for anything outside the verified set, open it in Web UI
before running `--activate`.
