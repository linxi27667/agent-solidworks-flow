# agent-solidworks-flow

**面向 SolidWorks 2020–2026、EDA 机电协同、钣金折弯/激光算料与中性 CAD 格式（STEP/DXF）的统一 AI Agent 建模、审图与批处理平台（CLI + 30 工具零依赖 MCP + 双轨无头解析，v0.3.0）。**

[English README](./README_EN.md)

---

## 为什么需要 `agent-solidworks-flow`？

调研 2025–2026 年 GitHub 主流 SolidWorks / CAD Agent 项目后，我们发现单一方案往往各有短板：纯 COM MCP 容易被弹窗卡死或批量盘点慢，纯 Code-CAD 无法直接改现有企业原生 `.SLDPRT/.SLDASM` 特征树，纯聊天插件缺乏量化校验与回滚门禁。

本项目以**零强制外部依赖（纯 Python 3.11+ 标准库核心，Windows Live COM 按需挂载 `pywin32`）**构建统一机械 CAD Agent 底座：

| 核心能力域 | 融合成的核心能力 | 对应模块 |
| :--- | :--- | :--- |
| **STA COM 防弹窗队列** | 专用单线程 **STA COM 队列 + 超时防弹窗死锁（`DIALOG_BLOCKING`）** + **零虚假成功（No-Fake-Success）** 重建错误核查与自动回滚 | `com_worker.py` + `verifier.py` |
| **量化闭环与单步撤销** | 每次操作强制返回体积、质量、包围盒、命名驱动尺寸（`length@BasePlate`）+ 写前审查计划与单步 Undo 事务块（SW 2020–2026） | `sw_backend.py` + `policy.py` + `runner.py` |
| **闭文件 OLE2 盘点 & 权限门控** | 不打开 SolidWorks 即可秒级盘点上万份 `.SLDPRT/.SLDASM/.SLDDRW` 属性、3D/2D 配套与字节去重 + `AgentPolicyEngine` 四级权限门控 | `ole_indexer.py` + `policy.py` |
| **无头 STEP/DXF/装配/BOM 审计** | 脱离 SolidWorks 授权直接解析 `.STEP`（包围盒/指纹查重/多件装配 AABB 干涉与间隙检测）、`.DXF`（激光周长/穿孔数/孔径）与 BOM 一致性检查 | `neutral_audit.py` |
| **EDA → 机械外壳协同桥** | 解析 `agent-eda-flow` 板框/安装孔/器件高度/边缘连接器 JSON，校核壁距/铜柱/上盖/Boss 外径与 M2–M4 紧固件间隙，生成批处理、VBA、CadQuery 与底板 DXF | `eda_bridge.py` |
| **工艺感知 DFM 规则引擎** | 支持 `general` / `sheet_metal` / `cnc` / `fdm_3d` 四种工艺：孔边距、折弯孔距（`2t+R`）、K 因子、激光穿孔、孔间距、CNC 内圆角/深腔比、M2–M16 螺栓过孔校核 | `dfm_audit.py` |
| **积木库、API 知识库与 30 工具 MCP** | 10 类工业参数化积木（含 `pcb_enclosure_tray` 与 `din_rail_bracket`）+ 自然语言编译器 + SW COM API 签名库 + 30 工具零依赖 stdio MCP | `blocks.py` + `intent_compiler.py` + `knowledge.py` + `mcp_server.py` |
| **钣金折弯展开与激光算料报价** | 精确 K 因子 `BA`/`BD`/`OSSB` 与多折弯展开长度、5 种常用材料库（`Q235B`/`Q355B`/`304SS`/`5052-H32`/`6061-T6`）、折弯机吨位与 `0.7*V` 最小翻边门禁、消费 `audit_dxf_file()` 的激光穿孔/切割工时与成本拆解 | `sheet_metal.py` |
| **装配孔位同心度与紧固件校核** | 配对两件装配孔位（如 PCB 安装孔 vs 外壳铜柱），核查同心度偏差 `<= tolerance_mm`、孤立孔（`orphan_a`/`orphan_b`）及公制紧固件/孔径兼容性 | `assembly_audit.py` |
| **零 CDN 单文件 HTML+SVG 工程报告** | 纯离线 Swiss-engineering 工业风格单文件 HTML5 报告：内置三视图+等轴测 SVG 几何预览、质量/包围盒/DFM 评分卡、EDA 间隙汇总、钣金/激光报价表与 BOM 表（零外链/零紫蓝渐变） | `showcase.py` |

---

## 核心设计铁律：双轨制 CAD 分流

- **盘点、查重、干涉/间隙、孔位配合、BOM 核查、钣金算料、激光报价、报告生成、EDA 桥接编译 → 无头离线管道（`ole-index` / `audit-step` / `dedup-step` / `audit-dxf` / `audit-clearance` / `audit-mates` / `audit-bom` / `sheet-metal-calc` / `laser-quote` / `showcase` / `eda-enclosure` / `dfm-audit`）**：不启动 SolidWorks GUI，不占软件许可，Linux/Windows 均可批量高速运行。
- **参数修改、特征建模、工程图与中性格式导出 → STA COM 托管管道（`LiveSolidWorksBackend` / `MockSolidWorksBackend`）**：受 `AgentPolicyEngine` 四级门控（`read_only` / `plan_only` / `assisted` / `autonomous`）保护，每步自动过 `NoFakeSuccessVerifier`，引入重建报错即自动回滚。

---

## 快速开始

```powershell
# 1. 检测本机 SolidWorks 2020-2026 COM 与无头能力
uv run agent-sw env

# 2. 一句话编译机械零件：输出校验快照 + DFM 报告 + STEP/DXF + SolidWorks VBA 宏 + CadQuery 脚本
uv run agent-sw design `
  --prompt "设计一块 220x140x12mm Q355B 安装底板，四角M12过孔，倒圆角R6" `
  --part-name base_plate_v1 --out-dir "./out/base_plate"

# 3. EDA -> 机械外壳协同桥：校核 PCB 间隙并输出底板开孔 DXF / STEP / VBA / CadQuery
uv run agent-sw eda-enclosure "./pcb_board.json" --part-name ctrl_box_v1 --out-dir "./out/ctrl_box"

# 4. 无头多件 STEP 装配干涉与间隙检查 + BOM 一致性检查 + 工艺感知 DFM 审计
uv run agent-sw audit-clearance "./out/a.step" "./out/b.step" --min-clearance-mm 0.5
uv run agent-sw audit-bom "./bom.json"
uv run agent-sw dfm-audit --block din_rail_bracket --process sheet_metal

# 5. 钣金折弯展开/吨位计算 + DXF 激光工时报价 + 装配孔位对准 + 零 CDN HTML+SVG 工程报告
uv run agent-sw sheet-metal-calc --thickness-mm 3 --material Q355B --legs-mm 50 100 50 --bend-length-mm 250
uv run agent-sw laser-quote "./out/base_plate/base_plate_v1.dxf" --material Q355B --thickness-mm 12 --quantity 10
uv run agent-sw audit-mates --part-a "./pcb_board.json" --part-b "./out/ctrl_box/ctrl_box_v1_enclosure.json" --tolerance-mm 0.15
uv run agent-sw showcase --block din_rail_bracket --out "./out/din_rail_report.html"

# 6. 不开 SolidWorks 秒级扫描老图库与 STEP/DXF 文件
uv run agent-sw ole-index "D:\CAD_Archive"
uv run agent-sw dedup-step "./out"
uv run agent-sw audit-dxf "./out/base_plate/base_plate_v1.dxf"

# 7. 查询 SolidWorks COM API 签名与单位防呆
uv run agent-sw api-docs "FeatureExtrusion2 units"

# 8. 启动 30 工具零依赖 stdio MCP Server（支持 Claude Code / Cursor / Codex / Antigravity）
uv run agent-sw mcp --mode mock
# Windows 本机已运行 SolidWorks 时切换实时 COM：
uv run agent-sw mcp --mode live
```

## MCP 配置示例

```json
{
  "mcpServers": {
    "agent-solidworks-flow": {
      "command": "uv",
      "args": ["--directory", "/path/to/agent-solidworks-flow", "run", "agent-sw", "mcp", "--mode", "live"]
    }
  }
}
```

## 开发与测试

```powershell
uv run ruff check src tests
uv run python -m pytest -v
```

## License

[MIT](./LICENSE)
