"""
Declarative schema for describing a Cloud Integration flow.

A "spec" is the structured, machine-buildable representation that a
natural-language requirement gets translated into (by a human, or by an
LLM acting as the translator -- see docs/architecture.md). iflow_builder.py
turns a Spec into BPMN2 iFlow XML; packager.py wraps that into a
deployable Integration Designtime Artifact project.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")


class SpecError(ValueError):
    """Raised when a spec YAML file is structurally invalid."""


def _require(d: dict, key: str, ctx: str) -> Any:
    if key not in d or d[key] in (None, ""):
        raise SpecError(f"{ctx}: missing required field '{key}'")
    return d[key]


def _valid_id(value: str, ctx: str) -> str:
    if not _ID_RE.match(value):
        raise SpecError(
            f"{ctx}: '{value}' is not a valid CPI identifier "
            "(must start with a letter, then letters/digits/underscore only)"
        )
    return value


def _check_known_keys(d: dict, known: set[str], ctx: str) -> None:
    """Reject unrecognized keys instead of silently ignoring them.

    A YAML typo (e.g. 'sneder' for 'sender', 'heder' for 'headers') would
    otherwise parse fine and just produce a flow that's quietly missing
    whatever that key was supposed to configure -- a plausible-looking
    artifact that's wrong, which is exactly the failure mode worth
    refusing outright rather than guessing past.
    """
    unexpected = set(d) - known
    if not unexpected:
        return
    parts = []
    for key in sorted(str(k) for k in unexpected):
        close = difflib.get_close_matches(key, [str(k) for k in known], n=1)
        parts.append(f"'{key}'" + (f" (did you mean '{close[0]}'?)" if close else ""))
    raise SpecError(
        f"{ctx}: unexpected key(s): {', '.join(parts)}. "
        f"Recognized keys: {', '.join(sorted(str(k) for k in known))}."
    )


@dataclass
class Endpoint:
    """A sender adapter attached to the flow's Start Event."""
    adapter: str
    config: dict = field(default_factory=dict)


@dataclass
class Step:
    """One processing step in the integration process (or exception subprocess)."""
    type: str
    name: str
    config: dict = field(default_factory=dict)


@dataclass
class Spec:
    id: str
    name: str
    package_id: str
    package_name: str
    description: str = ""
    sender: Endpoint | None = None
    steps: list[Step] = field(default_factory=list)
    exception_steps: list[Step] = field(default_factory=list)

    @staticmethod
    def from_yaml(path: str | Path) -> Spec:
        path = Path(path)
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        return Spec.from_dict(raw)

    @staticmethod
    def from_dict(raw: dict) -> Spec:
        if not isinstance(raw, dict):
            raise SpecError("spec file must contain a YAML mapping at the top level")
        _check_known_keys(
            raw, {"id", "name", "description", "package", "sender", "steps", "exception_subprocess"}, "spec"
        )

        flow_id = _valid_id(str(_require(raw, "id", "spec")), "spec.id")
        name = str(_require(raw, "name", "spec"))

        pkg = raw.get("package")
        if not isinstance(pkg, dict):
            raise SpecError("spec.package: required section (id, name) is missing")
        _check_known_keys(pkg, {"id", "name"}, "spec.package")
        package_id = _valid_id(str(_require(pkg, "id", "spec.package")), "spec.package.id")
        package_name = str(_require(pkg, "name", "spec.package"))

        sender_raw = raw.get("sender")
        sender = None
        if sender_raw:
            _check_known_keys(sender_raw, {"adapter", "config"}, "spec.sender")
            adapter = str(_require(sender_raw, "adapter", "spec.sender")).upper()
            sender = Endpoint(adapter=adapter, config=sender_raw.get("config", {}) or {})

        steps = [_parse_step(s, i, "spec.steps") for i, s in enumerate(raw.get("steps", []) or [])]
        exception_steps = [
            _parse_step(s, i, "spec.exception_subprocess")
            for i, s in enumerate(raw.get("exception_subprocess", []) or [])
        ]

        if not steps:
            raise SpecError("spec.steps: at least one processing step is required")

        return Spec(
            id=flow_id,
            name=name,
            package_id=package_id,
            package_name=package_name,
            description=str(raw.get("description", "")),
            sender=sender,
            steps=steps,
            exception_steps=exception_steps,
        )


def _parse_step(raw: dict, index: int, ctx: str) -> Step:
    if not isinstance(raw, dict):
        raise SpecError(f"{ctx}[{index}]: each step must be a mapping")
    _check_known_keys(raw, {"type", "name", "config"}, f"{ctx}[{index}]")
    step_type = str(_require(raw, "type", f"{ctx}[{index}]")).lower()
    name = str(raw.get("name", f"{step_type}_{index + 1}"))
    config = dict(raw.get("config", {}) or {})

    if step_type == "router":
        # Branch steps are nested step lists too -- parse them into Step
        # objects here so the builder doesn't have to special-case raw dicts.
        parsed_branches = []
        for bi, branch in enumerate(config.get("branches") or []):
            if not isinstance(branch, dict):
                raise SpecError(f"{ctx}[{index}].branches[{bi}]: each branch must be a mapping")
            _check_known_keys(branch, {"name", "condition", "default", "steps"}, f"{ctx}[{index}].branches[{bi}]")
            branch = dict(branch)
            branch["steps"] = [
                _parse_step(s, si, f"{ctx}[{index}].branches[{bi}].steps")
                for si, s in enumerate(branch.get("steps") or [])
            ]
            parsed_branches.append(branch)
        config["branches"] = parsed_branches

    return Step(type=step_type, name=name, config=config)
