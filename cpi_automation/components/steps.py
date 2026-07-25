"""
Property builders for straight-line flow steps.

Router, Request-Reply and the exception subprocess are structurally
special and are wired directly in iflow_builder.py.
"""
from __future__ import annotations

from xml.sax.saxutils import escape

from . import metadata


def _table(entries: list[dict]) -> str:
    """Serialize Content Modifier header/property entries into the row/cell
    format CPI stores. Encoding taken from a real SAP-generated .iflw."""
    rows = []
    for e in entries:
        name = e.get("name")
        if not name:
            raise ValueError("content_modifier: each header/property entry needs a 'name'")
        value = str(e.get("value", ""))
        # 'expression' lets the value use ${...}; 'constant' is literal text
        kind = "expression" if "${" in value else e.get("type", "constant")
        rows.append(
            "<row>"
            f"<cell id='Action'>Create</cell>"
            f"<cell id='Type'>{escape(kind)}</cell>"
            f"<cell id='Value'>{escape(value)}</cell>"
            f"<cell id='Default'></cell>"
            f"<cell id='Name'>{escape(str(name))}</cell>"
            f"<cell id='Datatype'>{escape(str(e.get('datatype', '')))}</cell>"
            "</row>"
        )
    return "".join(rows)


def content_modifier(config: dict) -> dict:
    """Content Modifier -- sets message headers and/or exchange properties.

    Body manipulation is intentionally not handled here: this reference
    had no Content Modifier that sets a body, so the property name for it
    is unverified. Use a `groovy_script` step for body changes, where
    message.setBody() is documented and stable.
    """
    headers = config.get("headers") or []
    properties = config.get("properties") or []
    if config.get("body") is not None:
        raise ValueError(
            "content_modifier: setting 'body' is not supported -- use a "
            "'groovy_script' step with message.setBody() instead"
        )
    if not headers and not properties:
        raise ValueError("content_modifier: needs at least one of config.headers / config.properties")

    return metadata.step_props(
        metadata.ENRICHER,
        activityType="Enricher",
        bodyType="expression",
        headerTable=_table(headers),
        propertyTable=_table(properties),
        wrapContent="",
    )


def groovy_script(script_resource: str) -> dict:
    """Groovy script step. `script` is the bare resource filename -- CPI
    resolves it against src/main/resources/script/ itself, so a path
    prefix here makes the artifact fail to build."""
    return metadata.step_props(
        metadata.GROOVY_SCRIPT,
        activityType="Script",
        subActivityType="GroovyScript",
        script=script_resource,
    )


def external_call() -> dict:
    """Request-Reply. Rendered as a bpmn2:serviceTask, not a callActivity --
    CPI rejects a sequence flow into a callActivity that owns an adapter
    message flow ("incompatible components")."""
    return metadata.step_props(metadata.EXTERNAL_CALL, activityType="ExternalCall")


def exclusive_gateway() -> dict:
    return metadata.step_props(
        metadata.EXCLUSIVE_GATEWAY,
        activityType="ExclusiveGateway",
        throwException="false",
    )
