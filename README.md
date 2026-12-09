# agent-solidworks-flow

**面向 SolidWorks 2020–2026 与中性 CAD 格式（STEP/DXF）的统一 AI Agent 建模、审图与批处理平台（CLI + 24 工具零依赖 MCP + 双轨无头解析）。**

[English README](./README_EN.md)

---

## 为什么需要 `agent-solidworks-flow`？

调研 2025–2026 年 GitHub 主流 SolidWorks / CAD Agent 项目后，我们发现单一方案往往各有短板：纯 COM MCP 容易被弹窗卡死或批量盘点慢，纯 Code-CAD 无法直接改现有企业原生 `.SLDPRT/.SLDASM` 特征树，纯聊天插件缺乏量化校验与回滚门禁。

本项目**深度融合全网 7 大标杆项目的核心架构优点**，以**零强制外部依赖（纯 Python 3.11+ 标准库核心，Windows Live COM 按需挂载 `pywin32`）**构建统一机械 CAD Agent 底座：

| 吸收来源 | 融合成的核心能力 | 对应模块 |
| :--- | :--- | :--- |
| **`soheil-mp/solidworks-mcp`** | 专用单线程 **STA COM 队列 + 超时防弹窗死锁（`DIALOG_BLOCKING`）** + **零虚假成功（No-Fake-Success）** 重建错误核查与自动回滚 | `com_worker.py` + `verifier.py` |
| **`hjbaard/SolidWorks-MCP`** | **量化反馈闭环**：每次操作强制返回体积、质量、包围盒、命名驱动尺寸（`length@BasePlate`）供 Agent 自纠偏；支持 SW 2020–2026 | `sw_backend.py` |
| **`Fab1e2000/SolidWorksAgent`** | **写前审查计划（Review-Before-Run Plan）+ 单步 Undo 事务块**（一键 `Ctrl+Z` 完整撤销 AI 改动） | `policy.py` + `runner.py` |
| **`Kadenvh/adze-cad`** | **闭文件 OLE2/CFBF 离线索引器**（不打开 SolidWorks 即可秒级盘点上万份 `.SLDPRT/.SLDASM/.SLDDRW` 属性、3D/2D 配套与字节去重）+ `AgentPolicyEngine` 四级权限门控 | `ole_indexer.py` + `policy.py` |
| **`agentcad` / `CadQuery`** | **双轨中性格式无头解析**：脱离 SolidWorks 授权直接解析 ISO-10303-21 `.STEP`（包围盒/拓扑统计/几何指纹查重）与 `.DXF`（激光切割周长/穿孔数/孔径统计），并同步生成 CadQuery 代码 | `neutral_audit.py` + `blocks.py` |
| **`solidworks-claude-plugin` / API Docs MCP** | **内置 SW COM API 签名与避坑知识库**（重点防呆米/毫米单位换算、STA 线程与常用枚举值）+ 机械 DFM 规则引擎 | `knowledge.py` + `dfm_audit.py` |
| **`agent-eda-flow` / `agent-mobile-auto` 范式** | **统一 JSON 信封 + 零依赖 stdio MCP Server（24 工具）+ 参数化积木库（8 类工业件）+ 自然语言意图编译器 + Mock 离线物理仿真（跨平台 CI）** | `mcp_server.py` + `intent_compiler.py` + `cli.py` |

---

## 核心设计铁律：双轨制 CAD 分流

- **盘点、查重、激光算料、规范体检 → 无头离线管道（`ole-index` / `audit-step` / `dedup-step` / `audit-dxf`）**：不启动 SolidWorks GUI，不占软件许可，Linux/Windows 均可批量高速运行。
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

# 3. 不开 SolidWorks 秒级扫描老图库（3D/2D 配套率、孤立工程图、损坏文件、重复文件）
uv run agent-sw ole-index "D:\CAD_Archive"

# 4. 无头 STEP 几何指纹查重（抓出“同几何不同图号”）与 DXF 激光切割周长统计
uv run agent-sw dedup-step "./out"
uv run agent-sw audit-dxf "./out/base_plate/base_plate_v1.dxf"

# 5. 查询 SolidWorks COM API 签名与单位防呆
uv run agent-sw api-docs "FeatureExtrusion2 units"

# 6. 启动零依赖 stdio MCP Server（支持 Claude Code / Cursor / Codex / Antigravity）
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
uv run pytest -v
```

## License

[MIT](./LICENSE)
