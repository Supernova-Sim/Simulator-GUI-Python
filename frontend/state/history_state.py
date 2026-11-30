"""Run snapshot history state and structural selection for up to 2 runs comparison."""

from __future__ import annotations

from dataclasses import dataclass

from hefesto.domain import RunSummary, SimulationResult
from hefesto.services import (
    delete_run_snapshot,
    list_run_snapshots,
    load_run_snapshot,
    save_run_snapshot,
)

MAX_COMPARISON_RUNS = 2


@dataclass
class HistoryState:
    """In-memory run snapshot summaries, active selection, and 2-run comparison slots."""

    repo_root: str | None = None
    run_summaries: tuple[RunSummary, ...] = ()
    selected_run_id: str | None = None
    comparison_run_ids: tuple[str, ...] = ()

    def refresh(self) -> tuple[RunSummary, ...]:
        """Refresh saved run summaries without creating data/runs/."""
        self.run_summaries = list_run_snapshots(repo_root=self.repo_root)
        valid_ids = {summary.run_id for summary in self.run_summaries}
        if self.selected_run_id is not None and self.selected_run_id not in valid_ids:
            self.selected_run_id = None
        if self.comparison_run_ids:
            self.comparison_run_ids = tuple(
                run_id for run_id in self.comparison_run_ids if run_id in valid_ids
            )
        return self.run_summaries

    def save_run(self, result: SimulationResult) -> RunSummary:
        """Persist a SimulationResult snapshot and refresh summaries."""
        summary = save_run_snapshot(result, repo_root=self.repo_root)
        self.refresh()
        self.selected_run_id = summary.run_id
        return summary

    def load_run(self, run_id: str) -> SimulationResult:
        """Load a saved run snapshot from disk and record it as selected."""
        result = load_run_snapshot(run_id, repo_root=self.repo_root)
        self.selected_run_id = result.run_id
        return result

    def delete_run(self, run_id: str) -> None:
        """Delete a saved run snapshot and refresh summaries."""
        delete_run_snapshot(run_id, repo_root=self.repo_root)
        self.refresh()

    def select_for_comparison(self, run_id: str) -> tuple[str, ...]:
        """Add run_id to comparison slots (at most 2 runs)."""
        if run_id in self.comparison_run_ids:
            return self.comparison_run_ids
        if len(self.comparison_run_ids) >= MAX_COMPARISON_RUNS:
            raise ValueError(
                f"Selecione no máximo {MAX_COMPARISON_RUNS} execuções para comparação."
            )
        self.comparison_run_ids = (*self.comparison_run_ids, run_id)
        return self.comparison_run_ids

    def deselect_for_comparison(self, run_id: str) -> tuple[str, ...]:
        """Remove run_id from comparison slots if present."""
        self.comparison_run_ids = tuple(
            item for item in self.comparison_run_ids if item != run_id
        )
        return self.comparison_run_ids

    def toggle_comparison(self, run_id: str) -> tuple[str, ...]:
        """Toggle run_id in comparison slots, respecting the 2-run limit."""
        if run_id in self.comparison_run_ids:
            return self.deselect_for_comparison(run_id)
        return self.select_for_comparison(run_id)

    def clear_comparison(self) -> None:
        """Clear all comparison slots."""
        self.comparison_run_ids = ()


__all__ = [
    "MAX_COMPARISON_RUNS",
    "HistoryState",
]
