"""Unpack a repository archive inside the isolation container; see archive_isolation.

    python -I -m refactra.archive_reader < archive.zip > files.bin

Reads at most MAX_ARCHIVE_BYTES from stdin, applies repository_snapshot's archive checks and
writes each kept file as a frame: a 4-byte big-endian path length, the UTF-8 path, a 4-byte
content length and the content. A zero path length ends the stream. Any problem exits with
no frames, so the caller never sees a partial snapshot: code 3 when the source is beyond the size
limits, code 2 for anything else.
"""

import struct
import sys

from refactra.repository_snapshot import MAX_ARCHIVE_BYTES, SourceTooLarge, _read_archive

TOO_LARGE = 3


def write_frames(files, output) -> None:
    for source in files:
        path = source.path.encode("utf-8")
        output.write(struct.pack(">I", len(path)) + path)
        output.write(struct.pack(">I", len(source.content)) + source.content)
    output.write(struct.pack(">I", 0))


def main() -> None:
    data = sys.stdin.buffer.read(MAX_ARCHIVE_BYTES + 1)
    if len(data) > MAX_ARCHIVE_BYTES:
        sys.exit(TOO_LARGE)
    try:
        files = _read_archive(data)
    except SourceTooLarge:
        sys.exit(TOO_LARGE)
    except Exception:  # Any parsing failure means no snapshot; details stay inside the sandbox.
        sys.exit(2)
    write_frames(files, sys.stdout.buffer)
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
