"""
Command-line entry point.

    python -m cpi_automation.cli build        specs/order_sync.yaml [--out out/]
    python -m cpi_automation.cli deploy       specs/order_sync.yaml [--activate]
    python -m cpi_automation.cli report       [--hours 24] [--status ERROR] [--flow OrderSync]
    python -m cpi_automation.cli certs        [--days 30]
    python -m cpi_automation.cli capabilities

`build` only generates the project zip locally -- no tenant credentials
needed, safe to run anytime to sanity-check a spec.
`deploy` additionally pushes the package/artifact to your CPI tenant via
the Integration Content API, and with --activate also starts it running.
`report` and `certs` are read-only monitoring commands -- safe to run at
any time, no confirmation needed.
`capabilities` lists supported adapters/step types and their verification
status -- also no credentials needed, reads straight from the builder's
own registries so it can't drift from what the code actually does.
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

import requests
import yaml

from .iflow_builder import SUPPORTED_STEP_TYPES, IFlowBuilder
from .packager import build_project_zip
from .spec import Spec, SpecError


def _generate(spec_path: str) -> tuple[Spec, bytes]:
    spec = Spec.from_yaml(spec_path)
    if spec.sender is None:
        print(
            "warning: this spec has no 'sender' adapter, so the flow has nothing to trigger "
            "it -- it will build and can deploy, but nothing will ever invoke it. This is "
            "usually a mistake unless the flow is meant to be called as a subprocess from "
            "another integration flow. Supported triggers today: HTTPS, SFTP (poll).",
            file=sys.stderr,
        )
    xml, resources = IFlowBuilder(spec).build()
    zip_bytes = build_project_zip(spec, xml, resources)
    return spec, zip_bytes


def cmd_build(args: argparse.Namespace) -> int:
    spec, zip_bytes = _generate(args.spec)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{spec.id}.zip"
    out_path.write_bytes(zip_bytes)
    print(f"Built {out_path}  ({len(zip_bytes)} bytes)")
    print(f"  Package : {spec.package_id} ({spec.package_name})")
    print(f"  Flow    : {spec.id} ({spec.name})")
    print("Import via Cloud Integration Web UI > Design > <package> > Artifacts > "
          "Add > Integration Flow > Upload, or run the 'deploy' command to push it via API.")
    return 0


def cmd_deploy(args: argparse.Namespace) -> int:
    from .cpi_client import CpiClient  # deferred: only needed here, so `build` never requires credentials

    spec, zip_bytes = _generate(args.spec)
    client = CpiClient()

    print(f"Ensuring package '{spec.package_id}' exists...")
    client.ensure_package(spec.package_id, spec.package_name, spec.description)

    print(f"Uploading integration flow '{spec.id}'...")
    client.upsert_artifact(spec.id, spec.name, spec.package_id, zip_bytes)
    print("Uploaded as a design-time draft.")

    if args.activate:
        print("Deploying to runtime...")
        client.deploy_artifact(spec.id)
        status = client.wait_for_deployment(spec.id, timeout_seconds=args.timeout)
        print(f"Deployment status: {status}")
        if status != "STARTED":
            print("Flow did not reach STARTED -- check Monitor > Integrations in Web UI.", file=sys.stderr)
            return 1
    else:
        print("Saved as draft only (not deployed). Open it in Web UI to review adapter "
              "config, or re-run with --activate to deploy.")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    from .cpi_client import CpiClient

    client = CpiClient()
    logs = client.get_message_processing_logs(hours=args.hours, status=args.status, integration_flow=args.flow)

    if not logs:
        print(f"No message processing activity in the last {args.hours}h"
              f"{f' matching status={args.status}' if args.status else ''}"
              f"{f' for flow={args.flow}' if args.flow else ''}.")
        return 0

    counts: dict[str, int] = {}
    for log in logs:
        counts[log.get("Status", "UNKNOWN")] = counts.get(log.get("Status", "UNKNOWN"), 0) + 1
    print(f"{len(logs)} messages in the last {args.hours}h:  " +
          ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    print()
    for log in logs[: args.limit]:
        end = log["LogEnd"].strftime("%Y-%m-%d %H:%M:%S UTC") if log.get("LogEnd") else "?"
        print(f"  [{log.get('Status', '?'):<7}] {end}  {log.get('IntegrationFlowName', '?')}"
              f"  ({log.get('MessageGuid', '?')})")
    if len(logs) > args.limit:
        print(f"  ... and {len(logs) - args.limit} more (raise --limit to see more)")
    return 0


def cmd_certs(args: argparse.Namespace) -> int:
    from .cpi_client import CpiClient

    client = CpiClient()
    certs = client.get_expiring_certificates(days=args.days)

    if not certs:
        print(f"No certificates expiring within {args.days} days.")
        return 0

    now = datetime.now(timezone.utc)
    print(f"{len(certs)} certificate(s) expiring within {args.days} days:")
    for c in certs:
        days_left = (c["ValidNotAfter"] - now).days
        print(f"  {c['Alias']:<45} expires {c['ValidNotAfter'].date()}  (~{days_left}d)")
    return 1  # non-zero so this is easy to wire into a CI/cron alert


def cmd_capabilities(args: argparse.Namespace) -> int:
    """What this toolkit actually supports right now, read live from the
    same registries the builder uses -- so it can't drift out of sync
    with the code the way prose documentation can."""
    from .components import adapters

    print("Sender adapters (spec.sender.adapter):")
    for name, verified in adapters.supported_senders().items():
        status = "verified against a live deploy" if verified else "generates; NOT verified against a live deploy"
        print(f"  {name:<8} {status}")

    print("\nReceiver adapters (request_reply/send -> config.receiver.adapter):")
    for name, verified in adapters.supported_receivers().items():
        status = "verified against a live deploy" if verified else "generates; NOT verified against a live deploy"
        print(f"  {name:<8} {status}")

    print("\nStep types (spec.steps[].type):")
    for name, note in SUPPORTED_STEP_TYPES:
        print(f"  {name:<24} {note}")

    print(
        "\nAny adapter or step's config also accepts 'extra_properties: {key: value}' -- a "
        "passthrough escape hatch for a property this toolkit doesn't model yet (e.g. one read "
        "from a real SAP-exported .iflw). Any other unrecognized config key is rejected at build "
        "time as a likely typo, rather than silently ignored."
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cpi-automate")
    sub = parser.add_subparsers(dest="command", required=True)

    p_build = sub.add_parser("build", help="Generate the iFlow project zip locally (no credentials needed)")
    p_build.add_argument("spec")
    p_build.add_argument("--out", default="out")
    p_build.set_defaults(func=cmd_build)

    p_deploy = sub.add_parser("deploy", help="Build and push the iFlow to your CPI tenant via API")
    p_deploy.add_argument("spec")
    p_deploy.add_argument("--activate", action="store_true", help="Also deploy to runtime, not just save as draft")
    p_deploy.add_argument("--timeout", type=int, default=180)
    p_deploy.set_defaults(func=cmd_deploy)

    p_report = sub.add_parser("report", help="Message processing activity in the last N hours (read-only)")
    p_report.add_argument("--hours", type=int, default=24)
    p_report.add_argument(
        "--status",
        help="Filter by Message Processing Log status, e.g. COMPLETED, FAILED, PROCESSING, RETRY, ESCALATED. "
        "Not validated client-side -- this tenant's full set of status values isn't confirmed, so any "
        "string is passed through as-is rather than rejecting one that turns out to be valid.",
    )
    p_report.add_argument("--flow", help="Filter to one integration flow name")
    p_report.add_argument("--limit", type=int, default=20)
    p_report.set_defaults(func=cmd_report)

    p_certs = sub.add_parser("certs", help="Keystore certificates expiring within N days (read-only)")
    p_certs.add_argument("--days", type=int, default=30)
    p_certs.set_defaults(func=cmd_certs)

    p_caps = sub.add_parser(
        "capabilities", help="List supported adapters/step types and their verification status (no credentials needed)"
    )
    p_caps.set_defaults(func=cmd_capabilities)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (
        SpecError,       # spec YAML is structurally invalid
        ValueError,       # builder-level rejection (bad step ordering, unsupported adapter, ...)
        RuntimeError,     # missing .env config, or CpiApiError (a RuntimeError subclass) from a rejected tenant call
        OSError,          # spec file not found / unreadable
        yaml.YAMLError,   # malformed YAML syntax
        requests.exceptions.RequestException,  # network/DNS/timeout talking to the tenant
    ) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
