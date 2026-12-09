"""Dual SolidWorks backend: Live COM (SW 2020-2026) and deterministic Mock CAD simulator.

Combines:
- Early/late COM compatibility and quantitative feedback (`hjbaard/SolidWorks-MCP`)
- STA thread affinity, modal guard, and What's Wrong checks (`soheil-mp/solidworks-mcp`)
- Single-step Undo transaction grouping (`Fab1e2000/SolidWorksAgent`)
"""

from __future__ import annotations

import copy
import math
from abc import ABC, abstractmethod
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


def get_material_density(material: str) -> float:
    return MATERIAL_DENSITY.get(material, 7850.0)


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


class LiveSolidWorksBackend(SolidWorksBackend):
    """Windows COM SolidWorks 2020-2026 live controller running on a dedicated STA thread."""

    backend_name = "live"

    def __init__(self, *, timeout_s: float = 20.0) -> None:
        self._worker = STAComWorker(default_timeout_s=timeout_s)
        self._sw_app: Any = None

    @staticmethod
    def _invoke_zero(obj: Any, method_name: str) -> Any:
        import pythoncom

        dispid = obj._oleobj_.GetIDsOfNames(method_name)
        return obj._oleobj_.Invoke(dispid, 0, pythoncom.DISPATCH_METHOD, True)

    @staticmethod
    def _select_ref_plane(doc: Any, plane_name: str = "Front Plane") -> bool:
        """Select a reference plane language-agnostically via RefPlane feature traversal."""
        aliases = {
            "front plane": ("front plane", "前视基准面"),
            "top plane": ("top plane", "上视基准面"),
            "right plane": ("right plane", "右视基准面"),
        }
        want = aliases.get(plane_name.lower(), (plane_name.lower(),))
        feat = doc.FirstFeature
        first_plane = None
        while feat is not None:
            if str(feat.GetTypeName2) == "RefPlane":
                if first_plane is None:
                    first_plane = feat
                if str(feat.Name).lower() in want:
                    return bool(feat.Select2(False, 0))
            feat = feat.GetNextFeature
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
            self.connect(launch_if_closed=False)
        return self._sw_app

    def _active_doc(self) -> Any:
        app = self._require_app()
        doc = app.ActiveDoc
        if doc is None:
            raise ComWorkerError("NO_ACTIVE_DOC", "No active SolidWorks document is open.")
        return doc

    def connect(self, *, launch_if_closed: bool = False) -> dict[str, Any]:
        def _do() -> dict[str, Any]:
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
            rev = str(app.RevisionNumber)
            return {
                "backend": self.backend_name,
                "connected": True,
                "sw_version": rev,
                "launch_if_closed": launch_if_closed,
            }

        return self._worker.call("connect", _do)

    def _extract_snapshot_on_sta(self, doc: Any) -> ModelSnapshot:
        title = str(doc.GetTitle)
        path = str(doc.GetPathName or "")
        doc_type_int = int(doc.GetType)
        doc_type = {1: "PART", 2: "ASSEMBLY", 3: "DRAWING"}.get(doc_type_int, "PART")

        features: list[FeatureInfo] = []
        dims: dict[str, DimensionSpec] = {}
        issues: list[RebuildIssue] = []

        feat = doc.FirstFeature
        while feat is not None:
            try:
                fname = str(feat.Name)
                ftype = str(feat.GetTypeName2)
                err_code = int(feat.GetErrorCode2(True)) if hasattr(feat, "GetErrorCode2") else 0
                features.append(FeatureInfo(name=fname, feature_type=ftype, error_code=err_code))
                if err_code != 0:
                    issues.append(RebuildIssue(fname, "error", err_code, f"SolidWorks error code {err_code}"))
                disp_dim = feat.GetFirstDisplayDimension
                while disp_dim is not None:
                    try:
                        d_obj = disp_dim.GetDimension2(0)
                        if d_obj is not None:
                            full_name = str(d_obj.FullName)
                            val_m = float(d_obj.SystemValue)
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
            feat = feat.GetNextFeature

        custom_props: dict[str, str] = {}
        try:
            cpm = doc.Extension.CustomPropertyManager("")
            names = cpm.GetNames
            if names:
                for prop_name in names:
                    res = cpm.Get4(prop_name, False)
                    if isinstance(res, tuple) and len(res) >= 3:
                        custom_props[str(prop_name)] = str(res[2] or res[1] or "")
        except Exception:
            pass

        mass_props = MassProperties()
        if doc_type in ("PART", "ASSEMBLY"):
            try:
                mp = doc.Extension.CreateMassProperty2
                if mp is not None:
                    mp.UseSystemUnits = True
                    vol_m3 = float(mp.Volume)
                    area_m2 = float(mp.SurfaceArea)
                    mass_kg = float(mp.Mass)
                    com = mp.CenterOfMass
                    mass_props = MassProperties(
                        volume_mm3=vol_m3 * 1e9,
                        surface_area_mm2=area_m2 * 1e6,
                        mass_kg=mass_kg,
                        density_kg_m3=float(mp.Density) if hasattr(mp, "Density") else 7850.0,
                        center_of_mass_mm=(
                            float(com[0]) * 1000.0,
                            float(com[1]) * 1000.0,
                            float(com[2]) * 1000.0,
                        )
                        if com
                        else (0.0, 0.0, 0.0),
                    )
            except Exception:
                pass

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
        def _do() -> ModelSnapshot:
            doc = self._active_doc()
            self._select_ref_plane(doc, sketch_plane)
            sm = doc.SketchManager
            sm.InsertSketch(True)
            hx = (length_mm / 1000.0) / 2.0
            hy = (width_mm / 1000.0) / 2.0
            sm.CreateCenterRectangle(0.0, 0.0, 0.0, hx, hy, 0.0)
            feat = doc.FeatureManager.FeatureExtrusion2(
                True, False, False, 6, 0, thickness_mm / 1000.0, 0.0,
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

        return self._worker.call("extrude_box", _do)

    def extrude_cylinder(
        self,
        *,
        name: str,
        outer_diameter_mm: float,
        height_mm: float,
        inner_diameter_mm: float = 0.0,
    ) -> ModelSnapshot:
        def _do() -> ModelSnapshot:
            doc = self._active_doc()
            self._select_ref_plane(doc, "Front Plane")
            sm = doc.SketchManager
            sm.InsertSketch(True)
            sm.CreateCircleByRadius(0.0, 0.0, 0.0, (outer_diameter_mm / 1000.0) / 2.0)
            if inner_diameter_mm > 0:
                sm.CreateCircleByRadius(0.0, 0.0, 0.0, (inner_diameter_mm / 1000.0) / 2.0)
            feat = doc.FeatureManager.FeatureExtrusion2(
                True, False, False, 6, 0, height_mm / 1000.0, 0.0,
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
        def _do() -> ModelSnapshot:
            doc = self._active_doc()
            self._select_ref_plane(doc, "Front Plane")
            sm = doc.SketchManager
            sm.InsertSketch(True)
            r_m = (diameter_mm / 1000.0) / 2.0
            for x_mm, y_mm in positions_mm:
                sm.CreateCircleByRadius(x_mm / 1000.0, y_mm / 1000.0, 0.0, r_m)
            end_cond = 1 if through_all else 0  # swEndCondThroughAll vs Blind
            feat = doc.FeatureManager.FeatureCut3(
                not through_all, False, False, end_cond, end_cond, depth_mm / 1000.0, depth_mm / 1000.0,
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
        self._worker.call("begin_undo_group", lambda: self._active_doc().Extension.StartRecordingUndoObject())

    def end_undo_group(self, *, commit: bool = True) -> None:
        def _do() -> None:
            doc = self._active_doc()
            doc.Extension.FinishRecordingUndoObject2("agent-solidworks-flow", False)
            if not commit:
                doc.EditUndo2(1)

        self._worker.call("end_undo_group", _do)

    def undo(self) -> ModelSnapshot:
        def _do() -> ModelSnapshot:
            doc = self._active_doc()
            doc.EditUndo2(1)
            doc.ForceRebuild3(False)
            return self._extract_snapshot_on_sta(doc)

        return self._worker.call("undo", _do)


def create_backend(mode: str = "mock", *, timeout_s: float = 20.0) -> SolidWorksBackend:
    """Factory returning MockSolidWorksBackend or LiveSolidWorksBackend."""
    if mode == "live":
        return LiveSolidWorksBackend(timeout_s=timeout_s)
    return MockSolidWorksBackend()
