"""Hardening tests for OpenMotor validator/runner and RocketPy environment_builder."""

from __future__ import annotations

import copy
import logging
import math
import sys
from pathlib import Path

import matplotlib
import pytest

from hefesto.adapters.openmotor.runner import (
    _RUNTIME_CACHE,
    _load_openmotor_runtime,
    isolated_uilib_guard,
    load_ric_props,
)
from hefesto.adapters.openmotor.validator import (
    apply_overrides_to_props,
    validate_override,
    validate_ric_dict,
)
from hefesto.adapters.rocketpy.environment_builder import (
    build_environment,
    build_isa_profiles,
    build_isa_wind,
    build_netcdf_dictionary,
)
from hefesto.domain import (
    EnvironmentSpec,
    Era5DatasetKind,
    IsaAtmosphereSpec,
    MotorOverride,
    NetCdfVariableMap,
)


def _sample_ric_props() -> dict[str, object]:
    return {
        "config": {
            "maxPressure": 6.9e6,
            "timestep": 0.03,
            "ambPressure": 101325.0,
            "mapDim": 500,
        },
        "nozzle": {
            "throat": 0.034,
            "exit": 0.078,
            "efficiency": 0.85,
        },
        "propellant": {
            "name": "KNSB",
            "density": 1841.0,
            "tabs": [
                {
                    "a": 0.0001,
                    "n": 0.32,
                    "k": 1.13,
                    "t": 1600.0,
                    "m": 39.9,
                    "minPressure": 1e5,
                    "maxPressure": 1e7,
                }
            ],
        },
        "grains": [
            {
                "type": "BATES",
                "properties": {
                    "diameter": 0.098,
                    "length": 0.16,
                    "coreDiameter": 0.039,
                    "inhibitedEnds": "Neither",
                },
            }
        ],
    }


# ---------------------------------------------------------------------------
# 1. openmotor/validator.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "value", "match"),
    [
        ("nozzle.throat", -0.01, "below minimum"),
        ("nozzle.throat", 99.0, "above maximum"),
        ("nozzle.unknown", 0.02, "Unknown OpenMotor nozzle"),
        ("config.mapDim", 500.5, "Expected integer"),
        ("config.mapDim", 10, "below minimum"),
        ("grains.0.properties.inhibitedEnds", "InvalidEnd", "Invalid enum"),
        ("grains.5.properties.length", 0.15, "out of bounds"),
        ("grains.bad.properties.length", 0.15, "Invalid selector"),
        ("propellant.tabs.2.a", 0.001, "out of bounds"),
        ("unknown.section", 1.0, "not in the OpenMotor whitelist"),
    ],
)
def test_openmotor_validator_rejects_invalid_overrides(
    path: str, value: float | int | str, match: str
) -> None:
    ov = MotorOverride.model_construct(path=path, value=value)
    with pytest.raises(ValueError, match=match):
        validate_override(ov, grain_types=("BATES",), tab_count=1)


def test_apply_overrides_preserves_original_props_and_validates_ric_invariants() -> None:
    original = _sample_ric_props()
    snapshot = copy.deepcopy(original)

    updated = apply_overrides_to_props(
        original,
        (MotorOverride(path="nozzle.throat", value=0.036),),
    )
    assert original == snapshot
    assert updated["nozzle"] != original["nozzle"]  # type: ignore[index]

    # Failed override mid-way must not mutate caller dict.
    with pytest.raises(ValueError):
        apply_overrides_to_props(
            original,
            (
                MotorOverride(path="nozzle.throat", value=0.036),
                MotorOverride(path="nozzle.exit", value=999.0),
            ),
        )
    assert original == snapshot

    # Physical invariants in validate_ric_dict: minPressure < maxPressure, End Burner only idx 0.
    bad_tab = copy.deepcopy(original)
    bad_tab["propellant"]["tabs"][0]["minPressure"] = 1e7  # type: ignore[index]
    with pytest.raises(ValueError, match="minPressure"):
        validate_ric_dict(bad_tab)

    bad_endburner = copy.deepcopy(original)
    bad_endburner["grains"].append(  # type: ignore[union-attr]
        {"type": "End Burner", "properties": {"diameter": 0.098, "length": 0.10}}
    )
    with pytest.raises(ValueError, match="End Burner"):
        validate_ric_dict(bad_endburner)


# ---------------------------------------------------------------------------
# 2. openmotor/runner.py
# ---------------------------------------------------------------------------


def test_isolated_uilib_guard_restores_globals_on_exception_and_blocks_qt() -> None:
    orig_use = matplotlib.use
    orig_hook = sys.excepthook
    uilib_logger = logging.getLogger("uilib")
    orig_level = uilib_logger.level

    with pytest.raises(RuntimeError, match="forced failure"):
        with isolated_uilib_guard():
            # Qt backend switches are neutralized silently inside the guard.
            assert matplotlib.use("Qt5Agg") is None
            sys.excepthook = lambda *_args: None
            assert uilib_logger.level == logging.ERROR
            raise RuntimeError("forced failure")

    assert matplotlib.use is orig_use
    assert sys.excepthook is orig_hook
    assert uilib_logger.level == orig_level


def test_openmotor_runtime_cache_returns_singleton_and_missing_ric_raises(tmp_path: Path) -> None:
    first = _load_openmotor_runtime()
    second = _load_openmotor_runtime()
    assert first is second
    assert len(_RUNTIME_CACHE) == 1

    with pytest.raises(FileNotFoundError):
        load_ric_props(tmp_path / "does_not_exist.ric")


# ---------------------------------------------------------------------------
# 3. rocketpy/environment_builder.py
# ---------------------------------------------------------------------------


def test_environment_builder_netcdf_mapping_errors_and_isa_profiles(tmp_path: Path) -> None:
    vmap = NetCdfVariableMap()
    oper_dict = build_netcdf_dictionary(vmap, Era5DatasetKind.OPER)
    assert "ensemble" not in oper_dict
    enda_dict = build_netcdf_dictionary(vmap, Era5DatasetKind.ENDA)
    assert enda_dict["ensemble"] == "number"

    bad_vmap = NetCdfVariableMap(ensemble_number=None)
    with pytest.raises(ValueError, match="ensemble_number"):
        build_netcdf_dictionary(bad_vmap, Era5DatasetKind.ENDA)

    spec = EnvironmentSpec(
        name="Test Site",
        atmosphere_asset="irec_era5_oper.nc",
        dataset_kind=Era5DatasetKind.OPER,
        date_utc=(2026, 6, 15, 12),
        latitude_deg=32.94,
        longitude_deg=-106.92,
        elevation_m=1401.0,
    )
    with pytest.raises(ValueError, match="non-empty"):
        build_environment(spec, atmosphere_path=None)
    with pytest.raises(ValueError, match="Only .nc"):
        build_environment(spec, atmosphere_path=tmp_path / "wrong.csv")
    with pytest.raises(FileNotFoundError):
        build_environment(spec, atmosphere_path=tmp_path / "missing.nc")

    # ISA profiles & wind components & Environment construction without any .nc file.
    isa = IsaAtmosphereSpec(
        elevation_m=1000.0,
        base_temperature_k=298.15,
        base_pressure_pa=90_000.0,
        wind_speed_ms=10.0,
        wind_direction_deg=90.0,  # blowing towards East (+u)
    )
    u_ms, v_ms = build_isa_wind(isa)
    assert u_ms == pytest.approx(10.0, abs=1e-9)
    assert v_ms == pytest.approx(0.0, abs=1e-9)

    pressure, temperature = build_isa_profiles(isa, max_height_m=25_000.0)
    assert len(pressure) == len(temperature) > 100
    assert all(p > 0.0 and math.isfinite(p) for _, p in pressure)
    assert all(t >= 150.0 and math.isfinite(t) for _, t in temperature)
    # Pressure decreases strictly monotonically with altitude.
    assert all(
        pressure[i][1] > pressure[i + 1][1] for i in range(len(pressure) - 1)
    )

    env = build_environment(spec, atmosphere_path=None, isa=isa)
    assert env.elevation == pytest.approx(1000.0)
    assert env.pressure(1000.0) == pytest.approx(90_000.0, rel=1e-3)
