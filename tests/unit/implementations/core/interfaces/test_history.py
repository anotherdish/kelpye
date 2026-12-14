from kelpye.implementations.core.implementations.history.tree import TreeHistory
from tests.unit.implementations.core.interfaces.history_contract import (
    UndoHistoryContract,
)


class TestTreeHistory(UndoHistoryContract):
    def make(self) -> TreeHistory:
        return TreeHistory()
