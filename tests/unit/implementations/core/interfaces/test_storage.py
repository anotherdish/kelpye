from kelpye._native import RopeStorage
from tests.unit.implementations.core.interfaces.storage_contract import (
    TextStorageContract,
    TextStorageSnapshotContract,
)


class TestRopeStorage(TextStorageContract):
    def make(self, s: str) -> RopeStorage:
        return RopeStorage(s)


class TestRopeStorageSnapshot(TextStorageSnapshotContract):
    def make(self, s: str) -> RopeStorage:
        return RopeStorage(s)
