"""
Structural tests: no live tenant needed. These verify the generator
produces well-formed XML with the graph wired consistently (every
sequenceFlow/messageFlow endpoint resolves to a real element, every
process node has correct incoming/outgoing bookkeeping, the zip has the
expected layout) -- not that SAP's runtime accepts it byte-for-byte.
"""
from __future__ import annotations

import sys
import zipfile
import io
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from cpi_automation.spec import Spec, SpecError
from cpi_automation.iflow_builder import IFlowBuilder, NS
from cpi_automation.packager import build_project_zip

SPECS_DIR = Path(__file__).resolve().parents[1] / "specs"


def _q(tag: str) -> str:
    prefix, local = tag.split(":", 1)
    return f"{{{NS[prefix]}}}{local}"


def _build(spec_path: Path):
    spec = Spec.from_yaml(spec_path)
    xml_text, resources = IFlowBuilder(spec).build()
    root = ET.fromstring(xml_text)
    return spec, xml_text, resources, root


def _all_element_ids(root: ET.Element) -> set[str]:
    ids = set()
    for el in root.iter():
        if "id" in el.attrib:
            ids.add(el.attrib["id"])
    return ids


@pytest.mark.parametrize("spec_file", ["example_order_sync.yaml", "example_router.yaml"])
def test_generates_well_formed_xml(spec_file):
    spec, xml_text, resources, root = _build(SPECS_DIR / spec_file)
    assert root.tag == _q("bpmn2:definitions")
    assert xml_text.startswith('<?xml version="1.0" encoding="UTF-8"?>')


@pytest.mark.parametrize("spec_file", ["example_order_sync.yaml", "example_router.yaml"])
def test_all_flow_endpoints_resolve(spec_file):
    """Every sequenceFlow/messageFlow sourceRef/targetRef must point at an
    id that actually exists somewhere in the document (participant or
    process element)."""
    spec, xml_text, resources, root = _build(SPECS_DIR / spec_file)
    ids = _all_element_ids(root)
    for tag in ("bpmn2:sequenceFlow", "bpmn2:messageFlow"):
        for el in root.iter(_q(tag)):
            assert el.attrib["sourceRef"] in ids, f"{tag} {el.attrib['id']} sourceRef unresolved"
            assert el.attrib["targetRef"] in ids, f"{tag} {el.attrib['id']} targetRef unresolved"


@pytest.mark.parametrize("spec_file", ["example_order_sync.yaml", "example_router.yaml"])
def test_incoming_outgoing_reference_real_sequence_flows(spec_file):
    spec, xml_text, resources, root = _build(SPECS_DIR / spec_file)
    sequence_flow_ids = {el.attrib["id"] for el in root.iter(_q("bpmn2:sequenceFlow"))}
    for tag in ("bpmn2:incoming", "bpmn2:outgoing"):
        for el in root.iter(_q(tag)):
            assert el.text in sequence_flow_ids


def _props(el) -> dict:
    ext = el.find(_q("bpmn2:extensionElements"))
    if ext is None:
        return {}
    return {p.find("key").text: p.find("value").text for p in ext.findall(_q("ifl:property"))}


def test_order_sync_has_https_sender_and_http_receiver():
    spec, xml_text, resources, root = _build(SPECS_DIR / "example_order_sync.yaml")
    flows = {}
    for mf in root.iter(_q("bpmn2:messageFlow")):
        p = _props(mf)
        flows[(p.get("ComponentType"), p.get("direction"))] = p
    assert ("HTTPS", "Sender") in flows
    # CPI's receiver-side component is named HTTP even for https:// targets
    assert ("HTTP", "Receiver") in flows
    assert flows[("HTTPS", "Sender")]["urlPath"] == "/orders/sync"


def test_every_component_declares_a_variant_uri():
    """CPI rejects any component whose variant it cannot resolve
    ("This component X with version 1.0 is not supported"). Regression
    test for the first live deploy failure."""
    spec, xml_text, resources, root = _build(SPECS_DIR / "example_order_sync.yaml")
    checked = 0
    for tag in ("bpmn2:messageFlow", "bpmn2:callActivity", "bpmn2:serviceTask",
                "bpmn2:endEvent", "bpmn2:process", "bpmn2:collaboration", "bpmn2:subProcess"):
        for el in root.iter(_q(tag)):
            p = _props(el)
            assert p.get("cmdVariantUri"), f"{tag} {el.attrib.get('id')} has no cmdVariantUri"
            checked += 1
    assert checked > 5


def test_request_reply_is_a_service_task_not_call_activity():
    """A callActivity that owns an adapter message flow is rejected as
    "incompatible components" -- Request-Reply must be a serviceTask."""
    spec, xml_text, resources, root = _build(SPECS_DIR / "example_order_sync.yaml")
    service_tasks = list(root.iter(_q("bpmn2:serviceTask")))
    assert len(service_tasks) == 1
    assert _props(service_tasks[0])["activityType"] == "ExternalCall"

    call_activity_ids = {el.attrib["id"] for el in root.iter(_q("bpmn2:callActivity"))}
    mf_sources = {mf.attrib["sourceRef"] for mf in root.iter(_q("bpmn2:messageFlow"))}
    assert not (call_activity_ids & mf_sources), "no callActivity may own an adapter message flow"


def test_subprocess_sequence_flows_are_nested_inside_it():
    """Sequence flows must be declared inside the element owning both
    endpoints. Emitting a subprocess's internal flows at process level
    produced three "incompatible components" errors on a live deploy."""
    spec, xml_text, resources, root = _build(SPECS_DIR / "example_order_sync.yaml")
    sub = root.find(".//" + _q("bpmn2:subProcess"))
    assert sub is not None

    inner_ids = {el.attrib["id"] for el in sub.iter() if "id" in el.attrib}
    process = root.find(_q("bpmn2:process"))
    for sf in process.findall(_q("bpmn2:sequenceFlow")):  # direct children only
        assert sf.attrib["sourceRef"] not in inner_ids, (
            f"{sf.attrib['id']} connects subprocess-internal nodes but sits at process level")
    assert len(sub.findall(_q("bpmn2:sequenceFlow"))) >= 2


def test_order_sync_has_exception_subprocess():
    spec, xml_text, resources, root = _build(SPECS_DIR / "example_order_sync.yaml")
    sub_procs = list(root.iter(_q("bpmn2:subProcess")))
    assert len(sub_procs) == 1
    assert _props(sub_procs[0])["activityType"] == "ErrorEventSubProcessTemplate"
    assert sub_procs[0].find(_q("bpmn2:startEvent") + "/" + _q("bpmn2:errorEventDefinition")) is not None


def test_participant_names_have_no_whitespace():
    """CPI: "Whitespace not allowed in Sender name"."""
    spec, xml_text, resources, root = _build(SPECS_DIR / "example_order_sync.yaml")
    for p in root.iter(_q("bpmn2:participant")):
        name = p.attrib.get("name", "")
        if p.attrib.get(_q("ifl:type")) != "IntegrationProcess":
            assert " " not in name, f"participant name {name!r} contains whitespace"


def test_order_sync_collects_groovy_resources():
    spec, xml_text, resources, root = _build(SPECS_DIR / "example_order_sync.yaml")
    # 1 main-flow mapping script + 1 in the exception subprocess
    assert len(resources) == 2
    assert all(content.strip() for content in resources.values())
    # CPI resolves script names against src/main/resources/script/ itself,
    # so a path prefix here breaks the build
    for ca in root.iter(_q("bpmn2:callActivity")):
        p = _props(ca)
        if p.get("activityType") == "Script":
            assert "/" not in p["script"], "script property must be a bare filename"


def test_router_creates_two_independent_end_events():
    spec, xml_text, resources, root = _build(SPECS_DIR / "example_router.yaml")
    end_events = list(root.iter(_q("bpmn2:endEvent")))
    assert len(end_events) == 2
    gateways = list(root.iter(_q("bpmn2:exclusiveGateway")))
    assert len(gateways) == 1


def test_router_default_branch_has_no_condition_others_do():
    spec, xml_text, resources, root = _build(SPECS_DIR / "example_router.yaml")
    flows_from_gateway = [
        el for el in root.iter(_q("bpmn2:sequenceFlow"))
        if el.attrib["sourceRef"].startswith("ExclusiveGateway")
    ]
    assert len(flows_from_gateway) == 2

    gateway = next(root.iter(_q("bpmn2:exclusiveGateway")))
    default_ref = gateway.attrib.get("default")
    assert default_ref, "gateway must name its default branch via a 'default' attribute"
    assert default_ref in {sf.attrib["id"] for sf in flows_from_gateway}

    conditioned = [sf for sf in flows_from_gateway if sf.attrib["id"] != default_ref]
    assert len(conditioned) == 1
    props = {p.find("key").text: p.find("value").text for p in conditioned[0].iter(_q("ifl:property"))}
    assert props.get("expressionType") == "NonXML"

    # the condition must be a conditionExpression CHILD element; as an
    # ifl:property CPI reports "Enter a condition expression for the
    # sequence flow <name>" and refuses to build
    cond = conditioned[0].find(_q("bpmn2:conditionExpression"))
    assert cond is not None and cond.text.strip()
    assert cond.attrib[_q("xsi:type")] == "bpmn2:tFormalExpression"


def test_receiver_system_names_are_unique():
    """Two receivers sharing a system name collide at build time with
    "multiple occurrences of ID value 'clientConfig_...'"."""
    spec, xml_text, resources, root = _build(SPECS_DIR / "example_router.yaml")
    names = [p.attrib["name"] for p in root.iter(_q("bpmn2:participant"))]
    assert len(names) == len(set(names)), f"duplicate participant names: {names}"


@pytest.mark.parametrize("spec_file", ["example_order_sync.yaml", "example_router.yaml"])
def test_project_zip_has_expected_layout(spec_file):
    spec, xml_text, resources, root = _build(SPECS_DIR / spec_file)
    zip_bytes = build_project_zip(spec, xml_text, resources)
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        names = set(zf.namelist())
        assert "META-INF/MANIFEST.MF" in names
        assert ".project" in names
        assert "metainfo.prop" in names
        assert f"src/main/resources/scenarioflows/integrationflow/{spec.id}.iflw" in names
        for filename in resources:
            assert f"src/main/resources/script/{filename}" in names
        # the packaged .iflw must itself be the exact same well-formed XML
        packaged_xml = zf.read(f"src/main/resources/scenarioflows/integrationflow/{spec.id}.iflw").decode("utf-8")
        ET.fromstring(packaged_xml)  # raises if malformed


def test_router_step_must_be_last_in_its_list():
    bad_spec = Spec.from_dict({
        "id": "Bad",
        "name": "Bad",
        "package": {"id": "Pkg", "name": "Pkg"},
        "steps": [
            {"type": "router", "name": "R", "config": {"branches": [
                {"name": "A", "steps": [{"type": "content_modifier", "name": "x", "config": {"body": "x"}}]},
            ]}},
            {"type": "content_modifier", "name": "after", "config": {"body": "y"}},
        ],
    })
    with pytest.raises(ValueError):
        IFlowBuilder(bad_spec).build()


def test_spec_rejects_missing_required_fields():
    with pytest.raises(SpecError):
        Spec.from_dict({"name": "No Id"})


def test_spec_rejects_invalid_id():
    with pytest.raises(SpecError):
        Spec.from_dict({
            "id": "bad id!",
            "name": "x",
            "package": {"id": "Pkg", "name": "Pkg"},
            "steps": [{"type": "content_modifier", "name": "s", "config": {"body": "x"}}],
        })
