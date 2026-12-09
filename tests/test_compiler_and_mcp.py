"""Unit tests for parametric blocks, intent compiler, API docs, CLI, and MCP server."""

from __future__ import annotations

import json
from pathlib import Path

from agent_solidworks_flow.blocks import instantiate_block, list_blocks
from agent_solidworks_flow.cli import main as cli_main
from agent_solidworks_flow.intent_compiler import compile_cad_from_prompt
from agent_solidworks_flow.knowledge import search_api_knowledge
from agent_solidworks_flow.mcp_server import TOOLS, SolidWorksMcpRuntime, handle_jsonrpc_message


def test_all_eight_parametric_blocks_instantiate_cleanly() -> None:
    blocks = list_blocks()
    assert len(blocks) == 8
    for b in blocks:
        out = instantiate_block(b["block_id"], part_name=f"test_{b['block_id']}")
        assert len(out["steps"]) >= 3
        assert "Sub main()" in out["solidworks_vba"]
        assert "import cadquery as cq" in out["cadquery_python"]


def test_intent_compiler_end_to_end_with_artifacts(tmp_path: Path) -> None:
    res = compile_cad_from_prompt(
        "设计一块 220x140x12mm Q355B 安装底板，四角M12过孔，倒圆角R6",
        part_name="plate_220",
        out_dir=tmp_path,
    )
    assert res["selected_block"] == "mounting_plate"
    assert res["resolved_params"]["length_mm"] == 220.0
    assert res["resolved_params"]["width_mm"] == 140.0
    assert res["resolved_params"]["thickness_mm"] == 12.0
    assert res["resolved_params"]["material"] == "Q355B"
    assert res["batch_execution"]["executed"] is True
    assert res["dfm_report"]["passed"] is True
    for artifact_path in res["artifacts"].values():
        assert Path(artifact_path).is_file()


def test_api_knowledge_search_returns_units_and_extrusion() -> None:
    entries = search_api_knowledge("FeatureExtrusion2 meters")
    assert len(entries) >= 2
    ids = {e["id"] for e in entries}
    assert "sw.feature.extrusion2" in ids


def test_mcp_jsonrpc_lifecycle_and_modeling_roundtrip() -> None:
    rt = SolidWorksMcpRuntime(mode="mock")
    init_resp = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 1, "method": "initialize"}, rt)
    assert init_resp is not None
    assert init_resp["result"]["serverInfo"]["name"] == "agent-solidworks-flow"

    list_resp = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, rt)
    assert list_resp is not None
    assert len(list_resp["result"]["tools"]) == len(TOOLS) == 24

    r1 = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "sw_new_part", "arguments": {"name": "McpPart", "material": "Q235B"}},
        },
        rt,
    )
    assert r1 is not None and r1["result"]["isError"] is False

    r2 = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "sw_extrude_box",
                "arguments": {"name": "Base", "length_mm": 150, "width_mm": 100, "thickness_mm": 8},
            },
        },
        rt,
    )
    assert r2 is not None and r2["result"]["isError"] is False
    payload = json.loads(r2["result"]["content"][0]["text"])
    assert payload["verification"]["verified"] is True


def test_cli_env_and_blocks_smoke(capsys: object) -> None:
    assert cli_main(["env"]) == 0
    assert cli_main(["blocks"]) == 0
    assert cli_main(["api-docs", "OpenDoc6"]) == 0
