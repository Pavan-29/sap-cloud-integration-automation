"""
Component variant identifiers required by Cloud Integration.

Every flow step and adapter in a .iflw carries a `cmdVariantUri` plus a
`componentVersion`. CPI's deploy-time validator rejects an artifact whose
variants it doesn't recognise ("This component X with version 1.0 is not
supported in Cloud Integration profile"), so these strings are not
cosmetic -- they are how the tenant resolves which component
implementation to build against.

Values below were taken from a real SAP-generated .iflw rather than
guessed. If a future tenant runs newer component versions, these are the
single place to bump.
"""
from __future__ import annotations

import difflib

# -- flow steps ------------------------------------------------------
IFLOW_CONFIG = ("1.1", "ctype::IFlowVariant/cname::IFlowConfiguration/version::1.1.15")
INTEGRATION_PROCESS = ("1.1", "ctype::FlowElementVariant/cname::IntegrationProcess/version::1.1.3")
MESSAGE_START_EVENT = (None, "ctype::FlowstepVariant/cname::MessageStartEvent")
MESSAGE_END_EVENT = ("1.1", "ctype::FlowstepVariant/cname::MessageEndEvent/version::1.1.0")
ENRICHER = ("1.4", "ctype::FlowstepVariant/cname::Enricher/version::1.4.2")
GROOVY_SCRIPT = ("1.0", "ctype::FlowstepVariant/cname::GroovyScript/version::1.0.1")
EXTERNAL_CALL = ("1.0", "ctype::FlowstepVariant/cname::ExternalCall/version::1.0.4")
EXCLUSIVE_GATEWAY = ("1.1", "ctype::FlowstepVariant/cname::ExclusiveGateway/version::1.1.2")
GATEWAY_ROUTE = ("1.0", "ctype::FlowstepVariant/cname::GatewayRoute/version::1.0.0")
ERROR_SUBPROCESS = ("1.0", "ctype::FlowstepVariant/cname::ErrorEventSubProcessTemplate/version::1.0.2")
ERROR_START_EVENT = (None, "ctype::FlowstepVariant/cname::ErrorStartEvent")


def check_known_keys(config: dict, known: set[str], ctx: str) -> None:
    """Reject an unrecognized config key instead of silently ignoring it.

    Every adapter/step config accepts 'extra_properties' as an escape
    hatch for a property this toolkit doesn't model yet, so callers
    should include it in `known`. Anything else unrecognized is almost
    always a YAML typo (e.g. 'heder' for 'headers') -- catching it here,
    at build time, is much cheaper than a confusing silent no-op that
    only shows up once the flow is deployed and the field turns out
    empty.
    """
    unexpected = set(config) - known
    if not unexpected:
        return
    parts = []
    for key in sorted(str(k) for k in unexpected):
        close = difflib.get_close_matches(key, [str(k) for k in known], n=1)
        parts.append(f"'{key}'" + (f" (did you mean '{close[0]}'?)" if close else ""))
    raise ValueError(
        f"{ctx}: unexpected config key(s): {', '.join(parts)}. "
        f"Recognized keys: {', '.join(sorted(str(k) for k in known))}."
    )


def step_props(variant: tuple[str | None, str], **extra) -> dict:
    """Build the standard extensionElements property set for a flow step."""
    version, uri = variant
    props: dict = {}
    if version:
        props["componentVersion"] = version
    props["cmdVariantUri"] = uri
    props.update(extra)
    return props


def adapter_props(
    *,
    component_type: str,
    adapter_cname: str,
    transport: str,
    message_protocol: str,
    direction: str,
    version: str,
    component_version: str,
    component_ns: str = "sap",
    swcv_name: str = "external",
    swcv_id: str | None = None,
    **extra,
) -> dict:
    """Build the metadata block every adapter message flow must carry.

    `version` is the full x.y.z variant version (e.g. "1.3.0");
    `component_version` is the two-part form CPI stores alongside it
    (e.g. "1.3"). They are not interchangeable.
    """
    props = {
        "ComponentType": component_type,
        "ComponentNS": component_ns,
        "ComponentSWCVName": swcv_name,
        "ComponentSWCVId": swcv_id if swcv_id is not None else version,
        "TransportProtocol": transport,
        "TransportProtocolVersion": version,
        "MessageProtocol": message_protocol,
        "MessageProtocolVersion": version,
        "direction": direction,
        "componentVersion": component_version,
        "cmdVariantUri": (
            f"ctype::AdapterVariant/cname::{adapter_cname}"
            f"/tp::{transport}/mp::{message_protocol}"
            f"/direction::{direction}/version::{version}"
        ),
        "Description": "",
    }
    props.update(extra)
    return props
