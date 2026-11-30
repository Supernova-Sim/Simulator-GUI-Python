"""RocketPy AirBrakes attachment delegating control decisions to AirBrakeControllerProtocol."""

from __future__ import annotations

import math
from typing import Any

from rocketpy import AirBrakes, Rocket

from hefesto.domain import (
    AirBrakeControllerProtocol,
    AirBrakeStepInput,
    AirBrakeTelemetrySample,
    PreparedRocketBuild,
)


def attach_air_brakes(
    rocket: Rocket,
    prepared_rocket: PreparedRocketBuild,
    controller: AirBrakeControllerProtocol,
) -> AirBrakes | None:
    """Attach RocketPy AirBrakes to ``rocket`` using the injected domain controller protocol.

    When air brakes are absent or disabled, this is a strict no-op and never calls
    ``rocket.add_air_brakes(...)``, preserving bit-for-bit baseline parity.
    """
    hardware = prepared_rocket.air_brakes_hardware
    control = prepared_rocket.air_brakes_control
    if hardware is None or control is None or not control.enabled:
        return None
    if not prepared_rocket.air_brakes_drag_table:
        raise ValueError(
            "PreparedRocketBuild.air_brakes_drag_table must be populated when "
            "air_brakes_control.enabled is True"
        )

    last_time_s: float | None = None

    def _controller_function(
        time: float,
        sampling_rate: float | None,
        state_vector: Any,
        state_history: Any,
        observed_variables: Any,
        interactive_objects: Any,
        sensors: Any,
        environment: Any,
    ) -> AirBrakeTelemetrySample:
        nonlocal last_time_s
        del sampling_rate, state_history, observed_variables, sensors

        time_s = float(time)
        dt_s = 0.0 if last_time_s is None else max(0.0, time_s - last_time_s)
        last_time_s = time_s

        z_msl_m = float(state_vector[2])
        vx = float(state_vector[3])
        vy = float(state_vector[4])
        vz = float(state_vector[5])

        elevation_m = float(environment.elevation)
        altitude_agl_m = z_msl_m - elevation_m
        wind_x = float(environment.wind_velocity_x(z_msl_m))
        wind_y = float(environment.wind_velocity_y(z_msl_m))
        speed_m_s = math.hypot(vx - wind_x, vy - wind_y, vz)
        sound_speed_m_s = float(environment.speed_of_sound(z_msl_m))
        mach = speed_m_s / sound_speed_m_s if sound_speed_m_s > 0.0 else 0.0
        air_density_kg_m3 = float(environment.density(z_msl_m))

        air_brakes_obj = (
            interactive_objects[0]
            if isinstance(interactive_objects, (list, tuple))
            else interactive_objects
        )
        current_deployment = float(air_brakes_obj.deployment_level)

        step_output = controller.step(
            AirBrakeStepInput(
                time_s=time_s,
                dt_s=dt_s,
                altitude_agl_m=altitude_agl_m,
                speed_m_s=speed_m_s,
                mach=mach,
                current_deployment=current_deployment,
                vertical_speed_m_s=vz,
                air_density_kg_m3=air_density_kg_m3,
            )
        )
        air_brakes_obj.deployment_level = step_output.actual_deployment

        if not hardware.override_rocket_drag and step_output.actual_deployment <= 0.0:
            cd_val = 0.0
        else:
            cd_val = float(air_brakes_obj.drag_coefficient(step_output.actual_deployment, mach))

        return AirBrakeTelemetrySample(
            time_s=time_s,
            commanded_deployment=step_output.commanded_deployment,
            actual_deployment=step_output.actual_deployment,
            cd=cd_val,
            air_density_kg_m3=air_density_kg_m3,
            speed_m_s=speed_m_s,
            mach=mach,
        )

    return rocket.add_air_brakes(
        drag_coefficient_curve=list(prepared_rocket.air_brakes_drag_table),
        controller_function=_controller_function,
        sampling_rate=control.sampling_rate_hz,
        clamp=hardware.actuator.clamp,
        reference_area=hardware.reference_area_m2,
        initial_observed_variables=None,
        override_rocket_drag=hardware.override_rocket_drag,
        name=hardware.name,
    )


__all__ = ["attach_air_brakes"]
