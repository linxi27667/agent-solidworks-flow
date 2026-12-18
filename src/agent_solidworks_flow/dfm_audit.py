"""Mechanical Design-for-Manufacturing (DFM) and drawing metadata compliance engine."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any

from .protocol import BoundingBox, FeatureInfo, ModelSnapshot

VALID_DFM_PROCESSES: tuple[str, ...] = ("general", "sheet_metal", "cnc", "fdm_3d")

# ISO 273 metric clearance hole standards (M2 - M16) in millimeters
METRIC_CLEARANCE_TABLE: dict[str, dict[str, float]] = {
    "M2": {"nominal_mm": 2.0, "close_mm": 2.2, "medium_mm": 2.4, "loose_mm": 2.6},
    "M2.5": {"nominal_mm": 2.5, "close_mm": 2.7, "medium_mm": 2.9, "loose_mm": 3.1},
    "M3": {"nominal_mm": 3.0, "close_mm": 3.2, "medium_mm": 3.4, "loose_mm": 3.6},
    "M4": {"nominal_mm": 4.0, "close_mm": 4.3, "medium_mm": 4.5, "loose_mm": 4.8},
    "M5": {"nominal_mm": 5.0, "close_mm": 5.3, "medium_mm": 5.5, "loose_mm": 5.8},
    "M6": {"nominal_mm": 6.0, "close_mm": 6.4, "medium_mm": 6.6, "loose_mm": 7.0},
    "M8": {"nominal_mm": 8.0, "close_mm": 8.4, "medium_mm": 9.0, "loose_mm": 10.0},
    "M10": {"nominal_mm": 10.0, "close_mm": 10.5, "medium_mm": 11.0, "loose_mm": 12.0},
    "M12": {"nominal_mm": 12.0, "close_mm": 13.0, "medium_mm": 13.5, "loose_mm": 14.5},
    "M14": {"nominal_mm": 14.0, "close_mm": 15.0, "medium_mm": 15.5, "loose_mm": 16.5},
    "M16": {"nominal_mm": 16.0, "close_mm": 17.0, "medium_mm": 17.5, "loose_mm": 18.5},
}


@dataclass(slots=True)
class DfmFinding:
    rule_id: str
    severity: str  # "error" | "warning" | "info"
    title: str
    message: str
    suggestion: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _get_ci_prop(props: dict[str, str], *keys: str) -> str:
    lowered = {k.lower(): v for k, v in props.items()}
    for key in keys:
        if key.lower() in lowered:
            return str(lowered[key.lower()]).strip()
    return ""


def _hole_diameter_mm(feat: FeatureInfo, snapshot: ModelSnapshot) -> float | None:
    d_dim = snapshot.dimensions.get(f"diameter@{feat.name}")
    if d_dim is not None:
        return float(d_dim.value_mm)
    raw = feat.params.get("diameter_mm")
    return float(raw) if raw is not None else None


def _extract_k_factors(snapshot: ModelSnapshot) -> list[tuple[str, float]]:
    found: list[tuple[str, float]] = []
    for feat in snapshot.features:
        if "k_factor" in feat.params and feat.params["k_factor"] is not None:
            try:
                found.append((feat.name, float(feat.params["k_factor"])))
            except (TypeError, ValueError):
                pass
    for dim in snapshot.dimensions.values():
        low = dim.name.lower()
        if dim.role == "k_factor" or "k_factor" in low or "kfactor" in low:
            found.append((dim.name, float(dim.value_mm)))
    prop_k = _get_ci_prop(snapshot.custom_properties, "KFactor", "K_Factor", "k_factor")
    if prop_k:
        try:
            found.append(("CustomProperty:KFactor", float(prop_k)))
        except ValueError:
            pass
    return found


def _min_hole_to_bend_distance(
    px: float,
    py: float,
    dia: float,
    flange: FeatureInfo,
    hole_feat: FeatureInfo,
    bbox: BoundingBox | None,
) -> float | None:
    if "bend_distance_mm" in hole_feat.params:
        return float(hole_feat.params["bend_distance_mm"])

    dists: list[float] = []
    bend_edge = str(flange.params.get("bend_edge", "")).strip().lower()
    if bbox is not None and bend_edge:
        if bend_edge in ("left", "x_min", "xmin"):
            dists.append(abs(px - bbox.min_x) - dia / 2.0)
        elif bend_edge in ("right", "x_max", "xmax"):
            dists.append(abs(bbox.max_x - px) - dia / 2.0)
        elif bend_edge in ("bottom", "y_min", "ymin"):
            dists.append(abs(py - bbox.min_y) - dia / 2.0)
        elif bend_edge in ("top", "y_max", "ymax"):
            dists.append(abs(bbox.max_y - py) - dia / 2.0)

    if "bend_line_x_mm" in flange.params:
        bx = float(flange.params["bend_line_x_mm"])
        dists.append(abs(px - bx) - dia / 2.0)
    if "bend_line_y_mm" in flange.params:
        by = float(flange.params["bend_line_y_mm"])
        dists.append(abs(py - by) - dia / 2.0)
    for bl in flange.params.get("bend_lines_mm", []):
        if isinstance(bl, dict):
            axis = str(bl.get("axis", "")).lower()
            pos = bl.get("pos_mm")
            if axis == "x" and pos is not None:
                dists.append(abs(px - float(pos)) - dia / 2.0)
            elif axis == "y" and pos is not None:
                dists.append(abs(py - float(pos)) - dia / 2.0)

    if not dists and bbox is not None:
        dists.append(
            min(
                abs(px - bbox.min_x),
                abs(bbox.max_x - px),
                abs(py - bbox.min_y),
                abs(bbox.max_y - py),
            )
            - dia / 2.0
        )

    return min(dists) if dists else None


def _collect_cnc_internal_fillets(snapshot: ModelSnapshot, process: str) -> list[tuple[str, float]]:
    radii: list[tuple[str, float]] = []
    seen_names: set[str] = set()

    for feat in snapshot.features:
        if feat.feature_type == "Fillet":
            r_dim = snapshot.dimensions.get(f"radius@{feat.name}")
            r_val = float(r_dim.value_mm) if r_dim is not None else feat.params.get("radius_mm")
            if r_val is None:
                continue
            r_float = float(r_val)
            edge_q = str(feat.params.get("edge_query", "")).lower()
            name_low = feat.name.lower()
            is_explicit_internal = bool(feat.params.get("is_internal")) or any(
                tok in edge_q or tok in name_low for tok in ("internal", "inner", "pocket")
            )
            is_explicit_outer = "outer" in edge_q or "external" in edge_q
            if is_explicit_internal or (process == "cnc" and not is_explicit_outer):
                radii.append((feat.name, r_float))
                seen_names.add(f"radius@{feat.name}")
        elif feat.feature_type in ("Pocket", "PocketCut", "PocketExtrude") or "corner_radius_mm" in feat.params:
            raw_r = feat.params.get("corner_radius_mm", feat.params.get("pocket_radius_mm"))
            if raw_r is None:
                r_dim = snapshot.dimensions.get(f"radius@{feat.name}")
                raw_r = r_dim.value_mm if r_dim is not None else None
            if raw_r is not None:
                radii.append((feat.name, float(raw_r)))
                seen_names.add(f"radius@{feat.name}")

    for dim in snapshot.dimensions.values():
        if dim.name in seen_names:
            continue
        low = dim.name.lower()
        if dim.role in ("internal_radius", "pocket_radius", "corner_radius", "internal_fillet") or any(
            tok in low for tok in ("internal_radius", "pocket_radius", "corner_radius", "internal_fillet")
        ):
            radii.append((dim.name, float(dim.value_mm)))

    prop_r = _get_ci_prop(
        snapshot.custom_properties,
        "PocketCornerRadiusMm",
        "PocketRadiusMm",
        "InternalCornerRadiusMm",
    )
    if prop_r:
        try:
            radii.append(("CustomProperty:PocketCornerRadiusMm", float(prop_r)))
        except ValueError:
            pass

    return radii


def _collect_cnc_pockets(snapshot: ModelSnapshot) -> list[tuple[str, float, float]]:
    pockets: list[tuple[str, float, float]] = []

    for feat in snapshot.features:
        depth = feat.params.get("pocket_depth_mm")
        if depth is None and feat.feature_type in ("Pocket", "PocketCut", "PocketExtrude"):
            d_dim = snapshot.dimensions.get(f"depth@{feat.name}") or snapshot.dimensions.get(
                f"pocket_depth@{feat.name}"
            )
            depth = d_dim.value_mm if d_dim is not None else feat.params.get("depth_mm")
        if depth is None:
            continue

        radius = feat.params.get(
            "corner_radius_mm",
            feat.params.get("pocket_radius_mm", feat.params.get("radius_mm")),
        )
        if radius is None:
            r_dim = snapshot.dimensions.get(f"radius@{feat.name}") or snapshot.dimensions.get(
                f"pocket_radius@{feat.name}"
            )
            radius = r_dim.value_mm if r_dim is not None else None
        if radius is not None:
            pockets.append((feat.name, float(depth), float(radius)))

    depth_dims = [
        d
        for d in snapshot.dimensions.values()
        if d.role == "pocket_depth" or "pocket_depth" in d.name.lower()
    ]
    if depth_dims:
        radius_dims = [
            d
            for d in snapshot.dimensions.values()
            if d.role in ("pocket_radius", "internal_radius", "corner_radius", "internal_fillet")
            or any(k in d.name.lower() for k in ("pocket_radius", "corner_radius", "internal_radius"))
        ]
        if radius_dims:
            for dd in depth_dims:
                pockets.append((dd.name, float(dd.value_mm), float(radius_dims[0].value_mm)))

    prop_d = _get_ci_prop(snapshot.custom_properties, "PocketDepthMm")
    prop_r = _get_ci_prop(snapshot.custom_properties, "PocketCornerRadiusMm", "PocketRadiusMm")
    if prop_d and prop_r:
        try:
            pockets.append(("CustomProperty:Pocket", float(prop_d), float(prop_r)))
        except ValueError:
            pass

    return pockets


def audit_model_dfm(
    snapshot: ModelSnapshot,
    *,
    required_properties: tuple[str, ...] = ("Material", "PartNo"),
    min_wall_thickness_mm: float = 1.5,
    process: str = "general",
) -> dict[str, Any]:
    """Run deterministic DFM and metadata compliance gates against a CAD model snapshot."""
    if process not in VALID_DFM_PROCESSES:
        raise ValueError(f"Unknown DFM process '{process}'. Must be one of {VALID_DFM_PROCESSES}.")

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

    bbox = snapshot.mass_props.bbox
    plate_t = thickness_dims[0].value_mm if thickness_dims else (bbox.dz if bbox is not None else 0.0)
    hole_features = [f for f in snapshot.features if f.feature_type == "HolePattern"]

    # 6. Hole-to-edge margin check (for box plates with HolePattern)
    if bbox is not None:
        for feat in hole_features:
            dia = _hole_diameter_mm(feat, snapshot)
            if dia is None:
                continue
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

    # 7. Sheet-metal specific rules (DFM-SM-HOLE-BEND-001, DFM-SM-KFACTOR-001, DFM-SM-KERF-001)
    if process in ("general", "sheet_metal"):
        flange_features = [f for f in snapshot.features if f.feature_type == "SheetMetalFlange"]
        if flange_features and hole_features:
            for flange in flange_features:
                t_dim = snapshot.dimensions.get(f"thickness@{flange.name}")
                r_dim = snapshot.dimensions.get(f"bend_radius@{flange.name}")
                flange_t = (
                    float(t_dim.value_mm)
                    if t_dim is not None
                    else float(flange.params.get("thickness_mm", plate_t))
                )
                bend_r = (
                    float(r_dim.value_mm)
                    if r_dim is not None
                    else float(flange.params.get("bend_radius_mm", bend_dims[0].value_mm if bend_dims else flange_t))
                )
                min_bend_dist = 2.0 * flange_t + bend_r
                flagged_bend = False
                for hfeat in hole_features:
                    dia = _hole_diameter_mm(hfeat, snapshot)
                    if dia is None:
                        continue
                    for px, py in hfeat.params.get("positions_mm", []):
                        b_dist = _min_hole_to_bend_distance(px, py, dia, flange, hfeat, bbox)
                        if b_dist is not None and b_dist < min_bend_dist:
                            findings.append(
                                DfmFinding(
                                    rule_id="DFM-SM-HOLE-BEND-001",
                                    severity="error" if b_dist <= 0.0 else "warning",
                                    title="Hole too close to sheet-metal bend line",
                                    message=(
                                        f"Hole at ({px}, {py}) D={dia}mm has bend-line distance {b_dist:.2f}mm "
                                        f"(< 2.0*t + R = {min_bend_dist:.2f}mm)."
                                    ),
                                    suggestion="Move hole >= 2.0*t + R from bend tangent line to avoid hole distortion during bending.",
                                )
                            )
                            flagged_bend = True
                            break
                    if flagged_bend:
                        break

        for kf_source, k_val in _extract_k_factors(snapshot):
            if k_val < 0.25 or k_val > 0.50:
                findings.append(
                    DfmFinding(
                        rule_id="DFM-SM-KFACTOR-001",
                        severity="error" if (k_val <= 0.0 or k_val >= 1.0) else "warning",
                        title="Sheet-metal K-factor out of standard range",
                        message=f"K-factor '{kf_source}' = {k_val:.3f} is outside [0.25, 0.50].",
                        suggestion="Set K-factor within 0.25–0.50 (typical air-bending steel ~0.40–0.45) to ensure accurate flat-pattern unfold.",
                    )
                )

        if plate_t > 0.0:
            for hfeat in hole_features:
                dia = _hole_diameter_mm(hfeat, snapshot)
                if dia is None:
                    continue
                min_kerf_dia = 0.8 * plate_t
                if dia < min_kerf_dia:
                    findings.append(
                        DfmFinding(
                            rule_id="DFM-SM-KERF-001",
                            severity="error" if (dia <= 0.0 or dia < 0.5 * plate_t) else "warning",
                            title="Hole diameter too small for laser pierce in plate thickness",
                            message=(
                                f"Hole feature '{hfeat.name}' D={dia:.2f}mm < 0.8*t ({min_kerf_dia:.2f}mm for t={plate_t:.2f}mm)."
                            ),
                            suggestion="Enlarge hole >= 0.8*t (prefer >= 1.0*t) or plan mechanical drilling after cutting.",
                        )
                    )

    # 8. Hole-to-hole web ligament spacing check (DFM-HOLE-SPACING-001)
    all_holes: list[tuple[float, float, float]] = []
    for hfeat in hole_features:
        dia = _hole_diameter_mm(hfeat, snapshot)
        if dia is None:
            continue
        for px, py in hfeat.params.get("positions_mm", []):
            all_holes.append((float(px), float(py), dia))

    spacing_violation: tuple[float, float, tuple[float, float, float], tuple[float, float, float]] | None = None
    for idx_a in range(len(all_holes)):
        x1, y1, d1 = all_holes[idx_a]
        for idx_b in range(idx_a + 1, len(all_holes)):
            x2, y2, d2 = all_holes[idx_b]
            center_dist = math.hypot(x2 - x1, y2 - y1)
            ligament = center_dist - (d1 + d2) / 2.0
            req_ligament = max(1.0 * max(d1, d2), 1.5 * plate_t)
            if ligament < req_ligament:
                if spacing_violation is None or ligament < spacing_violation[0]:
                    spacing_violation = (ligament, req_ligament, all_holes[idx_a], all_holes[idx_b])

    if spacing_violation is not None:
        lig, req_lig, h_a, h_b = spacing_violation
        findings.append(
            DfmFinding(
                rule_id="DFM-HOLE-SPACING-001",
                severity="error" if lig <= 0.0 else "warning",
                title="Insufficient web ligament between adjacent holes",
                message=(
                    f"Holes at ({h_a[0]}, {h_a[1]}) and ({h_b[0]}, {h_b[1]}) leave web ligament {lig:.2f}mm "
                    f"(< max(1.0*d, 1.5*t) = {req_lig:.2f}mm)."
                ),
                suggestion="Increase hole center spacing to avoid web tearing, thermal distortion, or fastener clash.",
            )
        )

    # 9. CNC machining rules (DFM-CNC-FILLET-001, DFM-CNC-DEEP-POCKET-001)
    if process in ("general", "cnc"):
        for label, r_val in _collect_cnc_internal_fillets(snapshot, process):
            if r_val < 1.0:
                findings.append(
                    DfmFinding(
                        rule_id="DFM-CNC-FILLET-001",
                        severity="error" if r_val <= 0.0 else "warning",
                        title="Tight CNC internal corner radius",
                        message=f"Internal corner radius '{label}' = {r_val:.3f}mm (< 1.0mm).",
                        suggestion="Use internal corner radius >= 1.0mm (prefer >= 2.0mm) so standard end mills avoid chatter.",
                    )
                )

        for label, p_depth, p_rad in _collect_cnc_pockets(snapshot):
            if p_rad <= 0.0 or (p_depth / p_rad) > 6.0:
                ratio_txt = "inf" if p_rad <= 0.0 else f"{p_depth / p_rad:.2f}"
                findings.append(
                    DfmFinding(
                        rule_id="DFM-CNC-DEEP-POCKET-001",
                        severity="error" if (p_rad <= 0.0 or (p_depth / p_rad) > 10.0) else "warning",
                        title="Deep CNC pocket depth-to-corner-radius ratio",
                        message=(
                            f"Pocket '{label}' depth={p_depth:.2f}mm, corner R={p_rad:.2f}mm "
                            f"(depth/R ratio = {ratio_txt} > 6.0)."
                        ),
                        suggestion="Increase pocket corner radius or reduce pocket depth so depth/R <= 6.0.",
                    )
                )

    # 10. Metric M2-M16 fastener clearance hole sanity check (DFM-FASTENER-001)
    doc_bolt = _get_ci_prop(snapshot.custom_properties, "bolt_size", "BoltSize", "Fastener")
    if doc_bolt and not hole_features:
        norm_bolt = doc_bolt.upper().replace(" ", "")
        if norm_bolt not in METRIC_CLEARANCE_TABLE:
            findings.append(
                DfmFinding(
                    rule_id="DFM-FASTENER-001",
                    severity="error",
                    title="Unsupported metric bolt_size metadata",
                    message=f"bolt_size '{doc_bolt}' is not in supported M2–M16 standard range.",
                    suggestion=f"Specify one of {list(METRIC_CLEARANCE_TABLE)}.",
                )
            )
    for hfeat in hole_features:
        raw_bolt = str(hfeat.params.get("bolt_size") or hfeat.params.get("fastener") or doc_bolt).strip()
        if not raw_bolt:
            continue
        norm_bolt = raw_bolt.upper().replace(" ", "")
        if norm_bolt not in METRIC_CLEARANCE_TABLE:
            findings.append(
                DfmFinding(
                    rule_id="DFM-FASTENER-001",
                    severity="error",
                    title="Unsupported metric bolt_size metadata",
                    message=f"Feature '{hfeat.name}' bolt_size '{raw_bolt}' is not in M2–M16 standard range.",
                    suggestion=f"Specify one of {list(METRIC_CLEARANCE_TABLE)}.",
                )
            )
            continue
        dia = _hole_diameter_mm(hfeat, snapshot)
        if dia is None:
            continue
        spec = METRIC_CLEARANCE_TABLE[norm_bolt]
        if dia < spec["nominal_mm"]:
            findings.append(
                DfmFinding(
                    rule_id="DFM-FASTENER-001",
                    severity="error",
                    title="Clearance hole smaller than nominal bolt diameter",
                    message=(
                        f"Feature '{hfeat.name}' hole D={dia:.2f}mm < {norm_bolt} nominal ({spec['nominal_mm']:.1f}mm)."
                    ),
                    suggestion=f"Enlarge hole to {spec['medium_mm']:.1f}mm (ISO 273 medium clearance for {norm_bolt}).",
                )
            )
        elif dia < spec["close_mm"]:
            findings.append(
                DfmFinding(
                    rule_id="DFM-FASTENER-001",
                    severity="warning",
                    title="Clearance hole tighter than ISO 273 close fit",
                    message=(
                        f"Feature '{hfeat.name}' hole D={dia:.2f}mm < {norm_bolt} close clearance ({spec['close_mm']:.1f}mm)."
                    ),
                    suggestion=f"Use >= {spec['close_mm']:.1f}mm (recommended medium {spec['medium_mm']:.1f}mm) for {norm_bolt}.",
                )
            )
        elif dia > spec["loose_mm"] + 1.5:
            findings.append(
                DfmFinding(
                    rule_id="DFM-FASTENER-001",
                    severity="warning",
                    title="Clearance hole oversized for specified metric bolt",
                    message=(
                        f"Feature '{hfeat.name}' hole D={dia:.2f}mm exceeds {norm_bolt} loose clearance ({spec['loose_mm']:.1f}mm)."
                    ),
                    suggestion=f"Reduce hole <= {spec['loose_mm']:.1f}mm or verify washer bearing area.",
                )
            )

    error_count = sum(1 for f in findings if f.severity == "error")
    warning_count = sum(1 for f in findings if f.severity == "warning")
    return {
        "doc_name": snapshot.doc_name,
        "process": process,
        "passed": error_count == 0,
        "error_count": error_count,
        "warning_count": warning_count,
        "findings": [f.to_dict() for f in findings],
    }
