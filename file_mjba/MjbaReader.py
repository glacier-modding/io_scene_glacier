"""
Kept for scripts that used the first MJBA reader. The format is now read by format.py,
this gives it the old name.
"""

import struct

from .format import Mjba, MjbaError


class MjbaReader(Mjba):
    """A Mjba read from a BinaryReader, like the first reader took"""

    def __init__(self, br=None):
        super().__init__()
        if br is not None:
            br.seek(0)
            try:
                self._read(br.file.read())
            except (struct.error, ValueError, IndexError, OverflowError) as error:
                raise MjbaError("Not a supported MJBA file (%s)" % error)


__all__ = ["MjbaReader", "MjbaError"]
