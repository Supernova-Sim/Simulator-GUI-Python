"""Exhaustive serialization, pickling, and JSON contract tests for domain & build DTOs."""

from __future__ import annotations

import itertools
import json
import pickle
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import BaseModel, ValidationError

from hefesto.domain import (
    AirBrakeActuatorSpec,
    AirBrakeAnalyticalDragSpec,
    AirBrakeConstantDragSpec,
    AirBrakeControlSpec,
    AirBrakeCsvTableDragSpec,
    AirBrakeDragModel,
    AirBrakeHardwareSpec,
    AirBrakePlacementCandidate,
    AirBrakePlacementReport,
    AxialExclusionZone,
    BarrowmanStabilityEstimate,
    BlueprintMarker,
    BlueprintPolygon,
    CalculationTrace,
    ConstantDeploymentStrategy,
    DragCurveSpec,
    DragSource,
    EnvironmentSpec,
    Era5DatasetKind,
    FinComponent,
    FinGeometryMode,
    FinSetSpec,
    FlightInstantSnapshot,
    FlightResult,
    FreeAxialBay,
    GrainSpec,
    IsaAtmosphereSpec,
    LaunchConfig,
    MassMode,
    MissionPreset,
    MissionSpec,
    MotorCasingSpec,
    MotorPreset,
    MotorSpec,
    NoseConeKind,
    NoseConeSpec,
    NozzleSpec,
    OutputSelection,
    ParachuteSpec,
    PointMassComponent,
    PreparedMotorBuild,
    PreparedRocketBuild,
    RailButtonsSpec,
    RocketBlueprintGeometry,
    RocketPreset,
    RocketSpec,
    SafetyLimits,
    ScheduledDeploymentStrategy,
    SimulationConfig,
    SimulationResult,
    TargetApogeeStrategy,
    TraceStage,
    TraceStep,
    TubeComponent,
    WatchpointAlert,
)
from hefesto.services import prepare_motor_build, prepare_rocket_build
from hefesto.storage import CatalogStore, RunStore, resolve_storage_paths


def _make_motor() -> MotorSpec:
    grains = (
        GrainSpec(length_m=0.16, outer_radius_m=0.049, inner_radius_m=0.019),
        GrainSpec(length_m=0.16, outer_radius_m=0.049, inner_radius_m=0.025),
    )
    return MotorSpec(
        name="ContractMotor",
        grains=grains,
        grain_separation_m=0.01,
        grains_center_of_mass_m=0.25,
        propellant_name="KNSB",
        propellant_density_kg_m3=1841.0,
        nozzle=NozzleSpec(throat_radius_m=0.015, exit_radius_m=0.032),
        casing=MotorCasingSpec(
            inner_radius_m=0.053,
            wall_thickness_m=0.003,
            length_m=0.50,
            internal_clearance_m=0.04,
            yield_strength_pa=145e6,
            dry_mass_kg=4.2,
            dry_inertia_kg_m2=(0.12, 0.12, 0.01),
            center_of_dry_mass_m=0.25,
        ),
        burn_time_s=(0.0, 2.5),
        thrust_curve=((0.0, 0.0), (0.1, 2200.0), (2.4, 1400.0), (2.5, 0.0)),
        motor_asset="medusa_knsb_a.ric",
        thrust_curve_asset="medusa_knsb_a.eng",
    )


def _make_rocket(
    *,
    drag_source: DragSource,
    dry_mass_override_kg: float | None,
) -> RocketSpec:
    # legacy_csv carries asset_name; in-memory sources omit asset_name.
    asset_off = "power_off.csv" if drag_source == "legacy_csv" else None
    asset_on = "power_on.csv" if drag_source == "legacy_csv" else None
    points_off = ((0.0, 0.45), (0.5, 0.50), (1.2, 0.78))
    points_on = ((0.0, 0.41), (0.5, 0.46), (1.2, 0.72))
    return RocketSpec(
        name="ContractRocket",
        radius_m=0.079,
        center_of_mass_without_motor_m=1.20,
        inertia_kg_m2=(10.5, 10.5, 0.08),
        motor_position_m=2.60,
        dry_mass_override_kg=dry_mass_override_kg,
        drag_source=drag_source,
        components=(
            TubeComponent(
                name="Airframe",
                outer_radius_m=0.079,
                wall_thickness_m=0.002,
                length_m=2.00,
                density_kg_m3=1850.0,
                position_m=1.45,
            ),
            PointMassComponent(name="Payload", mass_kg=1.5, position_m=0.60),
            FinComponent(
                name="Main Fins",
                count=4,
                shape_points_m=((0.0, 0.0), (0.07, 0.12), (0.21, 0.14), (0.18, 0.0)),
                thickness_m=0.004,
                density_kg_m3=2700.0,
                position_m=2.35,
            ),
        ),
        nose_cone=NoseConeSpec(length_m=0.45, kind=NoseConeKind.LV_HAACK, position_m=0.0),
        fins=FinSetSpec(
            name="Main Fins",
            count=4,
            position_m=2.35,
            shape_points_m=((0.0, 0.0), (0.07, 0.12), (0.21, 0.14), (0.18, 0.0)),
            root_chord_m=0.18,
            tip_chord_m=0.14,
            span_m=0.13,
            sweep_length_m=0.07,
        ),
        rail_buttons=RailButtonsSpec(
            upper_button_position_m=1.20,
            lower_button_position_m=2.10,
            radius_m=0.02,
        ),
        parachutes=(
            ParachuteSpec(name="drogue", cd_s_m2=0.8, trigger="apogee", lag_s=1.0),
        ),
        power_off_drag=DragCurveSpec(asset_name=asset_off, points=points_off),
        power_on_drag=DragCurveSpec(asset_name=asset_on, points=points_on),
        motor=_make_motor(),
    )


def _make_environment(kind: str) -> tuple[EnvironmentSpec, IsaAtmosphereSpec | None]:
    if kind == "oper":
        return (
            EnvironmentSpec(
                name="IREC OPER",
                atmosphere_asset="irec_era5_oper.nc",
                dataset_kind=Era5DatasetKind.OPER,
                date_utc=(2026, 6, 15, 12),
                latitude_deg=32.94,
                longitude_deg=-106.92,
                elevation_m=1401.0,
            ),
            None,
        )
    if kind == "enda":
        return (
            EnvironmentSpec(
                name="IREC ENDA",
                atmosphere_asset="irec_era5_enda.nc",
                dataset_kind=Era5DatasetKind.ENDA,
                ensemble_member=2,
                date_utc=(2026, 6, 15, 12),
                latitude_deg=32.94,
                longitude_deg=-106.92,
                elevation_m=1401.0,
            ),
            None,
        )
    return (
        EnvironmentSpec(
            name="ISA Site",
            atmosphere_asset="irec_era5_oper.nc",
            dataset_kind=Era5DatasetKind.OPER,
            date_utc=(2026, 6, 15, 12),
            latitude_deg=32.94,
            longitude_deg=-106.92,
            elevation_m=1000.0,
        ),
        IsaAtmosphereSpec(
            elevation_m=1000.0,
            base_temperature_k=298.15,
            base_pressure_pa=90_000.0,
            wind_speed_ms=4.5,
            wind_direction_deg=270.0,
        ),
    )


_CONFIG_MATRIX = list(
    itertools.product(
        ("oper", "enda", "isa"),
        ("legacy_csv", "analytical", "ork_sim", "rasaero_csv"),
        ("calculated", "measured"),
        ("freeform", "trapezoidal"),
    )
)


@pytest.mark.parametrize(
    ("env_kind", "drag_source", "mass_mode", "fin_mode"),
    _CONFIG_MATRIX,
)
def test_simulation_config_pickle_and_json_roundtrip_all_valid_combinations(
    env_kind: str,
    drag_source: DragSource,
    mass_mode: MassMode,
    fin_mode: FinGeometryMode,
) -> None:
    env, isa = _make_environment(env_kind)
    override_kg = 19.5 if mass_mode == "measured" else None
    rocket = _make_rocket(drag_source=drag_source, dry_mass_override_kg=override_kg)
    mission = MissionSpec(
        name=f"mission_{env_kind}_{drag_source}",
        rocket=rocket,
        environment=env,
        atmosphere=isa,
        launch=LaunchConfig(inclination_deg=86.0, terminate_on_apogee=True),
        safety_limits=SafetyLimits(),
    )
    config = SimulationConfig(
        mission=mission,
        mass_mode=mass_mode,
        fin_geometry_mode=fin_mode,
        drag_factor=1.05,
        thrust_factor=0.98,
        output_selection=OutputSelection(altitude_agl=True, mach=True),
    )

    assert pickle.loads(pickle.dumps(config)) == config
    assert SimulationConfig.model_validate_json(config.model_dump_json()) == config


@pytest.mark.parametrize("drag_source", ["legacy_csv", "analytical", "ork_sim", "rasaero_csv"])
@pytest.mark.parametrize("mass_mode", ["calculated", "measured"])
@pytest.mark.parametrize("fin_mode", ["freeform", "trapezoidal"])
def test_prepared_motor_and_rocket_builds_pickle_and_json_roundtrip(
    drag_source: DragSource,
    mass_mode: MassMode,
    fin_mode: FinGeometryMode,
) -> None:
    override_kg = 20.0 if mass_mode == "measured" else None
    rocket = _make_rocket(drag_source=drag_source, dry_mass_override_kg=override_kg)

    motor_build = prepare_motor_build(rocket.motor, thrust_factor=1.02)
    rocket_build = prepare_rocket_build(
        rocket,
        mass_mode=mass_mode,
        fin_geometry_mode=fin_mode,
        drag_factor=1.05,
        thrust_factor=1.02,
    )

    assert isinstance(motor_build, PreparedMotorBuild)
    assert isinstance(rocket_build, PreparedRocketBuild)
    assert pickle.loads(pickle.dumps(motor_build)) == motor_build
    assert pickle.loads(pickle.dumps(rocket_build)) == rocket_build
    assert PreparedMotorBuild.model_validate_json(motor_build.model_dump_json()) == motor_build
    assert PreparedRocketBuild.model_validate_json(rocket_build.model_dump_json()) == rocket_build


def _catalog_and_run_models() -> list[BaseModel]:
    motor_preset = MotorPreset(
        name="medusa_knsb_a",
        motor_asset="medusa_knsb_a.ric",
        thrust_curve_asset="medusa_knsb_a.eng",
        casing=_make_motor().casing,
        grain_separation_m=0.01,
        grains_center_of_mass_m=0.25,
    )
    rocket_preset = RocketPreset(
        name="contract_rocket",
        radius_m=0.079,
        center_of_mass_without_motor_m=1.20,
        inertia_kg_m2=(10.5, 10.5, 0.08),
        motor_position_m=2.60,
        components=_make_rocket(drag_source="legacy_csv", dry_mass_override_kg=None).components,
        nose_cone=NoseConeSpec(length_m=0.45, kind=NoseConeKind.LV_HAACK),
        fins=FinSetSpec(
            name="Main Fins",
            count=4,
            position_m=2.35,
            shape_points_m=((0.0, 0.0), (0.07, 0.12), (0.21, 0.14), (0.18, 0.0)),
        ),
        rail_buttons=RailButtonsSpec(upper_button_position_m=1.2, lower_button_position_m=2.1),
        power_off_drag_asset="power_off.csv",
        power_on_drag_asset="power_on.csv",
        motor_preset_name="medusa_knsb_a",
    )
    env, isa = _make_environment("isa")
    mission_preset = MissionPreset(
        name="isa_mission",
        rocket_preset_name="contract_rocket",
        environment_preset_name="irec_oper",
        atmosphere=isa,
    )
    sim_result = SimulationResult(
        run_id="run_contract_001",
        created_at_utc=datetime(2026, 11, 29, 12, 0, tzinfo=UTC),
        mission_name="isa_mission",
        motor_name="ContractMotor",
        flight=FlightResult(
            apogee_agl_m=3200.0,
            apogee_msl_m=4200.0,
            apogee_time_s=24.0,
            flight_time_s=120.0,
            max_speed_ms=290.0,
            max_mach=0.86,
            rail_exit_velocity_ms=25.0,
            min_static_margin_calibers=2.1,
            total_impulse_ns=9500.0,
            dry_mass_kg=18.0,
        ),
    )
    run_summary = sim_result.to_summary(snapshot_asset="run_contract_001.json")
    return [
        motor_preset,
        rocket_preset,
        env,
        mission_preset,
        SafetyLimits(),
        sim_result,
        run_summary,
    ]


@pytest.mark.parametrize("model", _catalog_and_run_models(), ids=lambda m: type(m).__name__)
def test_catalog_and_run_models_json_roundtrip_and_reject_corrupt_extra_nan_inf(
    model: BaseModel,
) -> None:
    cls = type(model)
    dumped = model.model_dump_json()
    assert cls.model_validate_json(dumped) == model

    # 1. Corrupted JSON syntax
    with pytest.raises(ValidationError):
        cls.model_validate_json(dumped[:-3] + "{corrupt")

    # 2. Extra unknown field (extra="forbid")
    payload = json.loads(dumped)
    payload["__unexpected_extra__"] = 123
    with pytest.raises(ValidationError):
        cls.model_validate_json(json.dumps(payload))

    # 3. NaN and Infinity injected into first float field (allow_inf_nan=False)
    float_key = next((k for k, v in payload.items() if isinstance(v, float)), None)
    if float_key is not None:
        for bad_literal in ("NaN", "Infinity", "-Infinity"):
            mutated = json.dumps(payload).replace(
                f'"{float_key}": {json.dumps(payload[float_key])}',
                f'"{float_key}": {bad_literal}',
                1,
            )
            with pytest.raises(ValidationError):
                cls.model_validate_json(mutated)


def test_run_store_rejects_corrupt_extra_and_non_finite_snapshots(tmp_path: Path) -> None:
    paths = resolve_storage_paths(tmp_path)
    store = RunStore(paths)
    valid = _catalog_and_run_models()[-2]
    assert isinstance(valid, SimulationResult)
    store.save_run(valid)
    assert store.load_run(valid.run_id) == valid

    # Write snapshots with extra field and NaN directly to disk.
    extra_payload = json.loads(valid.model_dump_json())
    extra_payload["run_id"] = "run_extra"
    extra_payload["rogue_field"] = True
    (paths.runs_dir / "run_extra.json").write_text(json.dumps(extra_payload), encoding="utf-8")

    nan_json = valid.model_dump_json().replace('"apogee_agl_m":3200.0', '"apogee_agl_m":NaN')
    nan_json = nan_json.replace('"run_contract_001"', '"run_nan"')
    (paths.runs_dir / "run_nan.json").write_text(nan_json, encoding="utf-8")

    with pytest.raises(ValidationError):
        store.load_run("run_extra")
    with pytest.raises(ValidationError):
        store.load_run("run_nan")

    listing = store.list_runs_report()
    assert [s.run_id for s in listing.summaries] == ["run_contract_001"]
    assert set(listing.invalid_snapshots) == {"run_extra.json", "run_nan.json"}


@pytest.mark.parametrize(
    "drag_model",
    [
        AirBrakeConstantDragSpec(cd=1.25),
        AirBrakeAnalyticalDragSpec(cd_max=1.28, compressibility_factor=0.15),
        AirBrakeCsvTableDragSpec(
            points=(
                (0.0, 0.0, 0.0),
                (0.0, 1.0, 0.0),
                (0.5, 0.0, 0.6),
                (0.5, 1.0, 0.7),
                (1.0, 0.0, 1.2),
                (1.0, 1.0, 1.4),
            )
        ),
    ],
    ids=["constant_drag", "analytical_drag", "csv_table_drag"],
)
@pytest.mark.parametrize(
    "control_spec",
    [
        AirBrakeControlSpec(
            enabled=True,
            sampling_rate_hz=20.0,
            time_overshoot=True,
            deploy_after_burnout_s=0.3,
            max_deploy_mach=0.80,
            min_deploy_altitude_m=100.0,
            strategy=ConstantDeploymentStrategy(deployment_level=0.5),
        ),
        AirBrakeControlSpec(
            enabled=True,
            sampling_rate_hz=25.0,
            time_overshoot=False,
            deploy_after_burnout_s=0.2,
            max_deploy_mach=0.85,
            min_deploy_altitude_m=50.0,
            strategy=ScheduledDeploymentStrategy(points=((3.0, 0.0), (5.0, 0.8), (12.0, 0.2))),
        ),
        AirBrakeControlSpec(
            enabled=True,
            sampling_rate_hz=20.0,
            time_overshoot=True,
            deploy_after_burnout_s=0.5,
            max_deploy_mach=0.85,
            min_deploy_altitude_m=0.0,
            strategy=TargetApogeeStrategy(
                target_apogee_m=3000.0,
                kp=0.015,
                ki=0.002,
                kd=0.001,
                deadband_m=2.0,
                integral_limit=1.0,
                retract_on_descent=True,
            ),
        ),
    ],
    ids=["constant_strategy", "scheduled_strategy", "target_apogee_strategy"],
)
def test_air_brakes_specs_and_prepared_build_pickle_and_json_roundtrip(
    drag_model: AirBrakeDragModel,
    control_spec: AirBrakeControlSpec,
) -> None:
    hardware = AirBrakeHardwareSpec(
        name="HefestoAirBrakes",
        reference_area_m2=0.008,
        override_rocket_drag=False,
        drag_model=drag_model,
        actuator=AirBrakeActuatorSpec(max_rate_per_s=2.5, dead_time_s=0.05, clamp=True),
    )
    rocket = _make_rocket(
        drag_source="legacy_csv", dry_mass_override_kg=None
    ).model_copy(update={"air_brakes": hardware})
    env, isa = _make_environment("isa")
    mission = MissionSpec(
        name="air_brakes_contract_mission",
        rocket=rocket,
        environment=env,
        atmosphere=isa,
        air_brakes_control=control_spec,
    )
    config = SimulationConfig(mission=mission)
    prepared = prepare_rocket_build(rocket, air_brakes_control=control_spec)

    for obj in (hardware, control_spec, config, prepared):
        assert pickle.loads(pickle.dumps(obj)) == obj
        cls = type(obj)
        assert cls.model_validate_json(obj.model_dump_json()) == obj


def test_existing_catalog_jsons_and_legacy_output_selection_remain_backward_compatible() -> None:
    store = CatalogStore()
    for rocket_id in store.list_rockets():
        preset = store.load_rocket(rocket_id)
        assert preset.air_brakes is None
    for mission_id in store.list_missions():
        preset = store.load_mission(mission_id)
        assert preset.air_brakes_control is None

    # Legacy OutputSelection JSON without "air_brakes" must deserialize cleanly.
    legacy_selection = OutputSelection.model_validate_json(
        '{"x": false, "y": false, "altitude_agl": true, "speed": false, '
        '"vertical_velocity": false, "acceleration": false, "mach": true, '
        '"cg": false, "cp": false, "static_margin": false, "drag": false, "thrust": false}'
    )
    assert legacy_selection.altitude_agl is True
    assert legacy_selection.air_brakes is False
    assert OutputSelection.none().air_brakes is False
    assert OutputSelection.all().air_brakes is True


def test_rocket_blueprint_geometry_pickle_and_json_roundtrip() -> None:
    blueprint = RocketBlueprintGeometry(
        total_length_m=2.78,
        max_radius_m=0.22,
        shapes=(
            BlueprintPolygon(
                component_id="nose_cone",
                component_kind="nose_cone",
                label="Nose Cone",
                layer="external",
                points_m=((0.0, 0.0), (0.45, 0.079), (0.45, -0.079)),
                metadata_summary="Perfil lvhaack · L=0.450 m",
            ),
            BlueprintPolygon(
                component_id="motor_casing",
                component_kind="motor_casing",
                label="Carcaça",
                layer="internal",
                points_m=((1.68, 0.054), (2.78, 0.054), (2.78, 0.057), (1.68, 0.057)),
                metadata_summary="Carcaça · L=1.100 m",
            ),
        ),
        markers=(
            BlueprintMarker(kind="cg_dry", label="CG Seco (1.233 m)", x_axial_m=1.233),
            BlueprintMarker(kind="cg_loaded", label="CG Carregado (1.650 m)", x_axial_m=1.650),
        ),
        scale_bars_m=(0.0, 0.5, 1.0, 1.5, 2.0, 2.5, 2.78),
    )

    assert pickle.loads(pickle.dumps(blueprint)) == blueprint
    dumped = blueprint.model_dump_json()
    assert RocketBlueprintGeometry.model_validate_json(dumped) == blueprint

    payload = json.loads(dumped)
    payload["unexpected_field"] = 1
    with pytest.raises(ValidationError):
        RocketBlueprintGeometry.model_validate_json(json.dumps(payload))


def test_calculation_trace_and_flight_snapshot_pickle_and_json_roundtrip() -> None:
    trace = CalculationTrace(
        mode="simulation",
        stages=(
            TraceStage(
                stage_id="structure_inertia",
                title="Estrutura & Inércia",
                status="ok",
                duration_ms=1.25,
                steps=(
                    TraceStep(
                        step_id="structure.cg_dry",
                        label="CG Seco",
                        symbol="x_CG",
                        formula="x_CG = Σ(m_i·x_i)/Σ(m_i)",
                        substituted="23.2 / 18.8 = 1.234 m",
                        value=1.234,
                        unit="m",
                        status="ok",
                        source_ref="physics/inertia.py::compute_center_of_mass_m",
                        component_id="component:0",
                    ),
                ),
            ),
        ),
        watchpoints=(
            WatchpointAlert(
                watchpoint_id="wp.flight.static_margin",
                label="Margem Estática",
                condition="SM >= 1.5 cal",
                observed_value=1.2,
                threshold_value=1.5,
                unit="cal",
                severity="warn",
                stage_id="safety_flutter",
                time_s=0.45,
            ),
        ),
        total_duration_ms=1.25,
    )
    assert pickle.loads(pickle.dumps(trace)) == trace
    assert CalculationTrace.model_validate_json(trace.model_dump_json()) == trace

    snap = FlightInstantSnapshot(
        time_s=12.5,
        altitude_agl_m=1420.5,
        vertical_speed_m_s=85.2,
        speed_m_s=92.4,
        mach=0.28,
        acceleration_m_s2=-12.1,
        air_brake_commanded=0.8,
        air_brake_actual=0.65,
        air_brake_cd=0.78,
    )
    assert pickle.loads(pickle.dumps(snap)) == snap
    assert FlightInstantSnapshot.model_validate_json(snap.model_dump_json()) == snap

    snap_payload = json.loads(snap.model_dump_json())
    snap_payload["extra_field"] = 42
    with pytest.raises(ValidationError):
        FlightInstantSnapshot.model_validate_json(json.dumps(snap_payload))


def test_barrowman_and_air_brake_placement_dtos_roundtrip_and_legacy_compat() -> None:
    # Legacy AirBrakeHardwareSpec JSON without Phase 6B optional fields must still validate.
    legacy_hw_json = json.dumps(
        {
            "name": "LegacyAB",
            "reference_area_m2": 0.012,
            "override_rocket_drag": False,
            "drag_model": {"kind": "constant", "cd": 1.28},
            "actuator": {"max_rate_per_s": 2.0, "dead_time_s": 0.0, "clamp": True},
        }
    )
    hw_legacy = AirBrakeHardwareSpec.model_validate_json(legacy_hw_json)
    assert hw_legacy.axial_position_m is None
    assert hw_legacy.module_length_m == 0.12
    assert hw_legacy.clearance_m == 0.015
    assert hw_legacy.mass_kg == 0.0
    assert hw_legacy.linked_point_mass_id is None
    assert pickle.loads(pickle.dumps(hw_legacy)) == hw_legacy

    est = BarrowmanStabilityEstimate(
        cp_axial_m=2.12,
        cn_alpha_total=14.5,
        cn_alpha_nose=2.0,
        cn_alpha_fins=12.5,
        cp_nose_m=0.20,
        cp_fins_m=2.43,
        cg_dry_m=1.45,
        cg_loaded_m=1.62,
        static_margin_dry_cal=4.24,
        static_margin_loaded_cal=3.16,
        reference_diameter_m=0.158,
    )
    assert pickle.loads(pickle.dumps(est)) == est
    assert BarrowmanStabilityEstimate.model_validate_json(est.model_dump_json()) == est

    zone = AxialExclusionZone(
        zone_id="motor_casing",
        label="Carcaça",
        reason="motor_casing",
        x_start_m=2.10,
        x_end_m=2.78,
        severity="hard",
    )
    bay = FreeAxialBay(
        bay_id="bay:1",
        x_start_m=1.50,
        x_end_m=1.90,
        length_m=0.40,
        usable_center_min_m=1.575,
        usable_center_max_m=1.825,
    )
    cand = AirBrakePlacementCandidate(
        rank_kind="closest_to_burnout_cg",
        bay_id="bay:1",
        axial_position_m=1.60,
        burnout_cg_before_m=1.55,
        burnout_cg_after_m=1.552,
        offset_from_burnout_cg_m=0.048,
        offset_from_burnout_cg_cal=0.304,
        distance_to_fin_leading_edge_m=0.97,
        burnout_static_margin_cal=3.6,
        loaded_static_margin_cal=2.9,
        is_valid=True,
        warnings=(),
    )
    report = AirBrakePlacementReport(
        burnout_cg_m=1.55,
        loaded_cg_m=1.68,
        cp_axial_m=2.12,
        fuselage_start_m=0.45,
        fuselage_end_m=2.75,
        module_length_m=0.12,
        clearance_m=0.015,
        effective_module_mass_kg=0.45,
        exclusion_zones=(zone,),
        free_bays=(bay,),
        recommended_closest=cand,
        recommended_stabilizing=cand.model_copy(update={"rank_kind": "closest_stabilizing"}),
        current_evaluation=cand.model_copy(update={"rank_kind": "current_position"}),
    )
    assert pickle.loads(pickle.dumps(report)) == report
    assert AirBrakePlacementReport.model_validate_json(report.model_dump_json()) == report




