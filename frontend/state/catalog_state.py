"""Catalog, preset selection, and asset inspection state for the frontend."""

from __future__ import annotations

from dataclasses import dataclass

from hefesto.domain import (
    AssetCategory,
    AssetEntry,
    CatalogDatabaseInspection,
    CatalogOverview,
    DragCurveTable,
    MotorOverrideOption,
    RocketSpec,
)
from hefesto.services import (
    DEFAULT_LIMITS_ID,
    DEFAULT_MOTOR_ID,
    DEFAULT_ROCKET_ID,
    DEFAULT_SITE_ID,
    get_catalog_overview,
    inspect_catalog_database,
    list_assets,
    list_available_motor_overrides,
    list_limits,
    load_mission_preset,
    load_motor_preset,
    load_rocket_preset,
    load_site_preset,
)


@dataclass
class CatalogState:
    """In-memory catalog metadata, active preset IDs, and asset lookup helpers."""

    repo_root: str | None = None
    catalog: CatalogOverview | None = None
    selected_mission_id: str | None = None
    selected_rocket_id: str = DEFAULT_ROCKET_ID
    selected_motor_id: str | None = DEFAULT_MOTOR_ID
    selected_site_id: str = DEFAULT_SITE_ID
    selected_limits_id: str = DEFAULT_LIMITS_ID

    def refresh(self) -> CatalogOverview:
        """Load CatalogOverview and align selected preset IDs with available entries."""
        overview = get_catalog_overview(repo_root=self.repo_root)
        self.catalog = overview

        if overview.rocket_presets and self.selected_rocket_id not in overview.rocket_presets:
            self.selected_rocket_id = overview.rocket_presets[0]
        available_motors = self.available_motor_ids()
        if (
            self.selected_motor_id is not None
            and available_motors
            and self.selected_motor_id not in available_motors
        ):
            self.selected_motor_id = available_motors[0]
        if (
            overview.environment_presets
            and self.selected_site_id not in overview.environment_presets
        ):
            self.selected_site_id = overview.environment_presets[0]
        if self.selected_mission_id is not None and (
            self.selected_mission_id not in overview.mission_presets
        ):
            self.selected_mission_id = None

        available_limits = list_limits(repo_root=self.repo_root)
        if available_limits and self.selected_limits_id not in available_limits:
            self.selected_limits_id = available_limits[0]

        return overview

    def available_motor_ids(self) -> tuple[str, ...]:
        """List selectable motor IDs: catalog presets first, then auto-discovered .ric."""
        overview = self.catalog
        if overview is None:
            return () if self.selected_motor_id is None else (self.selected_motor_id,)
        return (
            *overview.motor_presets,
            *(asset.preset_id for asset in overview.discovered_ric_motors),
        )

    def selectable_motor_options(self) -> dict[str, str]:
        """Build motor dropdown options, flagging motors discovered from raw .ric assets."""
        options: dict[str, str] = {"": "Padrão do Foguete"}
        overview = self.catalog
        if overview is None:
            if self.selected_motor_id:
                options[self.selected_motor_id] = self.selected_motor_id
            return options
        for motor_id in overview.motor_presets:
            options[motor_id] = motor_id
        for asset in overview.discovered_ric_motors:
            suffix = " (.ric ⚠)" if asset.warnings else " (.ric)"
            options[asset.preset_id] = f"{asset.preset_id}{suffix}"
        return options

    def available_motor_override_options(
        self,
        working_rocket: RocketSpec | None = None,
    ) -> tuple[MotorOverrideOption, ...]:
        """List guided OpenMotor override options for the currently selected motor preset."""
        motor_id = self.selected_motor_id
        if not motor_id:
            motor_id = working_rocket.motor.name if working_rocket is not None else DEFAULT_MOTOR_ID
        try:
            preset = load_motor_preset(motor_id, repo_root=self.repo_root)
        except (FileNotFoundError, ValueError):
            return ()
        return list_available_motor_overrides(preset, repo_root=self.repo_root)

    def preset_ork_drag_table(self) -> DragCurveTable | None:
        """Return the Cd table extracted from the selected preset's OpenRocket <flightdata>."""
        if not self.catalog or self.selected_rocket_id not in self.catalog.rocket_presets:
            return None
        try:
            return load_rocket_preset(self.selected_rocket_id, repo_root=self.repo_root).drag_table
        except (FileNotFoundError, ValueError):
            return None

    def atmosphere_summary(self) -> str:
        """Describe which atmosphere/site the next simulation will execute."""
        try:
            if self.selected_mission_id is not None:
                preset = load_mission_preset(self.selected_mission_id, repo_root=self.repo_root)
                if preset.atmosphere is not None:
                    return (
                        f"Missão '{self.selected_mission_id}': ISA "
                        f"(elevação {preset.atmosphere.elevation_m:.0f} m, "
                        f"{preset.atmosphere.wind_speed_ms:.1f} m/s) — sem ERA5."
                    )
                environment = load_site_preset(
                    preset.environment_preset_name, repo_root=self.repo_root
                )
                return (
                    f"Missão '{self.selected_mission_id}': ERA5 "
                    f"'{environment.atmosphere_asset}' em {environment.name}."
                )
            environment = load_site_preset(self.selected_site_id, repo_root=self.repo_root)
            return f"Manual: ERA5 '{environment.atmosphere_asset}' em {environment.name}."
        except (FileNotFoundError, ValueError) as exc:
            return f"Atmosfera indisponível: {exc}"

    def list_assets(self, category: AssetCategory | None = None) -> tuple[AssetEntry, ...]:
        """List raw assets in data/assets/ via hefesto.services."""
        return list_assets(category, repo_root=self.repo_root)

    def inspect_database(self) -> CatalogDatabaseInspection:
        """Inspect all catalog presets and saved runs via hefesto.services."""
        return inspect_catalog_database(repo_root=self.repo_root)


__all__ = ["CatalogState"]
