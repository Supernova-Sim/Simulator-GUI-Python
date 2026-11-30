"""Adversarial boundary tests for OpenRocket (.ork) and RASAero II CSV parsers."""

from __future__ import annotations

import io
import shutil
import zipfile
from pathlib import Path

import pytest

from hefesto.adapters import parse_rasaero_csv_text
from hefesto.adapters.openrocket import OrkParseError, parse_ork_bytes
from hefesto.adapters.openrocket.parser import _UNSUPPORTED_COMPONENT_TAGS
from hefesto.domain import OrkImportWarning
from hefesto.services import preview_ork_import

REPO_ROOT = Path(__file__).resolve().parents[2]

_BASE_ORK_TEMPLATE = """<?xml version='1.0' encoding='utf-8'?>
<openrocket version="1.9">
  <rocket>
    <name>Adversarial Rocket</name>
    <subcomponents>
      <stage>
        <name>Sustainer</name>
        <subcomponents>
          <nosecone>
            <name>Ogiva</name>
            <shape>ogive</shape>
            <length>0.40</length>
            <aftradius>0.075</aftradius>
          </nosecone>
          <bodytube>
            <name>Corpo</name>
            <length>1.00</length>
            <thickness>0.002</thickness>
            <radius>0.075</radius>
            <subcomponents>
              <trapezoidfinset>
                <name>Aletas</name>
                <fincount>4</fincount>
                <rootchord>0.20</rootchord>
                <tipchord>0.10</tipchord>
                <height>0.10</height>
                <sweeplength>0.05</sweeplength>
                <thickness>0.003</thickness>
              </trapezoidfinset>
              {extra_child}
            </subcomponents>
          </bodytube>
          {extra_stage}
        </subcomponents>
      </stage>
    </subcomponents>
  </rocket>
</openrocket>
"""


def _zip_ork(xml_text: str, *, entry_name: str = "rocket.ork") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(entry_name, xml_text.encode("utf-8"))
    return buf.getvalue()


def _setup_isolated_repo(tmp_path: Path) -> Path:
    (tmp_path / "data" / "assets" / "motors").mkdir(parents=True)
    (tmp_path / "data" / "assets" / "drag").mkdir(parents=True)
    (tmp_path / "data" / "catalog" / "motors").mkdir(parents=True)
    (tmp_path / "data" / "catalog" / "rockets").mkdir(parents=True)
    for rel in ("motors/medusa_knsb_a.eng", "motors/medusa_knsb_a.ric"):
        shutil.copy2(REPO_ROOT / "data" / "assets" / rel, tmp_path / "data" / "assets" / rel)
    for rel in ("drag/power_off.csv", "drag/power_on.csv"):
        shutil.copy2(REPO_ROOT / "data" / "assets" / rel, tmp_path / "data" / "assets" / rel)
    shutil.copy2(
        REPO_ROOT / "data" / "catalog" / "motors" / "medusa_knsb_a.json",
        tmp_path / "data" / "catalog" / "motors" / "medusa_knsb_a.json",
    )
    return tmp_path


# ---------------------------------------------------------------------------
# 1. OpenRocket (.ork) adversarial inputs
# ---------------------------------------------------------------------------


def test_parse_ork_rejects_corrupted_zip_and_missing_inner_ork() -> None:
    valid_zip = _zip_ork(_BASE_ORK_TEMPLATE.format(extra_child="", extra_stage=""))

    # Truncated ZIP header / garbage payload.
    with pytest.raises(OrkParseError):
        parse_ork_bytes(b"PK\x03\x04corrupted_not_a_real_zip")

    # Truncated mid-archive.
    with pytest.raises(OrkParseError):
        parse_ork_bytes(valid_zip[: len(valid_zip) // 2])

    # Valid ZIP structure with corrupted compressed payload (CRC / deflate mismatch).
    corrupted = bytearray(valid_zip)
    corrupted[45] ^= 0xFF
    corrupted[46] ^= 0xAA
    with pytest.raises(OrkParseError):
        parse_ork_bytes(bytes(corrupted))

    # Valid ZIP without any .ork XML member inside.
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("readme.txt", b"no rocket here")
    with pytest.raises(OrkParseError, match="rocket.ork"):
        parse_ork_bytes(buf.getvalue())

    # Empty bytes.
    with pytest.raises(OrkParseError, match="vazio"):
        parse_ork_bytes(b"")


@pytest.mark.parametrize(
    "evil_member",
    [
        "../escape.ork",
        "subdir/../../escape.txt",
        "/etc/passwd",
        r"C:\windows\evil.ork",
        r"..\win_escape.ork",
    ],
)
def test_parse_ork_blocks_zip_slip_and_unsafe_member_paths(evil_member: str) -> None:
    xml_ok = _BASE_ORK_TEMPLATE.format(extra_child="", extra_stage="")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("rocket.ork", xml_ok.encode("utf-8"))
        zf.writestr(evil_member, b"evil")
    with pytest.raises(OrkParseError):
        parse_ork_bytes(buf.getvalue())


@pytest.mark.parametrize(
    "bad_xml",
    [
        b"<openrocket><rocket><unclosed>",
        b"<notopenrocket><rocket/></notopenrocket>",
        b"<openrocket></openrocket>",
    ],
)
def test_parse_ork_rejects_malformed_or_incomplete_xml(bad_xml: bytes) -> None:
    with pytest.raises(OrkParseError):
        parse_ork_bytes(bad_xml)


@pytest.mark.parametrize("tag", sorted(_UNSUPPORTED_COMPONENT_TAGS))
def test_parse_ork_emits_warning_without_failing_for_every_unsupported_tag(tag: str) -> None:
    snippet = f"<{tag}><name>Unsupported {tag}</name><length>0.05</length></{tag}>"
    xml_text = (
        _BASE_ORK_TEMPLATE.format(extra_child="", extra_stage=snippet)
        if tag == "transition"
        else _BASE_ORK_TEMPLATE.format(extra_child=snippet, extra_stage="")
    )
    parsed = parse_ork_bytes(_zip_ork(xml_text))

    assert parsed.rocket_name == "Adversarial Rocket"
    matching = [
        w for w in parsed.warnings if isinstance(w, OrkImportWarning) and f"<{tag}>" in w.message
    ]
    assert len(matching) >= 1


def test_ork_sha256_cache_invalidates_when_content_changes(tmp_path: Path) -> None:
    repo = _setup_isolated_repo(tmp_path)
    xml_v1 = _BASE_ORK_TEMPLATE.format(extra_child="", extra_stage="")
    xml_v2 = xml_v1.replace("<length>1.00</length>", "<length>1.25</length>")
    bytes_v1 = _zip_ork(xml_v1)
    bytes_v2 = _zip_ork(xml_v2)

    first = preview_ork_import(
        bytes_v1,
        base_motor_id="medusa_knsb_a",
        power_off_drag_asset="power_off.csv",
        power_on_drag_asset="power_on.csv",
        repo_root=repo,
    )
    assert first.from_cache is False

    second = preview_ork_import(
        bytes_v1,
        base_motor_id="medusa_knsb_a",
        power_off_drag_asset="power_off.csv",
        power_on_drag_asset="power_on.csv",
        repo_root=repo,
    )
    assert second.from_cache is True

    # Modified content -> different SHA-256 -> cache miss and updated dry mass.
    changed = preview_ork_import(
        bytes_v2,
        base_motor_id="medusa_knsb_a",
        power_off_drag_asset="power_off.csv",
        power_on_drag_asset="power_on.csv",
        repo_root=repo,
    )
    assert changed.from_cache is False
    assert changed.calculated_dry_mass_kg > first.calculated_dry_mass_kg


# ---------------------------------------------------------------------------
# 2. RASAero II CSV adversarial inputs
# ---------------------------------------------------------------------------


def test_rasaero_csv_accepts_noisy_headers_and_sorts_out_of_order_mach() -> None:
    noisy_csv = (
        "  MACH   Number ,  Angle  of  Attack ,  CD   Power  Off ,  CD  Power  On \n"
        "0.70, 0.00, 0.560, 0.550\n"
        "0.20, 0.00, 0.470, 0.460\n"
        "0.50, 0.00, 0.515, 0.505\n"
    )
    table = parse_rasaero_csv_text(noisy_csv, source_name="noisy.csv")
    assert table.mach == [0.2, 0.5, 0.7]
    assert table.cd_power_off == [0.47, 0.515, 0.56]
    assert table.cd_power_on == [0.46, 0.505, 0.55]


@pytest.mark.parametrize(
    ("csv_text", "match"),
    [
        # Missing alpha = 0
        (
            "Mach Number,Angle of Attack (alpha),CD Power-Off,CD Power-On\n"
            "0.20,1.00,0.48,0.47\n"
            "0.50,1.00,0.52,0.51\n",
            "alpha = 0",
        ),
        # NaN in Mach
        (
            "Mach Number,Angle of Attack (alpha),CD Power-Off,CD Power-On\n"
            "NaN,0.00,0.48,0.47\n"
            "0.50,0.00,0.52,0.51\n",
            "finite",
        ),
        # Inf in CD Power-Off
        (
            "Mach Number,Angle of Attack (alpha),CD Power-Off,CD Power-On\n"
            "0.20,0.00,inf,0.47\n"
            "0.50,0.00,0.52,0.51\n",
            "finite",
        ),
        # -Inf in CD Power-On
        (
            "Mach Number,Angle of Attack (alpha),CD Power-Off,CD Power-On\n"
            "0.20,0.00,0.48,-inf\n"
            "0.50,0.00,0.52,0.51\n",
            "finite",
        ),
        # Negative Mach
        (
            "Mach Number,Angle of Attack (alpha),CD Power-Off,CD Power-On\n"
            "-0.10,0.00,0.48,0.47\n"
            "0.50,0.00,0.52,0.51\n",
            "Mach must be >= 0",
        ),
        # Negative CD
        (
            "Mach Number,Angle of Attack (alpha),CD Power-Off,CD Power-On\n"
            "0.20,0.00,-0.48,0.47\n"
            "0.50,0.00,0.52,0.51\n",
            "CD values must be >= 0",
        ),
        # Duplicate Mach row for alpha = 0
        (
            "Mach Number,Angle of Attack (alpha),CD Power-Off,CD Power-On\n"
            "0.20,0.00,0.48,0.47\n"
            "0.20,0.00,0.49,0.48\n"
            "0.50,0.00,0.52,0.51\n",
            "duplicated Mach",
        ),
    ],
)
def test_rasaero_csv_rejects_adversarial_rows(csv_text: str, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        parse_rasaero_csv_text(csv_text, source_name="bad.csv")
