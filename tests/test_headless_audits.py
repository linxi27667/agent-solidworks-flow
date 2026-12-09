"""Unit tests for closed-file OLE2 indexer and headless STEP/DXF auditors."""

from __future__ import annotations

import struct
from pathlib import Path

from agent_solidworks_flow.neutral_audit import (
    audit_dxf_file,
    audit_step_file,
    dedup_step_directory,
)
from agent_solidworks_flow.ole_indexer import OLE2_MAGIC, index_cad_directory


def _make_fake_ole2_sw_file(path: Path, material: str = "Q235B", extra_bytes: bytes = b"") -> None:
    """Create a minimal valid 1024-byte CFBF/OLE2 container with one Root Entry & SW markers."""
    header = bytearray(512)
    header[0:8] = OLE2_MAGIC
    struct.pack_into("<H", header, 30, 9)  # sector_shift = 9 (512 bytes)
    struct.pack_into("<I", header, 48, 0)  # first_dir_sector = 0 (at offset 512)

    dir_sector = bytearray(512)
    root_name = "Root Entry".encode("utf-16le") + b"\x00\x00"
    dir_sector[0 : len(root_name)] = root_name
    struct.pack_into("<H", dir_sector, 64, len(root_name))
    dir_sector[66] = 5  # Root Storage

    stream_name = "Contents".encode("utf-16le") + b"\x00\x00"
    dir_sector[128 : 128 + len(stream_name)] = stream_name
    struct.pack_into("<H", dir_sector, 128 + 64, len(stream_name))
    dir_sector[128 + 66] = 2  # Stream

    payload = f"SOLIDWORKS 2026 Material={material} PartNo={path.stem}".encode("ascii") + extra_bytes
    path.write_bytes(bytes(header) + bytes(dir_sector) + payload)


def test_ole_closed_file_indexer_audits_pairing_locks_and_duplicates(tmp_path: Path) -> None:
    _make_fake_ole2_sw_file(tmp_path / "P100.SLDPRT", material="Q355B", extra_bytes=b"AAA")
    _make_fake_ole2_sw_file(tmp_path / "P100.SLDDRW", material="Q355B", extra_bytes=b"DRW")
    _make_fake_ole2_sw_file(tmp_path / "P200.SLDPRT", material="Q235B", extra_bytes=b"BBB")
    # Exact byte duplicate of P200 under another folder
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "P200_COPY.SLDPRT").write_bytes((tmp_path / "P200.SLDPRT").read_bytes())
    # Orphan drawing without 3D model
    _make_fake_ole2_sw_file(tmp_path / "ORPHAN.SLDDRW")
    # SolidWorks temporary lock file should be isolated
    (tmp_path / "~$P100.SLDPRT").write_bytes(b"lock")

    report = index_cad_directory(tmp_path)
    assert report["total_sw_files"] == 5
    assert len(report["temp_lock_files"]) == 1
    assert report["corrupt_or_non_ole2_files"] == []
    assert report["pairing_audit"]["paired_count"] == 1
    assert "P200" in report["pairing_audit"]["models_without_drawing"]
    assert "ORPHAN" in report["pairing_audit"]["orphan_drawings"]
    assert len(report["exact_byte_duplicate_groups"]) == 1


def test_step_audit_and_geometric_dedup(tmp_path: Path) -> None:
    step_template = """ISO-10303-21;
HEADER;
FILE_DESCRIPTION(('test'),'2;1');
FILE_NAME('part.step','2026-12-09T00:00:00',(''),(''),'','','');
FILE_SCHEMA(('AUTOMOTIVE_DESIGN {{ 1 0 10303 214 1 1 1 1 }}'));
ENDSEC;
DATA;
#1=PRODUCT('{name}','{name}','',(#2));
#2=MANIFOLD_SOLID_BREP('Body1',#3);
#3=ADVANCED_FACE('',(),#4,.T.);
#4=CYLINDRICAL_SURFACE('',#5,6.0);
#5=CIRCLE('',#6,6.0);
#10=CARTESIAN_POINT('P1',(0.0,0.0,0.0));
#11=CARTESIAN_POINT('P2',({dx},{dy},{dz}));
ENDSEC;
END-ISO-10303-21;
"""
    p1 = tmp_path / "PART_A.step"
    p2 = tmp_path / "PART_B_ROTATED.step"
    p3 = tmp_path / "PART_C_DIFF.step"
    p1.write_text(step_template.format(name="PART_A", dx=200.0, dy=100.0, dz=12.0), encoding="utf-8")
    # Same part rotated (dy and dx swapped) should produce the SAME orientation-invariant fingerprint!
    p2.write_text(step_template.format(name="PART_B", dx=100.0, dy=200.0, dz=12.0), encoding="utf-8")
    p3.write_text(step_template.format(name="PART_C", dx=300.0, dy=150.0, dz=16.0), encoding="utf-8")

    r1 = audit_step_file(p1)
    assert r1["solid_brep_count"] == 1
    assert r1["bbox"]["size_mm"] == [200.0, 100.0, 12.0]
    assert r1["circle_radii_mm"] == [6.0]

    dedup = dedup_step_directory(tmp_path)
    assert dedup["total_step_files"] == 3
    assert dedup["duplicate_cluster_count"] == 1
    assert dedup["duplicate_clusters"][0]["count"] == 2


def test_dxf_audit_computes_cut_perimeter_and_pierces(tmp_path: Path) -> None:
    dxf = """0
SECTION
2
ENTITIES
0
LINE
8
OUTER
10
0.0
20
0.0
11
100.0
21
0.0
0
LINE
8
OUTER
10
100.0
20
0.0
11
100.0
21
50.0
0
LINE
8
OUTER
10
100.0
20
50.0
11
0.0
21
50.0
0
LINE
8
OUTER
10
0.0
20
50.0
11
0.0
21
0.0
0
CIRCLE
8
HOLES
10
25.0
20
25.0
40
5.0
0
ENDSEC
0
EOF
"""
    p = tmp_path / "plate.dxf"
    p.write_text(dxf, encoding="utf-8")
    res = audit_dxf_file(p)
    assert res["width_mm"] == 100.0
    assert res["height_mm"] == 50.0
    assert res["estimated_pierces"] == 2
    assert res["circle_hole_diameters_mm"] == [10.0]
    assert abs(res["total_cut_length_mm"] - (300.0 + 31.4159)) < 0.01
