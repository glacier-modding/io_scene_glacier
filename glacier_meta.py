"""
Meta files for new resources. The game finds the resources a file depends on (a
MJBA's rig, for example) in the reference table of its meta file. RPKG Tool and
Simple Mod Framework 2 read it as HASH.TYPE.meta.json, and version 3 of the framework as
HASH.TYPE.metadata.json, which GlacierKit 2 saves with the files that it extracts. Version 3 gives a file without one no references, even when it
replaces one of the game.
"""

import hashlib
import json
import os
import re
import struct

# The flag of a reference the file can't load without (a MJBA's MRTR, a PRIM's BORG)
FLAG_INSTALL_DEPENDENCY = "1F"

# The types of references by the first two bits of the flag, as Simple Mod Framework 3 calls them
REFERENCE_TYPES = ("install", "normal", "weak", "streamed")
NO_LANGUAGE = 0x1F
# The names that it has for some of them in files of the first games
OLD_TYPES = {"media": "weak", "state": "normal", "entityType": "install"}
LANGUAGES = ("xx", "en", "fr", "it", "de", "es", "ru", "cn", "tc", "jp")


def resource_hash(path):
    """The hash of a file named like 00E71E841B0C2B05.MRTR, or None"""
    name = os.path.basename(path).split(".")[0]
    return name.upper() if re.fullmatch(r"[0-9a-fA-F]{16}", name) else None


def resource_id(value):
    """The hash of a resource that is given as its hash or as its IOI path"""
    if re.fullmatch(r"[0-9a-fA-F]{16}", value):
        return value.upper()
    return "00" + hashlib.md5(value.lower().encode("utf-8")).hexdigest()[2:16].upper()


def _new_flag(old):
    if old & 0x90:
        kind = "install"
    elif old & 0x44:
        kind = "weak"
    else:
        kind = "normal"
    return REFERENCE_TYPES.index(kind) << 6 | (0x20 if old & 2 else 0) | NO_LANGUAGE


def _read_metadata(path):
    """What _read_table gives, from the .metadata.json of the file at path"""
    with open(path + ".metadata.json", encoding="utf-8-sig") as f:
        references = json.load(f).get("references", [])
    table = []
    for reference in references:
        if isinstance(reference, str):
            reference = {"id": reference}
        kind = reference.get("type", "install")
        flag = REFERENCE_TYPES.index(OLD_TYPES.get(kind, kind)) << 6
        flag |= 0x20 if reference.get("acquired") else 0
        language = reference.get("language")
        flag |= LANGUAGES.index(language) if language in LANGUAGES else reference.get("languageCode", NO_LANGUAGE)
        # Before version 3.0 of Simple Mod Framework was out, the ID was called resource
        table.append((reference.get("id") or reference["resource"], "%02X" % flag))
    return table


def _read_table(path):
    """The hash, or IOI path, and flag of the references in the meta file of the file at path. None without a meta file"""
    if os.path.isfile(path + ".metadata.json"):
        return _read_metadata(path)
    for extension in (".meta.json", ".meta.JSON"):
        if os.path.isfile(path + extension):
            with open(path + extension, encoding="utf-8-sig") as f:
                return [(r["hash"], r.get("flag", "1F")) for r in json.load(f).get("hash_reference_data", [])]
    if not os.path.isfile(path + ".meta"):
        return None
    with open(path + ".meta", "rb") as f:
        data = f.read()
    # The header has the size of the table, which is a count with two flag bits, a flag byte each, and a hash each
    if len(data) < 48 or not struct.unpack_from("<I", data, 24)[0]:
        return []
    count = struct.unpack_from("<I", data, 44)[0]
    is_new = bool(count & 0x40000000)
    count &= 0x3FFFFFFF
    if len(data) < 48 + 9 * count:
        return []
    # The first games have the hashes before the flags, and other flags
    flags = data[48 : 48 + count] if is_new else map(_new_flag, data[48 + 8 * count : 48 + 9 * count])
    hashes = struct.unpack_from("<%dQ" % count, data, 48 + count if is_new else 48)
    return [("%016X" % value, "%02X" % flag) for value, flag in zip(hashes, flags)]


def read_references(path):
    """The hashes, or IOI paths, of the references in the meta file of the file at path. Empty without a meta file"""
    return [value for value, _ in _read_table(path) or []]


def find_reference(path, candidates):
    """The first of the candidates, files that are named by their hash, that the file at path refers to, or None"""
    hashes = set(map(resource_id, read_references(path)))
    return next((p for p in candidates if resource_hash(p) in hashes), None)


def has_meta(path):
    """Whether the file at path has a meta file, which names what it refers to"""
    return _read_table(path) is not None


def _reference(value, flag):
    flag = int(flag, 16)
    reference = {"id": value, "type": REFERENCE_TYPES[flag >> 6]}
    if flag & 0x20:
        reference["acquired"] = True
    if flag & 0x1F != NO_LANGUAGE:
        reference["languageCode"] = flag & 0x1F
    return value if len(reference) == 2 and flag >> 6 == 0 else reference


def write_metadata(path, resource_type, references=()):
    """
    Write path.metadata.json, for Simple Mod Framework 3. references are hashes or IOI paths, each with its flag.
    Returns False when the file isn't named by its hash, then there is no metadata file.
    """
    value = resource_hash(path)
    if value is None:
        return False
    metadata = {"id": value, "type": resource_type, "references": [_reference(*r) for r in references]}
    with open(path + ".metadata.json", "w", encoding="utf-8") as f:
        json.dump(metadata, f, indent=4)
    return True


def keep_metadata(path, resource_type, original_path):
    """
    Write path.metadata.json with the references of the file that path was made from, or of the meta file that is
    already next to path. Returns False when there are none, or when there already is a metadata file.
    """
    if os.path.isfile(path + ".metadata.json"):
        return False
    references = _read_table(path)
    if references is None and original_path:
        references = _read_table(original_path)
    return references is not None and write_metadata(path, resource_type, references)


def write_meta(path, resource_type, references=()):
    """
    Write path.meta.json and path.metadata.json. references are hashes or IOI paths, each with its flag.
    Returns False when the file isn't named by its hash, then there are no meta files.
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
    return write_metadata(path, resource_type, references)
