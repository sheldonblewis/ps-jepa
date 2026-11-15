"""One SKU's projection, shared by the deterministic forecast and the simulation."""

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class Plan:
    """One SKU's projection, with everything fixed except daily production and demand.

    `run` and `limit` take either scalars (the average rates) or arrays of shape
    (paths, horizon), so the deterministic projection and the simulation share one definition.
    """

    start: float
    production: float
    demand: float
    fraction: np.ndarray
    extra_made: np.ndarray
    spare_by_due: float
    extra_qty: float
    due: int

    def _baseline(self, production: float | np.ndarray, demand: float | np.ndarray) -> np.ndarray:
        return self.start + np.cumsum(production * self.fraction - demand, axis=-1)

    def run(self, production: float | np.ndarray, demand: float | np.ndarray) -> np.ndarray:
        """Available units at the end of each day, with the extra order shipped on its due day."""
        shipped = np.where(np.arange(1, len(self.fraction) + 1) >= self.due, self.extra_qty, 0.0)
        return self._baseline(production, demand) + np.cumsum(self.extra_made) - shipped

    def limit(self, production: float | np.ndarray, demand: float | np.ndarray) -> np.ndarray:
        """The largest extra order that stays out of shortage; zero if there is one already."""
        baseline = self._baseline(production, demand)
        headroom = baseline[..., self.due - 1 :].min(axis=-1) + self.spare_by_due
        return np.where(baseline.min(axis=-1) >= 0, np.maximum(headroom, 0.0), 0.0)
