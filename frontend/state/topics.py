"""Topic enum and topic-scoped observer bus for reactive frontend state."""

from __future__ import annotations

from collections.abc import Callable, Collection
from enum import StrEnum


class StateTopic(StrEnum):
    """Granular notification topics for NiceGUI UI listeners."""

    CATALOG = "catalog"
    EDITOR = "editor"
    SIMULATION = "simulation"
    HISTORY = "history"
    ALL = "all"


class TopicBus:
    """In-memory topic-filtered observer registry with dead-owner pruning."""

    def __init__(self) -> None:
        self._entries: dict[
            Callable[[], None],
            tuple[frozenset[StateTopic], Callable[[], bool] | None],
        ] = {}

    def _prune_dead(self) -> None:
        dead = [
            cb
            for cb, (_, is_alive) in self._entries.items()
            if is_alive is not None and not is_alive()
        ]
        for cb in dead:
            self._entries.pop(cb, None)

    def subscribe(
        self,
        callback: Callable[[], None],
        topics: Collection[StateTopic] | None = None,
        *,
        is_alive: Callable[[], bool] | None = None,
    ) -> Callable[[], None]:
        """Register a listener for selected topics (defaults to ALL) and return unsubscribe."""
        self._prune_dead()
        resolved_topics = (
            frozenset({StateTopic.ALL}) if topics is None else frozenset(topics)
        )
        self._entries[callback] = (resolved_topics, is_alive)

        def _unsubscribe() -> None:
            self._entries.pop(callback, None)

        return _unsubscribe

    def notify(self, *topics: StateTopic) -> None:
        """Invoke listeners subscribed to any of the emitted topics (or ALL)."""
        emitted = frozenset(topics) if topics else frozenset({StateTopic.ALL})
        broadcast = StateTopic.ALL in emitted
        for callback, (subscribed, is_alive) in tuple(self._entries.items()):
            if is_alive is not None and not is_alive():
                self._entries.pop(callback, None)
                continue
            if not subscribed:
                continue
            if broadcast or StateTopic.ALL in subscribed or (emitted & subscribed):
                callback()

    def listener_count(self) -> int:
        """Return count of currently active (non-deleted) listeners."""
        self._prune_dead()
        return len(self._entries)


__all__ = [
    "StateTopic",
    "TopicBus",
]
