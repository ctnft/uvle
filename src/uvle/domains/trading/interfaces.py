"""Future Trading Intelligence Engine: interfaces only (V0.1).

Separation rules (enforced by tests/test_trading_boundary.py):

* ``uvle.core`` and the universal pipeline never import this package.
* There is no order-execution interface. ``PaperBroker`` simulates fills
  against recorded data only; nothing here talks to a live brokerage.
* A strategy learned from video starts as ``UNTESTED_SOURCE_CLAIM`` and can
  only advance through recorded backtest and paper-trading evidence.
  Nothing in this package can mark a strategy as profitable or "validated"
  from video content alone.
* Entry, stop-loss, and take-profit values are always *hypothetical scenarios*.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Iterable, Protocol, runtime_checkable


class StrategyStatus(str, Enum):
    UNTESTED_SOURCE_CLAIM = "untested_source_claim"   # extracted from education material
    SPECIFIED = "specified"                           # rules made precise and testable
    BACKTESTED = "backtested"                         # has a recorded backtest report
    PAPER_TRADED = "paper_traded"                     # has a recorded paper-trading period
    RETIRED = "retired"

    # No "validated", "approved", or "live" state exists by design.


ALLOWED_TRANSITIONS: dict[StrategyStatus, frozenset[StrategyStatus]] = {
    StrategyStatus.UNTESTED_SOURCE_CLAIM: frozenset({StrategyStatus.SPECIFIED, StrategyStatus.RETIRED}),
    StrategyStatus.SPECIFIED: frozenset({StrategyStatus.BACKTESTED, StrategyStatus.RETIRED}),
    StrategyStatus.BACKTESTED: frozenset({StrategyStatus.PAPER_TRADED, StrategyStatus.SPECIFIED,
                                          StrategyStatus.RETIRED}),
    StrategyStatus.PAPER_TRADED: frozenset({StrategyStatus.SPECIFIED, StrategyStatus.RETIRED}),
    StrategyStatus.RETIRED: frozenset(),
}


def can_transition(current: StrategyStatus, target: StrategyStatus, *, evidence_ids: Iterable[str]) -> bool:
    """A status change is allowed only along ALLOWED_TRANSITIONS and with recorded evidence."""
    return target in ALLOWED_TRANSITIONS[current] and any(True for _ in evidence_ids)


@dataclass(frozen=True)
class Bar:
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass(frozen=True)
class HypotheticalScenario:
    """A what-if setup. Never an instruction to trade."""
    symbol: str
    timeframe: str
    direction: str                  # "long" | "short"
    entry: float
    stop_loss: float
    take_profit: tuple[float, ...]
    rationale_claim_ids: tuple[str, ...]
    invalidation: str
    label: str = field(default="HYPOTHETICAL - NOT A TRADE INSTRUCTION", init=False)


@runtime_checkable
class ChartAnalyzer(Protocol):
    def describe(self, screenshot: Path) -> dict[str, Any]: ...


@runtime_checkable
class OHLCVValidator(Protocol):
    def validate(self, bars: list[Bar]) -> list[str]: ...  # returns problems; empty = valid


@runtime_checkable
class PatternRecognizer(Protocol):
    def find(self, bars: list[Bar], pattern_id: str) -> list[dict[str, Any]]: ...


@runtime_checkable
class ScenarioBuilder(Protocol):
    def build(self, bars: list[Bar], plan_id: str) -> list[HypotheticalScenario]: ...


@runtime_checkable
class RiskEvaluator(Protocol):
    def evaluate(self, scenario: HypotheticalScenario, account_size: float, risk_fraction: float) -> dict[str, Any]: ...


@runtime_checkable
class TradingPlanStore(Protocol):
    """Versioned plans; every version is immutable and keeps its status history."""
    def save(self, plan: dict[str, Any]) -> str: ...
    def history(self, plan_id: str) -> list[dict[str, Any]]: ...


@runtime_checkable
class MarketMonitor(Protocol):
    """Read-only market data polling."""
    def latest(self, symbol: str, timeframe: str) -> list[Bar]: ...


@runtime_checkable
class InvalidationDetector(Protocol):
    def check(self, scenario: HypotheticalScenario, bars: list[Bar]) -> str | None: ...


@runtime_checkable
class Notifier(Protocol):
    """Local Windows toast notification. Informational only."""
    def notify(self, title: str, message: str) -> None: ...


@runtime_checkable
class Backtester(Protocol):
    def run(self, plan_id: str, bars: list[Bar]) -> dict[str, Any]: ...


@runtime_checkable
class PaperBroker(Protocol):
    """Simulated fills against recorded bars. Not connected to any real account."""
    def simulate(self, scenario: HypotheticalScenario, bars: list[Bar]) -> dict[str, Any]: ...
