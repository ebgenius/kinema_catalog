"""``meshkit build --blend``: a family's robots as Blender assets.

The ``-blend`` zip (#26) holds, in one folder:

- one ``<id>.blend`` per entry: the rig as Kinema imports it, each visual shaded by a
  live Weighted Normal modifier, Kinema's capsules and a thumbnail, marked as an asset;
- ``<id>.urdf`` beside it, the same flat URDF the ``-glb`` zip has, which Kinema's
  solver reads;
- ``build.json``: which build this is, and what made it;
- the LICENSE files and the family's slice of ``catalog.json``, as in the ``-glb`` zip.

It takes a Blender, and the release zips of two of its add-ons: Kinema, which builds the
rig, and Mesh Polish, which shades it. They are installed in a Blender profile made for
the build and gone after it: yours is neither read nor changed. ``build.json`` records
their versions and checksums.

Every ``.blend`` is opened again in a Blender with neither add-on, and checked, before it
goes in the zip. One robot that fails refuses the family, as in ``build_glb``.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import tomllib
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from meshkit import lock as locks
from meshkit.blender import Blender, run_script
from meshkit.build import (Assembled, BuildError, assemble, check_version, left_out_note,
                           write_zip)
from meshkit.convert import sha256
from meshkit.gate import SMOOTH_ANGLE
from meshkit.scan import Scanner

SCRIPT = Path(__file__).parent / "blender_side" / "blend.py"
# The add-ons a build takes: each one's id in its manifest -> the variable naming its zip.
ADDONS = {"kinema": "KINEMA_ZIP", "mesh_polish": "MESH_POLISH_ZIP"}
# A robot takes seconds: ten minutes means Blender is stuck.
TIMEOUT = 600.0
# Robots built at once, each in a Blender of its own.
WORKERS = 3


@dataclass(frozen=True)
class Addon:
    """An add-on's release zip."""
    path: Path
    id: str
    version: str
    sha256: str


def read_addon(path: Path, wanted: str) -> Addon:
    """The add-on zip at ``path``, which must be ``wanted``'s."""
    try:
        with zipfile.ZipFile(path) as archive:
            manifest = tomllib.loads(archive.read("blender_manifest.toml").decode("utf-8"))
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as exc:
        raise BuildError(f"{path} is not a Blender extension's zip: {exc}") from None
    if manifest.get("id") != wanted:
        raise BuildError(f"{path} is the add-on {manifest.get('id')!r}, not {wanted!r}")
    return Addon(path.resolve(), wanted, str(manifest.get("version")), sha256(path))


def find_addons(given: dict[str, Path | None], env: dict[str, str] | None = None) -> list[Addon]:
    """Every add-on a build takes: from ``given``, else from its variable."""
    env = os.environ if env is None else env
    found, missing = [], []
    for name, variable in ADDONS.items():
        path = given.get(name) or env.get(variable)
        if path:
            found.append(read_addon(Path(path), name))
        else:
            missing.append(f"--{name.replace('_', '-')} (or {variable})")
    if missing:
        raise BuildError("--blend needs the add-ons' release zips: give " + " and ".join(missing))
    return found


def _environment(profile: Path) -> dict[str, str]:
    """This process's, with ``profile``, made here, as Blender's only one: a variable
    naming one of its folders apart (BLENDER_USER_EXTENSIONS) would win over it."""
    profile.mkdir(parents=True)
    kept = {k: v for k, v in os.environ.items() if not k.upper().startswith("BLENDER_USER_")}
    return {**kept, "BLENDER_USER_RESOURCES": str(profile)}


def _install(blender: Blender, addons: list[Addon], profile: Path) -> dict[str, str]:
    """A Blender profile with ``addons`` installed, as the environment that uses it."""
    env = _environment(profile)
    for addon in addons:
        done = subprocess.run(
            [str(blender.path), "--factory-startup", "--command", "extension", "install-file",
             "--repo", "user_default", str(addon.path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            env=env, timeout=TIMEOUT, check=False)
        if done.returncode or not (profile / "extensions" / "user_default" / addon.id).is_dir():
            said = (done.stdout + done.stderr).strip().splitlines()
            raise BuildError(f"Blender could not install {addon.path}: "
                             + (said[-1] if said else f"exit {done.returncode}"))
    return env


def sharp_angle(glb: Path) -> float:
    """The angle, in degrees, above which ``glb``'s edges are sharp: the one its lock
    records for its weighted normals, else for its smoothing, else convert's own."""
    try:
        found = locks.find(glb)
    except locks.LockError as exc:
        raise BuildError(str(exc)) from None
    entry = found[1] if found else {}
    for key in ("weighted_normals", "smooth_angle"):
        angle = entry.get(key)
        if angle is None:
            continue
        if isinstance(angle, bool) or not isinstance(angle, (int, float)) or not 0 <= angle <= 180:
            raise BuildError(f"{glb}: its lock's {key} is {angle!r}, not an angle in degrees")
        return float(angle)
    return SMOOTH_ANGLE


def _visuals(built: Assembled, urdf: bytes) -> tuple[dict[str, int], dict[str, float]]:
    """How many visuals each link has, and the angle its edges are sharp above. Kinema
    records the link a mesh draws, not its file, so a link has one angle: the smallest
    of its files', which keeps every edge that any of them keeps."""
    prefix = f"package://{built.name}/"
    counts, angles = {}, {}
    for link in ET.fromstring(urdf).iter("link"):
        name, visuals = link.get("name"), link.findall("visual")
        if not visuals:
            continue
        counts[name] = len(visuals)
        files = [mesh.get("filename", "").removeprefix(prefix)
                 for visual in visuals for mesh in visual.iterfind("geometry/mesh")]
        angles[name] = min((sharp_angle(built.files[f]) for f in files if f in built.files),
                           default=SMOOTH_ANGLE)
    return counts, angles


def _run(blender: Blender, mode: str, spec: dict, work: Path, log: Path,
         env: dict[str, str]) -> dict:
    """One run of the script in Blender: its result, or a BuildError that says why not."""
    result = work / f"{spec['id']}.{mode}.result.json"
    given = work / f"{spec['id']}.{mode}.json"
    given.write_text(json.dumps({**spec, "result": str(result)}), encoding="utf-8")
    code = run_script(blender, SCRIPT, [f"--{mode}", str(given)], log_path=log,
                      timeout=TIMEOUT, env=env)
    if code or not result.is_file():
        said = _said(log) or f"Blender failed (exit {code})"
        raise BuildError(f"{spec['id']}: {said}; see {log}")
    return json.loads(result.read_text(encoding="utf-8"))


def _said(log: Path) -> str:
    """The last error a Blender log holds, on one line."""
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    errors = [line.strip() for line in lines
              if re.match(r"\s*(\w+Error|meshkit)\b.*: ", line)]
    return errors[-1] if errors else ""


def _readme(family: str, entries: list[dict], glb_package: str) -> str:
    return "\n".join([
        f"# {family}, for Blender",
        "",
        f"The {family} robots of [kinema_catalog](https://github.com/ebgenius/kinema_catalog), "
        "one asset `.blend` each, rigged by [Kinema](https://github.com/ebgenius/kinema).",
        "",
        "To drag them from the Asset Browser, add this folder in *Preferences > File Paths > "
        "Asset Libraries*, with its import method set to **Append**: a linked or instanced rig "
        "can't be posed. The files need Blender 5.2 or newer. Without Kinema a robot can be "
        "posed joint by joint; with it, by its tool.",
        "",
        "Kinema's solver reads the `.urdf` beside each `.blend`. In a file saved somewhere "
        "else it can't find it on its own: *Locate Description*, in Kinema's panel, asks for it.",
        "",
        "Each part is shaded by a Weighted Normal modifier, not applied: change it, or its "
        "mesh's sharp edges, as you like.",
        "",
        "| Robot | Files | Licence |",
        "|---|---|---|",
        *(f"| {e['name']} | `{e['id']}.blend`, `{e['id']}.urdf` | {e['licence']} |"
          for e in entries),
        "",
        "`build.json` says which build this is: its version, the Blender and add-ons that made "
        "it, and each `.blend`'s checksum. `catalog.json` is the catalog's own record of these "
        "robots. The URDFs name their meshes in the ROS package of the family's `-glb` zip, "
        f"`{glb_package}`; the `.blend` files don't need it.",
        "",
    ])


def build_blend(root: Path, family: str, out: Path, *, blender: Blender, addons: list[Addon],
                version: str = "0.0.0", scanner: Scanner | None = None, logs: Path | None = None,
                progress=print) -> Path:
    """``<out>/<family>-blend.zip``; refused, with nothing written, if any robot fails."""
    check_version(version)
    built = assemble(root, family, scanner)
    logs = logs or built.root / "out" / "meshkit" / f"blend-{family}"
    robots, made, problems = {}, {}, []
    # Windows may hold a file of Blender's a moment after it: that is no failed build.
    with tempfile.TemporaryDirectory(prefix="meshkit-blend-", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp).resolve()
        package = work / built.name
        for where, data in {**built.urdfs, "package.xml": _marker(built.name)}.items():
            _place(package / where, data)
        for where, path in built.files.items():
            _place(package / where, path.read_bytes())
        # A home that is a drive's top, as a container's may be, is in every path.
        private = sorted({str(p) for p in (built.root, work, Path.home()) if len(p.parts) > 1})
        with ThreadPoolExecutor(WORKERS) as pool:
            building = [pool.submit(_build_one, built, entry, version, blender, addons, package,
                                    work, logs, private) for entry in built.entries]
            for entry, one in zip(built.entries, building, strict=True):
                try:
                    robot, made[f"{entry['id']}.blend"] = one.result()
                except BuildError as exc:
                    problems.append(str(exc))
                    continue
                robots[entry["id"]] = robot
                progress(f"  {entry['id']}: {robot['triangles']} triangles, "
                         f"{robot['capsules']} capsules, {robot['bytes'] / 1e6:.1f} MB")
        if problems:
            problems = list(dict.fromkeys(problems))
            raise BuildError(f"{family}: not built, {len(problems)} problem(s):\n  "
                             + "\n  ".join(problems))
    generated = {
        **made,
        **{f"{e['id']}.urdf": built.urdfs[f"urdf/{e['id']}.urdf"] for e in built.entries},
        "README.md": _readme(family, built.entries, built.name).encode(),
        "catalog.json": built.catalog_json(),
        "build.json": (json.dumps({
            "version": version,
            "blender": blender.version_string,
            "addons": {a.id: {"version": a.version, "sha256": a.sha256} for a in addons},
            "robots": robots,
        }, indent=2) + "\n").encode(),
    }
    target = out / f"{family}-blend.zip"
    write_zip(target, f"{built.name}_blend", generated, built.licences)
    progress(f"{target}: {len(robots)} robots{left_out_note(built)}")
    return target


def _marker(name: str) -> bytes:
    """All Kinema reads of a package.xml to find a ``package://`` file."""
    return f"<package><name>{name}</name></package>\n".encode()


def _place(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _build_one(built: Assembled, entry: dict, version: str, blender: Blender,
               addons: list[Addon], package: Path, work: Path, logs: Path,
               private: list[str]) -> tuple[dict, bytes]:
    """One entry's ``.blend``, built and checked: what build.json says of it, and its bytes."""
    where = f"urdf/{entry['id']}.urdf"
    visuals, angles = _visuals(built, built.urdfs[where])
    if not visuals:
        raise BuildError(f"{entry['id']}: its URDF has no visuals, so nothing to show")
    # Apart from the URDF: Kinema, saving beside it, would record where it is.
    blend = work / "blend" / f"{entry['id']}.blend"
    blend.parent.mkdir(parents=True, exist_ok=True)
    kind = entry.get("category") or entry["kind"]
    spec = {
        "id": entry["id"], "name": entry["name"], "version": version,
        "urdf": str(package / where), "blend": str(blend),
        "picture": str(work / f"{entry['id']}.png"),
        "visuals": visuals, "angles": angles, "default_angle": SMOOTH_ANGLE,
        "description": f"{entry['name']}, rigged by Kinema. From kinema_catalog "
                       f"{version}, {entry['id']}",
        "author": entry["maker"], "licence": entry["licence"],
        "tags": sorted({entry["family"], entry["kind"], kind, *entry["tags"]}),
    }
    # A profile for each robot. A Blender unpacks its add-ons' wheels into its profile and
    # clears out those it does not need, so two at once in one pull them from each other.
    profile = work / "profiles" / entry["id"]
    try:
        result = _run(blender, "build", spec, work, logs / f"{entry['id']}.log",
                      _install(blender, addons, profile))
    finally:
        shutil.rmtree(profile, ignore_errors=True)      # hundreds of MB
    # And an empty one for the check, which has neither add-on.
    checked = _run(blender, "check", {**spec, "links": result["links"], "private": private},
                   work, logs / f"{entry['id']}.check.log",
                   _environment(work / "bare" / entry["id"]))
    if checked["problems"]:
        raise BuildError("\n  ".join(f"{entry['id']}: {p}" for p in checked["problems"]))
    data = blend.read_bytes()
    return {
        "blend": blend.name, "urdf": f"{entry['id']}.urdf", "sha256": sha256(blend),
        "bytes": len(data), "capsules": result["capsules"],
        "triangles": sum(link["triangles"] for link in result["links"].values()),
        "sharp_angles": angles,
    }, data
