"""Raw asset discovery and resolution with strict extension whitelist and traversal guard."""

from __future__ import annotations

from pathlib import Path

from hefesto.domain import AssetCategory, AssetEntry
from hefesto.storage.paths import (
    StoragePaths,
    atomic_write_bytes,
    atomic_write_text,
    resolve_safe_relative_path,
    resolve_storage_paths,
    validate_safe_slug,
)

ASSET_EXTENSION_WHITELIST: dict[AssetCategory, frozenset[str]] = {
    AssetCategory.MOTORS: frozenset({".eng", ".ric"}),
    # `.cs` is the RASAero II aerodynamic-window export (see adapters.aerodynamics.rasaero_csv).
    AssetCategory.DRAG: frozenset({".csv", ".cs"}),
    AssetCategory.ATMOSPHERE: frozenset({".nc"}),
}

_RIC_EXTENSION = ".ric"
_MOTOR_DISCOVERY_CACHE_FILE = "discovery.json"


class AssetStore:
    """Asset resolver/indexer plus atomic uploads of user-provided .ork/.ric assets."""

    def __init__(self, paths: StoragePaths | None = None) -> None:
        self.paths = resolve_storage_paths() if paths is None else paths

    def resolve_asset(
        self,
        category: AssetCategory,
        relative_path: str,
        *,
        must_exist: bool = True,
    ) -> Path:
        """Validate category whitelist and containment, then return resolved asset Path."""
        resolved_category = AssetCategory(category)
        category_dir = self.paths.asset_category_dir(resolved_category)
        candidate = resolve_safe_relative_path(category_dir, relative_path)

        allowed_exts = ASSET_EXTENSION_WHITELIST[resolved_category]
        suffix = candidate.suffix.lower()
        if suffix not in allowed_exts:
            allowed_list = ", ".join(sorted(allowed_exts))
            raise ValueError(
                f"Disallowed file extension {suffix!r} for asset category "
                f"'{resolved_category.value}' (allowed: {allowed_list})"
            )

        if must_exist and not candidate.is_file():
            raise FileNotFoundError(
                f"Asset not found under '{resolved_category.value}': {relative_path}"
            )
        return candidate

    def asset_exists(self, category: AssetCategory, relative_path: str) -> bool:
        """Return whether a whitelisted relative asset exists on disk."""
        return self.resolve_asset(category, relative_path, must_exist=False).is_file()

    def list_assets(self, category: AssetCategory | None = None) -> tuple[AssetEntry, ...]:
        """List valid whitelisted assets under one category or all asset categories."""
        categories = (
            (AssetCategory(category),) if category is not None else tuple(AssetCategory)
        )
        entries: list[AssetEntry] = []

        for cat in categories:
            category_dir = self.paths.asset_category_dir(cat)
            if not category_dir.is_dir():
                continue
            resolved_root = category_dir.resolve()
            allowed_exts = ASSET_EXTENSION_WHITELIST[cat]

            for item in sorted(category_dir.rglob("*")):
                if not item.is_file():
                    continue
                resolved_item = item.resolve()
                if not resolved_item.is_relative_to(resolved_root):
                    continue
                suffix = item.suffix.lower()
                if suffix not in allowed_exts:
                    continue
                rel_posix = item.relative_to(category_dir).as_posix()
                entries.append(
                    AssetEntry(
                        category=cat,
                        relative_path=rel_posix,
                        name=item.stem,
                        file_format=suffix.lstrip("."),
                    )
                )

        entries.sort(key=lambda entry: (entry.category.value, entry.relative_path))
        return tuple(entries)

    def resolve_openrocket_asset(
        self,
        relative_path: str,
        *,
        must_exist: bool = True,
    ) -> Path:
        """Resolve an .ork asset strictly inside data/assets/openrocket/."""
        base_dir = self.paths.openrocket_assets_dir
        candidate = resolve_safe_relative_path(base_dir, relative_path)
        if candidate.suffix.lower() != ".ork":
            raise ValueError(
                f"Disallowed file extension {candidate.suffix.lower()!r} for openrocket asset "
                "(allowed: .ork)"
            )
        if must_exist and not candidate.is_file():
            raise FileNotFoundError(f"OpenRocket asset not found: {relative_path}")
        return candidate

    def list_openrocket_assets(self) -> tuple[str, ...]:
        """List relative .ork asset filenames under data/assets/openrocket/."""
        base_dir = self.paths.openrocket_assets_dir
        if not base_dir.is_dir():
            return ()
        resolved_root = base_dir.resolve()
        items = [
            item.relative_to(base_dir).as_posix()
            for item in sorted(base_dir.rglob("*.ork"))
            if item.is_file() and item.resolve().is_relative_to(resolved_root)
        ]
        return tuple(items)

    def save_openrocket_asset(
        self,
        filename: str,
        content: bytes,
        *,
        overwrite: bool = False,
    ) -> Path:
        """Persist an .ork binary archive atomically under data/assets/openrocket/."""
        cleaned = filename.strip()
        stem = cleaned[:-4] if cleaned.lower().endswith(".ork") else cleaned
        slug = validate_safe_slug(stem, "ork_filename")
        target = resolve_safe_relative_path(self.paths.openrocket_assets_dir, f"{slug}.ork")
        if target.exists() and not overwrite:
            raise FileExistsError(
                f"OpenRocket asset '{slug}.ork' already exists; pass overwrite=True to replace it."
            )
        return atomic_write_bytes(target, content)

    def save_motor_ric_asset(self, filename: str, content: bytes) -> Path:
        """Persist an OpenMotor .ric motor atomically under data/assets/motors/."""
        cleaned = filename.strip()
        stem = (
            cleaned[: -len(_RIC_EXTENSION)]
            if cleaned.lower().endswith(_RIC_EXTENSION)
            else cleaned
        )
        slug = validate_safe_slug(stem, "ric_filename")
        target = resolve_safe_relative_path(
            self.paths.asset_category_dir(AssetCategory.MOTORS), f"{slug}{_RIC_EXTENSION}"
        )
        return atomic_write_bytes(target, content)

    def load_motor_discovery_cache(self) -> str | None:
        """Return the cached .ric motor discovery JSON, or None when absent."""
        target = resolve_safe_relative_path(
            self.paths.motors_cache_dir, _MOTOR_DISCOVERY_CACHE_FILE
        )
        if not target.is_file():
            return None
        return target.read_text(encoding="utf-8")

    def save_motor_discovery_cache(self, payload_json: str) -> Path:
        """Persist the .ric motor discovery JSON under data/cache/motors/ atomically."""
        target = resolve_safe_relative_path(
            self.paths.motors_cache_dir, _MOTOR_DISCOVERY_CACHE_FILE
        )
        return atomic_write_text(target, payload_json)

    def load_openrocket_cache(self, sha256: str, parser_version: str = "v1") -> str | None:
        """Return cached OrkParsedDesign JSON for sha256 + parser_version, or None."""
        slug = validate_safe_slug(f"{sha256}_{parser_version}", "cache_key")
        target = resolve_safe_relative_path(self.paths.openrocket_cache_dir, f"{slug}.json")
        if not target.is_file():
            return None
        return target.read_text(encoding="utf-8")

    def save_openrocket_cache(
        self,
        sha256: str,
        payload_json: str,
        parser_version: str = "v1",
    ) -> Path:
        """Persist parsed OrkParsedDesign JSON under data/cache/openrocket/."""
        slug = validate_safe_slug(f"{sha256}_{parser_version}", "cache_key")
        target = resolve_safe_relative_path(self.paths.openrocket_cache_dir, f"{slug}.json")
        return atomic_write_text(target, payload_json)

    def prune_obsolete_openrocket_cache(
        self,
        parser_version: str,
        *,
        sha256: str | None = None,
    ) -> int:
        """Remove cached .ork JSON files whose version suffix differs from parser_version."""
        version_slug = validate_safe_slug(parser_version, "parser_version")
        sha_prefix = (
            f"{validate_safe_slug(sha256, 'sha256')}_" if sha256 is not None else None
        )
        cache_dir = self.paths.openrocket_cache_dir
        if not cache_dir.is_dir():
            return 0
        resolved_root = cache_dir.resolve()
        current_suffix = f"_{version_slug}.json"
        removed = 0
        for item in sorted(cache_dir.glob("*.json")):
            if not item.is_file():
                continue
            if not item.resolve().is_relative_to(resolved_root):
                continue
            if sha_prefix is not None and not item.name.startswith(sha_prefix):
                continue
            if item.name.endswith(current_suffix):
                continue
            item.unlink(missing_ok=True)
            removed += 1
        return removed


__all__ = ["ASSET_EXTENSION_WHITELIST", "AssetStore"]
