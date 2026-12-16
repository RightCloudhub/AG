"""A malicious or broken partial JSON response must still respect the deadline."""

import os
import time

from agentic_graphrag.eval.public.driver_io import LineReader


def test_partial_line_times_out_and_can_be_completed():
    reader_fd, writer_fd = os.pipe()
    try:
        with os.fdopen(reader_fd, "rb", buffering=0) as reader:
            lines = LineReader()
            os.write(writer_fd, b'{"ok":')
            start = time.monotonic()
            assert lines.read(reader, 0.05) is None
            assert time.monotonic() - start < 0.5
            os.write(writer_fd, b"true}\nnext\n")
            assert lines.read(reader, 0.05) == b'{"ok":true}'
            assert lines.read(reader, 0.05) == b"next"
    finally:
        os.close(writer_fd)
