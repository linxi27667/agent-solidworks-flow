"""AgentPolicyEngine: trust-tiered CAD write gating, review plans, and protected path guards.

Inspired by Kadenvh/adze-cad's AgentPolicyEngine and Fab1e2000/SolidWorksAgent's review-before-run
single undo block workflow.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any


class TrustTier(StrEnum):
    """Execution governance level for CAD operations."""

    READ_ONLY = "read_only"  # Only inspection, indexing, auditing, exports to new temp dirs
    PLAN_ONLY = "plan_only"  # Generate reviewable write plans without executing mutations
    ASSISTED = "assisted"  # Execute mutations only when explicitly approved or inside sandbox
    AUTONOMOUS = "autonomous"  # Full execution within allowed workspace roots


class ActionClass(StrEnum):
    """Risk classification for every CAD tool."""

    READ = "read"
    EXPORT = "export"
    MODEL_MUTATION = "model_mutation"
    FILE_SAVE = "file_save"
    DESTRUCTIVE = "destructive"


@dataclass(slots=True)
class PolicyDecision:
    """Result of evaluating a proposed CAD action against AgentPolicyEngine."""

    allowed: bool
    requires_review: bool
    tier: str
    action_class: str
    reason: str
    undo_block_required: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "requires_review": self.requires_review,
            "tier": self.tier,
            "action_class": self.action_class,
            "reason": self.reason,
            "undo_block_required": self.undo_block_required,
        }


@dataclass(slots=True)
class ReviewPlanStep:
    """Single reviewable CAD mutation step before COM execution."""

    index: int
    action: str
    params: dict[str, Any]
    action_class: str
    estimated_impact: str
    reversible: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "action": self.action,
            "params": dict(self.params),
            "action_class": self.action_class,
            "estimated_impact": self.estimated_impact,
            "reversible": self.reversible,
        }


@dataclass
class AgentPolicyEngine:
    """Evaluates whether an AI agent may execute a CAD tool under active safety rules."""

    tier: TrustTier = TrustTier.ASSISTED
    protected_directories: list[str] = field(default_factory=list)
    protected_filename_tokens: list[str] = field(
        default_factory=lambda: ["RELEASED", "LOCKED", "ARCHIVE"]
    )
    require_undo_block: bool = True

    def _is_protected_path(self, target_path: str | None) -> tuple[bool, str]:
        if not target_path:
            return False, ""
        norm_target = str(Path(target_path)).lower()
        for pdir in self.protected_directories:
            norm_dir = str(Path(pdir)).lower()
            if norm_dir and norm_target.startswith(norm_dir):
                return True, f"Target path is inside protected directory: {pdir}"
        upper_name = Path(target_path).name.upper()
        for token in self.protected_filename_tokens:
            if token and token.upper() in upper_name:
                return True, f"Target file name matches protected token '{token}': {upper_name}"
        return False, ""

    def evaluate(
        self,
        action_name: str,
        action_class: ActionClass,
        *,
        target_path: str | None = None,
        approved: bool = False,
        dry_run: bool = False,
    ) -> PolicyDecision:
        """Return a deterministic governance decision before invoking SolidWorks."""
        if action_class == ActionClass.READ:
            return PolicyDecision(
                allowed=True,
                requires_review=False,
                tier=self.tier.value,
                action_class=action_class.value,
                reason="Read-only inspection is always permitted.",
                undo_block_required=False,
            )

        if dry_run or self.tier == TrustTier.PLAN_ONLY:
            return PolicyDecision(
                allowed=False,
                requires_review=True,
                tier=self.tier.value,
                action_class=action_class.value,
                reason=f"Action '{action_name}' held in plan_only/dry_run mode for human review.",
                undo_block_required=self.require_undo_block,
            )

        if self.tier == TrustTier.READ_ONLY:
            return PolicyDecision(
                allowed=False,
                requires_review=True,
                tier=self.tier.value,
                action_class=action_class.value,
                reason=f"Action '{action_name}' blocked: policy tier is read_only.",
                undo_block_required=False,
            )

        if action_class in (ActionClass.FILE_SAVE, ActionClass.DESTRUCTIVE):
            is_prot, prot_reason = self._is_protected_path(target_path)
            if is_prot and not approved:
                return PolicyDecision(
                    allowed=False,
                    requires_review=True,
                    tier=self.tier.value,
                    action_class=action_class.value,
                    reason=f"Blocked by protected-asset guard ({prot_reason}). Pass explicit approval.",
                    undo_block_required=self.require_undo_block,
                )

        if self.tier == TrustTier.ASSISTED and action_class == ActionClass.DESTRUCTIVE and not approved:
            return PolicyDecision(
                allowed=False,
                requires_review=True,
                tier=self.tier.value,
                action_class=action_class.value,
                reason=f"Destructive action '{action_name}' requires explicit human approval in assisted mode.",
                undo_block_required=self.require_undo_block,
            )

        return PolicyDecision(
            allowed=True,
            requires_review=False,
            tier=self.tier.value,
            action_class=action_class.value,
            reason=f"Action '{action_name}' permitted under '{self.tier.value}' policy.",
            undo_block_required=(
                self.require_undo_block and action_class == ActionClass.MODEL_MUTATION
            ),
        )

    def build_review_plan(self, steps: list[dict[str, Any]]) -> dict[str, Any]:
        """Compile a human-readable execution plan prior to touching a live CAD model."""
        plan_steps: list[ReviewPlanStep] = []
        for idx, raw in enumerate(steps, start=1):
            action = str(raw.get("action", "unknown"))
            params = dict(raw.get("params", {}))
            a_class = str(raw.get("action_class", ActionClass.MODEL_MUTATION.value))
            impact = str(raw.get("impact", f"Execute {action} inside single SolidWorks Undo block"))
            reversible = a_class not in (ActionClass.DESTRUCTIVE.value, ActionClass.FILE_SAVE.value)
            plan_steps.append(
                ReviewPlanStep(
                    index=idx,
                    action=action,
                    params=params,
                    action_class=a_class,
                    estimated_impact=impact,
                    reversible=reversible,
                )
            )
        return {
            "policy_tier": self.tier.value,
            "single_undo_block": self.require_undo_block,
            "step_count": len(plan_steps),
            "steps": [s.to_dict() for s in plan_steps],
        }
