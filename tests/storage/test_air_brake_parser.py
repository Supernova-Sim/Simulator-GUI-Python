"""Unit and adversarial tests for the 3-column air-brake drag CSV parser."""

from __future__ import annotations

from pathlib import Path

import pytest

from hefesto.storage import (
    load_air_brake_drag_table,
    parse_air_brake_drag_csv_file,
    parse_air_brake_drag_csv_text,
)

_VALID_CSV = """
# Air brake wind-tunnel / CFD table
  Deployment_Level ,  MACH , Cd
0.0, 0.0, 0.0
0.0, 0.8, 0.0
0.5, 0.0, 0.60
0.5, 0.8, 0.72
1.0, 0.0, 1.20
1.0, 0.8, 1.44
"""


def test_parse_air_brake_drag_csv_valid_and_reordered_headers(tmp_path: Path) -> None:
    rows = parse_air_brake_drag_csv_text(_VALID_CSV)
    assert len(rows) == 6
    assert rows[0] == (0.0, 0.0, 0.0)
    assert rows[-1] == (1.0, 0.8, 1.44)

    reordered = """
    cd, mach, deployment
    0.0, 0.0, 0.0
    0.0, 1.0, 0.0
    1.1, 0.0, 1.0
    1.3, 1.0, 1.0
    """
    reordered_rows = parse_air_brake_drag_csv_text(reordered)
    assert reordered_rows == [
        (0.0, 0.0, 0.0),
        (0.0, 1.0, 0.0),
        (1.0, 0.0, 1.1),
        (1.0, 1.0, 1.3),
    ]

    csv_file = tmp_path / "air_brakes.csv"
    csv_file.write_text(_VALID_CSV, encoding="utf-8")
    assert parse_air_brake_drag_csv_file(csv_file) == rows
    spec = load_air_brake_drag_table(csv_file, asset_name="air_brakes.csv")
    assert spec.asset_name == "air_brakes.csv"
    assert len(spec.points) == 6


@pytest.mark.parametrize(
    ("label", "csv_text"),
    [
        (
            "nan_cd",
            "deployment_level,mach,cd\n0.0,0.0,0.0\n0.0,1.0,0.0\n1.0,0.0,NaN\n1.0,1.0,1.2\n",
        ),
        (
            "inf_mach",
            "deployment_level,mach,cd\n0.0,0.0,0.0\n0.0,inf,0.0\n1.0,0.0,1.0\n1.0,1.0,1.2\n",
        ),
        (
            "deploy_above_one",
            "deployment_level,mach,cd\n0.0,0.0,0.0\n0.0,1.0,0.0\n1.2,0.0,1.0\n1.2,1.0,1.2\n",
        ),
        (
            "deploy_negative",
            "deployment_level,mach,cd\n-0.1,0.0,0.0\n-0.1,1.0,0.0\n1.0,0.0,1.0\n1.0,1.0,1.2\n",
        ),
        (
            "negative_mach",
            "deployment_level,mach,cd\n0.0,-0.2,0.0\n0.0,1.0,0.0\n1.0,0.0,1.0\n1.0,1.0,1.2\n",
        ),
        (
            "negative_cd",
            "deployment_level,mach,cd\n0.0,0.0,0.0\n0.0,1.0,0.0\n1.0,0.0,-0.5\n1.0,1.0,1.2\n",
        ),
        (
            "duplicate_pair",
            "deployment_level,mach,cd\n0.0,0.0,0.0\n0.0,1.0,0.0\n1.0,0.0,1.0\n1.0,0.0,1.1\n1.0,1.0,1.2\n",
        ),
        (
            "missing_deploy_zero",
            "deployment_level,mach,cd\n0.5,0.0,0.5\n0.5,1.0,0.6\n1.0,0.0,1.0\n1.0,1.0,1.2\n",
        ),
        (
            "missing_deploy_one",
            "deployment_level,mach,cd\n0.0,0.0,0.0\n0.0,1.0,0.0\n0.5,0.0,0.5\n0.5,1.0,0.6\n",
        ),
        (
            "single_mach_per_level",
            "deployment_level,mach,cd\n0.0,0.0,0.0\n1.0,0.0,1.0\n",
        ),
        (
            "bad_header",
            "deploy,speed,drag\n0.0,0.0,0.0\n0.0,1.0,0.0\n1.0,0.0,1.0\n1.0,1.0,1.2\n",
        ),
        (
            "wrong_column_count",
            "deployment_level,mach,cd\n0.0,0.0\n",
        ),
    ],
)
def test_parse_air_brake_drag_csv_rejects_adversarial_inputs(label: str, csv_text: str) -> None:
    with pytest.raises(ValueError, match=r".+"):
        parse_air_brake_drag_csv_text(csv_text, source_name=f"{label}.csv")


def test_parse_air_brake_drag_csv_missing_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        parse_air_brake_drag_csv_file(tmp_path / "does_not_exist.csv")


def test_parse_air_brake_drag_csv_unsorted_whitespace_semicolon_and_crlf() -> None:
    # Unsorted rows + extra spaces + ';' separator + CRLF line endings.
    raw = (
        "# comment line\r\n"
        "  deployment_level ; mach ; cd  \r\n"
        "  1.0 ; 0.8 ; 1.44  \r\n"
        "  0.0 ; 0.8 ; 0.00  \r\n"
        "  0.5 ; 0.0 ; 0.60  \r\n"
        "  1.0 ; 0.0 ; 1.20  \r\n"
        "  0.0 ; 0.0 ; 0.00  \r\n"
        "  0.5 ; 0.8 ; 0.72  \r\n"
    )
    rows = parse_air_brake_drag_csv_text(raw, source_name="semicolon_crlf.csv")
    assert rows == [
        (0.0, 0.0, 0.0),
        (0.0, 0.8, 0.0),
        (0.5, 0.0, 0.6),
        (0.5, 0.8, 0.72),
        (1.0, 0.0, 1.2),
        (1.0, 0.8, 1.44),
    ]


@pytest.mark.parametrize(
    ("label", "csv_text"),
    [
        (
            "incomplete_rectangular_grid_counts",
            (
                "deployment_level,mach,cd\n"
                "0.0,0.0,0.0\n0.0,0.5,0.0\n0.0,1.0,0.0\n"
                "1.0,0.0,1.2\n1.0,1.0,1.4\n"
            ),
        ),
        (
            "mismatched_mach_grid_values",
            (
                "deployment_level,mach,cd\n"
                "0.0,0.0,0.0\n0.0,0.6,0.0\n"
                "1.0,0.0,1.2\n1.0,0.8,1.4\n"
            ),
        ),
    ],
)
def test_parse_air_brake_drag_csv_rejects_non_rectangular_grid(
    label: str, csv_text: str
) -> None:
    with pytest.raises(ValueError, match="rectangular"):
        parse_air_brake_drag_csv_text(csv_text, source_name=f"{label}.csv")
