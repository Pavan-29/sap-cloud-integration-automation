"""
BPMN2 / SAP Cloud Integration ".iflw" generator.

Builds an Integration Process from a `Spec`: a collaboration with
sender/receiver participants and adapter message flows, a process
containing the step chain, and a BPMNDiagram laid out left-to-right.

Structure and component metadata were derived from a real SAP-generated
.iflw and confirmed by a successful deploy to a live tenant. Details that
CPI's validator enforces, and that are easy to get wrong:

  * every element carries a `cmdVariantUri` + `componentVersion`
    (see components/metadata.py) -- unknown variants are rejected
  * Request-Reply is a `bpmn2:serviceTask`, NOT a `callActivity`; a
    callActivity owning an adapter message flow is an "incompatible
    components" error
  * child order within events is extensionElements, incoming/outgoing,
    then the event definition
  * participant names must not contain whitespace
  * an exclusive gateway needs its default branch as a `default`
    attribute on the element, not only on the sequence flow
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from .components import adapters, metadata
from .components import steps as step_builders
from .spec import Spec, Step

NS = {
    "bpmn2": "http://www.omg.org/spec/BPMN/20100524/MODEL",
    "bpmndi": "http://www.omg.org/spec/BPMN/20100524/DI",
    "dc": "http://www.omg.org/spec/DD/20100524/DC",
    "di": "http://www.omg.org/spec/DD/20100524/DI",
    "ifl": "http:///com.sap.ifl.model/Ifl.xsd",
    "xsi": "http://www.w3.org/2001/XMLSchema-instance",
}
for _prefix, _uri in NS.items():
    ET.register_namespace(_prefix, _uri)


def _q(tag: str) -> str:
    prefix, local = tag.split(":", 1)
    return f"{{{NS[prefix]}}}{local}"


def _system_name(raw: str) -> str:
    """Participant/system names must not contain whitespace."""
    cleaned = re.sub(r"[^A-Za-z0-9_]+", "_", raw).strip("_")
    return cleaned or "System"


# Kept next to the dispatch logic that implements them (_build_activity_node,
# _process_step_list, _add_router, _add_exception_subprocess) so the CLI's
# `capabilities` command can print this without a second, driftable copy.
SUPPORTED_STEP_TYPES: tuple[tuple[str, str], ...] = (
    ("content_modifier", "Sets message headers and/or exchange properties (not body -- use groovy_script)."),
    ("groovy_script / mapping", "Inline Groovy via com.sap.gateway.ip.core.customdev.util.Message."),
    ("request_reply", "Calls a receiver adapter and waits for the response."),
    ("router", "Exclusive gateway with named branches; a branch may end in a 'send' step, "
               "but branches cannot nest another router."),
    ("send", "Fire-and-forget to a send-only adapter (e.g. MAIL); must be the last step in its list "
             "(top level, a router branch, or the exception subprocess)."),
    ("exception_subprocess", "Top-level spec key, not a step type -- a global error handler subprocess."),
)


COLLABORATION_PROPS = metadata.step_props(
    metadata.IFLOW_CONFIG,
    namespaceMapping="",
    allowedHeaderList="*",
    httpSessionHandling="onIntegrationFlow",
    ServerTrace="false",
    returnExceptionToSender="false",
    log="All events",
)

PROCESS_PROPS = metadata.step_props(
    metadata.INTEGRATION_PROCESS,
    transactionTimeout="30",
    transactionalHandling="Required",
)


class IFlowBuilder:
    LANE_Y = 150
    START_X = 292
    STEP_DX = 160
    NODE_W = 100
    NODE_H = 60

    def __init__(self, spec: Spec):
        self.spec = spec
        self.resources: dict[str, str] = {}

        self._counters: dict[str, int] = {}
        self.participants: list[dict] = []
        self.message_flows: list[dict] = []
        self.sequence_flows: list[dict] = []

        self.nodes: dict[str, ET.Element] = {}
        self.node_order: list[str] = []
        self.all_nodes: dict[str, ET.Element] = {}
        self.shapes: dict[str, tuple] = {}
        self.gateway_defaults: dict[str, str] = {}

        # sequence flows must be declared inside the element that owns
        # both endpoints -- a subprocess's internal flows belong to the
        # subProcess, not the process, or CPI reports the connection as
        # being "between incompatible components"
        self._sf_container: ET.Element | None = None
        self.sf_owner: dict[str, ET.Element | None] = {}
        self._used_systems: set[str] = set()
        self._used_resource_names: set[str] = set()

        self._x = self.START_X

    def _unique_system(self, base: str) -> str:
        """Participant/system names feed generated component IDs, so two
        receivers sharing a name collide at build time with
        "multiple occurrences of ID value 'clientConfig_...'"."""
        name = _system_name(base)
        if name in self._used_systems:
            i = 2
            while f"{name}_{i}" in self._used_systems:
                i += 1
            name = f"{name}_{i}"
        self._used_systems.add(name)
        return name

    def _unique_resource_name(self, base: str) -> str:
        """Groovy resource filenames are derived from the step name, so two
        steps sharing a name (e.g. identically-named steps in different
        router branches, or a name reused between the main flow and the
        exception subprocess) would otherwise collide on the same zip
        entry -- the second script's content silently overwrites the
        first's, and both call activities end up running whichever script
        wrote last, even though the generated XML is well-formed and both
        `script` properties still resolve. Suffix on collision instead."""
        stem, dot, ext = base.rpartition(".")
        stem, ext = (stem, ext) if dot else (base, "")
        name = base
        if name in self._used_resource_names:
            i = 2
            while (candidate := f"{stem}_{i}{'.' + ext if ext else ''}") in self._used_resource_names:
                i += 1
            name = candidate
        self._used_resource_names.add(name)
        return name

    # -- helpers ------------------------------------------------------
    def _next_id(self, prefix: str) -> str:
        n = self._counters.get(prefix, 0) + 1
        self._counters[prefix] = n
        return f"{prefix}_{n}"

    @staticmethod
    def _extension(el: ET.Element, props: dict) -> ET.Element:
        ext = ET.SubElement(el, _q("bpmn2:extensionElements"))
        for k, v in props.items():
            prop = ET.SubElement(ext, _q("ifl:property"))
            ET.SubElement(prop, "key").text = str(k)
            ET.SubElement(prop, "value").text = "" if v is None else str(v)
        return ext

    def _connect(self, source_id: str, target_id: str, *, name: str | None = None,
                 condition: str | None = None, is_default: bool = False) -> str:
        sf_id = self._next_id("SequenceFlow")
        self.sequence_flows.append({
            "id": sf_id, "source": source_id, "target": target_id,
            "name": name, "condition": condition, "is_default": is_default,
        })
        if is_default:
            self.gateway_defaults[source_id] = sf_id
        self.sf_owner[sf_id] = self._sf_container
        return sf_id

    def _place(self, node_id: str, el: ET.Element, shape: tuple) -> None:
        self.nodes[node_id] = el
        self.node_order.append(node_id)
        self.all_nodes[node_id] = el
        self.shapes[node_id] = shape

    # -- public -------------------------------------------------------
    def build(self) -> tuple[str, dict[str, str]]:
        start_id = self._add_start_event()
        last_id = self._process_step_list(self.spec.steps, start_id)
        if last_id is not None:
            self._add_end_event(last_id)
        if self.spec.exception_steps:
            self._add_exception_subprocess(self.spec.exception_steps)
        return self._render(), self.resources

    # -- events -------------------------------------------------------
    def _add_start_event(self) -> str:
        node_id = self._next_id("StartEvent")
        el = ET.Element(_q("bpmn2:startEvent"), {"id": node_id, "name": "Start"})
        self._extension(el, metadata.step_props(metadata.MESSAGE_START_EVENT))
        ET.SubElement(el, _q("bpmn2:messageEventDefinition"))
        self._place(node_id, el, (self._x, self.LANE_Y + 14, 32, 32))

        if self.spec.sender:
            self._add_sender(node_id)
        self._x += self.STEP_DX
        return node_id

    def _add_sender(self, start_event_id: str) -> None:
        system = self._unique_system(self.spec.sender.config.get("system") or f"{self.spec.sender.adapter}_Sender")
        participant_id = self._next_id("Participant")
        self.participants.append({
            "id": participant_id, "type": "EndpointSender", "name": system,
            "props": {"ifl:type": "EndpointSender", "enableBasicAuthentication": "false"},
        })
        self.shapes[participant_id] = (66, self.LANE_Y - 40, 100, 140)

        mf_id = self._next_id("MessageFlow")
        props = adapters.build_sender(
            self.spec.sender.adapter, self.spec.sender.config,
            name=system, system=system,
        )
        self.message_flows.append({
            "id": mf_id, "source": participant_id, "target": start_event_id,
            "name": self.spec.sender.adapter, "props": props,
        })

    def _add_end_event(self, incoming_id: str, *, x: float | None = None, y: float | None = None,
                        name: str | None = None, condition: str | None = None,
                        is_default: bool = False) -> str:
        node_id = self._next_id("EndEvent")
        el = ET.Element(_q("bpmn2:endEvent"), {"id": node_id, "name": "End"})
        self._extension(el, metadata.step_props(metadata.MESSAGE_END_EVENT))
        ET.SubElement(el, _q("bpmn2:messageEventDefinition"))
        px = self._x if x is None else x
        py = (self.LANE_Y + 14) if y is None else y
        self._place(node_id, el, (px, py, 32, 32))
        self._connect(incoming_id, node_id, name=name, condition=condition, is_default=is_default)
        if x is None:
            self._x += self.STEP_DX
        return node_id

    # -- step chain ---------------------------------------------------
    def _process_step_list(self, step_list: list[Step], incoming_id: str) -> str | None:
        last_id = incoming_id
        for i, step in enumerate(step_list):
            if step.type == "router":
                if i != len(step_list) - 1:
                    raise ValueError(
                        f"step '{step.name}': a router must be the last step in its list "
                        "-- each branch terminates the flow independently"
                    )
                self._add_router(step, last_id)
                return None
            if step.type == "send":
                if i != len(step_list) - 1:
                    raise ValueError(
                        f"step '{step.name}': a 'send' step must be last -- it terminates "
                        "the flow with an end event that hands the message to the receiver"
                    )
                self._add_send(step, last_id)
                return None
            node_id, el = self._build_activity_node(step)
            self._place(node_id, el, self.shapes[node_id])
            self._connect(last_id, node_id)
            self._x += self.STEP_DX
            last_id = node_id
        return last_id

    def _build_activity_node(self, step: Step) -> tuple[str, ET.Element]:
        if step.type == "content_modifier":
            props, tag, prefix = step_builders.content_modifier(step.config), "bpmn2:callActivity", "CallActivity"
        elif step.type in ("groovy_script", "mapping"):
            script = step.config.get("groovy")
            if not script:
                raise ValueError(f"step '{step.name}' ({step.type}): config.groovy inline script text is required")
            base_filename = re.sub(r"[^A-Za-z0-9_]+", "_", step.name.strip()) + ".groovy"
            filename = self._unique_resource_name(base_filename)
            self.resources[filename] = script
            props, tag, prefix = (
                step_builders.groovy_script(filename, step.config), "bpmn2:callActivity", "CallActivity",
            )
        elif step.type == "request_reply":
            return self._build_request_reply(step)
        else:
            raise ValueError(f"step '{step.name}': unsupported step type '{step.type}'")

        node_id = self._next_id(prefix)
        el = ET.Element(_q(tag), {"id": node_id, "name": step.name})
        self._extension(el, props)
        self.shapes[node_id] = (self._x, self.LANE_Y, self.NODE_W, self.NODE_H)
        return node_id, el

    def _build_request_reply(self, step: Step) -> tuple[str, ET.Element]:
        receiver = step.config.get("receiver")
        if not receiver or "adapter" not in receiver:
            raise ValueError(f"step '{step.name}' (request_reply): config.receiver.adapter is required")

        node_id = self._next_id("ServiceTask")
        el = ET.Element(_q("bpmn2:serviceTask"), {"id": node_id, "name": step.name})
        self._extension(el, step_builders.external_call(step.config))
        self.shapes[node_id] = (self._x, self.LANE_Y, self.NODE_W, self.NODE_H)

        rcfg = receiver.get("config", {}) or {}
        system = self._unique_system(rcfg.get("system") or f"{receiver['adapter']}_{step.name}")
        participant_id = self._next_id("Participant")
        self.participants.append({
            "id": participant_id, "type": "EndpointRecevier", "name": system,
            "props": {"ifl:type": "EndpointRecevier"},
        })
        self.shapes[participant_id] = (self._x, self.LANE_Y + 200, 100, 140)

        mf_id = self._next_id("MessageFlow")
        props = adapters.build_receiver(receiver["adapter"], rcfg, name=system, system=system)
        self.message_flows.append({
            "id": mf_id, "source": node_id, "target": participant_id,
            "name": receiver["adapter"], "props": props,
        })
        return node_id, el

    def _attach_receiver_to_end(self, end_id: str, receiver: dict | None, step_name: str, *,
                                 shape: tuple[float, float, float, float]) -> None:
        """Attach a receiver-only message flow (e.g. Mail) from an end event
        that already exists. Shared by top-level `send` steps, `send`
        steps that terminate a router branch, and the exception
        subprocess's `send` -- one place that builds the participant +
        message flow so the three call sites can't drift apart."""
        if not receiver or "adapter" not in receiver:
            raise ValueError(f"step '{step_name}' (send): config.receiver.adapter is required")
        rcfg = receiver.get("config", {}) or {}
        system = self._unique_system(rcfg.get("system") or f"{receiver['adapter']}_{step_name}")

        participant_id = self._next_id("Participant")
        self.participants.append({
            "id": participant_id, "type": "EndpointRecevier", "name": system,
            "props": {"ifl:type": "EndpointRecevier"},
        })
        self.shapes[participant_id] = shape

        mf_id = self._next_id("MessageFlow")
        props = adapters.build_receiver(receiver["adapter"], rcfg, name=system, system=system)
        self.message_flows.append({
            "id": mf_id, "source": end_id, "target": participant_id,
            "name": receiver["adapter"], "props": props,
        })

    def _add_send(self, step: Step, incoming_id: str) -> None:
        """Fire-and-forget send to a receiver (e.g. Mail).

        Send-only adapters cannot sit on a Request-Reply -- CPI reports
        "<name> is not supported for the adapter". They attach to the
        end event instead, which is also what SAP's own editor produces.
        """
        end_id = self._add_end_event(incoming_id)
        self._attach_receiver_to_end(
            end_id, step.config.get("receiver"), step.name,
            shape=(self._x, self.LANE_Y + 200, 100, 140),
        )

    # -- router -------------------------------------------------------
    def _add_router(self, step: Step, incoming_id: str) -> None:
        branches = step.config.get("branches")
        if not branches:
            raise ValueError(f"step '{step.name}' (router): config.branches is required and must be non-empty")

        gw_id = self._next_id("ExclusiveGateway")
        el = ET.Element(_q("bpmn2:exclusiveGateway"), {"id": gw_id, "name": step.name})
        self._extension(el, step_builders.exclusive_gateway(step.config))
        self._place(gw_id, el, (self._x, self.LANE_Y + 10, 40, 40))
        self._connect(incoming_id, gw_id)
        gw_x = self._x

        default_branch = next((b for b in branches if b.get("default")), branches[-1])
        max_x = gw_x + self.STEP_DX
        base_lane_y = self.LANE_Y

        for i, branch in enumerate(branches):
            branch_steps = branch.get("steps") or []
            if not branch_steps:
                raise ValueError(f"router '{step.name}': branch '{branch.get('name', '?')}' has no steps")

            self._x = gw_x + self.STEP_DX
            self.LANE_Y = base_lane_y + i * 180
            is_default = branch is default_branch

            last_id = gw_id
            first_connected = False
            send_step: Step | None = None
            for j, s in enumerate(branch_steps):
                if s.type == "router":
                    raise ValueError(
                        f"router '{step.name}': branch '{branch.get('name', '?')}' step '{s.name}': "
                        "nested router steps are not supported -- routing only goes one level deep"
                    )
                if s.type == "send":
                    if j != len(branch_steps) - 1:
                        raise ValueError(
                            f"router '{step.name}': branch '{branch.get('name', '?')}': 'send' step "
                            f"'{s.name}' must be last in its branch"
                        )
                    send_step = s
                    break
                node_id, node_el = self._build_activity_node(s)
                self._place(node_id, node_el, self.shapes[node_id])
                if not first_connected:
                    self._connect(
                        gw_id, node_id, name=branch.get("name"),
                        condition=None if is_default else branch.get("condition"),
                        is_default=is_default,
                    )
                    first_connected = True
                else:
                    self._connect(last_id, node_id)
                self._x += self.STEP_DX
                last_id = node_id

            if first_connected:
                end_id = self._add_end_event(last_id, x=self._x, y=self.LANE_Y + 14)
            else:
                # the branch's only step is `send` -- the gateway connects
                # straight to the end event, so THAT sequence flow is the
                # one that must carry the branch's name/condition/default
                end_id = self._add_end_event(
                    gw_id, x=self._x, y=self.LANE_Y + 14, name=branch.get("name"),
                    condition=None if is_default else branch.get("condition"),
                    is_default=is_default,
                )
            if send_step is not None:
                self._attach_receiver_to_end(
                    end_id, send_step.config.get("receiver"), send_step.name,
                    shape=(self._x + 120, self.LANE_Y - 20, 100, 140),
                )
            max_x = max(max_x, self._x)

        self.LANE_Y = base_lane_y
        self._x = max_x

    # -- exception subprocess -----------------------------------------
    def _add_exception_subprocess(self, step_list: list[Step]) -> None:
        sub_id = self._next_id("SubProcess")
        sub_el = ET.Element(_q("bpmn2:subProcess"), {"id": sub_id, "name": "Exception Subprocess"})
        self._extension(sub_el, metadata.step_props(
            metadata.ERROR_SUBPROCESS, activityType="ErrorEventSubProcessTemplate"))

        saved_x, saved_lane_y = self._x, self.LANE_Y
        self._x = 350
        self.LANE_Y = saved_lane_y + 400
        self._sf_container = sub_el

        start_id = self._next_id("StartEvent")
        start_el = ET.SubElement(sub_el, _q("bpmn2:startEvent"), {"id": start_id, "name": "Error Start"})
        err_def = ET.SubElement(start_el, _q("bpmn2:errorEventDefinition"))
        self._extension(err_def, metadata.step_props(
            metadata.ERROR_START_EVENT, activityType="StartErrorEvent"))
        self.all_nodes[start_id] = start_el
        self.shapes[start_id] = (self._x, self.LANE_Y + 14, 32, 32)
        self._x += self.STEP_DX

        last_id = start_id
        send_step: Step | None = None
        for i, step in enumerate(step_list):
            if step.type == "router":
                raise ValueError("exception_subprocess: router steps are not supported inside the error handler")
            if step.type == "send":
                if i != len(step_list) - 1:
                    raise ValueError(f"exception_subprocess: 'send' step '{step.name}' must be last")
                send_step = step
                break
            node_id, node_el = self._build_activity_node(step)
            sub_el.append(node_el)
            self.all_nodes[node_id] = node_el
            self._connect(last_id, node_id)
            self._x += self.STEP_DX
            last_id = node_id

        end_id = self._next_id("EndEvent")
        end_el = ET.SubElement(sub_el, _q("bpmn2:endEvent"), {"id": end_id, "name": "End"})
        self._extension(end_el, metadata.step_props(metadata.MESSAGE_END_EVENT))
        ET.SubElement(end_el, _q("bpmn2:messageEventDefinition"))
        self.all_nodes[end_id] = end_el
        self.shapes[end_id] = (self._x, self.LANE_Y + 14, 32, 32)
        self._connect(last_id, end_id)

        if send_step is not None:
            self._attach_receiver_to_end(
                end_id, send_step.config.get("receiver"), send_step.name,
                shape=(self._x + 120, self.LANE_Y - 20, 100, 140),
            )

        self._sf_container = None
        self._place(sub_id, sub_el, (300, self.LANE_Y - 60, self._x - 300 + 100, 180))
        self._x, self.LANE_Y = saved_x, saved_lane_y

    # -- wiring -------------------------------------------------------
    def _wire_incoming_outgoing(self) -> None:
        incoming: dict[str, list[str]] = {}
        outgoing: dict[str, list[str]] = {}
        for sf in self.sequence_flows:
            outgoing.setdefault(sf["source"], []).append(sf["id"])
            incoming.setdefault(sf["target"], []).append(sf["id"])

        for node_id, el in self.all_nodes.items():
            # insert after extensionElements but before any event definition
            insert_at = 0
            for i, child in enumerate(list(el)):
                if child.tag.split("}")[-1] == "extensionElements":
                    insert_at = i + 1
                    break
            for sf_id in incoming.get(node_id, []):
                e = ET.Element(_q("bpmn2:incoming"))
                e.text = sf_id
                el.insert(insert_at, e)
                insert_at += 1
            for sf_id in outgoing.get(node_id, []):
                e = ET.Element(_q("bpmn2:outgoing"))
                e.text = sf_id
                el.insert(insert_at, e)
                insert_at += 1

            if node_id in self.gateway_defaults:
                el.set("default", self.gateway_defaults[node_id])

    # -- render -------------------------------------------------------
    def _render(self) -> str:
        definitions = ET.Element(_q("bpmn2:definitions"), {
            "id": "Definitions_1",
            f"{{{NS['xsi']}}}schemaLocation": "http://www.omg.org/spec/BPMN/20100524/MODEL BPMN20.xsd",
        })

        collab = ET.SubElement(definitions, _q("bpmn2:collaboration"),
                               {"id": "Collaboration_1", "name": "Default Collaboration"})
        self._extension(collab, COLLABORATION_PROPS)

        for p in self.participants:
            p_el = ET.SubElement(collab, _q("bpmn2:participant"), {
                "id": p["id"], "name": p["name"], f"{{{NS['ifl']}}}type": p["type"],
            })
            self._extension(p_el, p["props"])

        proc_participant_id = "Participant_Process_1"
        proc_p = ET.SubElement(collab, _q("bpmn2:participant"), {
            "id": proc_participant_id, "name": "Integration Process",
            f"{{{NS['ifl']}}}type": "IntegrationProcess", "processRef": "Process_1",
        })
        self._extension(proc_p, {"ifl:type": "IntegrationProcess"})

        for mf in self.message_flows:
            mf_el = ET.SubElement(collab, _q("bpmn2:messageFlow"), {
                "id": mf["id"], "name": mf["name"], "sourceRef": mf["source"], "targetRef": mf["target"],
            })
            self._extension(mf_el, mf["props"])

        process = ET.SubElement(definitions, _q("bpmn2:process"),
                                {"id": "Process_1", "name": "Integration Process"})
        self._extension(process, PROCESS_PROPS)

        self._wire_incoming_outgoing()
        for node_id in self.node_order:
            process.append(self.nodes[node_id])

        for sf in self.sequence_flows:
            attrs = {"id": sf["id"], "sourceRef": sf["source"], "targetRef": sf["target"]}
            if sf["name"]:
                attrs["name"] = sf["name"]
            container = self.sf_owner.get(sf["id"]) or process
            sf_el = ET.SubElement(container, _q("bpmn2:sequenceFlow"), attrs)
            if sf["condition"]:
                # the condition lives in a conditionExpression CHILD element,
                # not an ifl:property -- as an ifl:property CPI reports
                # "Enter a condition expression for the sequence flow <name>"
                self._extension(sf_el, metadata.step_props(
                    metadata.GATEWAY_ROUTE, expressionType="NonXML"))
                cond = ET.SubElement(sf_el, _q("bpmn2:conditionExpression"), {
                    "id": f"FormalExpression_{sf['id']}",
                    f"{{{NS['xsi']}}}type": "bpmn2:tFormalExpression",
                })
                cond.text = sf["condition"]

        self._add_diagram(definitions, proc_participant_id)

        ET.indent(definitions, space="  ")
        xml_text = ET.tostring(definitions, encoding="UTF-8", xml_declaration=True).decode("utf-8")
        return xml_text.replace(
            "<?xml version='1.0' encoding='UTF-8'?>", '<?xml version="1.0" encoding="UTF-8"?>')

    def _add_diagram(self, definitions: ET.Element, proc_participant_id: str) -> None:
        diagram = ET.SubElement(definitions, _q("bpmndi:BPMNDiagram"), {"id": "BPMNDiagram_1"})
        plane = ET.SubElement(diagram, _q("bpmndi:BPMNPlane"),
                              {"id": "BPMNPlane_1", "bpmnElement": "Collaboration_1"})

        max_x = max((x + w for x, y, w, h in self.shapes.values()), default=400.0)
        max_y = max((y + h for x, y, w, h in self.shapes.values()), default=300.0)
        proc_shape = ET.SubElement(plane, _q("bpmndi:BPMNShape"), {
            "id": f"BPMNShape_{proc_participant_id}", "bpmnElement": proc_participant_id})
        ET.SubElement(proc_shape, _q("dc:Bounds"), {
            "x": "240", "y": "80", "width": str(max_x - 180), "height": str(max_y - 40)})

        for elem_id, (x, y, w, h) in self.shapes.items():
            shape = ET.SubElement(plane, _q("bpmndi:BPMNShape"),
                                  {"id": f"BPMNShape_{elem_id}", "bpmnElement": elem_id})
            ET.SubElement(shape, _q("dc:Bounds"),
                          {"x": str(x), "y": str(y), "width": str(w), "height": str(h)})

        for mf in self.message_flows:
            self._add_edge(plane, mf["id"], mf["source"], mf["target"])
        for sf in self.sequence_flows:
            self._add_edge(plane, sf["id"], sf["source"], sf["target"])

    def _add_edge(self, plane: ET.Element, edge_id: str, source: str, target: str) -> None:
        edge = ET.SubElement(plane, _q("bpmndi:BPMNEdge"),
                             {"id": f"BPMNEdge_{edge_id}", "bpmnElement": edge_id,
                              "sourceElement": f"BPMNShape_{source}", "targetElement": f"BPMNShape_{target}"})
        sx, sy, sw, sh = self.shapes.get(source, (0, 0, 0, 0))
        tx, ty, tw, th = self.shapes.get(target, (0, 0, 0, 0))
        ET.SubElement(edge, _q("di:waypoint"), {"x": str(sx + sw), "y": str(sy + sh / 2), "xsi:type": "dc:Point"})
        ET.SubElement(edge, _q("di:waypoint"), {"x": str(tx), "y": str(ty + th / 2), "xsi:type": "dc:Point"})
