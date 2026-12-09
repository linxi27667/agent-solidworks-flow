"""Mechanical Design-for-Manufacturing (DFM) and drawing metadata compliance engine."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from .protocol import ModelSnapshot


@dataclass(slots=True)
class DfmFinding:
    rule_id: str
    severity: str  # "error" | "warning" | "info"
    title: str
    message: str
    suggestion: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def audit_model_dfm(
    snapshot: ModelSnapshot,
    *,
    required_properties: tuple[str, ...] = ("Material", "PartNo"),
    min_wall_thickness_mm: float = 1.5,
) -> dict[str, Any]:
    """Run deterministic DFM and metadata compliance gates against a CAD model snapshot."""
    findings: list[DfmFinding] = []

    # 1. Zero rebuild errors gate
    rebuild_errors = [i for i in snapshot.rebuild_issues if i.severity == "error"]
    if rebuild_errors:
        findings.append(
            DfmFinding(
                rule_id="DFM-REBUILD-001",
                severity="error",
                title="Active SolidWorks rebuild errors",
                message=f"Model has {len(rebuild_errors)} rebuild error(s): {rebuild_errors[0].feature_name}.",
                suggestion="Resolve all What's Wrong errors before releasing or exporting STEP/DXF.",
            )
        )

    # 2. Required custom properties gate
    for prop in required_properties:
        val = snapshot.custom_properties.get(prop, "").strip()
        if not val or val.lower() in ("unknown", "tbd", "none"):
            findings.append(
                DfmFinding(
                    rule_id=f"DFM-META-{prop.upper()}",
                    severity="error",
                    title=f"Missing required custom property '{prop}'",
                    message=f"Custom property '{prop}' is blank or placeholder.",
                    suggestion=f"Populate '{prop}' in SolidWorks File Properties so BOM/PLM sync succeeds.",
                )
            )

    # 3. Positive solid volume / mass gate
    if snapshot.doc_type == "PART" and snapshot.mass_props.volume_mm3 <= 0.0:
        findings.append(
            DfmFinding(
                rule_id="DFM-GEO-001",
                severity="error",
                title="Empty or zero-volume part body",
                message="Part snapshot reports 0 mm^3 solid volume.",
                suggestion="Verify base solid feature exists and is not suppressed.",
            )
        )

    # 4. Minimum sheet/plate thickness check
    thickness_dims = [
        d for d in snapshot.dimensions.values() if d.role == "thickness" or "thickness" in d.name.lower()
    ]
    for dim in thickness_dims:
        if dim.value_mm < min_wall_thickness_mm:
            findings.append(
                DfmFinding(
                    rule_id="DFM-THICK-001",
                    severity="warning",
                    title="Thin plate / wall thickness warning",
                    message=f"Dimension '{dim.name}' = {dim.value_mm} mm is below threshold {min_wall_thickness_mm} mm.",
                    suggestion="Confirm laser cutting warpage and structural stiffness tolerance.",
                )
            )

    # 5. Sheet metal bend radius >= thickness guideline
    bend_dims = [d for d in snapshot.dimensions.values() if d.role == "bend_radius"]
    if bend_dims and thickness_dims:
        min_t = min(d.value_mm for d in thickness_dims)
        for bdim in bend_dims:
            if bdim.value_mm < min_t * 0.8:
                findings.append(
                    DfmFinding(
                        rule_id="DFM-SM-BEND-001",
                        severity="warning",
                        title="Tight sheet-metal bend radius",
                        message=f"Bend radius {bdim.value_mm} mm < 0.8x plate thickness ({min_t} mm).",
                        suggestion="Use R >= 1.0*t for carbon steel Q235B/Q355B to avoid outer-bend cracking.",
                    )
                )

    # 6. Hole-to-edge margin check (for box plates with HolePattern)
    bbox = snapshot.mass_props.bbox
    if bbox is not None:
        plate_t = thickness_dims[0].value_mm if thickness_dims else bbox.dz
        for feat in snapshot.features:
            if feat.feature_type != "HolePattern":
                continue
            d_dim = snapshot.dimensions.get(f"diameter@{feat.name}")
            if d_dim is None:
                continue
            dia = d_dim.value_mm
            min_edge_clearance = max(1.2 * dia, plate_t * 1.5)
            for px, py in feat.params.get("positions_mm", []):
                dist_x = min(abs(px - bbox.min_x), abs(bbox.max_x - px)) - dia / 2.0
                dist_y = min(abs(py - bbox.min_y), abs(bbox.max_y - py)) - dia / 2.0
                edge_dist = min(dist_x, dist_y)
                if edge_dist < min_edge_clearance:
                    findings.append(
                        DfmFinding(
                            rule_id="DFM-HOLE-EDGE-001",
                            severity="error" if edge_dist <= 0 else "warning",
                            title="Hole too close to plate edge",
                            message=(
                                f"Hole at ({px}, {py}) D={dia}mm has edge clearance {edge_dist:.2f}mm "
                                f"(< recommended {min_edge_clearance:.2f}mm)."
                            ),
                            suggestion="Increase hole inset from edge to prevent shear tear-out or laser burn-through.",
                        )
                    )
                    break

    error_count = sum(1 for f in findings if f.severity == "error")
    warning_count = sum(1 for f in findings if f.severity == "warning")
    return {
        "doc_name": snapshot.doc_name,
        "passed": error_count == 0,
        "error_count": error_count,
        "warning_count": warning_count,
        "findings": [f.to_dict() for f in findings],
    }
