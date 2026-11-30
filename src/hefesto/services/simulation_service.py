"""Mission composition and picklable deterministic simulation orchestration services."""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from hefesto.adapters import DragModelProtocol, run_flight
from hefesto.domain import (
    AirBrakeAnalyticalDragSpec,
    AirBrakeConstantDragSpec,
    AirBrakeControlSpec,
    AirBrakeCsvTableDragSpec,
    AirBrakeHardwareSpec,
    AirBrakeTelemetrySample,
    AssetCategory,
    BallisticsResult,
    DragCurveSpec,
    FinGeometryMode,
    GeometryValidationError,
    LaunchConfig,
    MassMode,
    MissionSpec,
    MotorCasingSpec,
    MotorOverride,
    MotorSpec,
    OutputSelection,
    PreparedMotorBuild,
    PreparedRocketBuild,
    RocketSpec,
    SafetyReport,
    SimulationConfig,
    SimulationResult,
)
from hefesto.physics import (
    DeterministicAirBrakeController,
    build_constant_air_brake_drag_table,
    compute_air_brake_normal_force_n,
    compute_analytical_air_brake_drag_table,
    derive_dry_mass,
    derive_effective_grain_geometry,
    derive_rocket_structure,
    interpolate_air_brake_base_cd,
    validate_grain_casing_fit,
)
from hefesto.services.asset_service import resolve_asset_path
from hefesto.services.catalog_service import (
    DEFAULT_LIMITS_ID,
    DEFAULT_MOTOR_ID,
    DEFAULT_ROCKET_ID,
    DEFAULT_SITE_ID,
    load_limits_preset,
    load_mission_preset,
    load_rocket_preset,
    load_site_preset,
)
from hefesto.services.motor_service import (
    SimulationServiceError,
    evaluate_safety,
    load_motor_spec,
    resolve_motor_for_simulation,
    run_motor_ballistics_for_preset,
)
from hefesto.services.rocket_service import build_rocket_spec
from hefesto.storage import (
    parse_air_brake_drag_csv_file,
    parse_air_brake_drag_csv_text,
)

_MOTOR_COORDINATE_SYSTEM = "nozzle_to_combustion_chamber"
_ROCKET_COORDINATE_SYSTEM = "nose_to_tail"


def _require_positive_finite(value: float, name: str) -> float:
    if isinstance(value, bool) or not math.isfinite(value) or value <= 0.0:
        raise ValueError(f"{name} must be finite and > 0, got {value!r}")
    return float(value)


def _scale_xy_curve(
    points: Sequence[tuple[float, float]],
    *,
    factor: float,
    label: str,
) -> tuple[tuple[float, float], ...]:
    scaled: list[tuple[float, float]] = []
    prev_x: float | None = None
    for idx, (x_raw, y_raw) in enumerate(points):
        x_val = float(x_raw)
        y_val = float(y_raw) * factor
        if not (math.isfinite(x_val) and math.isfinite(y_val)) or x_val < 0.0 or y_val < 0.0:
            raise ValueError(f"{label} point [{idx}] must be finite and >= 0: {(x_val, y_val)!r}")
        if prev_x is not None and x_val <= prev_x:
            raise ValueError(f"{label} abscissa must strictly increase at [{idx}]")
        prev_x = x_val
        scaled.append((x_val, y_val))
    if len(scaled) < 2:
        raise ValueError(f"{label} requires at least 2 points, got {len(scaled)}")
    return tuple(scaled)


def _resolve_rocket_drag_specs(rocket: RocketSpec) -> tuple[DragCurveSpec, DragCurveSpec]:
    """Dispatch RocketSpec.drag_source into its (power_off, power_on) curve pair."""
    if rocket.drag_source == "legacy_csv":
        return rocket.power_off_drag, rocket.power_on_drag
    if rocket.drag_source in {"analytical", "ork_sim", "rasaero_csv"}:
        curves = (rocket.power_off_drag, rocket.power_on_drag)
        assets = [curve.asset_name for curve in curves if curve.asset_name is not None]
        if assets:
            raise ValueError(
                f"drag_source={rocket.drag_source!r} requires in-memory curves, "
                f"got CSV assets {assets!r}"
            )
        return curves
    raise ValueError(f"Unsupported drag_source: {rocket.drag_source!r}")


def prepare_motor_build(
    motor: MotorSpec,
    *,
    thrust_factor: float = 1.0,
) -> PreparedMotorBuild:
    """Validate motor geometry via hefesto.physics and return a PreparedMotorBuild DTO."""
    if motor.coordinate_system != _MOTOR_COORDINATE_SYSTEM:
        raise GeometryValidationError(
            f"Motor coordinate_system must be {_MOTOR_COORDINATE_SYSTEM!r}, "
            f"got {motor.coordinate_system!r}"
        )
    factor = _require_positive_finite(thrust_factor, "thrust_factor")
    validate_grain_casing_fit(motor)
    effective = derive_effective_grain_geometry(motor.grains, motor.grain_separation_m)
    thrust_curve = _scale_xy_curve(motor.thrust_curve, factor=factor, label="thrust_curve")
    return PreparedMotorBuild(
        motor=motor,
        thrust_curve=thrust_curve,
        grain_count=effective.grain_count,
        effective_grain_outer_radius_m=effective.effective_outer_radius_m,
        effective_grain_inner_radius_m=effective.effective_inner_radius_m,
        effective_grain_height_m=effective.effective_height_m,
        geometry_validated=True,
    )


def parse_air_brake_drag_csv(
    csv_text: str,
    source_name: str = "air_brakes.csv",
) -> tuple[tuple[float, float, float], ...]:
    """Parse and validate a 3D air-brake drag CSV text via the storage layer."""
    return tuple(parse_air_brake_drag_csv_text(csv_text, source_name=source_name))


def _resolve_air_brake_drag_table(
    hardware: AirBrakeHardwareSpec,
    *,
    repo_root: Path | str | None = None,
) -> tuple[tuple[float, float, float], ...]:
    """Resolve AirBrakeHardwareSpec.drag_model into an in-memory 2D (deploy, mach, cd) table."""
    drag_model = hardware.drag_model
    if isinstance(drag_model, AirBrakeConstantDragSpec):
        return build_constant_air_brake_drag_table(
            drag_model, override_rocket_drag=hardware.override_rocket_drag
        )
    if isinstance(drag_model, AirBrakeAnalyticalDragSpec):
        return compute_analytical_air_brake_drag_table(
            drag_model, override_rocket_drag=hardware.override_rocket_drag
        )
    if isinstance(drag_model, AirBrakeCsvTableDragSpec):
        if drag_model.points:
            return drag_model.points
        if drag_model.asset_name is None:
            raise SimulationServiceError(
                "AirBrakeCsvTableDragSpec requires inline points or a relative asset_name",
                stage="air_brakes",
            )
        csv_path = resolve_asset_path(
            AssetCategory.DRAG, drag_model.asset_name, repo_root=repo_root
        )
        return tuple(parse_air_brake_drag_csv_file(csv_path))
    raise SimulationServiceError(
        f"Unsupported air-brake drag_model: {drag_model!r}",
        stage="air_brakes",
    )


def prepare_rocket_build(
    rocket: RocketSpec,
    *,
    mass_mode: MassMode | None = None,
    fin_geometry_mode: FinGeometryMode = "freeform",
    drag_factor: float = 1.0,
    thrust_factor: float = 1.0,
    dry_mass_kg: float | None = None,
    drag_model: DragModelProtocol | None = None,
    air_brakes_control: AirBrakeControlSpec | None = None,
    repo_root: Path | str | None = None,
) -> PreparedRocketBuild:
    """Resolve mass, inertia, drag curves, and motor geometry via hefesto.physics."""
    if rocket.coordinate_system != _ROCKET_COORDINATE_SYSTEM:
        raise GeometryValidationError(
            f"Rocket coordinate_system must be {_ROCKET_COORDINATE_SYSTEM!r}, "
            f"got {rocket.coordinate_system!r}"
        )
    if fin_geometry_mode not in ("freeform", "trapezoidal"):
        raise ValueError(f"Unsupported fin_geometry_mode: {fin_geometry_mode!r}")
    if mass_mode not in (None, "calculated", "measured"):
        raise ValueError(f"Unsupported mass_mode: {mass_mode!r}")

    factor = _require_positive_finite(drag_factor, "drag_factor")
    resolved_inertia_kg_m2 = rocket.inertia_kg_m2
    resolved_mass_mode: MassMode
    if dry_mass_kg is not None:
        resolved_mass_kg = _require_positive_finite(dry_mass_kg, "dry_mass_kg")
        resolved_mass_mode = "calculated" if mass_mode is None else mass_mode
    elif mass_mode == "measured":
        if rocket.dry_mass_override_kg is None:
            raise ValueError(
                "mass_mode='measured' requires rocket.dry_mass_override_kg to be set"
            )
        resolved_mass_kg = _require_positive_finite(
            rocket.dry_mass_override_kg, "dry_mass_override_kg"
        )
        calculated_mass_kg = derive_rocket_structure(rocket).dry_mass_kg
        inertia_scale = resolved_mass_kg / calculated_mass_kg
        if inertia_scale != 1.0:
            i_t1, i_t2, i_l = rocket.inertia_kg_m2
            resolved_inertia_kg_m2 = (
                i_t1 * inertia_scale,
                i_t2 * inertia_scale,
                i_l * inertia_scale,
            )
        resolved_mass_mode = "measured"
    elif mass_mode == "calculated":
        resolved_mass_kg = _require_positive_finite(
            derive_rocket_structure(rocket).dry_mass_kg, "dry_mass_kg"
        )
        resolved_mass_mode = "calculated"
    else:
        resolved_mass_kg = _require_positive_finite(derive_dry_mass(rocket), "dry_mass_kg")
        resolved_mass_mode = "measured" if rocket.dry_mass_override_kg is not None else "calculated"

    motor_build = prepare_motor_build(rocket.motor, thrust_factor=thrust_factor)

    if drag_model is None:
        power_off_spec, power_on_spec = _resolve_rocket_drag_specs(rocket)
        power_off_curve = _scale_xy_curve(
            power_off_spec.points, factor=factor, label="power_off_drag"
        )
        power_on_curve = _scale_xy_curve(
            power_on_spec.points, factor=factor, label="power_on_drag"
        )
    else:
        power_off_curve = _scale_xy_curve(
            drag_model.power_off_curve(), factor=factor, label="power_off_drag"
        )
        power_on_curve = _scale_xy_curve(
            drag_model.power_on_curve(), factor=factor, label="power_on_drag"
        )

    air_brakes_drag_table: tuple[tuple[float, float, float], ...] = ()
    if air_brakes_control is not None and air_brakes_control.enabled:
        if rocket.air_brakes is None:
            raise SimulationServiceError(
                "Air brakes control is enabled, but rocket.air_brakes hardware is not configured",
                stage="air_brakes",
            )
        air_brakes_drag_table = _resolve_air_brake_drag_table(
            rocket.air_brakes, repo_root=repo_root
        )

    return PreparedRocketBuild(
        rocket=rocket,
        motor_build=motor_build,
        dry_mass_kg=resolved_mass_kg,
        center_of_mass_without_motor_m=rocket.center_of_mass_without_motor_m,
        inertia_kg_m2=resolved_inertia_kg_m2,
        power_off_drag_curve=power_off_curve,
        power_on_drag_curve=power_on_curve,
        fin_geometry_mode=fin_geometry_mode,
        mass_mode=resolved_mass_mode,
        air_brakes_hardware=rocket.air_brakes,
        air_brakes_control=air_brakes_control,
        air_brakes_drag_table=air_brakes_drag_table,
    )


def build_mission_from_selection(
    rocket_id: str = DEFAULT_ROCKET_ID,
    motor_id: str | None = DEFAULT_MOTOR_ID,
    site_id: str = DEFAULT_SITE_ID,
    limits_id: str = DEFAULT_LIMITS_ID,
    *,
    launch: LaunchConfig | None = None,
    mission_name: str | None = None,
    rocket_spec: RocketSpec | None = None,
    rocket_preset_id: str | None = None,
    repo_root: Path | str | None = None,
) -> MissionSpec:
    """Compose a MissionSpec from explicit catalog preset IDs or an in-memory RocketSpec."""
    if rocket_spec is not None:
        if motor_id is not None and motor_id != rocket_spec.motor.name:
            resolved_motor = load_motor_spec(motor_id, repo_root=repo_root)
            resolved_rocket = rocket_spec.model_copy(update={"motor": resolved_motor})
        else:
            resolved_rocket = rocket_spec
        resolved_motor_id = resolved_rocket.motor.name
        resolved_preset_id = rocket_preset_id
    else:
        rocket_preset = load_rocket_preset(rocket_id, repo_root=repo_root)
        resolved_motor_id = rocket_preset.motor_preset_name if motor_id is None else motor_id
        motor_spec = load_motor_spec(resolved_motor_id, repo_root=repo_root)
        resolved_rocket = build_rocket_spec(rocket_preset, motor=motor_spec, repo_root=repo_root)
        resolved_preset_id = rocket_id if rocket_preset_id is None else rocket_preset_id

    environment = load_site_preset(site_id, repo_root=repo_root)
    safety_limits = load_limits_preset(limits_id, repo_root=repo_root)
    resolved_name = (
        f"{resolved_rocket.name}_{resolved_motor_id}_{site_id}"
        if mission_name is None
        else mission_name
    )

    return MissionSpec(
        name=resolved_name,
        rocket=resolved_rocket,
        rocket_preset_id=resolved_preset_id,
        environment=environment,
        launch=LaunchConfig() if launch is None else launch,
        safety_limits=safety_limits,
    )


def build_mission_from_preset(
    mission_id: str,
    *,
    motor_id: str | None = None,
    limits_id: str | None = None,
    rocket_spec: RocketSpec | None = None,
    rocket_preset_id: str | None = None,
    repo_root: Path | str | None = None,
) -> MissionSpec:
    """Compose a MissionSpec from a persisted MissionPreset in data/catalog/missions/.

    rocket_spec, when supplied, replaces the mission's own vehicle (and optional motor)
    while keeping the mission's site/atmosphere/launch/safety limits.
    """
    mission_preset = load_mission_preset(mission_id, repo_root=repo_root)
    if rocket_spec is not None:
        resolved_rocket = rocket_spec
        if motor_id is not None and motor_id != rocket_spec.motor.name:
            resolved_rocket = rocket_spec.model_copy(
                update={"motor": load_motor_spec(motor_id, repo_root=repo_root)}
            )
        resolved_preset_id = rocket_preset_id
    else:
        rocket_preset = load_rocket_preset(
            mission_preset.rocket_preset_name, repo_root=repo_root
        )
        resolved_motor_id = rocket_preset.motor_preset_name if motor_id is None else motor_id
        motor_spec = load_motor_spec(resolved_motor_id, repo_root=repo_root)
        resolved_rocket = build_rocket_spec(rocket_preset, motor=motor_spec, repo_root=repo_root)
        resolved_preset_id = (
            mission_preset.rocket_preset_name
            if rocket_preset_id is None
            else rocket_preset_id
        )
    environment = load_site_preset(mission_preset.environment_preset_name, repo_root=repo_root)
    safety_limits = (
        mission_preset.safety_limits
        if limits_id is None
        else load_limits_preset(limits_id, repo_root=repo_root)
    )

    return MissionSpec(
        name=mission_preset.name,
        rocket=resolved_rocket,
        rocket_preset_id=resolved_preset_id,
        environment=environment,
        launch=mission_preset.launch,
        safety_limits=safety_limits,
        atmosphere=mission_preset.atmosphere,
        air_brakes_control=mission_preset.air_brakes_control,
    )


def compose_simulation_config(
    *,
    mission_id: str | None = None,
    rocket_id: str = DEFAULT_ROCKET_ID,
    motor_id: str | None = None,
    site_id: str = DEFAULT_SITE_ID,
    limits_id: str = DEFAULT_LIMITS_ID,
    launch: LaunchConfig | None = None,
    mass_mode: MassMode = "calculated",
    fin_geometry_mode: FinGeometryMode = "freeform",
    drag_factor: float = 1.0,
    thrust_factor: float = 1.0,
    motor_overrides: tuple[MotorOverride, ...] = (),
    output_selection: OutputSelection | None = None,
    rocket_spec: RocketSpec | None = None,
    rocket_preset_id: str | None = None,
    air_brakes_control: AirBrakeControlSpec | None = None,
    repo_root: Path | str | None = None,
) -> SimulationConfig:
    """Build a picklable SimulationConfig from either MissionPreset or explicit selection.

    Mission presets keep their site/atmosphere/launch/limits; when an in-memory
    RocketSpec is supplied it supplies the vehicle (and active motor), so a mission
    is never silently discarded just because the UI holds a working rocket.
    """
    if mission_id is not None:
        mission = build_mission_from_preset(
            mission_id,
            motor_id=motor_id,
            rocket_spec=rocket_spec,
            rocket_preset_id=rocket_preset_id,
            repo_root=repo_root,
        )
        if launch is not None:
            mission = mission.model_copy(update={"launch": launch})
    else:
        mission = build_mission_from_selection(
            rocket_id=rocket_id,
            motor_id=motor_id,
            site_id=site_id,
            limits_id=limits_id,
            launch=launch,
            rocket_spec=rocket_spec,
            rocket_preset_id=rocket_preset_id,
            repo_root=repo_root,
        )

    if air_brakes_control is not None:
        mission = mission.model_copy(update={"air_brakes_control": air_brakes_control})

    return SimulationConfig(
        mission=mission,
        mass_mode=mass_mode,
        fin_geometry_mode=fin_geometry_mode,
        drag_factor=drag_factor,
        thrust_factor=thrust_factor,
        motor_overrides=motor_overrides,
        output_selection=OutputSelection.all() if output_selection is None else output_selection,
    )


def run_deterministic(
    config: SimulationConfig,
    repo_root: Path | str | None = None,
) -> SimulationResult:
    """Execute ballistics, blocking fit guards, non-blocking safety, and 6-DOF flight."""
    if config.mass_mode == "measured" and config.mission.rocket.dry_mass_override_kg is None:
        raise ValueError(
            "SimulationConfig with mass_mode='measured' requires "
            "mission.rocket.dry_mass_override_kg to be set"
        )

    mission = config.mission
    resolved_motor, ballistics = resolve_motor_for_simulation(
        mission.rocket.motor,
        runtime_overrides=config.motor_overrides,
        repo_root=repo_root,
    )
    safety_report = evaluate_safety(
        ballistics,
        resolved_motor.casing,
        limits=mission.safety_limits,
        motor=resolved_motor,
    )

    # ISA missions never touch the site's NetCDF file; ERA5 stays the default path.
    atmosphere_path = (
        None
        if mission.atmosphere is not None
        else resolve_asset_path(
            AssetCategory.ATMOSPHERE,
            mission.environment.atmosphere_asset,
            repo_root=repo_root,
        )
    )
    resolved_rocket = mission.rocket.model_copy(update={"motor": resolved_motor})
    resolved_mission = mission.model_copy(update={"rocket": resolved_rocket})
    prepared_rocket = prepare_rocket_build(
        resolved_rocket,
        mass_mode=config.mass_mode,
        fin_geometry_mode=config.fin_geometry_mode,
        drag_factor=config.drag_factor,
        thrust_factor=config.thrust_factor,
        air_brakes_control=resolved_mission.air_brakes_control,
        repo_root=repo_root,
    )

    air_brake_controller: DeterministicAirBrakeController | None = None
    air_brake_samples: list[AirBrakeTelemetrySample] | None = None
    if (
        prepared_rocket.air_brakes_control is not None
        and prepared_rocket.air_brakes_control.enabled
        and prepared_rocket.air_brakes_hardware is not None
    ):
        air_brake_controller = DeterministicAirBrakeController(
            prepared_rocket.air_brakes_control,
            prepared_rocket.air_brakes_hardware.actuator,
            burnout_time_s=float(resolved_motor.burn_time_s[1]),
            dry_mass_kg=prepared_rocket.dry_mass_kg,
            rocket_reference_area_m2=math.pi * (prepared_rocket.rocket.radius_m**2),
            base_cd_curve=prepared_rocket.power_off_drag_curve,
        )
        air_brake_samples = []

    try:
        flight_result = run_flight(
            resolved_mission,
            atmosphere_path,
            prepared_rocket=prepared_rocket,
            output_selection=config.output_selection,
            air_brake_controller=air_brake_controller,
            air_brake_samples_out=air_brake_samples,
        )
    except GeometryValidationError:
        raise
    except Exception as exc:
        raise SimulationServiceError(
            f"Flight simulation failed for '{mission.name}': {exc}",
            stage="flight",
        ) from exc

    if air_brake_samples and prepared_rocket.air_brakes_hardware is not None:
        ref_area_m2 = prepared_rocket.air_brakes_hardware.reference_area_m2
        override_drag = prepared_rocket.air_brakes_hardware.override_rocket_drag
        max_normal_force_n = max(
            compute_air_brake_normal_force_n(
                air_density_kg_m3=sample.air_density_kg_m3,
                speed_m_s=sample.speed_m_s,
                reference_area_m2=ref_area_m2,
                cd=sample.cd,
                deployment_level=sample.actual_deployment,
                override_rocket_drag=override_drag,
                base_cd=(
                    interpolate_air_brake_base_cd(
                        prepared_rocket.air_brakes_drag_table, sample.mach
                    )
                    if override_drag
                    else 0.0
                ),
            )
            for sample in air_brake_samples
        )
        flight_result = flight_result.model_copy(
            update={"air_brake_max_normal_force_n": max_normal_force_n}
        )

    created_at_utc = datetime.now(UTC)
    run_id = f"run_{created_at_utc:%Y%m%dT%H%M%SZ}_{uuid4().hex[:8]}"
    return SimulationResult(
        run_id=run_id,
        created_at_utc=created_at_utc,
        mission_name=mission.name,
        motor_name=resolved_motor.name,
        flight=flight_result,
        ballistics=ballistics,
        safety=safety_report,
        executed_config=config,
    )


def run_ballistics_check(
    motor_id: str = DEFAULT_MOTOR_ID,
    overrides: tuple[MotorOverride, ...] = (),
    *,
    limits_id: str = DEFAULT_LIMITS_ID,
    casing: MotorCasingSpec | None = None,
    repo_root: Path | str | None = None,
) -> tuple[BallisticsResult, SafetyReport]:
    """Run OpenMotor .ric ballistics and evaluate SafetyReport on the active casing.

    casing carries the session's edited casing (GUI); None falls back to the catalog preset.
    """
    ballistics = run_motor_ballistics_for_preset(motor_id, overrides, repo_root=repo_root)
    resolved_casing = casing
    if resolved_casing is None:
        motor_spec = load_motor_spec(
            motor_id, overrides=overrides, simulate_ric=True, repo_root=repo_root
        )
        resolved_casing = motor_spec.casing
    limits = load_limits_preset(limits_id, repo_root=repo_root)
    safety = evaluate_safety(ballistics, resolved_casing, limits=limits)
    return ballistics, safety


__all__ = [
    "build_mission_from_preset",
    "build_mission_from_selection",
    "compose_simulation_config",
    "parse_air_brake_drag_csv",
    "prepare_motor_build",
    "prepare_rocket_build",
    "run_ballistics_check",
    "run_deterministic",
]
