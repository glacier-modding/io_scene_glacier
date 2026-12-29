"""
Gets the files of the game with rpkg-cli, the command line version of RPKG Tool, and converts textures with
HMTextureTools of TonyTools. Both have downloads of their own, and version 2 of Simple Mod Framework came with them.
"""

import glob
import hashlib
import json
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor

from .outfit import OutfitError, runtime_id
from ..glacier_meta import read_references

# What Simple Mod Framework 3 has for the entities of materials and aspects, which are not in QuickEntity's format
NOT_TEMPLATES = (".material.entity.json", ".aspect.entity.json")
ABSENT = "absent.json"  # in the folder of what is extracted: the IDs that the game doesn't have, by what was asked for
CLI = "rpkg-cli.exe"
TEXTURE_TOOL = "HMTextureTools.exe"
GAMES = ("HITMAN 3", "HITMAN2", "HITMAN™", "HITMAN")
TEXTURE_FILE = re.compile(r"([0-9A-F]{16})\.(TEXT|TEXD)", re.IGNORECASE)
RESOURCE_FILE = re.compile(r"([0-9A-F]{16})\.(PRIM|BORG|MRTR|MJBA|ATMD)", re.IGNORECASE)
# What an entity JSON is of comes first in it: the "factory" since QuickEntity 3.2, and the "tempHash" before, when a
# "factory" was only that of an entity in it
TEMPLATE = re.compile(r'\s*\{\s*"(?:factory|tempHash)"\s*:\s*"([^"\\]+)"')


def _steam_libraries():
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            steam = winreg.QueryValueEx(key, "SteamPath")[0]
    except (ImportError, OSError):
        return []
    libraries = [steam]
    try:
        with open(os.path.join(steam, "steamapps", "libraryfolders.vdf"), encoding="utf-8") as file:
            libraries += [p.replace("\\\\", "\\") for p in re.findall(r'"path"\s+"([^"]+)"', file.read())]
    except OSError:
        pass
    return libraries


def find_runtime():
    """The Runtime folder of a HITMAN game that is installed with Steam, or \"\""""
    for game in GAMES:
        for library in _steam_libraries():
            path = os.path.join(library, "steamapps", "common", game, "Runtime")
            if os.path.isdir(path):
                return os.path.normpath(path)
    return ""


def find_tool(runtime, name, beside=""):
    """
    The path of a program that is in the same folder as @p beside, in the folder of the game, in a folder in that, or in
    the Third-Party folder of one as Simple Mod Framework 2 has it, or \"\"
    """
    folders = [os.path.dirname(beside)] if beside else []
    if runtime:
        game = glob.escape(os.path.dirname(os.path.normpath(runtime)))
        folders += [f for p in ("", "*", os.path.join("*", "Third-Party")) for f in sorted(glob.glob(os.path.join(game, p)))]
    return next((p for p in (os.path.join(f, name) for f in folders) if os.path.isfile(p)), "")


def _texture_game(runtime):
    """The game that a Runtime folder is of, by HMTextureTools' names"""
    retail = os.path.join(os.path.dirname(runtime), "Retail")
    for executable, game in (("HITMAN3.exe", "H3"), ("HITMAN2.exe", "H2"), ("HITMAN.exe", "H2016")):
        if os.path.isfile(os.path.join(retail, executable)):
            return game
    return "H3"


class Extractor:
    """
    Extracts to a folder in @p output, and uses what is there again until the game's packages change. Files of the mod
    that the outfit's JSON at @p outfit_path is in are used in place of the game's
    """

    def __init__(self, cli, runtime, output, outfit_path, texture_tool=""):
        if not os.path.isdir(runtime):
            raise OutfitError("Set the Runtime folder of the game in the preferences of the add-on")
        if not os.path.isfile(cli):
            raise OutfitError(
                "Put rpkg-cli, the command line version of RPKG Tool, in a folder in that of the game, or set its path in "
                "the preferences of the add-on"
            )
        self.cli = cli
        self.texture_tool = texture_tool
        self.runtime = os.path.normpath(runtime)
        key = hashlib.md5(os.path.normcase(self.runtime).encode("utf-8")).hexdigest()[:8]
        self.output = os.path.join(output, key)
        os.makedirs(self.output, exist_ok=True)
        # The time of the folder changes when a package is added or removed
        packages = [os.path.join(self.runtime, name) for name in os.listdir(self.runtime) if name.endswith(".rpkg")]
        self.changed = max(os.path.getmtime(path) for path in packages + [self.runtime])
        self.mod_templates, self.mod_files = _mod_files(outfit_path)

    def templates(self, ids):
        """The paths of the QuickEntity JSONs of templates, by ID. Those that don't exist are left out"""
        return self._get(ids, "-extract_entity_to_qn", self.mod_templates, r"([0-9A-F]{16})\.entity\.json")

    def resources(self, ids):
        """The paths of the PRIMs, BORGs, MRTRs, MJBAs and ATMDs, by ID"""
        return self._get(ids, "-extract_latest_hash", self.mod_files, RESOURCE_FILE.pattern)

    def behavior_trees(self, ids):
        """The paths of compiled behavior trees (AIBZ), by ID"""
        return self._get(ids, "-extract_latest_hash", {}, r"([0-9A-F]{16})\.AIBZ")

    def aspects(self, ids):
        """The IDs of the templates that aspects (ASET) are made of, by the ID of the aspect"""
        paths = self._get(ids, "-extract_latest_hash", {}, r"([0-9A-F]{16})\.ASET")
        # The last reference is the blueprint
        return {i: [runtime_id(reference) for reference in read_references(path)][:-1] for i, path in paths.items()}

    def materials(self, ids):
        """The paths of the JSONs of materials, by ID"""
        return self._get(ids, "-extract_material_to_json", {}, r"([0-9A-F]{16})\.material\.json")

    def textures(self, ids):
        """The paths of textures as TGAs, by ID, of those that could be converted"""
        texts = self._get(ids, "-extract_latest_hash", {}, TEXTURE_FILE.pattern)
        # A TEXT has a small version of the texture, and names the TEXD that has it in full
        texds = {i: next(map(runtime_id, read_references(path)), "") for i, path in texts.items()}
        paths = self._get(sorted({i for i in texds.values() if i}), "-extract_latest_hash", {}, TEXTURE_FILE.pattern)
        game = _texture_game(self.runtime)

        def convert(resource):
            text, texd = texts[resource], paths.get(texds[resource])
            tga = os.path.join(self.output, resource + ".tga")
            if os.path.isfile(tga) and os.path.getmtime(tga) >= max(self.changed, os.path.getmtime(text)):
                return tga
            if game == "H3":
                arguments = [text, tga] + (["--texd", texd] if texd else [])
            else:
                arguments = [texd, tga, "--istexd"] if texd else [text, tga]
            # Not to take a part of a file for the texture if it is stopped
            arguments[1] = tga[:-4] + ".part.tga"
            try:
                self._call([self.texture_tool, "convert", game] + arguments, 120)
                os.replace(arguments[1], tga)
            except (OSError, subprocess.TimeoutExpired):
                return ""
            finally:
                for path in (arguments[1], arguments[1] + ".meta"):
                    if os.path.isfile(path):
                        os.remove(path)
            return tga

        with ThreadPoolExecutor(4) as pool:
            return {i: tga for i, tga in zip(texts, pool.map(convert, texts)) if tga}

    def _get(self, ids, command, mod_files, pattern):
        found = {i: mod_files[i] for i in ids if i in mod_files}
        found.update(self._extracted([i for i in ids if i not in found], pattern))
        # Looking for what the game doesn't have takes as long as extracting, so that is remembered
        absent = self._absent()
        known = absent.setdefault(command + pattern, [])
        wanted = [i for i in ids if i not in found and i not in known]
        if not wanted:
            return found
        # Windows limits how long a command can be
        pending = [sorted(wanted[start:start + 500]) for start in range(0, len(wanted), 500)]
        succeeded = True
        while pending:
            batch = pending.pop()
            has_finished = self._run(command, batch)
            found.update(self._extracted(batch, pattern))
            missing = [i for i in batch if i not in found]
            if not has_finished and missing:
                # It crashes on some resources, and doesn't get to those after them
                succeeded = False
                if len(missing) > 1:
                    pending.append(missing[1:])
        if succeeded:
            known += [i for i in wanted if i not in found]
            with open(os.path.join(self.output, ABSENT), "w", encoding="utf-8") as file:
                json.dump({"changed": self.changed, "absent": absent}, file)
        return found

    def _absent(self):
        try:
            with open(os.path.join(self.output, ABSENT), encoding="utf-8") as file:
                data = json.load(file)
            return data["absent"] if data["changed"] == self.changed else {}
        except (OSError, ValueError, KeyError, TypeError):
            return {}

    def _extracted(self, ids, pattern):
        """Files are in folders by package, so an ID can also have an older file, of a package that had it before"""
        ids, newest = set(ids), {}
        if not ids:
            return {}
        for folder, _, names in os.walk(self.output):
            for name in names:
                match = re.fullmatch(pattern, name, re.IGNORECASE)
                if not match or match.group(1).upper() not in ids:
                    continue
                path = os.path.join(folder, name)
                time = os.path.getmtime(path)
                if time >= self.changed and time >= newest.get(match.group(1).upper(), (0,))[0]:
                    newest[match.group(1).upper()] = time, path
        return {resource: path for resource, (_, path) in newest.items()}

    def _run(self, command, ids):
        """Returns whether rpkg-cli got to the end"""
        arguments = [self.cli, command, self.runtime, "-filter", ",".join(ids), "-output_path", self.output]
        try:
            return self._call(arguments, 600) == 0
        except (OSError, subprocess.TimeoutExpired) as error:
            raise OutfitError("Could not run rpkg-cli: %s" % error) from error

    @staticmethod
    def _call(arguments, timeout):
        return subprocess.run(
            arguments, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).returncode


def _mod_files(outfit_path):
    """
    The entity JSONs, and the files that RESOURCE_FILE is for, of the mod that a file is in, by ID: those in Simple Mod
    Framework's content folder that it is in, else those beside it
    """
    folder = os.path.dirname(os.path.abspath(outfit_path))
    content = folder
    while os.path.basename(content).lower() != "content":
        parent = os.path.dirname(content)
        if parent == content:
            content = ""
            break
        content = parent
    templates, files = {}, {}
    for root, folders, names in os.walk(content or folder):
        if not content:
            folders.clear()
        for name in names:
            path = os.path.join(root, name)
            resource = RESOURCE_FILE.fullmatch(name)
            if resource:
                files[resource.group(1).upper()] = path
            elif name.lower().endswith(".entity.json") and not name.lower().endswith(NOT_TEMPLATES):
                try:
                    with open(path, encoding="utf-8-sig", errors="replace") as file:
                        match = TEMPLATE.match(file.read(1000))
                except OSError:
                    continue
                if match:
                    templates[runtime_id(match.group(1))] = path
    return templates, files
