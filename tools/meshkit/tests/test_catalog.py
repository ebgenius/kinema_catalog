"""The catalog index: the repository's own, and the rules it is held to."""

import json
import subprocess
import sys
from pathlib import Path

import jsonschema
import pytest

from meshkit import catalog

REPO = Path(__file__).resolve().parents[3]

ENTRY = """\
  - id: {id}
    name: Arm {id}
    category: arm
    submodule: {submodule}
    entry: src/{submodule}/urdf/arm.urdf.xacro
    licence: MIT
"""


GRIPPER = """\
  - id: gripper
    name: Acme gripper
    kind: end_effector
    tags: [gripper, parallel]
    submodule: arm_fork
    entry: src/arm_fork/urdf/arm.urdf.xacro
    licence: MIT
"""


def make(root: Path, *, family: str = "acme", entries: str | None = None,
         submodules=("arm_fork",), clone=True) -> Path:
    """A small catalog: one family file, its submodules declared and cloned."""
    (root / "catalog").mkdir(parents=True, exist_ok=True)
    body = entries if entries is not None else ENTRY.format(id="arm", submodule=submodules[0])
    (root / "catalog" / f"{family}.yaml").write_text(
        f"family: {family}\nmaker: Acme\nentries:\n{body}", encoding="utf-8")
    (root / ".gitmodules").write_text("".join(
        f'[submodule "src/{name}"]\n\tpath = src/{name}\n\turl = git@example.com:{name}.git\n'
        for name in submodules), encoding="utf-8")
    if clone:
        for name in submodules:
            urdf = root / "src" / name / "urdf" / "arm.urdf.xacro"
            urdf.parent.mkdir(parents=True, exist_ok=True)
            urdf.write_text("<robot name='arm'/>", encoding="utf-8")
    return root


# ------------------------------------------------------------- the real catalog

def test_the_repository_catalog_has_no_problems():
    # Built, current, every submodule listed, every entry point present (in
    # the submodules this checkout has cloned).
    assert catalog.check(REPO) == []


def test_the_repository_catalog_matches_its_schema():
    schema = json.loads((REPO / catalog.SCHEMA_FILE).read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    document = json.loads((REPO / catalog.INDEX_FILE).read_text(encoding="utf-8"))
    jsonschema.validate(document, schema, cls=jsonschema.Draft202012Validator)


def test_built_entries_match_the_schema_with_every_optional_field(tmp_path):
    # The repository's own entries may not use every field; these do.
    make(tmp_path, entries=ENTRY.format(id="arm", submodule="arm_fork") + """\
    tags: [wheeled]
    args:
      dof: "7"
    mesh_base: src/arm_fork/urdf
    licence_note: Non-commercial use only.
    flange_link: tool0
""" + GRIPPER.replace("    kind: end_effector\n",
                      "    kind: end_effector\n    mount_link: base\n    tcp_link: tcp\n"))
    schema = json.loads((REPO / catalog.SCHEMA_FILE).read_text(encoding="utf-8"))
    jsonschema.validate(catalog.build(tmp_path), schema, cls=jsonschema.Draft202012Validator)


def test_the_schema_and_meshkit_hold_the_same_lists():
    """Two copies of each list, one for JSON Schema and one for meshkit: held
    together here, so one can't gain a value the other refuses."""
    entry = json.loads((REPO / catalog.SCHEMA_FILE).read_text(encoding="utf-8"))["$defs"]["entry"]
    assert tuple(entry["properties"]["kind"]["enum"]) == catalog.KINDS
    assert tuple(entry["properties"]["category"]["enum"]) == catalog.CATEGORIES


@pytest.mark.parametrize(("entry", "valid"), [
    ({"kind": "robot", "category": "arm"}, True),
    ({"kind": "robot"}, False),                              # a robot without one
    ({"kind": "end_effector"}, True),
    ({"kind": "hand", "category": "arm"}, False),            # anything else with one
    ({"kind": "robot", "category": "legged"}, False),        # schema 1's, gone
    # A tag meshkit doesn't know is the sources' problem: a reader takes it.
    ({"kind": "robot", "category": "arm", "tags": ["two_finger"]}, True),
])
def test_the_schema_holds_the_category_to_the_kind(entry, valid):
    """What meshkit refuses in the YAML, the schema refuses in catalog.json, for
    a reader holding the file to the schema alone."""
    schema = json.loads((REPO / catalog.SCHEMA_FILE).read_text(encoding="utf-8"))
    document = {"schema_version": catalog.SCHEMA_VERSION, "entries": [{
        "id": "x", "name": "X", "family": "acme", "maker": "Acme", "tags": [],
        "licence": "MIT", "submodule": "x", "entry": "src/x/x.urdf", "format": "urdf",
        "args": {}, "mesh_base": None, **entry}]}
    errors = list(jsonschema.Draft202012Validator(schema).iter_errors(document))
    assert (not errors) == valid, errors


# ------------------------------------------------------------------ the sources

def test_an_entry_is_complete_after_building(tmp_path):
    [entry] = catalog.build(make(tmp_path))["entries"]
    assert entry == {
        "id": "arm", "name": "Arm arm", "kind": "robot", "category": "arm",
        "family": "acme", "maker": "Acme", "tags": [], "licence": "MIT",
        "submodule": "arm_fork", "entry": "src/arm_fork/urdf/arm.urdf.xacro",
        "format": "xacro", "args": {}, "mesh_base": None,
    }


def test_an_end_effector_is_built_without_a_category(tmp_path):
    entries = catalog.build(make(tmp_path, entries=GRIPPER))["entries"]
    assert entries == [{
        "id": "gripper", "name": "Acme gripper", "kind": "end_effector",
        "family": "acme", "maker": "Acme", "tags": ["gripper", "parallel"], "licence": "MIT",
        "submodule": "arm_fork", "entry": "src/arm_fork/urdf/arm.urdf.xacro",
        "format": "xacro", "args": {}, "mesh_base": None,
    }]


@pytest.mark.parametrize(("entry", "message"), [
    (ENTRY.replace("    category: arm\n", ""), "a robot needs a category"),
    (ENTRY.replace("category: arm", "category: legged"), "category must be one of"),
    (GRIPPER + "    category: arm\n", "only a robot has a category; this is kind end_effector"),
    (ENTRY + "    tags: [two_finger]\n", "unknown tag.*two_finger"),
    (ENTRY + "    tags: [wheeled, wheeled]\n", "a tag is given twice"),
])
def test_a_label_out_of_its_lists_is_refused(tmp_path, entry, message):
    make(tmp_path, entries=entry.format(id="arm", submodule="arm_fork"))
    with pytest.raises(catalog.CatalogError, match=message):
        catalog.build(tmp_path)


@pytest.mark.parametrize(("extra", "message"), [
    ("    colour: red\n", "unknown key"),
    ("    args:\n      dof: 7\n", "quote numbers"),
    ("    args:\n      name: two words\n", "whitespace"),
    ("    mesh_base: /tmp\n", "mesh_base must be relative"),
    ("    mesh_base: C:/meshes\n", "mesh_base must be relative"),
    ("    mesh_base: src/arm_fork/../other_fork\n", "mesh_base must be relative"),
    ("    joint_limits: C:/limits.yaml\n", "joint_limits must be relative"),
    ("    joint_limits: src/arm_fork/limits.xacro\n", "joint_limits must end in .yaml"),
    ("    joint_limits: 5\n", "joint_limits must be a non-empty string"),
])
def test_a_bad_entry_names_itself(tmp_path, extra, message):
    make(tmp_path, entries=ENTRY.format(id="arm", submodule="arm_fork") + extra)
    with pytest.raises(catalog.CatalogError, match=message) as info:
        catalog.build(tmp_path)
    assert "catalog/acme.yaml entry 1 (arm)" in str(info.value)


def test_a_key_given_twice_is_an_error_not_the_last_one_winning(tmp_path):
    # Each args block passes alone; safe_load would keep the second and lose
    # the first without a word.
    make(tmp_path, entries=ENTRY.format(id="arm", submodule="arm_fork") + """\
    args:
      ur_type: ur5e
    args:
      name: ur5e
""")
    with pytest.raises(catalog.CatalogError, match="duplicate key 'args'"):
        catalog.build(tmp_path)
    assert any("duplicate key 'args'" in problem for problem in catalog.check(tmp_path))


def test_an_id_is_unique_across_families(tmp_path):
    make(tmp_path)
    (tmp_path / "catalog" / "other.yaml").write_text(
        "family: other\nmaker: Other\nentries:\n" + ENTRY.format(id="arm", submodule="arm_fork"),
        encoding="utf-8")
    with pytest.raises(catalog.CatalogError, match="also in catalog/acme.yaml"):
        catalog.build(tmp_path)


def test_the_family_is_the_file_name(tmp_path):
    make(tmp_path)
    path = tmp_path / "catalog" / "acme.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("family: acme", "family: acme_co"),
                    encoding="utf-8")
    with pytest.raises(catalog.CatalogError, match="must match"):
        catalog.build(tmp_path)


def test_entry_must_be_xacro_urdf_or_mjcf_inside_the_repository(tmp_path):
    for entry, message in [("src/arm_fork/robot.sdf", r".xacro, .urdf or .xml \(MJCF\)"),
                           ("../elsewhere/arm.urdf", "relative to the repository root"),
                           ("/elsewhere/arm.urdf", "relative to the repository root")]:
        make(tmp_path, entries=ENTRY.format(id="arm", submodule="arm_fork").replace(
            "src/arm_fork/urdf/arm.urdf.xacro", entry))
        with pytest.raises(catalog.CatalogError, match=message):
            catalog.build(tmp_path)


# ---------------------------------------------------------------------- check

def test_check_passes_a_built_catalog(tmp_path):
    catalog.write(make(tmp_path))
    assert catalog.check(tmp_path) == []


def test_check_finds_a_stale_or_missing_index(tmp_path):
    make(tmp_path)
    assert catalog.check(tmp_path) == ["catalog.json is missing: run `meshkit index`"]
    catalog.write(tmp_path)
    path = tmp_path / "catalog" / "acme.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("Arm arm", "Arm A"),
                    encoding="utf-8")
    assert catalog.check(tmp_path) == [
        "catalog.json does not match catalog/*.yaml: run `meshkit index`"]


def test_check_reads_a_crlf_checkout_as_current(tmp_path):
    catalog.write(make(tmp_path))
    index = tmp_path / catalog.INDEX_FILE
    index.write_bytes(index.read_bytes().replace(b"\n", b"\r\n"))
    assert catalog.check(tmp_path) == []


def test_check_wants_an_entry_for_every_submodule(tmp_path):
    catalog.write(make(tmp_path, submodules=("arm_fork", "base_fork")))
    assert catalog.check(tmp_path) == ["src/base_fork has no catalog entry"]


def test_check_wants_every_entry_in_a_declared_submodule(tmp_path):
    make(tmp_path)
    (tmp_path / ".gitmodules").write_text("", encoding="utf-8")
    catalog.write(tmp_path)
    assert catalog.check(tmp_path) == [
        "acme/arm: submodule 'arm_fork' is not in .gitmodules"]


def test_check_finds_a_missing_entry_point_only_where_it_can_look(tmp_path):
    catalog.write(make(tmp_path, clone=False))
    assert catalog.check(tmp_path) == []          # not cloned: nothing to look at
    # Initialised, nothing checked out: its .git file alone.
    (tmp_path / "src" / "arm_fork").mkdir(parents=True)
    (tmp_path / "src" / "arm_fork" / ".git").write_text("gitdir: x", encoding="utf-8")
    assert catalog.check(tmp_path) == []
    stray = tmp_path / "src" / "arm_fork" / "README.md"
    stray.write_text("", encoding="utf-8")
    assert catalog.check(tmp_path) == [
        "acme/arm: entry src/arm_fork/urdf/arm.urdf.xacro does not exist"]


def test_check_always_looks_for_a_wrapper_kept_in_this_repository(tmp_path):
    make(tmp_path, clone=False, entries=ENTRY.format(id="arm", submodule="arm_fork").replace(
        "src/arm_fork/urdf/arm.urdf.xacro", "descriptions/acme/arm.urdf.xacro"))
    catalog.write(tmp_path)
    assert catalog.check(tmp_path) == [
        "acme/arm: entry descriptions/acme/arm.urdf.xacro does not exist"]


def test_check_wants_a_path_under_src_in_the_entrys_own_submodule(tmp_path):
    make(tmp_path, submodules=("arm_fork", "other_fork"), entries=(
        ENTRY.format(id="arm", submodule="arm_fork").replace("src/arm_fork/", "src/other_fork/")
        + ENTRY.format(id="other", submodule="other_fork")))
    catalog.write(tmp_path)
    assert catalog.check(tmp_path) == [
        "acme/arm: entry src/other_fork/urdf/arm.urdf.xacro is not in src/arm_fork"]


# ---------------------------------------------------------------- the launcher

def test_catalog_rows_gives_the_launcher_eight_fields(tmp_path):
    make(tmp_path, entries=ENTRY.format(id="arm", submodule="arm_fork") + """\
    args:
      ur_type: ur5e
      name: ur5e
""" + ENTRY.format(id="plain", submodule="arm_fork"))
    catalog.write(tmp_path)
    out = subprocess.run(
        [sys.executable, "-I", str(REPO / "docker" / "catalog_rows.py"),
         str(tmp_path / catalog.INDEX_FILE)],
        capture_output=True, text=True, check=True).stdout
    assert [line.split("\t") for line in out.splitlines()] == [
        ["arm", "arm", "arm_fork", "xacro", "src/arm_fork/urdf/arm.urdf.xacro",
         "ur_type:=ur5e name:=ur5e", "-", "Arm arm"],
        ["plain", "arm", "arm_fork", "xacro", "src/arm_fork/urdf/arm.urdf.xacro",
         "-", "-", "Arm plain"],
    ]


def test_catalog_rows_groups_what_is_not_a_robot_by_its_kind(tmp_path):
    """It has no category, and the launcher still lists it, under its kind."""
    catalog.write(make(tmp_path, entries=GRIPPER))
    out = subprocess.run(
        [sys.executable, "-I", str(REPO / "docker" / "catalog_rows.py"),
         str(tmp_path / catalog.INDEX_FILE)],
        capture_output=True, text=True, check=True).stdout
    assert out.split("\t")[:2] == ["gripper", "end_effector"]


def test_catalog_rows_fails_loudly_on_an_unreadable_file(tmp_path):
    bad = tmp_path / "catalog.json"
    bad.write_text("{not json", encoding="utf-8")
    result = subprocess.run([sys.executable, "-I", str(REPO / "docker" / "catalog_rows.py"),
                             str(bad)], capture_output=True, text=True)
    assert result.returncode == 1
    assert result.stdout == ""
    assert "cannot read" in result.stderr


# ------------------------------------------------------------------ MJCF (#42)

MJCF = """\
  - id: arm_mj
    name: Arm (MJCF)
    category: arm
    submodule: arm_fork
    entry: src/arm_fork/mjcf/arm.xml
    licence: MIT
"""


def test_an_xml_entry_is_an_mjcf_one(tmp_path):
    root = make(tmp_path, entries=MJCF)
    (root / "src" / "arm_fork" / "mjcf").mkdir()
    (root / "src" / "arm_fork" / "mjcf" / "arm.xml").write_text("<mujoco/>", encoding="utf-8")
    document = catalog.build(root)
    [entry] = document["entries"]
    assert (entry["format"], entry["args"], entry["mesh_base"]) == ("mjcf", {}, None)
    schema = json.loads((REPO / catalog.SCHEMA_FILE).read_text(encoding="utf-8"))
    jsonschema.validate(document, schema, cls=jsonschema.Draft202012Validator)


@pytest.mark.parametrize("extra", ["    args:\n      dof: \"7\"\n",
                                   "    mesh_base: src/arm_fork/mjcf\n"])
def test_an_mjcf_entry_takes_no_args_or_mesh_base(tmp_path, extra):
    with pytest.raises(catalog.CatalogError, match="an MJCF entry takes no"):
        catalog.build(make(tmp_path, entries=MJCF + extra))


def test_the_schema_and_meshkit_hold_the_same_formats():
    entry = json.loads((REPO / catalog.SCHEMA_FILE).read_text(encoding="utf-8"))["$defs"]["entry"]
    assert set(entry["properties"]["format"]["enum"]) == set(catalog.FORMATS.values())


@pytest.mark.parametrize(("entry", "valid"), [
    ({"entry": "src/x/x.xml", "format": "mjcf"}, True),
    ({"entry": "src/x/x.urdf", "format": "mjcf"}, False),       # not an MJCF file
    ({"entry": "src/x/x.xml", "format": "urdf"}, False),        # each format, its suffix
    ({"entry": "src/x/x.xml", "format": "xacro"}, False),
    ({"entry": "src/x/x.urdf", "format": "xacro"}, False),
    ({"entry": "src/x/x.urdf.xacro", "format": "xacro"}, True),
    ({"entry": "src/x/x.xml", "format": "mjcf", "args": {"a": "1"}}, False),
    ({"entry": "src/x/x.xml", "format": "mjcf", "mesh_base": "src/x"}, False),
])
def test_the_schema_holds_an_mjcf_entry_to_its_shape(entry, valid):
    schema = json.loads((REPO / catalog.SCHEMA_FILE).read_text(encoding="utf-8"))
    document = {"schema_version": catalog.SCHEMA_VERSION, "entries": [{
        "id": "x", "name": "X", "kind": "robot", "category": "arm", "family": "acme",
        "maker": "Acme", "tags": [], "licence": "MIT", "submodule": "x",
        "args": {}, "mesh_base": None, **entry}]}
    errors = list(jsonschema.Draft202012Validator(schema).iter_errors(document))
    assert (not errors) == valid, errors


# ----------------------------------------------------------- joint limits (#146)

LIMITS = "    joint_limits: src/arm_fork/config/joint_limits.yaml\n"


def test_joint_limits_are_in_the_index_only_where_an_entry_names_them(tmp_path):
    entries = (ENTRY.format(id="arm", submodule="arm_fork") + LIMITS
               + ENTRY.format(id="other", submodule="arm_fork"))
    built = catalog.build(make(tmp_path, entries=entries))["entries"]
    assert built[0]["joint_limits"] == "src/arm_fork/config/joint_limits.yaml"
    assert "joint_limits" not in built[1]


def test_check_finds_a_missing_joint_limits_file(tmp_path):
    root = make(tmp_path, entries=ENTRY.format(id="arm", submodule="arm_fork") + LIMITS)
    entry = root / "src/arm_fork/urdf/arm.urdf.xacro"
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.write_text("<robot/>", encoding="utf-8")
    catalog.write(root)
    assert catalog.check(root) == [
        "acme/arm: joint_limits src/arm_fork/config/joint_limits.yaml does not exist"]
    limits = root / "src/arm_fork/config/joint_limits.yaml"
    limits.mkdir(parents=True)
    assert catalog.check(root) == [
        "acme/arm: joint_limits src/arm_fork/config/joint_limits.yaml is not a file"]
    limits.rmdir()
    limits.write_text("joint_limits: {}\n", encoding="utf-8")
    assert catalog.check(root) == []


def test_an_mjcf_entry_takes_no_joint_limits(tmp_path):
    entry = ENTRY.format(id="arm", submodule="arm_fork").replace(
        "urdf/arm.urdf.xacro", "arm.xml") + LIMITS
    with pytest.raises(catalog.CatalogError, match="takes no joint_limits"):
        catalog.build(make(tmp_path, entries=entry))


@pytest.mark.parametrize(("entry", "valid"), [
    ({"joint_limits": "src/x/limits.yaml"}, True),
    ({"joint_limits": "src/x/limits.yml"}, True),
    ({"joint_limits": "src/x/limits.xacro"}, False),
    ({"joint_limits": "src/x/limits.yaml", "entry": "src/x/x.xml", "format": "mjcf"}, False),
])
def test_the_schema_holds_joint_limits_to_a_yaml_file(entry, valid):
    schema = json.loads((REPO / catalog.SCHEMA_FILE).read_text(encoding="utf-8"))
    document = {"schema_version": catalog.SCHEMA_VERSION, "entries": [{
        "id": "x", "name": "X", "kind": "robot", "category": "arm", "family": "acme",
        "maker": "Acme", "tags": [], "licence": "MIT", "submodule": "x",
        "entry": "src/x/x.urdf", "format": "urdf", "args": {}, "mesh_base": None, **entry}]}
    errors = list(jsonschema.Draft202012Validator(schema).iter_errors(document))
    assert (not errors) == valid, errors


# ----------------------------------------------------------- mount frames (#27)

def test_mount_frames_are_built_after_mesh_base(tmp_path):
    arm = ENTRY.format(id="arm", submodule="arm_fork").replace(
        "    category: arm\n", "    category: arm\n    flange_link: tool0\n")
    gripper = GRIPPER.replace("    kind: end_effector\n",
                              "    kind: end_effector\n    mount_link: base\n    tcp_link: tcp\n")
    built = catalog.build(make(tmp_path, entries=arm + gripper))["entries"]
    assert list(built[0])[-2:] == ["mesh_base", "flange_link"]
    assert built[0]["flange_link"] == "tool0"
    assert {k: built[1][k] for k in ("mount_link", "tcp_link")} == {"mount_link": "base",
                                                                     "tcp_link": "tcp"}
    assert "mount_link" not in built[0] and "flange_link" not in built[1]


@pytest.mark.parametrize(("entry", "message"), [
    (GRIPPER.replace("    kind: end_effector\n", "    kind: end_effector\n    flange_link: x\n"),
     "only a robot has a flange_link"),
    (ENTRY.format(id="arm", submodule="arm_fork") + "    mount_link: base\n",
     "only an end_effector or a hand has a mount_link"),
    (ENTRY.format(id="arm", submodule="arm_fork") + "    tcp_link: tcp\n",
     "only an end_effector or a hand has a tcp_link"),
    (GRIPPER + "    tcp_link: tcp\n", "a tcp_link needs the mount_link"),
    (GRIPPER + "    mount_link: ''\n", "mount_link must be a non-empty string"),
    (ENTRY.format(id="arm", submodule="arm_fork") + "    flange_link: [tool0]\n",
     "flange_link must be a non-empty string"),
])
def test_a_mount_frame_out_of_place_is_refused(tmp_path, entry, message):
    with pytest.raises(catalog.CatalogError, match=message):
        catalog.build(make(tmp_path, entries=entry))


def test_an_mjcf_entry_takes_no_mount_frames_yet(tmp_path):
    entry = ENTRY.format(id="arm", submodule="arm_fork").replace(
        "urdf/arm.urdf.xacro", "arm.xml") + "    flange_link: tool0\n"
    with pytest.raises(catalog.CatalogError, match="takes no mount frames"):
        catalog.build(make(tmp_path, entries=entry))


@pytest.mark.parametrize(("entry", "valid"), [
    ({"kind": "robot", "category": "arm", "flange_link": "tool0"}, True),
    ({"kind": "end_effector", "flange_link": "tool0"}, False),
    ({"kind": "end_effector", "mount_link": "base", "tcp_link": "tcp"}, True),
    ({"kind": "hand", "mount_link": "palm"}, True),
    ({"kind": "end_effector", "tcp_link": "tcp"}, False),                # no mount_link
    ({"kind": "robot", "category": "arm", "mount_link": "base"}, False),
    ({"kind": "robot", "category": "arm", "flange_link": ""}, False),
    ({"kind": "robot", "category": "arm", "flange_link": "x",
      "entry": "src/x/x.xml", "format": "mjcf"}, False),
])
def test_the_schema_holds_mount_frames_to_the_kind(entry, valid):
    schema = json.loads((REPO / catalog.SCHEMA_FILE).read_text(encoding="utf-8"))
    document = {"schema_version": catalog.SCHEMA_VERSION, "entries": [{
        "id": "x", "name": "X", "family": "acme", "maker": "Acme", "tags": [],
        "licence": "MIT", "submodule": "x", "entry": "src/x/x.urdf", "format": "urdf",
        "args": {}, "mesh_base": None, **entry}]}
    errors = list(jsonschema.Draft202012Validator(schema).iter_errors(document))
    assert (not errors) == valid, errors


ROBOT = """<robot name="r">
  <link name="base"/><link name="hand"/><link name="tcp"/><link name="other"/>
  <joint name="a" type="fixed"><parent link="base"/><child link="hand"/></joint>
  <joint name="b" type="fixed"><parent link="hand"/><child link="tcp"/></joint>
  <joint name="c" type="fixed"><parent link="base"/><child link="other"/></joint>
</robot>"""


@pytest.mark.parametrize(("frames", "problems"), [
    ({"mount_link": "base", "tcp_link": "tcp"}, []),
    ({"mount_link": "hand", "tcp_link": "tcp"}, []),
    ({"flange_link": "tool0"}, ["x: flange_link 'tool0' is no link of its description"]),
    ({"mount_link": "hand", "tcp_link": "other"},
     ["x: tcp_link 'other' is not below mount_link 'hand'"]),
    ({"mount_link": "hand", "tcp_link": "hand"},                     # the mount itself
     ["x: tcp_link 'hand' is not below mount_link 'hand'"]),
    ({"mount_link": "nope", "tcp_link": "tcp"},
     ["x: mount_link 'nope' is no link of its description"]),
])
def test_frame_problems_reads_the_rendered_description(frames, problems):
    import xml.etree.ElementTree as ET
    assert catalog.frame_problems({"id": "x", **frames}, ET.fromstring(ROBOT)) == problems


def test_a_tcp_on_the_mount_is_refused_even_where_the_graph_loops_back():
    import xml.etree.ElementTree as ET
    looped = ROBOT.replace("</robot>", '  <joint name="d" type="fixed"><parent link="tcp"/>'
                                       '<child link="hand"/></joint>\n</robot>')
    assert catalog.frame_problems({"id": "x", "mount_link": "hand", "tcp_link": "hand"},
                                  ET.fromstring(looped)) == [
        "x: tcp_link 'hand' is not below mount_link 'hand'"]
