# agent-solidworks-flow

**面向 SolidWorks 2020–2026、端到端 EDA→双件外壳装配编译、1D 最坏情况/RSS 公差栈分析、逆向测绘建模、ArUco 标定提轮廓、钣金折弯/加固激光报价与中性 CAD（STEP/DXF）的统一 AI Agent 建模、审图与批处理平台（CLI + 38 工具零依赖 MCP + 双轨无头解析，v0.5.0）。**

[English README](./README_EN.md) · [Interactive Showcase (GitHub Pages)](https://linxi27667.github.io/agent-solidworks-flow/)

---

## 为什么需要 `agent-solidworks-flow`？

调研 2025–2026 年 GitHub 主流 SolidWorks / CAD Agent 项目后，我们发现单一方案往往各有短板：纯 COM MCP 容易被弹窗卡死、草图自动吸附跑偏或批量盘点慢，纯 Code-CAD 无法直接改现有企业原生 `.SLDPRT/.SLDASM` 特征树，纯聊天插件缺乏量化校验、测绘防呆与回滚门禁。

本项目以**零强制外部依赖（纯 Python 3.11+ 标准库核心，Windows Live COM / OpenCV / PyMuPDF / OpenCASCADE 全部按需可选挂载）**构建统一机械 CAD Agent 底座：

| 核心能力域 | 融合成的核心能力 | 对应模块 |
| :--- | :--- | :--- |
| **端到端 EDA → 双件外壳装配编译器（v0.5.0）** | 输入 PCB 板框/安装孔/高器件/边缘连接器（USB-C/RJ45/SMA/端子）JSON，自动编译**底盒 + 顶盖匹配双件装配**，一键输出 CadQuery 装配脚本、SolidWorks VBA、底盒与顶盖真实展开平面 DXF（含弯折线与侧壁 I/O 切口）、STEP 与紧固件 BOM，并自动闭环跑完 **6 道工程门禁**（间隙 + 双组孔位同心度 + 双件 DFM + 折弯/激光报价 + 1D 公差栈 + BOM）输出零 CDN HTML+SVG 签审卷宗 | `eda_assembly.py` + `showcase.py` |
| **1D 最坏情况 / RSS / Modified-RSS 公差栈引擎（v0.5.0）** | 纯标准库支持对称与非对称双向公差（精确均值偏移）、ISO 2768-1（`f/m/c/v`）与工艺公差表、`Worst-Case` / `RSS 3σ` / `Bender Modified-RSS`、基于 `math.erf` 的精确 `Cpk` / 良率 / `PPM` 缺陷率、方差 Pareto 贡献排序与可落地整改建议 | `tolerance_stack.py` |
| **STA COM 防弹窗 + AddToDB 加固** | 专用单线程 **STA COM 队列 + 超时防弹窗死锁（`DIALOG_BLOCKING`）** + `AddToDB=True` 草图防吸附 + 建后包围盒/体积核验 + **零虚假成功（No-Fake-Success）**（含惯量/读错阻断与已确认回滚） | `com_worker.py` + `sw_backend.py` + `verifier.py` |
| **ArUco 标定板与拍照提 1:1 DXF** | 纯标准库生成真实 OpenCV `DICT_4X4_50` 1:1 毫米 A4/A3 SVG 标定垫板 + 纯 Python 8×8 DLT 单应性纠偏、RDP 简化、Kasa 最小二乘拟圆与 `CUT_OUTER`/`CUT_HOLES` DXF 导出（可选 OpenCV/PIL 直接拍图提取） | `aruco_to_dxf.py` |
| **逆向测绘工作区、表单校验与独立 STEP 验收** | 标准测绘目录脚手架 + 唯一 `dimensions.csv` 校验 + 禁用 `obsolete`/`pending` 查表器 + 三次测量均值与重复性离散超差告警 + 双录 CSV 逐格比对 + 独立 STEP 实体/孔距/件数/可选 OCP 体积核验 | `survey.py` |
| **建模前几何/运动学预检 & 工程图 PDF 门禁** | 开 SW 前毫秒级校验槽宽间隙、圆角/抽壳/孔边距、ISO M2–M30 紧固件与 2D 剪叉多角度行程/防顶撞 + 交付物 SHA-256 新鲜度门禁 + 导出工程图 PDF 文字/乱码/禁标词/总表尺寸回读 | `preflight.py` + `drawing_verify.py` |
| **钣金折弯展开与加固激光报价** | 精确 K 因子 `BA`/`BD`/`OSSB` 与多折弯展开、5 种常用材料库、折弯机吨位与 `0.7*V` 最小翻边门禁；`quote_basis.py` 单价来源溯源 + 缺外框/重量比异常（2.5x–5x 多件告警、>5x 整板拒用）/零件属性读取失败自动降级为未确认 `placeholder` | `sheet_metal.py` + `quote_basis.py` |
| **纯离线钣金 DXF 可制造性审计（`dxf-dfm`）** | `ezdxf` 可选加速 + 纯标准库兜底解析：检出未闭合微断口、精确/部分共线重线与重复圆、相对板厚 `d/t` 极小孔径、孔边距与孔间距红线、按材料与板厚分流激光/等离子/火焰/水刀工艺、合成 DXF 夹具生成与零 CDN HTML+SVG 钣金 DFM 体检单 | `dxf_dfm_audit.py` |
| **闭文件 OLE2 盘点 & 无头 STEP/DXF/BOM/配合审计** | 脱离 SW 授权秒级盘点 `.SLDPRT/.SLDASM/.SLDDRW`；无头 STEP 解析（含平移旋转不变的孔位指纹防误查重）、多件装配 AABB 干涉间隙、M2–M30 孔位同心度与 BOM 一致性核查 | `ole_indexer.py` + `neutral_audit.py` + `assembly_audit.py` |
| **EDA → 机械外壳协同桥 & 工艺感知 DFM** | 解析 `agent-eda-flow` 板框/安装孔/器件高度/边缘连接器 JSON，校核间隙并编译批处理/VBA/CadQuery/DXF；支持 `general`/`sheet_metal`/`cnc`/`fdm_3d` 四工艺 DFM | `eda_bridge.py` + `dfm_audit.py` |
| **积木库、API 知识库、上游追更与 38 工具 MCP** | 10 类工业参数化积木 + 自然语言编译器 + SW COM API 签名库 + 通用开源 CAD 上游台账（SPDX 许可证白名单巡检）+ 零 CDN HTML+SVG 工程签审卷宗 + 38 工具 UTF-8 stdio MCP | `blocks.py` + `intent_compiler.py` + `knowledge.py` + `showcase.py` + `upstream_tracker.py` + `mcp_server.py` |

---

## 核心设计铁律：双轨制 CAD 分流

- **盘点、查重、测绘表单校验、ArUco 轮廓转 DXF、建模前预检、工程图 PDF/新鲜度门禁、干涉/间隙、孔位配合、BOM 核查、钣金算料、加固激光报价、报告生成、EDA 桥接编译、上游台账巡检 → 无头离线管道**：不启动 SolidWorks GUI，不占软件许可，Linux/Windows/CI 均可批量高速运行。
- **参数修改、特征建模、工程图与中性格式导出 → STA COM 托管管道（`LiveSolidWorksBackend` / `MockSolidWorksBackend`）**：受 `AgentPolicyEngine` 四级门控（`read_only` / `plan_only` / `assisted` / `autonomous`）、`AddToDB` 草图防吸附与 `NoFakeSuccessVerifier` 保护，引入重建报错、读数缺失或无几何变化即自动回滚并验证复原。

---

## 快速开始

```powershell
# 1. 检测本机 SolidWorks 2020-2026 COM 与无头能力
uv run agent-sw env

# 2. ArUco 1:1 毫米 A4/A3 标定板生成（纯标准库 SVG + 可选 PNG/PDF）与轮廓转 DXF
uv run agent-sw aruco-dxf board --paper a4 --out-dir "./out/aruco"
uv run agent-sw aruco-dxf from-json "./contours.json" --out-dxf "./out/part.dxf"

# 3. 逆向测绘工作区、尺寸总表校验、现场测量表单合并与独立 STEP 实体核验
uv run agent-sw survey init "./survey_job"
uv run agent-sw survey check-table "./survey_job/dimensions.csv"
uv run agent-sw survey import-form "./round1_form.csv" "./survey_job/dimensions.csv" --apply
uv run agent-sw survey verify-step "./part.step" "./survey_job/dimensions.csv" "./checklist.csv"

# 4. 建模前几何/运动学预检 + 交付物 SHA-256 新鲜度与工程图 PDF 回读门禁
uv run agent-sw preflight "./preflight_spec.json"
uv run agent-sw freshness-check "./out/part.step" "./out/part.pdf" --save-manifest "./out/manifest.json"
uv run agent-sw drawing-verify "./out/part.pdf" --require-token "PART-101" --forbid-token "APPROVED"

# 5. 一句话编译机械零件 + 端到端 EDA 双件外壳装配（6 门禁闭环 + 签审卷宗）+ 1D 公差栈
uv run agent-sw design --prompt "设计一块 220x140x12mm Q355B 安装底板，四角M12过孔，倒圆角R6" --out-dir "./out/plate"
uv run agent-sw eda-assembly "./pcb_board.json" --assembly-name ctrl_box_v1 --style sheet_metal_2pc --material 5052-H32 --thickness-mm 1.5 --criterion rss --out-dir "./out/ctrl_assy"
uv run agent-sw tolerance-stack "./tolerance_loops.json" --criterion worst_case --out-html "./out/tol_report.html"
uv run agent-sw eda-enclosure "./pcb_board.json" --part-name ctrl_box_v1 --out-dir "./out/ctrl_box"
uv run agent-sw dfm-audit --block din_rail_bracket --process sheet_metal
uv run agent-sw showcase --block din_rail_bracket --out "./out/din_rail_report.html"

# 6. 钣金折弯展开/吨位 + 离线钣金 DXF 工艺审计 + 加固激光报价 + 装配配合/BOM/STEP 审计
uv run agent-sw sheet-metal-calc --thickness-mm 3 --material Q355B --legs-mm 50 100 50 --bend-length-mm 250
uv run agent-sw dxf-dfm "./out/plate/compiled_part_v1.dxf" --thickness-mm 6 --material Q355B --out-html "./out/dxf_dfm_report.html" --strict
uv run agent-sw dxf-dfm --generate-fixture kitchen_sink --out-dxf "./out/sample_dfm.dxf" --thickness-mm 5 --out-html "./out/sample_dfm.html"
uv run agent-sw laser-quote "./out/plate/compiled_part_v1.dxf" --material Q355B --thickness-mm 12 --rate-sheet "./rates.json"
uv run agent-sw audit-mates --part-a "./pcb_board.json" --part-b "./out/ctrl_box/ctrl_box_v1_enclosure.json"
uv run agent-sw audit-clearance "./out/a.step" "./out/b.step" --min-clearance-mm 0.5
uv run agent-sw audit-bom "./bom.json"

# 7. 闭文件 OLE2 盘点、STEP 孔位指纹查重与开源上游 CAD 台账巡检
uv run agent-sw ole-index "D:\CAD_Archive"
uv run agent-sw dedup-step "./out"
uv run agent-sw upstream-check

# 8. 启动 38 工具零依赖 stdio MCP Server（支持 Claude Code / Cursor / Codex / Antigravity）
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
uv sync --extra dev
uv run ruff check .
uv run pytest -v
```

## License

[MIT](./LICENSE)
