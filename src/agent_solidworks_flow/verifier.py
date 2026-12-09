"""No-Fake-Success verification & automatic rollback engine.

Inspired by `soheil-mp/solidworks-mcp` (verify feature identity, rebuild errors, mass/geometry
changes, and auto-rollback on invalid mutations) and `hjbaard/SolidWorks-MCP` (quantitative feedback).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .protocol import ModelSnapshot, VerificationDiff
from .sw_backend import SolidWorksBackend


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

        if expect_geometry_change and abs(vol_delta) < 1e-9 and not added_features and not changed_dims:
            return VerificationDiff(
                verified=False,
                rolled_back=False,
                volume_delta_mm3=vol_delta,
                mass_delta_kg=mass_delta,
                added_features=added_features,
                changed_dimensions=changed_dims,
                new_rebuild_errors=[],
                reason="No measurable geometry, feature, or dimension change detected (No-Fake-Success guard).",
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
            raise RuntimeError(f"Mutation '{label}' failed and was rolled back: {exc}") from exc

        diff = self.compare(before, after, expect_geometry_change=expect_geometry_change)
        if not diff.verified and auto_rollback:
            self._backend.end_undo_group(commit=False)
            rolled_snap = self._backend.get_snapshot()
            diff.rolled_back = True
            return {
                "snapshot": rolled_snap.to_dict(),
                "verification": diff.to_dict(),
            }

        self._backend.end_undo_group(commit=True)
        return {
            "snapshot": after.to_dict(),
            "verification": diff.to_dict(),
        }
