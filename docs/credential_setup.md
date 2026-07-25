# Getting API credentials for your CPI trial tenant

The generator (`build`) needs no credentials at all -- it only needs
credentials for the `deploy` command, which pushes content to your tenant
via the **Integration Content API**. That API is authenticated with
OAuth2 client-credentials, sourced from a **Service Key** on a
**Process Integration Runtime** service instance.

Since I (the agent) can't drive the BTP cockpit UI in this session, do
these steps yourself in the cockpit tab you have open, then either paste
me the resulting JSON key and I'll wire up `.env` for you, or fill in
`.env` yourself using the mapping below.

## Steps

1. In the BTP Cockpit, open your trial subaccount, then the Cloud Foundry
   space Cloud Integration is running in (usually `dev`).
2. Go to **Instances and Subscriptions** (or **Services > Instances** in
   the older nav) > **Create**.
3. Search for the service **"Process Integration Runtime"**.
4. Pick the **`api`** plan (this is the plan meant for programmatic
   access to packages/flows -- not the `integration-flow` or `b2b`
   plans, if those are also listed on your account).
5. Give the instance a name, e.g. `cpi-automation-api`, and finish
   creation.
6. Open the new instance and choose **Create Service Key** (name it
   e.g. `cpi-automation-key`). Leave parameters empty unless your
   account's entitlement requires an explicit `{"roles": [...]}` block --
   if `deploy` later fails with `403 Forbidden`, come back here and add
   role parameters, or check **Security > Role Collections** for a
   collection that grants access to this service's scopes and assign it
   to your user/technical user.
7. Open the generated key. It will contain (naming varies slightly by
   plan/region -- look for these regardless of exact nesting):
   - a **client id** and **client secret**
   - a **token URL** (an `.../oauth/token` endpoint under
     `authentication.<region>.hana.ondemand.com`)
   - a **runtime URL** for the tenant itself
     (`https://<tenant>.it-cpi<...>-rt.cfapps.<region>.hana.ondemand.com`)

## Wiring it into `.env`

Copy `.env.example` to `.env` and fill in:

```
CPI_OAUTH_TOKEN_URL=<the token URL from the key>
CPI_OAUTH_CLIENT_ID=<clientid>
CPI_OAUTH_CLIENT_SECRET=<clientsecret>
CPI_API_BASE_URL=<the runtime URL>/api/v1
```

`.env` is already gitignored -- it will never be committed.

If it's easier, just paste the full service key JSON into the chat and
I'll extract the right fields and write `.env` for you directly.

## Sanity-checking access before a real deploy

Run `build` first (no credentials needed) to confirm the generator
produces a sensible zip:

```
python -m cpi_automation.cli build specs/example_order_sync.yaml
```

Then run `deploy` **without** `--activate` -- this only uploads the
package/flow as a design-time draft, it does not start it running:

```
python -m cpi_automation.cli deploy specs/example_order_sync.yaml
```

Open the result in Cloud Integration Web UI (Design > your package) and
look at it in the graphical editor. Adapter property sets in this tool
are a best-effort reconstruction of what SAP's own UI writes (SAP doesn't
publish the `.iflw` schema), so this is the point to fill in anything
adapter-specific that didn't carry over cleanly -- most commonly, picking
the stored Security Material / credential name from a dropdown instead of
the free-text name the spec declared. Once it looks right, re-run with
`--activate` to deploy to runtime.
