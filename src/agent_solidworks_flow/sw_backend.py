"""Dual SolidWorks backend: Live COM (SW 2020-2026) and deterministic Mock CAD simulator.

Combines:
- Early/late COM compatibility and quantitative feedback (`hjbaard/SolidWorks-MCP`)
- STA thread affinity, modal guard, and What's Wrong checks (`soheil-mp/solidworks-mcp`)
- Single-step Undo transaction grouping (`Fab1e2000/SolidWorksAgent`)
"""

from __future__ import annotations

import copy
import math
import os
import threading
from abc import ABC, abstractmethod
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .com_worker import ComWorkerError, STAComWorker
from .protocol import (
    BoundingBox,
    DimensionSpec,
    FeatureInfo,
    MassProperties,
    ModelSnapshot,
    RebuildIssue,
)

# Common engineering material densities (kg/m^3)
MATERIAL_DENSITY: dict[str, float] = {
    "Q235B": 7850.0,
    "Q355B": 7850.0,
    "45# Steel": 7850.0,
    "SUS304": 7930.0,
    "6061-T6": 2700.0,
    "Plain Carbon Steel": 7850.0,
    "AISI 304": 7930.0,
    "Aluminum 6061": 2700.0,
}

_SW_DIM_LINEAR = 0  # IDimension.GetType: 0 linear, 1 angular, 2 integer (pattern count)


def get_material_density(material: str) -> float:
    return MATERIAL_DENSITY.get(material, 7850.0)


def _norm_doc_path(raw: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if text.startswith("\\\\?\\"):
        text = text[4:]
    return os.path.normcase(os.path.normpath(os.path.abspath(text)))


def _require_positive_mm(value: float, label: str) -> float:
    if isinstance(value, bool):
        raise ComWorkerError("INVALID_DIMENSION", f"'{label}' must be a positive number, got {value!r}.")
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ComWorkerError("INVALID_DIMENSION", f"'{label}' must be a positive number, got {value!r}.") from exc
    if not math.isfinite(num) or num <= 0.0:
        raise ComWorkerError("INVALID_DIMENSION", f"'{label}' must be finite and > 0, got {value!r}.")
    return num


def _verify_extrude_box_geometry(
    *,
    name: str,
    snapshot: ModelSnapshot,
    length_mm: float,
    width_mm: float,
    thickness_mm: float,
    sketch_plane: str,
    had_bodies_before: bool,
) -> None:
    """Verify post-build box bounding box and positive volume against requested dimensions."""
    tol_mm = max(0.05, max(length_mm, width_mm, thickness_mm) * 1e-4)
    bbox = snapshot.mass_props.bbox
    if bbox is None:
        raise ComWorkerError(
            "EXTRUDE_BOX_UNVERIFIED",
            f"Extrude box '{name}' produced no readable bounding box; refusing to report success.",
        )

    actual_dims = (float(bbox.dx), float(bbox.dy), float(bbox.dz))
    expected_dims = (float(length_mm), float(width_mm), float(thickness_mm))

    if not had_bodies_before:
        plane_key = sketch_plane.strip().lower()
        if plane_key in ("front plane", "前视基准面"):
            mismatch = any(abs(a - e) > tol_mm for a, e in zip(actual_dims, expected_dims, strict=True))
        else:
            mismatch = any(
                abs(a - e) > tol_mm for a, e in zip(sorted(actual_dims), sorted(expected_dims), strict=True)
            )
        if mismatch:
            raise ComWorkerError(
                "EXTRUDE_BOX_DIM_MISMATCH",
                f"Extrude box '{name}' dimension mismatch on '{sketch_plane}': "
                f"expected ({expected_dims[0]:g}, {expected_dims[1]:g}, {expected_dims[2]:g}) mm, "
                f"got ({actual_dims[0]:g}, {actual_dims[1]:g}, {actual_dims[2]:g}) mm.",
            )
        expected_vol = expected_dims[0] * expected_dims[1] * expected_dims[2]
        actual_vol = float(snapshot.mass_props.volume_mm3)
        if actual_vol <= 0.0:
            raise ComWorkerError(
                "EXTRUDE_BOX_UNVERIFIED",
                f"Extrude box '{name}' produced no readable positive volume ({actual_vol:g} mm^3).",
            )
        if abs(actual_vol - expected_vol) > max(1.0, expected_vol * 1e-3):
            raise ComWorkerError(
                "EXTRUDE_BOX_VOLUME_MISMATCH",
                f"Extrude box '{name}' volume mismatch: expected {expected_vol:g} mm^3, got {actual_vol:g} mm^3.",
            )
    else:
        if any(a + tol_mm < e for a, e in zip(sorted(actual_dims), sorted(expected_dims), strict=True)):
            raise ComWorkerError(
                "EXTRUDE_BOX_DIM_MISMATCH",
                f"Extrude box '{name}' combined bounding box is smaller than requested feature: "
                f"expected at least {tuple(round(v, 3) for v in sorted(expected_dims))} mm, "
                f"got {tuple(round(v, 3) for v in sorted(actual_dims))} mm.",
            )


class SolidWorksBackend(ABC):
    """Abstract interface shared by Live COM and Mock CAD simulator backends."""

    backend_name: str = "abstract"

    @abstractmethod
    def connect(self, *, launch_if_closed: bool = False) -> dict[str, Any]: ...

    @abstractmethod
    def new_part(
        self,
        name: str = "Part1",
        *,
        material: str = "Q235B",
        template_path: str | None = None,
    ) -> ModelSnapshot: ...

    @abstractmethod
    def open_document(self, path: str, *, read_only: bool = True) -> ModelSnapshot: ...

    @abstractmethod
    def get_snapshot(self) -> ModelSnapshot: ...

    @abstractmethod
    def extrude_box(
        self,
        *,
        name: str,
        length_mm: float,
        width_mm: float,
        thickness_mm: float,
        sketch_plane: str = "Front Plane",
    ) -> ModelSnapshot: ...

    @abstractmethod
    def extrude_cylinder(
        self,
        *,
        name: str,
        outer_diameter_mm: float,
        height_mm: float,
        inner_diameter_mm: float = 0.0,
    ) -> ModelSnapshot: ...

    @abstractmethod
    def add_hole_pattern(
        self,
        *,
        name: str,
        diameter_mm: float,
        depth_mm: float,
        positions_mm: list[tuple[float, float]],
        through_all: bool = True,
    ) -> ModelSnapshot: ...

    @abstractmethod
    def add_fillet(self, *, name: str, radius_mm: float, edge_query: str = "outer_vertical") -> ModelSnapshot: ...

    @abstractmethod
    def add_sheet_metal_flange(
        self,
        *,
        name: str,
        flange_length_mm: float,
        thickness_mm: float,
        bend_radius_mm: float,
        angle_deg: float = 90.0,
        k_factor: float = 0.44,
    ) -> ModelSnapshot: ...

    @abstractmethod
    def set_dimension(self, dim_name: str, value_mm: float) -> ModelSnapshot: ...

    @abstractmethod
    def set_custom_properties(self, properties: dict[str, str]) -> ModelSnapshot: ...

    @abstractmethod
    def check_interference(self) -> dict[str, Any]: ...

    @abstractmethod
    def export_file(self, output_path: str, *, fmt: str | None = None) -> dict[str, Any]: ...

    @abstractmethod
    def capture_viewport(self, output_path: str, *, view: str = "Isometric") -> dict[str, Any]: ...

    @abstractmethod
    def begin_undo_group(self, label: str) -> None: ...

    @abstractmethod
    def end_undo_group(self, *, commit: bool = True) -> None: ...

    @abstractmethod
    def undo(self) -> ModelSnapshot: ...

    def close_document(self, title: str) -> bool:
        """Close the named document without risking accidental closure of another active document."""
        return False


class MockSolidWorksBackend(SolidWorksBackend):
    """Deterministic parametric CAD physics simulator for cross-platform dev, dry-run, and CI."""

    backend_name = "mock"

    def __init__(self) -> None:
        self._connected = False
        self._doc_name = "Part1"
        self._doc_type = "PART"
        self._file_path = ""
        self._material = "Q235B"
        self._features: list[FeatureInfo] = []
        self._dimensions: dict[str, DimensionSpec] = {}
        self._custom_properties: dict[str, str] = {}
        self._rebuild_issues: list[RebuildIssue] = []
        self._volume_mm3: float = 0.0
        self._surface_area_mm2: float = 0.0
        self._bbox: BoundingBox | None = None
        self._history: list[dict[str, Any]] = []
        self._undo_group_checkpoint: dict[str, Any] | None = None

    def _serialize_state(self) -> dict[str, Any]:
        return copy.deepcopy(
            {
                "doc_name": self._doc_name,
                "doc_type": self._doc_type,
                "file_path": self._file_path,
                "material": self._material,
                "features": self._features,
                "dimensions": self._dimensions,
                "custom_properties": self._custom_properties,
                "rebuild_issues": self._rebuild_issues,
                "volume_mm3": self._volume_mm3,
                "surface_area_mm2": self._surface_area_mm2,
                "bbox": self._bbox,
            }
        )

    def _restore_state(self, state: dict[str, Any]) -> None:
        self._doc_name = state["doc_name"]
        self._doc_type = state["doc_type"]
        self._file_path = state["file_path"]
        self._material = state["material"]
        self._features = state["features"]
        self._dimensions = state["dimensions"]
        self._custom_properties = state["custom_properties"]
        self._rebuild_issues = state["rebuild_issues"]
        self._volume_mm3 = state["volume_mm3"]
        self._surface_area_mm2 = state["surface_area_mm2"]
        self._bbox = state["bbox"]

    def _push_history(self) -> None:
        if self._undo_group_checkpoint is None:
            self._history.append(self._serialize_state())

    def _recompute_geometry(self) -> None:
        """Recompute quantitative volume, area, bbox, and rebuild errors from feature tree."""
        self._rebuild_issues = []
        vol = 0.0
        area = 0.0
        min_x = min_y = min_z = 0.0
        max_x = max_y = max_z = 0.0
        has_solid = False

        for feat in self._features:
            if feat.suppressed:
                continue
            p = feat.params
            ftype = feat.feature_type
            if ftype == "BossExtrudeBox":
                lx = float(self._dimensions[f"length@{feat.name}"].value_mm)
                ly = float(self._dimensions[f"width@{feat.name}"].value_mm)
                lz = float(self._dimensions[f"thickness@{feat.name}"].value_mm)
                if lx <= 0 or ly <= 0 or lz <= 0:
                    self._rebuild_issues.append(
                        RebuildIssue(feat.name, "error", 1001, "Non-positive extrude box dimension")
                    )
                    continue
                vol += lx * ly * lz
                area += 2.0 * (lx * ly + ly * lz + lx * lz)
                min_x, max_x = min(min_x, -lx / 2.0), max(max_x, lx / 2.0)
                min_y, max_y = min(min_y, -ly / 2.0), max(max_y, ly / 2.0)
                min_z, max_z = min(min_z, 0.0), max(max_z, lz)
                has_solid = True

            elif ftype == "BossExtrudeCylinder":
                od = float(self._dimensions[f"outer_diameter@{feat.name}"].value_mm)
                h = float(self._dimensions[f"height@{feat.name}"].value_mm)
                id_mm = float(self._dimensions.get(f"inner_diameter@{feat.name}", DimensionSpec("", 0.0)).value_mm)
                if od <= 0 or h <= 0 or id_mm < 0 or id_mm >= od:
                    self._rebuild_issues.append(
                        RebuildIssue(feat.name, "error", 1002, "Invalid cylinder OD/ID/height")
                    )
                    continue
                r_out = od / 2.0
                r_in = id_mm / 2.0
                ring_area = math.pi * (r_out**2 - r_in**2)
                vol += ring_area * h
                area += 2.0 * ring_area + 2.0 * math.pi * (r_out + r_in) * h
                min_x, max_x = min(min_x, -r_out), max(max_x, r_out)
                min_y, max_y = min(min_y, -r_out), max(max_y, r_out)
                min_z, max_z = min(min_z, 0.0), max(max_z, h)
                has_solid = True

            elif ftype == "HolePattern":
                d = float(self._dimensions[f"diameter@{feat.name}"].value_mm)
                depth = float(self._dimensions[f"depth@{feat.name}"].value_mm)
                positions = p.get("positions_mm", [])
                if d <= 0 or depth <= 0:
                    self._rebuild_issues.append(
                        RebuildIssue(feat.name, "error", 1003, "Invalid hole diameter or depth")
                    )
                    continue
                if not has_solid:
                    self._rebuild_issues.append(
                        RebuildIssue(feat.name, "error", 1004, "Cannot cut holes with no base solid")
                    )
                    continue
                cut_depth = min(depth, max_z - min_z) if p.get("through_all", True) else depth
                single_vol = math.pi * (d / 2.0) ** 2 * cut_depth
                total_cut = single_vol * len(positions)
                if total_cut >= vol:
                    self._rebuild_issues.append(
                        RebuildIssue(feat.name, "error", 1005, "Cut removes entire solid body")
                    )
                    continue
                vol -= total_cut
                area += len(positions) * (math.pi * d * cut_depth - 2.0 * math.pi * (d / 2.0) ** 2)

            elif ftype == "Fillet":
                r = float(self._dimensions[f"radius@{feat.name}"].value_mm)
                edge_q = str(p.get("edge_query", "outer_vertical"))
                if has_solid:
                    span_ref = (
                        min(max_x - min_x, max_y - min_y)
                        if edge_q == "outer_vertical"
                        else min(max_x - min_x, max_y - min_y, max_z - min_z)
                    )
                else:
                    span_ref = 0.0
                if not has_solid or r <= 0 or r >= span_ref / 2.0:
                    self._rebuild_issues.append(
                        RebuildIssue(
                            feat.name,
                            "error",
                            1006,
                            f"Fillet radius {r}mm fails geometric constraint (span {span_ref}mm)",
                        )
                    )
                    continue
                # Approximate corner material removed across 4 vertical edges
                vol -= max(0.0, 4.0 * (1.0 - math.pi / 4.0) * (r**2) * (max_z - min_z))

            elif ftype == "SheetMetalFlange":
                fl_len = float(self._dimensions[f"flange_length@{feat.name}"].value_mm)
                t = float(self._dimensions[f"thickness@{feat.name}"].value_mm)
                bend_r = float(self._dimensions[f"bend_radius@{feat.name}"].value_mm)
                if not has_solid or fl_len <= 0 or t <= 0 or bend_r < 0.2 * t:
                    self._rebuild_issues.append(
                        RebuildIssue(
                            feat.name,
                            "error",
                            1007,
                            f"Sheet metal flange invalid (flange={fl_len}, t={t}, bend_r={bend_r})",
                        )
                    )
                    continue
                width_span = max(max_y - min_y, 10.0)
                vol += fl_len * width_span * t
                area += 2.0 * fl_len * width_span
                max_z = max(max_z, fl_len + t)

        self._volume_mm3 = max(0.0, vol)
        self._surface_area_mm2 = max(0.0, area)
        self._bbox = (
            BoundingBox(min_x, min_y, min_z, max_x, max_y, max_z) if has_solid else None
        )

    def connect(self, *, launch_if_closed: bool = False) -> dict[str, Any]:
        self._connected = True
        return {
            "backend": self.backend_name,
            "connected": True,
            "sw_version": "SOLIDWORKS 2026 (Mock Simulator)",
            "launch_if_closed": launch_if_closed,
        }

    def new_part(
        self,
        name: str = "Part1",
        *,
        material: str = "Q235B",
        template_path: str | None = None,
    ) -> ModelSnapshot:
        self._connected = True
        self._doc_name = name
        self._doc_type = "PART"
        self._file_path = f"{name}.SLDPRT"
        self._material = material
        self._features = []
        self._dimensions = {}
        self._custom_properties = {"Material": material, "PartNo": name}
        self._rebuild_issues = []
        self._volume_mm3 = 0.0
        self._surface_area_mm2 = 0.0
        self._bbox = None
        self._history = []
        return self.get_snapshot()

    def open_document(self, path: str, *, read_only: bool = True) -> ModelSnapshot:
        p = Path(path)
        ext = p.suffix.upper()
        doc_type = {".SLDPRT": "PART", ".SLDASM": "ASSEMBLY", ".SLDDRW": "DRAWING"}.get(ext, "PART")
        self._connected = True
        self._doc_name = p.stem
        self._doc_type = doc_type
        self._file_path = str(p)
        self._custom_properties.setdefault("PartNo", p.stem)
        self._custom_properties.setdefault("Material", self._material)
        return self.get_snapshot()

    def get_snapshot(self) -> ModelSnapshot:
        density = get_material_density(self._material)
        mass_kg = (self._volume_mm3 * 1e-9) * density
        com = (0.0, 0.0, self._bbox.dz / 2.0) if self._bbox else (0.0, 0.0, 0.0)
        return ModelSnapshot(
            doc_name=self._doc_name,
            doc_type=self._doc_type,
            file_path=self._file_path,
            material=self._material,
            feature_count=len(self._features),
            features=copy.deepcopy(self._features),
            dimensions=copy.deepcopy(self._dimensions),
            custom_properties=dict(self._custom_properties),
            mass_props=MassProperties(
                volume_mm3=self._volume_mm3,
                surface_area_mm2=self._surface_area_mm2,
                mass_kg=mass_kg,
                density_kg_m3=density,
                center_of_mass_mm=com,
                bbox=copy.deepcopy(self._bbox),
            ),
            rebuild_issues=copy.deepcopy(self._rebuild_issues),
        )

    def extrude_box(
        self,
        *,
        name: str,
        length_mm: float,
        width_mm: float,
        thickness_mm: float,
        sketch_plane: str = "Front Plane",
    ) -> ModelSnapshot:
        self._push_history()
        self._features.append(
            FeatureInfo(
                name=name,
                feature_type="BossExtrudeBox",
                params={"sketch_plane": sketch_plane},
            )
        )
        self._dimensions[f"length@{name}"] = DimensionSpec(f"length@{name}", length_mm, "length", name)
        self._dimensions[f"width@{name}"] = DimensionSpec(f"width@{name}", width_mm, "width", name)
        self._dimensions[f"thickness@{name}"] = DimensionSpec(
            f"thickness@{name}", thickness_mm, "thickness", name
        )
        self._custom_properties["Thickness"] = f"{thickness_mm:g}mm"
        self._recompute_geometry()
        return self.get_snapshot()

    def extrude_cylinder(
        self,
        *,
        name: str,
        outer_diameter_mm: float,
        height_mm: float,
        inner_diameter_mm: float = 0.0,
    ) -> ModelSnapshot:
        self._push_history()
        self._features.append(FeatureInfo(name=name, feature_type="BossExtrudeCylinder"))
        self._dimensions[f"outer_diameter@{name}"] = DimensionSpec(
            f"outer_diameter@{name}", outer_diameter_mm, "outer_diameter", name
        )
        self._dimensions[f"height@{name}"] = DimensionSpec(f"height@{name}", height_mm, "height", name)
        self._dimensions[f"inner_diameter@{name}"] = DimensionSpec(
            f"inner_diameter@{name}", inner_diameter_mm, "inner_diameter", name
        )
        self._recompute_geometry()
        return self.get_snapshot()

    def add_hole_pattern(
        self,
        *,
        name: str,
        diameter_mm: float,
        depth_mm: float,
        positions_mm: list[tuple[float, float]],
        through_all: bool = True,
    ) -> ModelSnapshot:
        self._push_history()
        self._features.append(
            FeatureInfo(
                name=name,
                feature_type="HolePattern",
                params={"positions_mm": list(positions_mm), "through_all": through_all},
            )
        )
        self._dimensions[f"diameter@{name}"] = DimensionSpec(f"diameter@{name}", diameter_mm, "hole_dia", name)
        self._dimensions[f"depth@{name}"] = DimensionSpec(f"depth@{name}", depth_mm, "hole_depth", name)
        self._recompute_geometry()
        return self.get_snapshot()

    def add_fillet(self, *, name: str, radius_mm: float, edge_query: str = "outer_vertical") -> ModelSnapshot:
        self._push_history()
        self._features.append(
            FeatureInfo(name=name, feature_type="Fillet", params={"edge_query": edge_query})
        )
        self._dimensions[f"radius@{name}"] = DimensionSpec(f"radius@{name}", radius_mm, "fillet_radius", name)
        self._recompute_geometry()
        return self.get_snapshot()

    def add_sheet_metal_flange(
        self,
        *,
        name: str,
        flange_length_mm: float,
        thickness_mm: float,
        bend_radius_mm: float,
        angle_deg: float = 90.0,
        k_factor: float = 0.44,
    ) -> ModelSnapshot:
        self._push_history()
        self._features.append(
            FeatureInfo(
                name=name,
                feature_type="SheetMetalFlange",
                params={"angle_deg": angle_deg, "k_factor": k_factor},
            )
        )
        self._dimensions[f"flange_length@{name}"] = DimensionSpec(
            f"flange_length@{name}", flange_length_mm, "flange_length", name
        )
        self._dimensions[f"thickness@{name}"] = DimensionSpec(
            f"thickness@{name}", thickness_mm, "thickness", name
        )
        self._dimensions[f"bend_radius@{name}"] = DimensionSpec(
            f"bend_radius@{name}", bend_radius_mm, "bend_radius", name
        )
        self._custom_properties["SheetMetal"] = "Yes"
        self._custom_properties["KFactor"] = str(k_factor)
        self._recompute_geometry()
        return self.get_snapshot()

    def set_dimension(self, dim_name: str, value_mm: float) -> ModelSnapshot:
        if dim_name not in self._dimensions:
            raise KeyError(f"Dimension '{dim_name}' not found. Available: {sorted(self._dimensions)}")
        self._push_history()
        self._dimensions[dim_name].value_mm = float(value_mm)
        self._recompute_geometry()
        return self.get_snapshot()

    def set_custom_properties(self, properties: dict[str, str]) -> ModelSnapshot:
        self._push_history()
        for k, v in properties.items():
            self._custom_properties[str(k)] = str(v)
        if "Material" in properties:
            self._material = str(properties["Material"])
        return self.get_snapshot()

    def check_interference(self) -> dict[str, Any]:
        return {
            "doc_name": self._doc_name,
            "interference_count": 0,
            "interferences": [],
            "rebuild_error_count": len([i for i in self._rebuild_issues if i.severity == "error"]),
        }

    def export_file(self, output_path: str, *, fmt: str | None = None) -> dict[str, Any]:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        resolved_fmt = (fmt or out.suffix.lstrip(".") or "step").lower()
        snap = self.get_snapshot()
        bbox = snap.mass_props.bbox or BoundingBox(0, 0, 0, 100, 100, 10)
        if resolved_fmt in ("step", "stp"):
            # Emit a valid minimal ISO-10303-21 STEP file carrying exact bounding-box corners
            corners = [
                (bbox.min_x, bbox.min_y, bbox.min_z),
                (bbox.max_x, bbox.min_y, bbox.min_z),
                (bbox.max_x, bbox.max_y, bbox.min_z),
                (bbox.min_x, bbox.max_y, bbox.min_z),
                (bbox.min_x, bbox.min_y, bbox.max_z),
                (bbox.max_x, bbox.min_y, bbox.max_z),
                (bbox.max_x, bbox.max_y, bbox.max_z),
                (bbox.min_x, bbox.max_y, bbox.max_z),
            ]
            lines = [
                "ISO-10303-21;",
                "HEADER;",
                "FILE_DESCRIPTION(('Generated by agent-solidworks-flow mock'),'2;1');",
                f"FILE_NAME('{out.name}','2026-12-09T00:00:00',('agent'),(''),'','','');",
                "FILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }'));",
                "ENDSEC;",
                "DATA;",
                f"#1=PRODUCT('{snap.doc_name}','{snap.doc_name}','',(#2));",
                "#2=MANIFOLD_SOLID_BREP('Body1',#3);",
                "#3=CLOSED_SHELL('',(#4));",
                "#4=ADVANCED_FACE('',(),#5,.T.);",
                "#5=PLANE('',#6);",
            ]
            for idx, (x, y, z) in enumerate(corners, start=10):
                lines.append(f"#{idx}=CARTESIAN_POINT('P{idx}',({x:.4f},{y:.4f},{z:.4f}));")
            lines.extend(["ENDSEC;", "END-ISO-10303-21;"])
            out.write_text("\n".join(lines) + "\n", encoding="utf-8")
        elif resolved_fmt == "dxf":
            # Emit a clean R12 ASCII DXF outer rectangle representing flat-pattern contour
            dxf_lines = [
                "0", "SECTION", "2", "ENTITIES",
                "0", "LINE", "8", "CUT_OUTER",
                "10", f"{bbox.min_x:.4f}", "20", f"{bbox.min_y:.4f}",
                "11", f"{bbox.max_x:.4f}", "21", f"{bbox.min_y:.4f}",
                "0", "LINE", "8", "CUT_OUTER",
                "10", f"{bbox.max_x:.4f}", "20", f"{bbox.min_y:.4f}",
                "11", f"{bbox.max_x:.4f}", "21", f"{bbox.max_y:.4f}",
                "0", "LINE", "8", "CUT_OUTER",
                "10", f"{bbox.max_x:.4f}", "20", f"{bbox.max_y:.4f}",
                "11", f"{bbox.min_x:.4f}", "21", f"{bbox.max_y:.4f}",
                "0", "LINE", "8", "CUT_OUTER",
                "10", f"{bbox.min_x:.4f}", "20", f"{bbox.max_y:.4f}",
                "11", f"{bbox.min_x:.4f}", "21", f"{bbox.min_y:.4f}",
                "0", "ENDSEC", "0", "EOF",
            ]
            out.write_text("\n".join(dxf_lines) + "\n", encoding="utf-8")
        else:
            out.write_text(f"Mock export ({resolved_fmt}) for {snap.doc_name}\n", encoding="utf-8")
        return {
            "exported": True,
            "path": str(out),
            "format": resolved_fmt,
            "size_bytes": out.stat().st_size,
        }

    def capture_viewport(self, output_path: str, *, view: str = "Isometric") -> dict[str, Any]:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        # Emit a clean lightweight SVG orthographic/isometric preview card
        snap = self.get_snapshot()
        bbox = snap.mass_props.bbox
        dims_txt = f"{bbox.dx}x{bbox.dy}x{bbox.dz} mm" if bbox else "empty"
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="640" height="360">'
            f'<rect width="100%" height="100%" fill="#f8fafc"/>'
            f'<rect x="180" y="90" width="280" height="170" fill="#dbeafe" stroke="#1e3a8a" stroke-width="2"/>'
            f'<text x="24" y="34" font-family="sans-serif" font-size="18" fill="#0f172a">'
            f'{snap.doc_name} [{view}] ({dims_txt})</text>'
            f'<text x="24" y="60" font-family="sans-serif" font-size="13" fill="#334155">'
            f'Material: {snap.material} | Mass: {snap.mass_props.mass_kg:.4f} kg | Features: {snap.feature_count}</text>'
            f"</svg>"
        )
        out.write_text(svg, encoding="utf-8")
        return {"captured": True, "path": str(out), "view": view, "size_bytes": out.stat().st_size}

    def begin_undo_group(self, label: str) -> None:
        self._undo_group_checkpoint = self._serialize_state()

    def end_undo_group(self, *, commit: bool = True) -> None:
        if self._undo_group_checkpoint is None:
            return
        if commit:
            self._history.append(self._undo_group_checkpoint)
        else:
            self._restore_state(self._undo_group_checkpoint)
        self._undo_group_checkpoint = None

    def undo(self) -> ModelSnapshot:
        if self._history:
            self._restore_state(self._history.pop())
        return self.get_snapshot()

    def close_document(self, title: str) -> bool:
        return True


class LiveSolidWorksBackend(SolidWorksBackend):
    """Windows COM SolidWorks 2020-2026 live controller running on a dedicated STA thread."""

    backend_name = "live"

    def __init__(self, *, timeout_s: float = 20.0) -> None:
        self._worker = STAComWorker(default_timeout_s=timeout_s)
        self._sw_app: Any = None
        self._undo_doc: Any = None

    @staticmethod
    def _invoke_zero(obj: Any, method_name: str) -> Any:
        import pythoncom

        dispid = obj._oleobj_.GetIDsOfNames(method_name)
        return obj._oleobj_.Invoke(dispid, 0, pythoncom.DISPATCH_METHOD, True)

    @staticmethod
    def _read_prop(obj: Any, name: str) -> Any:
        """Read a COM property or plain Python zero-arg method without mis-calling CDispatch."""
        val = getattr(obj, name)
        if callable(val) and not hasattr(val, "_oleobj_"):
            return val()
        return val

    @classmethod
    @contextmanager
    def _sketch_no_snap(cls, sketch_mgr: Any) -> Iterator[None]:
        """Temporarily enable AddToDB and disable DisplayWhenAdded to prevent SolidWorks auto-snapping."""
        prev_add_to_db: Any = None
        prev_display: Any = None
        set_add_to_db = False
        set_display = False
        try:
            try:
                prev_add_to_db = cls._read_prop(sketch_mgr, "AddToDB")
                sketch_mgr.AddToDB = True
                set_add_to_db = True
            except Exception:
                pass
            try:
                prev_display = cls._read_prop(sketch_mgr, "DisplayWhenAdded")
                sketch_mgr.DisplayWhenAdded = False
                set_display = True
            except Exception:
                pass
            yield
        finally:
            if set_display and prev_display is not None:
                try:
                    sketch_mgr.DisplayWhenAdded = prev_display
                except Exception:
                    pass
            if set_add_to_db and prev_add_to_db is not None:
                try:
                    sketch_mgr.AddToDB = prev_add_to_db
                except Exception:
                    pass

    @staticmethod
    def _read_custom_props_scope(doc: Any, cpm: Any, scope: str) -> dict[str, str]:
        """Read custom properties for a single scope using Get5 (VT_BYREF) with fallback."""
        out: dict[str, str] = {}
        try:
            names = LiveSolidWorksBackend._read_prop(cpm, "GetNames")
        except Exception:
            names = None
        if not names:
            return out
        for raw_name in names:
            prop_name = str(raw_name)
            value = ""
            read_ok = False
            try:
                import pythoncom
                import win32com.client

                val_out = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BSTR, "")
                res_out = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BSTR, "")
                was_res = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False)
                cpm.Get5(prop_name, False, val_out, res_out, was_res)
                resolved_str = str(res_out.value or "")
                raw_str = str(val_out.value or "")
                value = resolved_str if resolved_str != "" else raw_str
                read_ok = True
            except Exception:
                pass
            if not read_ok:
                try:
                    value = str(doc.GetCustomInfoValue(scope, prop_name) or "")
                except Exception:
                    continue
            out[prop_name] = value
        return out

    @classmethod
    def _select_ref_plane(cls, doc: Any, plane_name: str = "Front Plane") -> bool:
        """Select a reference plane language-agnostically via RefPlane feature traversal."""
        aliases = {
            "front plane": ("front plane", "前视基准面"),
            "top plane": ("top plane", "上视基准面"),
            "right plane": ("right plane", "右视基准面"),
        }
        want = aliases.get(plane_name.lower(), (plane_name.lower(),))
        feat = cls._read_prop(doc, "FirstFeature")
        first_plane = None
        while feat is not None:
            if str(cls._read_prop(feat, "GetTypeName2")) == "RefPlane":
                if first_plane is None:
                    first_plane = feat
                if str(cls._read_prop(feat, "Name")).lower() in want:
                    return bool(feat.Select2(False, 0))
            feat = cls._read_prop(feat, "GetNextFeature")
        if first_plane is not None:
            return bool(first_plane.Select2(False, 0))
        return False

    @staticmethod
    def _resolve_part_template(app: Any, template_path: str | None) -> str:
        if template_path and Path(template_path).is_file():
            return template_path
        pref = str(app.GetUserPreferenceStringValue(8) or "").strip()
        if pref and Path(pref).is_file():
            return pref
        for root in (Path(r"C:\ProgramData\SOLIDWORKS"),):
            if root.exists():
                hits = sorted(root.rglob("*.prtdot"))
                if hits:
                    return str(hits[-1])
        return pref

    def _require_app(self) -> Any:
        if self._sw_app is None:
            if threading.current_thread() is self._worker._thread:
                self._connect_on_sta(launch_if_closed=False)
            else:
                self.connect(launch_if_closed=False)
        return self._sw_app

    def _active_doc(self) -> Any:
        app = self._require_app()
        doc = self._read_prop(app, "ActiveDoc")
        if doc is None:
            raise ComWorkerError("NO_ACTIVE_DOC", "No active SolidWorks document is open.")
        return doc

    def _connect_on_sta(self, *, launch_if_closed: bool = False) -> dict[str, Any]:
        import win32com.client

        try:
            app = win32com.client.GetActiveObject("SldWorks.Application")
        except Exception as exc:
            if not launch_if_closed:
                raise ComWorkerError(
                    "SW_NOT_RUNNING",
                    f"No running SolidWorks instance found ({exc}). Start SolidWorks or pass launch_if_closed=True.",
                ) from exc
            app = win32com.client.Dispatch("SldWorks.Application")
            app.Visible = True
            app.UserControl = True
        self._sw_app = app
        rev = str(self._read_prop(app, "RevisionNumber"))
        return {
            "backend": self.backend_name,
            "connected": True,
            "sw_version": rev,
            "launch_if_closed": launch_if_closed,
        }

    def connect(self, *, launch_if_closed: bool = False) -> dict[str, Any]:
        eff_timeout = (
            max(self._worker._default_timeout_s, 90.0)
            if launch_if_closed
            else self._worker._default_timeout_s
        )
        return self._worker.call(
            "connect",
            lambda: self._connect_on_sta(launch_if_closed=launch_if_closed),
            timeout_s=eff_timeout,
        )

    def _extract_snapshot_on_sta(self, doc: Any) -> ModelSnapshot:
        title = str(self._read_prop(doc, "GetTitle"))
        path = str(self._read_prop(doc, "GetPathName") or "")
        doc_type_int = int(self._read_prop(doc, "GetType"))
        doc_type = {1: "PART", 2: "ASSEMBLY", 3: "DRAWING"}.get(doc_type_int, "PART")

        features: list[FeatureInfo] = []
        dims: dict[str, DimensionSpec] = {}
        issues: list[RebuildIssue] = []
        read_errors: list[str] = []

        feat = self._read_prop(doc, "FirstFeature")
        while feat is not None:
            fname = ""
            ftype = ""
            try:
                fname = str(self._read_prop(feat, "Name"))
                ftype = str(self._read_prop(feat, "GetTypeName2"))
            except Exception as exc:
                read_errors.append(f"features: tree traversal stopped after {len(features)} feature(s): {exc}")
                break

            err_code = 0
            is_warning = False
            try:
                try:
                    import pythoncom
                    import win32com.client

                    warn_flag: Any = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False)
                    has_variant = True
                except ImportError:
                    warn_flag = False
                    has_variant = False
                raw_err = feat.GetErrorCode2(warn_flag)
                if isinstance(raw_err, tuple) and len(raw_err) >= 1:
                    err_code = int(raw_err[0] or 0)
                    is_warning = (
                        bool(raw_err[1])
                        if len(raw_err) >= 2
                        else (bool(warn_flag.value) if has_variant else False)
                    )
                else:
                    err_code = int(raw_err or 0)
                    is_warning = bool(warn_flag.value) if has_variant else False
            except Exception as exc:
                read_errors.append(f"features: rebuild state of '{fname}' unreadable: {exc}")

            features.append(FeatureInfo(name=fname, feature_type=ftype, error_code=err_code))
            if err_code != 0:
                severity = "warning" if is_warning else "error"
                issues.append(RebuildIssue(fname, severity, err_code, f"SolidWorks error code {err_code}"))

            try:
                disp_dim = self._read_prop(feat, "GetFirstDisplayDimension")
                while disp_dim is not None:
                    try:
                        d_obj = disp_dim.GetDimension2(0)
                        if d_obj is not None and int(self._read_prop(d_obj, "GetType")) == _SW_DIM_LINEAR:
                            full_name = str(self._read_prop(d_obj, "FullName"))
                            val_m = float(self._read_prop(d_obj, "SystemValue"))
                            dims[full_name] = DimensionSpec(
                                name=full_name,
                                value_mm=round(val_m * 1000.0, 4),
                                feature=fname,
                            )
                    except Exception:
                        pass
                    disp_dim = feat.GetNextDisplayDimension(disp_dim)
            except Exception:
                pass

            try:
                feat = self._read_prop(feat, "GetNextFeature")
            except Exception as exc:
                read_errors.append(f"features: tree traversal stopped after '{fname}': {exc}")
                break

        custom_props: dict[str, str] = {}
        try:
            cpm_file = doc.Extension.CustomPropertyManager("")
            custom_props.update(self._read_custom_props_scope(doc, cpm_file, ""))
        except Exception:
            pass
        try:
            active_cfg = str(self._read_prop(doc.ConfigurationManager.ActiveConfiguration, "Name") or "")
            if active_cfg:
                cpm_cfg = doc.Extension.CustomPropertyManager(active_cfg)
                cfg_props = self._read_custom_props_scope(doc, cpm_cfg, active_cfg)
                for k, v in cfg_props.items():
                    if k not in custom_props or custom_props[k] == "":
                        custom_props[k] = v
        except Exception:
            pass

        bbox: BoundingBox | None = None
        if doc_type == "PART":
            try:
                raw_box = doc.GetPartBox(True)
                if raw_box and len(raw_box) == 6:
                    bbox = BoundingBox(
                        float(raw_box[0]) * 1000.0,
                        float(raw_box[1]) * 1000.0,
                        float(raw_box[2]) * 1000.0,
                        float(raw_box[3]) * 1000.0,
                        float(raw_box[4]) * 1000.0,
                        float(raw_box[5]) * 1000.0,
                    )
            except Exception:
                pass

        mass_props = MassProperties(bbox=bbox)
        has_mass = doc_type == "ASSEMBLY"
        if doc_type == "PART":
            try:
                has_mass = bool(doc.GetBodies2(0, False))
            except Exception as exc:
                read_errors.append(f"mass: solid bodies unreadable: {exc}")
        if has_mass:
            try:
                mp = self._read_prop(doc.Extension, "CreateMassProperty2")
                if mp is None:
                    read_errors.append("mass: SolidWorks returned no mass properties")
                if mp is not None:
                    mp.UseSystemUnits = True
                    try:
                        mp.Recalculate()
                    except Exception:
                        pass
                    vol_m3 = float(self._read_prop(mp, "Volume"))
                    area_m2 = float(self._read_prop(mp, "SurfaceArea"))
                    mass_kg = float(self._read_prop(mp, "Mass"))
                    com = self._read_prop(mp, "CenterOfMass")
                    inertia = (
                        self._read_prop(mp, "PrincipalMomentsOfInertia")
                        if hasattr(mp, "PrincipalMomentsOfInertia")
                        else None
                    )
                    mass_props = MassProperties(
                        volume_mm3=vol_m3 * 1e9,
                        surface_area_mm2=area_m2 * 1e6,
                        mass_kg=mass_kg,
                        density_kg_m3=float(self._read_prop(mp, "Density")) if hasattr(mp, "Density") else 7850.0,
                        center_of_mass_mm=(
                            float(com[0]) * 1000.0,
                            float(com[1]) * 1000.0,
                            float(com[2]) * 1000.0,
                        )
                        if com
                        else (0.0, 0.0, 0.0),
                        bbox=bbox,
                        inertia_kg_mm2=tuple(float(v) * 1e6 for v in inertia) if inertia else None,
                    )
            except Exception as exc:
                read_errors.append(f"mass: mass properties unreadable: {exc}")

        return ModelSnapshot(
            doc_name=title,
            doc_type=doc_type,
            file_path=path,
            material=custom_props.get("Material", "Unknown"),
            feature_count=len(features),
            features=features,
            dimensions=dims,
            custom_properties=custom_props,
            mass_props=mass_props,
            rebuild_issues=issues,
            read_errors=read_errors,
        )

    def new_part(
        self,
        name: str = "Part1",
        *,
        material: str = "Q235B",
        template_path: str | None = None,
    ) -> ModelSnapshot:
        def _do() -> ModelSnapshot:
            app = self._require_app()
            tpl = self._resolve_part_template(app, template_path)
            doc = app.NewDocument(tpl, 0, 0, 0)
            if doc is None:
                raise ComWorkerError("NEW_PART_FAILED", f"Failed to create part from template: {tpl}")
            try:
                cpm = doc.Extension.CustomPropertyManager("")
                cpm.Add3("Material", 30, material, 2)
                cpm.Add3("PartNo", 30, name, 2)
            except Exception:
                pass
            return self._extract_snapshot_on_sta(doc)

        return self._worker.call("new_part", _do)

    def open_document(self, path: str, *, read_only: bool = True) -> ModelSnapshot:
        def _do() -> ModelSnapshot:
            import pythoncom
            import win32com.client

            app = self._require_app()
            p = Path(path).resolve()
            ext = p.suffix.upper()
            doc_type = {".SLDPRT": 1, ".SLDASM": 2, ".SLDDRW": 3}.get(ext, 1)
            options = 1 | (2 if read_only else 0)  # swOpenDocOptions_Silent | ReadOnly
            errs = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
            warns = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
            doc = app.OpenDoc6(str(p), doc_type, options, "", errs, warns)
            if doc is None:
                raise ComWorkerError("OPEN_DOC_FAILED", f"Could not open document: {p}")
            expected_path = _norm_doc_path(str(p))
            doc_raw = str(self._read_prop(doc, "GetPathName") or "")
            if doc_raw and _norm_doc_path(doc_raw) != expected_path:
                raise ComWorkerError(
                    "ACTIVATE_DOC_FAILED",
                    f"Opened '{p}', but SolidWorks returned document '{doc_raw}'; refusing to continue on wrong document.",
                )
            active = self._read_prop(app, "ActiveDoc")
            active_raw = str(self._read_prop(active, "GetPathName") or "") if active is not None else ""
            if active is None or _norm_doc_path(active_raw) != expected_path:
                title = str(self._read_prop(doc, "GetTitle") or p.name)
                act_errs = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
                try:
                    app.ActivateDoc3(title, False, 0, act_errs)
                except Exception as exc:
                    raise ComWorkerError(
                        "ACTIVATE_DOC_FAILED",
                        f"Failed to activate '{p}' (title='{title}'): {exc}",
                    ) from exc
                active = self._read_prop(app, "ActiveDoc")
                active_raw = str(self._read_prop(active, "GetPathName") or "") if active is not None else ""
                if active is None or _norm_doc_path(active_raw) != expected_path:
                    raise ComWorkerError(
                        "ACTIVATE_DOC_FAILED",
                        f"Opened '{p}', but ActiveDoc is '{active_raw or '<none>'}' (errs={act_errs.value}); "
                        "refusing to continue on wrong document.",
                    )
            return self._extract_snapshot_on_sta(doc)

        return self._worker.call("open_document", _do, timeout_s=30.0)

    def get_snapshot(self) -> ModelSnapshot:
        return self._worker.call("get_snapshot", lambda: self._extract_snapshot_on_sta(self._active_doc()))

    def extrude_box(
        self,
        *,
        name: str,
        length_mm: float,
        width_mm: float,
        thickness_mm: float,
        sketch_plane: str = "Front Plane",
    ) -> ModelSnapshot:
        lx = _require_positive_mm(length_mm, "length_mm")
        ly = _require_positive_mm(width_mm, "width_mm")
        lz = _require_positive_mm(thickness_mm, "thickness_mm")

        def _do() -> ModelSnapshot:
            doc = self._active_doc()
            doc_type = int(self._read_prop(doc, "GetType"))
            if doc_type != 1:
                type_name = {2: "ASSEMBLY", 3: "DRAWING"}.get(doc_type, f"TYPE_{doc_type}")
                raise ComWorkerError(
                    "NOT_A_PART",
                    f"Active document is {type_name}, not a PART; extrude_box requires a part document.",
                )
            try:
                had_bodies_before = bool(doc.GetBodies2(0, False))
            except Exception:
                had_bodies_before = False
            if not self._select_ref_plane(doc, sketch_plane):
                raise ComWorkerError(
                    "PLANE_SELECT_FAILED",
                    f"Could not select reference plane '{sketch_plane}' for extrude_box '{name}'.",
                )
            sm = doc.SketchManager
            sm.InsertSketch(True)
            hx = (lx / 1000.0) / 2.0
            hy = (ly / 1000.0) / 2.0
            with self._sketch_no_snap(sm):
                segs = sm.CreateCenterRectangle(0.0, 0.0, 0.0, hx, hy, 0.0)
            if segs is None or (isinstance(segs, (tuple, list)) and len(segs) == 0):
                raise ComWorkerError(
                    "SKETCH_FAILED",
                    f"CreateCenterRectangle produced no sketch segments for extrude_box '{name}'.",
                )
            feat = doc.FeatureManager.FeatureExtrusion2(
                True, False, False, 6, 0, lz / 1000.0, 0.0,
                False, False, False, False, 0.0, 0.0,
                False, False, False, False, True, True, True, 0, 0.0, False,
            )
            if feat is None:
                raise ComWorkerError(
                    "EXTRUDE_FAILED",
                    f"FeatureExtrusion2 returned None for extrude_box '{name}'.",
                )
            if name:
                try:
                    feat.Name = name
                except Exception:
                    pass
            doc.ForceRebuild3(False)
            snap = self._extract_snapshot_on_sta(doc)
            _verify_extrude_box_geometry(
                name=name,
                snapshot=snap,
                length_mm=lx,
                width_mm=ly,
                thickness_mm=lz,
                sketch_plane=sketch_plane,
                had_bodies_before=had_bodies_before,
            )
            return snap

        return self._worker.call("extrude_box", _do)

    def extrude_cylinder(
        self,
        *,
        name: str,
        outer_diameter_mm: float,
        height_mm: float,
        inner_diameter_mm: float = 0.0,
    ) -> ModelSnapshot:
        od = _require_positive_mm(outer_diameter_mm, "outer_diameter_mm")
        h = _require_positive_mm(height_mm, "height_mm")

        def _do() -> ModelSnapshot:
            doc = self._active_doc()
            if not self._select_ref_plane(doc, "Front Plane"):
                raise ComWorkerError(
                    "PLANE_SELECT_FAILED",
                    f"Could not select Front Plane for extrude_cylinder '{name}'.",
                )
            sm = doc.SketchManager
            sm.InsertSketch(True)
            with self._sketch_no_snap(sm):
                sm.CreateCircleByRadius(0.0, 0.0, 0.0, (od / 1000.0) / 2.0)
                if inner_diameter_mm > 0:
                    sm.CreateCircleByRadius(0.0, 0.0, 0.0, (inner_diameter_mm / 1000.0) / 2.0)
            feat = doc.FeatureManager.FeatureExtrusion2(
                True, False, False, 6, 0, h / 1000.0, 0.0,
                False, False, False, False, 0.0, 0.0,
                False, False, False, False, True, True, True, 0, 0.0, False,
            )
            if feat is not None and name:
                try:
                    feat.Name = name
                except Exception:
                    pass
            doc.ForceRebuild3(False)
            return self._extract_snapshot_on_sta(doc)

        return self._worker.call("extrude_cylinder", _do)

    def add_hole_pattern(
        self,
        *,
        name: str,
        diameter_mm: float,
        depth_mm: float,
        positions_mm: list[tuple[float, float]],
        through_all: bool = True,
    ) -> ModelSnapshot:
        dia = _require_positive_mm(diameter_mm, "diameter_mm")
        depth = _require_positive_mm(depth_mm, "depth_mm")

        def _do() -> ModelSnapshot:
            doc = self._active_doc()
            if not self._select_ref_plane(doc, "Front Plane"):
                raise ComWorkerError(
                    "PLANE_SELECT_FAILED",
                    f"Could not select Front Plane for add_hole_pattern '{name}'.",
                )
            sm = doc.SketchManager
            sm.InsertSketch(True)
            r_m = (dia / 1000.0) / 2.0
            with self._sketch_no_snap(sm):
                for x_mm, y_mm in positions_mm:
                    sm.CreateCircleByRadius(x_mm / 1000.0, y_mm / 1000.0, 0.0, r_m)
            end_cond = 1 if through_all else 0  # swEndCondThroughAll vs Blind
            feat = doc.FeatureManager.FeatureCut3(
                not through_all, False, False, end_cond, end_cond, depth / 1000.0, depth / 1000.0,
                False, False, False, False, 0.0, 0.0,
                False, False, False, False, False, True, True, True, True, False, 0, 0.0, False,
            )
            if feat is not None and name:
                try:
                    feat.Name = name
                except Exception:
                    pass
            doc.ForceRebuild3(False)
            return self._extract_snapshot_on_sta(doc)

        return self._worker.call("add_hole_pattern", _do)

    def add_fillet(self, *, name: str, radius_mm: float, edge_query: str = "outer_vertical") -> ModelSnapshot:
        raise ComWorkerError(
            "LIVE_FILLET_REQUIRES_EDGE_REF",
            f"Live COM fillet '{name}' (R{radius_mm}) requires explicit edge selection via geometric query '{edge_query}'.",
        )

    def add_sheet_metal_flange(
        self,
        *,
        name: str,
        flange_length_mm: float,
        thickness_mm: float,
        bend_radius_mm: float,
        angle_deg: float = 90.0,
        k_factor: float = 0.44,
    ) -> ModelSnapshot:
        raise ComWorkerError(
            "LIVE_FLANGE_REQUIRES_EDGE_REF",
            f"Live COM sheet metal flange '{name}' (L={flange_length_mm}, t={thickness_mm}, R={bend_radius_mm}) "
            "requires an active base flange edge reference; use generated VBA/Python macro for full edge traversal.",
        )

    def set_dimension(self, dim_name: str, value_mm: float) -> ModelSnapshot:
        def _do() -> ModelSnapshot:
            doc = self._active_doc()
            dim = doc.Parameter(dim_name)
            if dim is None:
                raise ComWorkerError("DIM_NOT_FOUND", f"Dimension '{dim_name}' not found in active document.")
            if int(self._read_prop(dim, "GetType")) != _SW_DIM_LINEAR:
                raise ComWorkerError(
                    "DIM_NOT_LINEAR",
                    f"Dimension '{dim_name}' is an angle or a count, not a length; value_mm cannot drive it.",
                )
            dim.SystemValue = float(value_mm) / 1000.0
            doc.ForceRebuild3(False)
            return self._extract_snapshot_on_sta(doc)

        return self._worker.call("set_dimension", _do)

    def set_custom_properties(self, properties: dict[str, str]) -> ModelSnapshot:
        def _do() -> ModelSnapshot:
            doc = self._active_doc()
            cpm = doc.Extension.CustomPropertyManager("")
            for k, v in properties.items():
                cpm.Add3(str(k), 30, str(v), 2)  # swCustomInfoText, swCustomPropertyReplaceValue
            return self._extract_snapshot_on_sta(doc)

        return self._worker.call("set_custom_properties", _do)

    def check_interference(self) -> dict[str, Any]:
        def _do() -> dict[str, Any]:
            doc = self._active_doc()
            if int(doc.GetType) != 2:
                return {"doc_name": str(doc.GetTitle), "interference_count": 0, "interferences": []}
            mgr = doc.InterferenceDetectionManager
            mgr.TreatCoincidenceAsInterference = False
            results = mgr.GetInterferences
            items = []
            if results:
                for it in results:
                    items.append({"volume_mm3": round(float(it.Volume) * 1e9, 3)})
            self._invoke_zero(mgr, "Done")
            return {"doc_name": str(doc.GetTitle), "interference_count": len(items), "interferences": items}

        return self._worker.call("check_interference", _do, timeout_s=30.0)

    def export_file(self, output_path: str, *, fmt: str | None = None) -> dict[str, Any]:
        def _do() -> dict[str, Any]:
            import pythoncom
            import win32com.client

            doc = self._active_doc()
            out = Path(output_path).resolve()
            out.parent.mkdir(parents=True, exist_ok=True)
            null_disp = win32com.client.VARIANT(pythoncom.VT_DISPATCH, None)
            errs = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
            warns = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
            options = 1 if out.suffix.upper() in (".SLDPRT", ".SLDASM", ".SLDDRW") else 2
            ok = bool(doc.Extension.SaveAs3(str(out), 0, options, null_disp, null_disp, errs, warns))
            if not ok or not out.exists():
                raise ComWorkerError("EXPORT_FAILED", f"SolidWorks failed to export '{out}' (errs={errs.value}).")
            return {
                "exported": True,
                "path": str(out),
                "format": (fmt or out.suffix.lstrip(".")).lower(),
                "size_bytes": out.stat().st_size,
            }

        return self._worker.call("export_file", _do, timeout_s=30.0)

    def capture_viewport(self, output_path: str, *, view: str = "Isometric") -> dict[str, Any]:
        def _do() -> dict[str, Any]:
            doc = self._active_doc()
            out = Path(output_path).resolve()
            out.parent.mkdir(parents=True, exist_ok=True)
            try:
                doc.ActiveView.DisplayMode = 5  # swViewDisplayMode_ShadedWithEdges
                doc.ShowNamedView2(f"*{view}", -1)
                self._invoke_zero(doc, "ViewZoomtofit2")
                self._invoke_zero(doc, "GraphicsRedraw2")
            except Exception:
                pass
            ok = bool(doc.SaveBMP(str(out), 1600, 1000))
            if not ok:
                raise ComWorkerError("VIEWPORT_CAPTURE_FAILED", f"Failed to capture viewport to {out}")
            return {"captured": True, "path": str(out), "view": view, "size_bytes": out.stat().st_size}

        return self._worker.call("capture_viewport", _do)

    def begin_undo_group(self, label: str) -> None:
        def _do() -> None:
            self._undo_doc = self._active_doc()
            self._undo_doc.Extension.StartRecordingUndoObject()

        self._worker.call("begin_undo_group", _do)

    def end_undo_group(self, *, commit: bool = True) -> None:
        def _do() -> None:
            doc = self._undo_doc if self._undo_doc is not None else self._active_doc()
            self._undo_doc = None
            recorded = bool(doc.Extension.FinishRecordingUndoObject2("agent-solidworks-flow", False))
            if not commit and recorded:
                doc.EditUndo2(1)
                doc.ForceRebuild3(False)

        self._worker.call("end_undo_group", _do)

    def undo(self) -> ModelSnapshot:
        def _do() -> ModelSnapshot:
            doc = self._active_doc()
            doc.EditUndo2(1)
            doc.ForceRebuild3(False)
            return self._extract_snapshot_on_sta(doc)

        return self._worker.call("undo", _do)

    def close_document(self, title: str) -> bool:
        def _do() -> bool:
            self._require_app().CloseDoc(title)
            return True

        return self._worker.call("close_document", _do)


def create_backend(mode: str = "mock", *, timeout_s: float = 20.0) -> SolidWorksBackend:
    """Factory returning MockSolidWorksBackend or LiveSolidWorksBackend."""
    if mode == "live":
        return LiveSolidWorksBackend(timeout_s=timeout_s)
    return MockSolidWorksBackend()
