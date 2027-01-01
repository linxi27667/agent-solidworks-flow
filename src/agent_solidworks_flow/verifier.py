"""No-Fake-Success verification & automatic rollback engine.

Inspired by `soheil-mp/solidworks-mcp` (verify feature identity, rebuild errors, mass/geometry
changes, and auto-rollback on invalid mutations) and `hjbaard/SolidWorks-MCP` (quantitative feedback).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .protocol import ModelSnapshot, VerificationDiff
from .sw_backend import SolidWorksBackend


def _tolerance(magnitude: float) -> float:
    """Absolute floor plus a relative part, so float noise on large parts is not read as a change."""
    return max(1e-6, abs(magnitude) * 1e-9)


def _rollback_gap(before: ModelSnapshot, rolled: ModelSnapshot) -> str:
    """Return what still differs from the state before the operation, or '' when fully restored."""
    if (rolled.doc_name, rolled.file_path) != (before.doc_name, before.file_path):
        return f"active document is now '{rolled.doc_name}'"
    if rolled.read_errors and not before.read_errors:
        return f"state unreadable after undo: {rolled.read_errors[0]}"
    if [f.name for f in rolled.features] != [f.name for f in before.features]:
        return "feature tree differs"
    for name, dim in before.dimensions.items():
        now = rolled.dimensions.get(name)
        if now is None or abs(now.value_mm - dim.value_mm) > 1e-6:
            return f"dimension '{name}' not restored"
    if rolled.custom_properties != before.custom_properties:
        return "custom properties differ"
    volume = before.mass_props.volume_mm3
    if abs(rolled.mass_props.volume_mm3 - volume) > max(1e-3, abs(volume) * 1e-9):
        return "volume not restored"
    return ""


class NoFakeSuccessVerifier:
    """Wraps any SolidWorks mutation with before/after snapshot diffing and auto-rollback."""

    def __init__(self, backend: SolidWorksBackend) -> None:
        self._backend = backend

    def compare(
        self,
        before: ModelSnapshot,
        after: ModelSnapshot,
        *,
        expect_geometry_change: bool = True,
    ) -> VerificationDiff:
        before_names = {f.name for f in before.features}
        added_features = [f.name for f in after.features if f.name not in before_names]

        changed_dims: dict[str, tuple[float, float]] = {}
        for k, after_dim in after.dimensions.items():
            if k in before.dimensions:
                prev_v = before.dimensions[k].value_mm
                if abs(after_dim.value_mm - prev_v) > 1e-6:
                    changed_dims[k] = (prev_v, after_dim.value_mm)
            else:
                changed_dims[k] = (0.0, after_dim.value_mm)

        before_err_keys = {(i.feature_name, i.code) for i in before.rebuild_issues if i.severity == "error"}
        new_errors = [
            i
            for i in after.rebuild_issues
            if i.severity == "error" and (i.feature_name, i.code) not in before_err_keys
        ]

        vol_delta = after.mass_props.volume_mm3 - before.mass_props.volume_mm3
        mass_delta = after.mass_props.mass_kg - before.mass_props.mass_kg
        area_delta = after.mass_props.surface_area_mm2 - before.mass_props.surface_area_mm2
        com_delta = max(
            abs(a - b)
            for a, b in zip(
                after.mass_props.center_of_mass_mm,
                before.mass_props.center_of_mass_mm,
                strict=False,
            )
        )
        b_before = before.mass_props.bbox
        b_after = after.mass_props.bbox
        if b_before is None or b_after is None:
            bbox_changed = False  # one side unread is not evidence of a change
        else:
            bbox_changed = (
                max(
                    abs(b_after.min_x - b_before.min_x),
                    abs(b_after.min_y - b_before.min_y),
                    abs(b_after.min_z - b_before.min_z),
                    abs(b_after.max_x - b_before.max_x),
                    abs(b_after.max_y - b_before.max_y),
                    abs(b_after.max_z - b_before.max_z),
                )
                >= 1e-5
            )
        # Moving a mirrored hole pair keeps volume, area, centroid and box; only inertia shifts.
        i_before = before.mass_props.inertia_kg_mm2
        i_after = after.mass_props.inertia_kg_mm2
        inertia_changed = (
            i_before is not None
            and i_after is not None
            and max(abs(a - b) for a, b in zip(i_after, i_before, strict=True))
            > 1e-8 * max(1.0, max(map(abs, i_before)))
        )
        has_geometry_delta = (
            abs(vol_delta) >= _tolerance(before.mass_props.volume_mm3)
            or abs(area_delta) >= _tolerance(before.mass_props.surface_area_mm2)
            or com_delta >= 1e-5
            or bbox_changed
            or inertia_changed
        )

        # Without a trustworthy read-back the outcome is unknown, so it must not count as success.
        blocker = ""
        if (after.doc_name, after.file_path) != (before.doc_name, before.file_path):
            blocker = f"Active document switched from '{before.doc_name}' to '{after.doc_name}' during the operation."
        else:
            unread = [
                e
                for e in (*before.read_errors, *after.read_errors)
                if expect_geometry_change or e.startswith("features")
            ]
            if unread:
                blocker = f"Model state could not be read back completely: {unread[0]}"
        if blocker:
            return VerificationDiff(
                verified=False,
                rolled_back=False,
                volume_delta_mm3=vol_delta,
                mass_delta_kg=mass_delta,
                added_features=added_features,
                changed_dimensions=changed_dims,
                new_rebuild_errors=new_errors,
                reason=blocker,
            )

        if new_errors:
            return VerificationDiff(
                verified=False,
                rolled_back=False,
                volume_delta_mm3=vol_delta,
                mass_delta_kg=mass_delta,
                added_features=added_features,
                changed_dimensions=changed_dims,
                new_rebuild_errors=new_errors,
                reason=f"Introduced {len(new_errors)} SolidWorks rebuild error(s): {new_errors[0].message}",
            )

        if expect_geometry_change and not has_geometry_delta and not added_features:
            if changed_dims:
                dim_list = ", ".join(sorted(changed_dims))
                reason = (
                    f"Dimension(s) changed ({dim_list}) but no measurable geometry change "
                    "was detected (No-Fake-Success guard)."
                )
            else:
                reason = (
                    "No measurable geometry, feature, or dimension change detected "
                    "(No-Fake-Success guard)."
                )
            return VerificationDiff(
                verified=False,
                rolled_back=False,
                volume_delta_mm3=vol_delta,
                mass_delta_kg=mass_delta,
                added_features=added_features,
                changed_dimensions=changed_dims,
                new_rebuild_errors=[],
                reason=reason,
            )

        return VerificationDiff(
            verified=True,
            rolled_back=False,
            volume_delta_mm3=vol_delta,
            mass_delta_kg=mass_delta,
            added_features=added_features,
            changed_dimensions=changed_dims,
            new_rebuild_errors=[],
            reason="Verified: zero new rebuild errors and expected state delta confirmed.",
        )

    def execute_verified(
        self,
        label: str,
        mutate_fn: Callable[[], ModelSnapshot],
        *,
        expect_geometry_change: bool = True,
        auto_rollback: bool = True,
    ) -> dict[str, Any]:
        """Run a mutation inside a single Undo block, verify delta, and rollback if invalid."""
        before = self._backend.get_snapshot()
        self._backend.begin_undo_group(label)
        try:
            after = mutate_fn()
        except Exception as exc:
            self._backend.end_undo_group(commit=False)
            leftover = _rollback_gap(before, self._backend.get_snapshot())
            outcome = f"rollback is NOT confirmed ({leftover})" if leftover else "was rolled back"
            raise RuntimeError(f"Mutation '{label}' failed and {outcome}: {exc}") from exc

        diff = self.compare(before, after, expect_geometry_change=expect_geometry_change)
        if not diff.verified and auto_rollback:
            self._backend.end_undo_group(commit=False)
            rolled_snap = self._backend.get_snapshot()
            leftover = _rollback_gap(before, rolled_snap)
            diff.rolled_back = not leftover
            if leftover:
                diff.reason += f" Rollback is NOT confirmed: {leftover}."
            return {
                "snapshot": rolled_snap.to_dict(),
                "verification": diff.to_dict(),
            }

        self._backend.end_undo_group(commit=True)
        return {
            "snapshot": after.to_dict(),
            "verification": diff.to_dict(),
        }
