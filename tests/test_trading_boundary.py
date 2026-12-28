import ast
import inspect
import unittest

from tests import SRC
from uvle.domains.trading import interfaces as trading


class TradingBoundaryTests(unittest.TestCase):
    def test_universal_engine_never_imports_domains(self):
        package = SRC / "uvle"
        offenders = []
        for path in package.rglob("*.py"):
            if "domains" in path.relative_to(package).parts:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [("." * node.level) + (node.module or "")]
                if any("domains" in name for name in names):
                    offenders.append(str(path))
        self.assertEqual(offenders, [])

    def test_no_validated_or_live_strategy_state(self):
        values = {status.value for status in trading.StrategyStatus}
        self.assertFalse(values & {"validated", "approved", "live", "profitable"})

    def test_no_order_execution_surface(self):
        forbidden = ("order", "execute", "submit", "place_", "buy", "sell", "withdraw")
        for name, obj in inspect.getmembers(trading, inspect.isclass):
            for member in dir(obj):
                if member.startswith("_"):
                    continue
                self.assertFalse(any(word in member.lower() for word in forbidden), f"{name}.{member}")

    def test_strategy_cannot_skip_testing(self):
        S = trading.StrategyStatus
        self.assertFalse(trading.can_transition(S.UNTESTED_SOURCE_CLAIM, S.PAPER_TRADED, evidence_ids=["E1"]))
        self.assertFalse(trading.can_transition(S.UNTESTED_SOURCE_CLAIM, S.BACKTESTED, evidence_ids=["E1"]))
        self.assertFalse(trading.can_transition(S.SPECIFIED, S.BACKTESTED, evidence_ids=[]))
        self.assertTrue(trading.can_transition(S.SPECIFIED, S.BACKTESTED, evidence_ids=["BT-1"]))

    def test_scenarios_are_labelled_hypothetical(self):
        scenario = trading.HypotheticalScenario("EURUSD", "H1", "long", 1.10, 1.09, (1.12,), ("CLM-0001",),
                                                "close below 1.09")
        self.assertIn("HYPOTHETICAL", scenario.label)


if __name__ == "__main__":
    unittest.main()
