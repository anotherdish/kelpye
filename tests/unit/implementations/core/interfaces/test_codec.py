from kelpye.implementations.core.implementations.codec.utf8 import Utf8Codec
from tests.unit.implementations.core.interfaces.codec_contract import CodecContract


class TestUtf8Codec(CodecContract):
    def make(self) -> Utf8Codec:
        return Utf8Codec()
