from kelpye.implementations.core.implementations.storage.lines import LinesStorage
from tests.unit.implementations.core.interfaces.storage_contract import (
    TextStorageContract,
    TextStorageSnapshotContract,
)


class TestLinesStorage(TextStorageContract):
    def make(self, s: str) -> LinesStorage:
        return LinesStorage(s)


class TestLinesStorageSnapshot(TextStorageSnapshotContract):
    def make(self, s: str) -> LinesStorage:
        return LinesStorage(s)
