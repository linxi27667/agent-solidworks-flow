"""Curated SolidWorks 2020-2026 COM API Reference & CAD Best-Practice Knowledge Base.

Inspired by `SolidWorks API Documentation MCP Server` and `Erfouni/solidworks-claude-plugin`:
gives LLMs instant deterministic access to COM method signatures, unit rules, and enum constants
to eliminate API hallucinations.
"""

from __future__ import annotations

from typing import Any

SW_API_ENTRIES: list[dict[str, Any]] = [
    {
        "id": "sw.units.system",
        "topic": "units",
        "title": "SolidWorks COM Internal System Units (Meters & Radians)",
        "signature": "Dimension.SystemValue = value_mm / 1000.0",
        "notes": "ALL SolidWorks COM geometry and dimension APIs expect METERS and RADIANS regardless of document display units (MMGS).",
        "gotchas": ["Passing 100 instead of 0.1 creates a 100-meter extrusion!"],
    },
    {
        "id": "sw.com.sta",
        "topic": "threading",
        "title": "Single-Threaded Apartment (STA) COM Requirement",
        "signature": "pythoncom.CoInitialize() on one dedicated worker thread",
        "notes": "SolidWorks COM objects are STA thread-affine. Never invoke COM pointers across asyncio threads.",
        "gotchas": ["Cross-thread calls raise RPC_E_WRONG_THREAD or silently corrupt the SolidWorks UI."],
    },
    {
        "id": "sw.app.opendoc6",
        "topic": "document",
        "title": "ISldWorks::OpenDoc6",
        "signature": "OpenDoc6(FileName, Type, Options, Configuration, Errors, Warnings) -> ModelDoc2",
        "notes": "Type: swDocPART=1, swDocASSEMBLY=2, swDocDRAWING=3. Options: Silent=1, ReadOnly=2, RapidDraft=8.",
        "gotchas": ["Always pass Options=1|2 (Silent + ReadOnly) during batch inspection to avoid modal dialogs."],
    },
    {
        "id": "sw.ext.saveas3",
        "topic": "export",
        "title": "IModelDocExtension::SaveAs3 (STEP / DXF / PDF)",
        "signature": "Extension.SaveAs3(Name, Version=0, Options=2, ExportData, AdvancedSaveAsOptions, Errors, Warnings)",
        "notes": "Preferred over deprecated SaveAs2. Extension (.STEP/.DXF/.PDF/.STL) determines export translator.",
        "gotchas": ["Ensure target directory exists before calling SaveAs3."],
    },
    {
        "id": "sw.sketch.center_rect",
        "topic": "sketch",
        "title": "ISketchManager::CreateCenterRectangle",
        "signature": "CreateCenterRectangle(X1, Y1, Z1, X2, Y2, Z2)",
        "notes": "Center at (X1,Y1,Z1), corner at (X2,Y2,Z2) in meters. Produces symmetric fully-constrainable rectangle.",
        "gotchas": ["Always call InsertSketch(True) to open and InsertSketch(True) again to close."],
    },
    {
        "id": "sw.feature.extrusion2",
        "topic": "feature",
        "title": "IFeatureManager::FeatureExtrusion2",
        "signature": "FeatureExtrusion2(Sd, Flip, Dir, T1, T2, D1, D2, ...)",
        "notes": "T1=0 (Blind), T1=1 (ThroughAll), T1=6 (MidPlane). Depth D1 is in meters.",
        "gotchas": ["Check returned Feature is not None and run ForceRebuild3(False) + GetErrorCode2."],
    },
    {
        "id": "sw.feature.cut4",
        "topic": "feature",
        "title": "IFeatureManager::FeatureCut4",
        "signature": "FeatureCut4(Sd, Flip, Dir, T1, T2, D1, D2, ...)",
        "notes": "Creates extruded cut / hole pattern from active closed sketch contours. T1=1 for ThroughAll.",
        "gotchas": ["Verify mass/volume decreases after cut; zero volume delta means cut missed solid body."],
    },
    {
        "id": "sw.undo.group",
        "topic": "safety",
        "title": "Single-Step Undo Grouping (StartRecordingUndoObject)",
        "signature": "Extension.StartRecordingUndoObject() ... FinishRecordingUndoObject2(label, False)",
        "notes": "Wraps multi-step AI mutations into ONE user-reversible Ctrl+Z undo entry.",
        "gotchas": ["Call doc.EditUndo2(1) to rollback cleanly if post-verification detects rebuild errors."],
    },
    {
        "id": "sw.customprops.add3",
        "topic": "metadata",
        "title": "ICustomPropertyManager::Add3",
        "signature": "CustomPropertyManager('').Add3(FieldName, FieldType=30, FieldValue, OverwriteExisting=2)",
        "notes": "FieldType=30 (swCustomInfoText). OverwriteExisting=2 (swCustomPropertyReplaceValue).",
        "gotchas": ["Use '' for file-level properties or active configuration name for config-specific properties."],
    },
    {
        "id": "sw.assembly.interference",
        "topic": "assembly",
        "title": "IAssemblyDoc::InterferenceDetectionManager",
        "signature": "mgr = doc.InterferenceDetectionManager; mgr.GetInterferences(); mgr.Done()",
        "notes": "Detects 3D volume collisions across components in an assembly.",
        "gotchas": ["Always call mgr.Done() to release interference graphic buffers."],
    },
    {
        "id": "sw.sheetmetal.dxf",
        "topic": "sheet_metal",
        "title": "IPartDoc::ExportToDWG2 (Sheet Metal Flat Pattern DXF)",
        "signature": "ExportToDWG2(FilePath, ModelName, Action=1, ExportToSingleFile=True, Alignment, IsXDirFlipped, IsYDirFlipped, SheetMetalOptions=1, Views)",
        "notes": "Action=1 exports flat pattern geometry directly for CNC laser cutting. SheetMetalOptions bit 0 = geometry, bit 2 = bend lines.",
        "gotchas": ["Unfold check must pass first; exclude bend lines from outer cut layer or separate by layer."],
    },
    {
        "id": "sw.formats.strategy",
        "topic": "architecture",
        "title": "Native (.SLDPRT/.SLDASM/.SLDDRW) vs Neutral (.STEP/.DXF/.PDF) Split",
        "signature": "Read/Audit/Dedup -> STEP/DXF/OLE; Parametric Edit/Drawing -> Native COM",
        "notes": "STEP preserves exact B-Rep geometry without Feature Tree; Native preserves Feature Tree & drawing links.",
        "gotchas": ["Never convert an entire company archive away from native SolidWorks to STEP/STL."],
    },
]


def search_api_knowledge(query: str, *, limit: int = 6) -> list[dict[str, Any]]:
    """Case-insensitive keyword search over curated SolidWorks COM API entries."""
    tokens = [t.strip().lower() for t in query.split() if t.strip()]
    if not tokens:
        return SW_API_ENTRIES[:limit]

    scored: list[tuple[int, dict[str, Any]]] = []
    for entry in SW_API_ENTRIES:
        haystack = " ".join(
            [
                entry["id"],
                entry["topic"],
                entry["title"],
                entry["signature"],
                entry["notes"],
                " ".join(entry.get("gotchas", [])),
            ]
        ).lower()
        score = sum(2 if tok in entry["title"].lower() or tok in entry["topic"].lower() else 1 for tok in tokens if tok in haystack)
        if score > 0:
            scored.append((score, entry))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [item for _, item in scored[:limit]]
