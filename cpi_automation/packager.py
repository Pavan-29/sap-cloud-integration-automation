"""
Packages a generated iFlow (+ resources) into the on-disk / zip project
structure SAP Cloud Integration's design-time API expects for an
Integration Designtime Artifact.
"""
from __future__ import annotations

import io
import zipfile
from datetime import datetime, timezone

from .spec import Spec

MANIFEST_TEMPLATE = """Manifest-Version: 1.0
Bundle-SymbolicName: {flow_id}; singleton:=true
Bundle-Name: {flow_name}
Bundle-Version: 1.0.0
SAP-BundleType: IntegrationFlow
SAP-NodeType: IFLMAP
SAP-RuntimeProfile: iflmap
"""

METAINFO_TEMPLATE = "#{timestamp}\n#Description={description}\n"

DOT_PROJECT_TEMPLATE = """<?xml version="1.0" encoding="UTF-8"?>
<projectDescription>
\t<name>{flow_id}</name>
\t<comment></comment>
\t<projects>
\t</projects>
\t<buildSpec>
\t</buildSpec>
\t<natures>
\t\t<nature>com.sap.ifl.project.support.project.nature</nature>
\t</natures>
</projectDescription>
"""


def build_project_zip(spec: Spec, iflow_xml: str, resources: dict[str, str]) -> bytes:
    """Assemble the iFlow design-time project as an in-memory zip.

    Structure mirrors what SAP Web UI produces / what the
    IntegrationDesigntimeArtifacts API expects as ArtifactContent:

        META-INF/MANIFEST.MF
        .project
        metainfo.prop
        src/main/resources/scenarioflows/integrationflow/<id>.iflw
        src/main/resources/parameters.prop
        src/main/resources/parameters.propdef
        src/main/resources/script/*.groovy
    """
    buf = io.BytesIO()
    now = datetime.now(timezone.utc).strftime("%a %b %d %H:%M:%S UTC %Y")

    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("META-INF/MANIFEST.MF", MANIFEST_TEMPLATE.format(flow_id=spec.id, flow_name=spec.name))
        zf.writestr(".project", DOT_PROJECT_TEMPLATE.format(flow_id=spec.id))
        zf.writestr("metainfo.prop", METAINFO_TEMPLATE.format(timestamp=now, description=spec.description))
        zf.writestr(f"src/main/resources/scenarioflows/integrationflow/{spec.id}.iflw", iflow_xml)
        zf.writestr("src/main/resources/parameters.prop", "")
        zf.writestr("src/main/resources/parameters.propdef", "[]")
        for filename, content in resources.items():
            zf.writestr(f"src/main/resources/script/{filename}", content)

    return buf.getvalue()
