"""Unified JSON envelope and strongly-typed CAD verification models."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any


@dataclass(slots=True)
class BoundingBox:
    """Axis-aligned 3D bounding box in millimeters."""

    min_x: float
    min_y: float
    min_z: float
    max_x: float
    max_y: float
    max_z: float

    @property
    def dx(self) -> float:
        return round(abs(self.max_x - self.min_x), 4)

    @property
    def dy(self) -> float:
        return round(abs(self.max_y - self.min_y), 4)

    @property
    def dz(self) -> float:
        return round(abs(self.max_z - self.min_z), 4)

    def to_dict(self) -> dict[str, Any]:
        return {
            "min": [round(self.min_x, 4), round(self.min_y, 4), round(self.min_z, 4)],
            "max": [round(self.max_x, 4), round(self.max_y, 4), round(self.max_z, 4)],
            "size_mm": [self.dx, self.dy, self.dz],
        }


@dataclass(slots=True)
class MassProperties:
    """Quantitative physical properties returned after every CAD operation."""

    volume_mm3: float = 0.0
    surface_area_mm2: float = 0.0
    mass_kg: float = 0.0
    density_kg_m3: float = 7850.0
    center_of_mass_mm: tuple[float, float, float] = (0.0, 0.0, 0.0)
    bbox: BoundingBox | None = None
    # Principal moments about the centre of mass; None when the backend does not provide them.
    inertia_kg_mm2: tuple[float, float, float] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "volume_mm3": round(self.volume_mm3, 3),
            "surface_area_mm2": round(self.surface_area_mm2, 3),
            "mass_kg": round(self.mass_kg, 5),
            "density_kg_m3": round(self.density_kg_m3, 2),
            "center_of_mass_mm": [round(v, 4) for v in self.center_of_mass_mm],
            "bbox": self.bbox.to_dict() if self.bbox else None,
            "inertia_kg_mm2": [round(v, 6) for v in self.inertia_kg_mm2] if self.inertia_kg_mm2 else None,
        }


@dataclass(slots=True)
class DimensionSpec:
    """Named SolidWorks driving dimension (e.g. D1@Sketch1)."""

    name: str
    value_mm: float
    role: str = ""
    feature: str = ""
    tolerance_plus_mm: float | None = None
    tolerance_minus_mm: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class FeatureInfo:
    """Single node in a SolidWorks FeatureManager tree."""

    name: str
    feature_type: str
    suppressed: bool = False
    error_code: int = 0
    error_message: str = ""
    params: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class RebuildIssue:
    """Single item from SolidWorks What's Wrong diagnostics."""

    feature_name: str
    severity: str  # "error" | "warning"
    code: int
    message: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ModelSnapshot:
    """Complete quantitative state snapshot for before/after verification."""

    doc_name: str
    doc_type: str  # "PART" | "ASSEMBLY" | "DRAWING"
    file_path: str
    material: str
    feature_count: int
    features: list[FeatureInfo]
    dimensions: dict[str, DimensionSpec]
    custom_properties: dict[str, str]
    mass_props: MassProperties
    rebuild_issues: list[RebuildIssue] = field(default_factory=list)
    # What could not be read back ("features: ..." / "mass: ..."); a gap is unknown, never zero.
    read_errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "doc_name": self.doc_name,
            "doc_type": self.doc_type,
            "file_path": self.file_path,
            "material": self.material,
            "feature_count": self.feature_count,
            "features": [f.to_dict() for f in self.features],
            "dimensions": {k: v.to_dict() for k, v in self.dimensions.items()},
            "custom_properties": dict(self.custom_properties),
            "mass_props": self.mass_props.to_dict(),
            "rebuild_issues": [i.to_dict() for i in self.rebuild_issues],
            "read_errors": list(self.read_errors),
        }


@dataclass(slots=True)
class VerificationDiff:
    """No-Fake-Success verification outcome comparing before and after snapshots."""

    verified: bool
    rolled_back: bool
    volume_delta_mm3: float
    mass_delta_kg: float
    added_features: list[str]
    changed_dimensions: dict[str, tuple[float, float]]
    new_rebuild_errors: list[RebuildIssue]
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "verified": self.verified,
            "rolled_back": self.rolled_back,
            "volume_delta_mm3": round(self.volume_delta_mm3, 3),
            "mass_delta_kg": round(self.mass_delta_kg, 5),
            "added_features": list(self.added_features),
            "changed_dimensions": {
                k: [round(v[0], 4), round(v[1], 4)] for k, v in self.changed_dimensions.items()
            },
            "new_rebuild_errors": [i.to_dict() for i in self.new_rebuild_errors],
            "reason": self.reason,
        }


def make_envelope(
    command: str,
    *,
    ok: bool = True,
    data: Any = None,
    error: dict[str, Any] | None = None,
    warnings: list[str] | None = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a uniform machine-readable JSON response envelope."""
    return {
        "ok": ok,
        "command": command,
        "timestamp": datetime.now(UTC).isoformat(),
        "data": data,
        "warnings": warnings or [],
        "error": error,
        "meta": meta or {},
    }


def make_error(code: str, message: str, *, details: Any = None) -> dict[str, Any]:
    """Structured error object following fail-loud semantics."""
    payload: dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        payload["details"] = details
    return payload
