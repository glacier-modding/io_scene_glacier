"""
Meta files for new resources. The game finds the resources a file depends on (a
MJBA's rig, for example) in the reference table of its meta file. RPKG Tool and the
Simple Mod Framework read it as HASH.TYPE.meta.json.
"""

import json
import os
import re

# The flag of a reference the file can't load without (a MJBA's MRTR, a PRIM's BORG)
FLAG_INSTALL_DEPENDENCY = "1F"


def resource_hash(path):
    """The hash of a file named like 00E71E841B0C2B05.MRTR, or None"""
    name = os.path.basename(path).split(".")[0]
    return name.upper() if re.fullmatch(r"[0-9a-fA-F]{16}", name) else None


def write_meta(path, resource_type, references=()):
    """
    Write path.meta.json. references are hashes or IOI paths, each with its flag.
    Returns False when the file isn't named by its hash, then there is no meta file.
    """
    references = list(references)
    value = resource_hash(path)
    if value is None:
        return False
    meta = {
        "hash_value": value,
        "hash_offset": 0,
        "hash_size": 0,
        "hash_resource_type": resource_type,
        # a count, then a flag byte and a hash for every reference
        "hash_reference_table_size": 4 + 9 * len(references) if references else 0,
        "hash_reference_table_dummy": 0,
        "hash_size_final": os.path.getsize(path) if os.path.isfile(path) else 0,
        "hash_size_in_memory": 4294967295,
        "hash_size_in_video_memory": 4294967295,
        "hash_reference_data": [{"hash": h, "flag": f} for h, f in references],
    }
    with open(path + ".meta.json", "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=4)
    return True
