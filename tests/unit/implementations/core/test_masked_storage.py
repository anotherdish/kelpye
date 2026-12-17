"""Implementation contract of ``MaskedStorage`` (implementations/core/buffer.py):
a secret never goes into a storage made by ``new_storage``, the native
``RopeStorage``.
"""

from typing import Any

import pytest

from kelpye.implementations.core.buffer import MaskedStorage
from kelpye._native import RopeStorage
from kelpye.interfaces.text.text import Position, Range, TextEdit

SECRET = "hunter2"


@pytest.mark.security
def test_the_plaintext_never_enters_a_storage_from_new_storage() -> None:
    made: list[RopeStorage] = []

    def new_storage(**kwargs: Any) -> RopeStorage:
        storage = RopeStorage(**kwargs)
        made.append(storage)
        return storage

    masked = MaskedStorage(new_storage, "pass")
    end = Position(0, 4)
    masked.apply((TextEdit(Range(end, end), SECRET),))
    assert masked.plaintext() == "pass" + SECRET
    assert made and all(set(str(s)) <= {"*"} for s in made)
