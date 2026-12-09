"""Deterministic multi-step batch pipeline runner with policy gating and No-Fake-Success verification."""

from __future__ import annotations

from typing import Any

from .policy import ActionClass, AgentPolicyEngine, TrustTier
from .sw_backend import SolidWorksBackend
from .verifier import NoFakeSuccessVerifier

ACTION_CLASS_MAP: dict[str, ActionClass] = {
    "connect": ActionClass.READ,
    "get_snapshot": ActionClass.READ,
    "check_interference": ActionClass.READ,
    "open_document": ActionClass.READ,
    "capture_viewport": ActionClass.EXPORT,
    "export_file": ActionClass.EXPORT,
    "new_part": ActionClass.MODEL_MUTATION,
    "extrude_box": ActionClass.MODEL_MUTATION,
    "extrude_cylinder": ActionClass.MODEL_MUTATION,
    "add_hole_pattern": ActionClass.MODEL_MUTATION,
    "add_fillet": ActionClass.MODEL_MUTATION,
    "add_sheet_metal_flange": ActionClass.MODEL_MUTATION,
    "set_dimension": ActionClass.MODEL_MUTATION,
    "set_custom_properties": ActionClass.MODEL_MUTATION,
    "undo": ActionClass.MODEL_MUTATION,
}


def run_batch_steps(
    backend: SolidWorksBackend,
    steps: list[dict[str, Any]],
    *,
    policy: AgentPolicyEngine | None = None,
    dry_run: bool = False,
    approved: bool = False,
) -> dict[str, Any]:
    """Execute a sequence of CAD steps with policy enforcement and quantitative verification."""
    pol = policy or AgentPolicyEngine(tier=TrustTier.ASSISTED)
    if dry_run or pol.tier == TrustTier.PLAN_ONLY:
        return {
            "executed": False,
            "dry_run": True,
            "review_plan": pol.build_review_plan(steps),
            "results": [],
        }

    verifier = NoFakeSuccessVerifier(backend)
    results: list[dict[str, Any]] = []

    for idx, step in enumerate(steps, start=1):
        action = str(step.get("action", ""))
        params = dict(step.get("params", {}))
        a_class = ACTION_CLASS_MAP.get(action, ActionClass.MODEL_MUTATION)
        target_path = params.get("output_path") or params.get("path")
        decision = pol.evaluate(action, a_class, target_path=target_path, approved=approved, dry_run=False)
        if not decision.allowed:
            results.append(
                {
                    "step": idx,
                    "action": action,
                    "ok": False,
                    "policy_decision": decision.to_dict(),
                }
            )
            return {
                "executed": False,
                "stopped_at_step": idx,
                "reason": decision.reason,
                "results": results,
            }

        if action == "new_part":
            snap = backend.new_part(**params)
            results.append({"step": idx, "action": action, "ok": True, "snapshot": snap.to_dict()})
        elif action == "open_document":
            snap = backend.open_document(**params)
            results.append({"step": idx, "action": action, "ok": True, "snapshot": snap.to_dict()})
        elif action == "get_snapshot":
            snap = backend.get_snapshot()
            results.append({"step": idx, "action": action, "ok": True, "snapshot": snap.to_dict()})
        elif action == "check_interference":
            res = backend.check_interference()
            results.append({"step": idx, "action": action, "ok": True, "data": res})
        elif action == "export_file":
            res = backend.export_file(**params)
            results.append({"step": idx, "action": action, "ok": True, "data": res})
        elif action == "capture_viewport":
            res = backend.capture_viewport(**params)
            results.append({"step": idx, "action": action, "ok": True, "data": res})
        elif action in (
            "extrude_box",
            "extrude_cylinder",
            "add_hole_pattern",
            "add_fillet",
            "add_sheet_metal_flange",
            "set_dimension",
            "set_custom_properties",
        ):
            method = getattr(backend, action)
            expect_geo = action != "set_custom_properties"
            verified_res = verifier.execute_verified(
                label=f"step_{idx}_{action}",
                mutate_fn=lambda m=method, kw=params: m(**kw),
                expect_geometry_change=expect_geo,
                auto_rollback=True,
            )
            step_ok = bool(verified_res["verification"]["verified"])
            results.append({"step": idx, "action": action, "ok": step_ok, **verified_res})
            if not step_ok:
                return {
                    "executed": False,
                    "stopped_at_step": idx,
                    "reason": verified_res["verification"]["reason"],
                    "results": results,
                }
        else:
            results.append({"step": idx, "action": action, "ok": False, "reason": f"Unknown action: {action}"})
            return {
                "executed": False,
                "stopped_at_step": idx,
                "reason": f"Unknown action: {action}",
                "results": results,
            }

    return {
        "executed": True,
        "dry_run": False,
        "steps_completed": len(results),
        "results": results,
    }
