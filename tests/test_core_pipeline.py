"""Unit tests for STA COM worker, Mock CAD simulator, verifier rollback, policy, and DFM."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from agent_solidworks_flow.com_worker import DialogBlockingError, STAComWorker
from agent_solidworks_flow.dfm_audit import audit_model_dfm
from agent_solidworks_flow.policy import ActionClass, AgentPolicyEngine, TrustTier
from agent_solidworks_flow.sw_backend import MockSolidWorksBackend
from agent_solidworks_flow.verifier import NoFakeSuccessVerifier


def test_sta_worker_runs_on_single_thread_and_guards_modal_timeout() -> None:
    worker = STAComWorker(default_timeout_s=0.15)
    try:
        tid1 = worker.call("get_tid_1", lambda: __import__("threading").get_ident())
        tid2 = worker.call("get_tid_2", lambda: __import__("threading").get_ident())
        assert tid1 == tid2

        with pytest.raises(DialogBlockingError) as exc_info:
            worker.call("simulated_modal_hang", lambda: time.sleep(0.4), timeout_s=0.05)
        assert exc_info.value.code == "DIALOG_BLOCKING"
        time.sleep(0.42)
    finally:
        worker.close()


def test_verifier_confirms_geometry_delta_and_auto_rollbacks_invalid_fillet() -> None:
    backend = MockSolidWorksBackend()
    backend.new_part("TestPlate", material="Q355B")
    verifier = NoFakeSuccessVerifier(backend)

    # Valid extrusion: 200 x 100 x 10 mm => 200,000 mm^3, 1.57 kg
    res1 = verifier.execute_verified(
        "box",
        lambda: backend.extrude_box(name="BasePlate", length_mm=200.0, width_mm=100.0, thickness_mm=10.0),
    )
    assert res1["verification"]["verified"] is True
    assert res1["verification"]["rolled_back"] is False
    assert abs(res1["snapshot"]["mass_props"]["volume_mm3"] - 200000.0) < 1e-3
    assert abs(res1["snapshot"]["mass_props"]["mass_kg"] - 1.57) < 1e-4

    # Invalid fillet (R=60mm on 100mm wide plate => exceeds 50mm half-span) => automatic rollback
    res2 = verifier.execute_verified(
        "bad_fillet",
        lambda: backend.add_fillet(name="BadFillet", radius_mm=60.0),
    )
    assert res2["verification"]["verified"] is False
    assert res2["verification"]["rolled_back"] is True
    assert len(res2["verification"]["new_rebuild_errors"]) == 1
    assert res2["snapshot"]["feature_count"] == 1
    assert abs(res2["snapshot"]["mass_props"]["volume_mm3"] - 200000.0) < 1e-3


def test_policy_engine_enforces_tiers_and_protected_paths() -> None:
    ro = AgentPolicyEngine(tier=TrustTier.READ_ONLY)
    assert ro.evaluate("get_snapshot", ActionClass.READ).allowed is True
    assert ro.evaluate("extrude_box", ActionClass.MODEL_MUTATION).allowed is False

    assisted = AgentPolicyEngine(
        tier=TrustTier.ASSISTED,
        protected_directories=[r"C:\ReleasedLibrary"],
    )
    d_prot = assisted.evaluate(
        "save_as",
        ActionClass.FILE_SAVE,
        target_path=r"C:\ReleasedLibrary\Part100.SLDPRT",
    )
    assert d_prot.allowed is False
    assert d_prot.requires_review is True

    d_prot_approved = assisted.evaluate(
        "save_as",
        ActionClass.FILE_SAVE,
        target_path=r"C:\ReleasedLibrary\Part100.SLDPRT",
        approved=True,
    )
    assert d_prot_approved.allowed is True

    plan = assisted.build_review_plan([{"action": "extrude_box", "params": {"length_mm": 100}}])
    assert plan["single_undo_block"] is True
    assert plan["step_count"] == 1


def test_dfm_audit_detects_hole_edge_violation_and_missing_metadata(tmp_path: Path) -> None:
    backend = MockSolidWorksBackend()
    backend.new_part("EdgeViolation", material="Q235B")
    backend.extrude_box(name="BasePlate", length_mm=100.0, width_mm=80.0, thickness_mm=10.0)
    # Place D=12mm hole 2mm inside edge (clearance = -4mm -> hard error)
    backend.add_hole_pattern(
        name="TooCloseHoles",
        diameter_mm=12.0,
        depth_mm=10.0,
        positions_mm=[(48.0, 0.0)],
    )
    backend.set_custom_properties({"Material": "TBD"})
    report = audit_model_dfm(backend.get_snapshot())
    assert report["passed"] is False
    rule_ids = {f["rule_id"] for f in report["findings"]}
    assert "DFM-META-MATERIAL" in rule_ids
    assert "DFM-HOLE-EDGE-001" in rule_ids
