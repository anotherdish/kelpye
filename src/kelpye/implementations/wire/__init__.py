"""The Client wire: ``ui/client.py`` messages as length-prefixed protobuf
on a user-only Unix socket (ADR 0001). Implements ``client.serve`` and
``client.connect``.
"""
