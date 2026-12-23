"""build --blend without Blender: what goes in the zip, from what, and what refuses it."""

import json
import zipfile
from pathlib import Path

import pytest
from test_build import ARM, catalog, write  # noqa: F401 - catalog is a fixture

from meshkit import blend
from meshkit import lock as locks
from meshkit.blend import build_blend, find_addons, read_addon, sharp_angle
from meshkit.blender import Blender
from meshkit.build import BuildError, build_glb
from meshkit.cli import main

BLENDER = Blender(Path("blender"), (5, 2, 0), "Blender 5.2.0", "test")
FOLDER = "kinema_catalog_test_blend"


def addon_zip(folder: Path, name: str, version: str = "1.2.3") -> Path:
    path = folder / f"{name}.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("blender_manifest.toml", f'id = "{name}"\nversion = "{version}"\n')
    return path


@pytest.fixture
def addons(tmp_path):
    return find_addons({name: addon_zip(tmp_path, name) for name in blend.ADDONS}, env={})


@pytest.fixture
def runs(monkeypatch):
    """Blender played by a stand-in: every run it was asked for, in order. ``problems``
    is what its check finds, by entry id."""
    seen = {"runs": [], "problems": {}}

    def install(_blender, _addons, profile):
        return blend._environment(profile)

    def run(_blender, mode, spec, _work, _log, env):
        seen["runs"].append((mode, spec, env))
        if mode == "build":
            assert Path(spec["urdf"]).is_file()
            Path(spec["blend"]).write_bytes(b"BLENDER " + spec["id"].encode())
            return {"links": {link: {"triangles": 10} for link in spec["visuals"]}, "capsules": 2}
        return {"problems": seen["problems"].get(spec["id"], [])}

    monkeypatch.setattr(blend, "_install", install)
    monkeypatch.setattr(blend, "_run", run)
    return seen


def build(root: Path, addons, **options) -> Path:
    return build_blend(root, "test", root / "dist", blender=BLENDER, addons=addons,
                       progress=lambda _: None, **options)


def second_entry(root: Path) -> None:
    index = json.loads((root / "catalog.json").read_text(encoding="utf-8"))
    index["entries"].append({**index["entries"][0], "id": "arm_two", "name": "Arm two"})
    (root / "catalog.json").write_text(json.dumps(index), encoding="utf-8")


def test_the_zip_holds_each_robot_its_urdf_and_the_licences(catalog, addons, runs):  # noqa: F811
    with zipfile.ZipFile(build(catalog, addons, version="1.0.0")) as archive:
        assert set(archive.namelist()) == {f"{FOLDER}/{n}" for n in (
            "arm.blend", "arm.urdf", "README.md", "catalog.json", "build.json",
            "arm_fork/LICENSE", "arm_fork/arm_description/LICENSE.txt")}
        data = archive.read(f"{FOLDER}/arm.blend")
        urdf = archive.read(f"{FOLDER}/arm.urdf")
        made = json.loads(archive.read(f"{FOLDER}/build.json"))
        index = json.loads(archive.read(f"{FOLDER}/catalog.json"))
    assert data == b"BLENDER arm"
    assert [e["id"] for e in index["entries"]] == ["arm"]
    # The -glb zip's own: one description of a robot, whichever zip it came in.
    with zipfile.ZipFile(build_glb(catalog, "test", catalog / "dist",
                                   progress=lambda _: None)) as archive:
        assert archive.read("kinema_catalog_test/urdf/arm.urdf") == urdf
    assert made["version"] == "1.0.0" and made["blender"] == "Blender 5.2.0"
    assert made["addons"] == {a.id: {"version": "1.2.3", "sha256": a.sha256} for a in addons}
    robot = made["robots"]["arm"]
    assert robot["blend"] == "arm.blend" and robot["triangles"] == 20
    assert robot["sha256"] == blend.sha256(write(catalog, "copy.blend", data))


def test_a_robot_is_checked_in_a_profile_without_the_add_ons(catalog, addons, runs,  # noqa: F811
                                                             monkeypatch):
    monkeypatch.setenv("BLENDER_USER_EXTENSIONS", "yours")
    second_entry(catalog)
    build(catalog, addons)
    assert sorted((mode, spec["id"]) for mode, spec, _ in runs["runs"]) == [
        ("build", "arm"), ("build", "arm_two"), ("check", "arm"), ("check", "arm_two")]
    profiles = [env["BLENDER_USER_RESOURCES"] for _, _, env in runs["runs"]]
    assert len(set(profiles)) == 4, "two Blenders in one profile pull its wheels away"
    assert not any("BLENDER_USER_EXTENSIONS" in env for _, _, env in runs["runs"])
    checked = [spec for mode, spec, _ in runs["runs"] if mode == "check"]
    assert all(str(catalog) in spec["private"] for spec in checked)


def test_one_robot_that_fails_refuses_the_family_and_leaves_the_last_zip(catalog, addons,  # noqa: F811
                                                                         runs):
    second_entry(catalog)
    target = build(catalog, addons)
    last = target.read_bytes()
    runs["problems"]["arm_two"] = ["link tool is gone"]
    with pytest.raises(BuildError, match="arm_two: link tool is gone"):
        build(catalog, addons)
    assert target.read_bytes() == last
    assert [p.name for p in target.parent.iterdir()] == [target.name]


def test_a_link_takes_the_smallest_angle_its_files_record(catalog, addons, runs):  # noqa: F811
    text = (catalog / f"{ARM}/urdf/arm.urdf.xacro").read_text(encoding="utf-8")
    visual = text[text.index("<visual>"):text.index("</visual>") + len("</visual>")]
    other = visual.replace("base.glb", "cover.glb")
    write(catalog, f"{ARM}/urdf/arm.urdf.xacro", text.replace(visual, visual + other, 1))
    base = catalog / f"{ARM}/meshes/visual/base.glb"
    write(catalog, f"{ARM}/meshes/visual/cover.glb", base.read_bytes())
    record(catalog, {"base.glb": {"smooth_angle": 30.0},
                     "cover.glb": {"smooth_angle": 30.0, "weighted_normals": 20.0}})
    build(catalog, addons)
    spec = runs["runs"][0][1]
    assert spec["visuals"] == {"base": 2, "tool": 1}
    assert spec["angles"] == {"base": 20.0, "tool": 30.0}


def record(root: Path, entries: dict[str, dict]) -> None:
    fork = root / "src" / "arm_fork"
    whole = {f"arm_description/meshes/visual/{name}": {
        "source": "x.stl", "source_sha256": "0", "sha256": "0", "materials": "meshkit",
        "normals": "smoothed", "geometry": {"digest": "0"}, "meshkit": "0", **entry}
        for name, entry in entries.items()}

    (fork / locks.LOCK_NAME).write_text(json.dumps(
        {"schema": locks.SCHEMA, "meshes": whole}), encoding="utf-8")



@pytest.mark.parametrize("entry, angle", [
    ({"smooth_angle": 40.0, "weighted_normals": 20.0}, 20.0),
    ({"smooth_angle": 40.0}, 40.0),
    ({"smooth_angle": None}, 30.0),
])
def test_the_angle_is_the_locks(catalog, entry, angle):  # noqa: F811
    record(catalog, {"base.glb": entry})
    assert sharp_angle(catalog / f"{ARM}/meshes/visual/base.glb") == angle


def test_an_angle_that_is_none_refuses(catalog):  # noqa: F811
    record(catalog, {"base.glb": {"weighted_normals": 900}})
    with pytest.raises(BuildError, match="weighted_normals is 900, not an angle"):
        sharp_angle(catalog / f"{ARM}/meshes/visual/base.glb")


def test_an_add_on_is_known_by_its_manifest_not_its_name(tmp_path):
    path = addon_zip(tmp_path, "mesh_polish")
    assert read_addon(path, "mesh_polish").version == "1.2.3"
    with pytest.raises(BuildError, match="is the add-on 'mesh_polish', not 'kinema'"):
        read_addon(path, "kinema")
    with pytest.raises(BuildError, match="not a Blender extension's zip"):
        read_addon(write(tmp_path, "kinema.zip", "not a zip"), "kinema")


def test_an_add_on_comes_from_its_option_or_its_variable(tmp_path):
    given, set_ = addon_zip(tmp_path, "kinema"), addon_zip(tmp_path, "mesh_polish")
    env = {"KINEMA_ZIP": "elsewhere.zip", "MESH_POLISH_ZIP": str(set_)}
    assert [a.path for a in find_addons({"kinema": given}, env)] == [given.resolve(),
                                                                     set_.resolve()]
    with pytest.raises(BuildError, match=r"--kinema \(or KINEMA_ZIP\) and --mesh-polish"):
        find_addons({}, {})


def test_the_add_on_options_are_blends_alone(catalog, capsys):  # noqa: F811
    with pytest.raises(SystemExit) as stop:
        main(["--root", str(catalog), "build", "test", "--kinema", "k.zip"])
    assert stop.value.code == 2 and "go with --blend" in capsys.readouterr().err


def test_blend_without_its_add_ons_says_what_it_needs(catalog, monkeypatch):  # noqa: F811
    for variable in blend.ADDONS.values():
        monkeypatch.delenv(variable, raising=False)
    with pytest.raises(SystemExit, match="needs the add-ons' release zips"):
        main(["--root", str(catalog), "build", "--blend", "test"])


def test_the_last_error_in_a_log_is_what_is_said(tmp_path):
    log = write(tmp_path, "x.log", "Info: fine\nRuntimeError: meshkit: Kinema did not import x\n"
                                   "\nError: script failed, file: 'blend.py', exiting.\n")
    assert blend._said(log) == "RuntimeError: meshkit: Kinema did not import x"
