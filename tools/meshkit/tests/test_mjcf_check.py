"""docker/mjcf_check.py: --check for an MJCF entry, the model loaded by MuJoCo (#42)."""

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

# Only the tests that load a model need MuJoCo (a dev dependency); the script's
# own answers, without one or without an argument, are checked everywhere.
needs_mujoco = pytest.mark.skipif(importlib.util.find_spec("mujoco") is None,
                                  reason="MuJoCo is not installed (uv sync --group dev)")

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "docker" / "mjcf_check.py"

# A tetrahedron: the smallest mesh MuJoCo takes.
TETRA = "v 0 0 0\nv 1 0 0\nv 0 1 0\nv 0 0 1\nf 1 3 2\nf 1 2 4\nf 1 4 3\nf 2 3 4\n"

ARM = """<mujoco model="arm">
  <compiler meshdir="assets"/>
  <asset>
    <mesh file="base.obj"/>
    <mesh name="link" file="link_v2.obj"/>
    <model name="tool" file="tool.xml"/>
  </asset>
  <worldbody>
    <body name="base"><geom type="mesh" mesh="base"/>
      <body name="link"><geom type="mesh" mesh="link"/>
        <attach model="tool" body="tool" prefix="tool_"/>
      </body>
    </body>
  </worldbody>
</mujoco>
"""

TOOL = """<mujoco model="tool">
  <compiler meshdir="assets"/>
  <asset><mesh file="tool.obj"/></asset>
  <worldbody><body name="tool"><geom type="mesh" mesh="tool"/></body></worldbody>
</mujoco>
"""


def write(root: Path, relative: str, text: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def model(tmp_path: Path) -> Path:
    for name in ("base", "link_v2", "tool"):
        write(tmp_path, f"assets/{name}.obj", TETRA)
    write(tmp_path, "tool.xml", TOOL)
    return write(tmp_path, "arm.xml", ARM)


def check(path: Path, **env) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPT), str(path)], capture_output=True,
                          text=True, check=False, env={**os.environ, **env})


@needs_mujoco
def test_a_model_mujoco_loads_passes(model):
    done = check(model)
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith("3 bodies, 3 meshes, 0 textures; MuJoCo ")


@needs_mujoco
@pytest.mark.parametrize(("spoil", "message"), [
    # A mesh of the model, and one of a model it attaches.
    (lambda root: (root / "assets" / "link_v2.obj").unlink(), "link_v2.obj"),
    (lambda root: (root / "assets" / "tool.obj").unlink(), "tool.obj"),
    (lambda root: (root / "tool.xml").unlink(), "tool.xml"),
    # A geom that takes an undefined mesh from its default class.
    (lambda root: write(root, "arm.xml", ARM.replace(
        "<asset>", '<default><default class="v"><geom type="mesh" mesh="nope"/></default>'
        "</default><asset>").replace('<geom type="mesh" mesh="base"/>', '<geom class="v"/>')),
     "nope"),
])
def test_a_model_mujoco_refuses_fails_with_its_reason(model, spoil, message):
    spoil(model.parent)
    done = check(model)
    assert done.returncode == 1
    errors = [line for line in done.stderr.splitlines() if line.startswith("error: ")]
    assert errors and any(message in line for line in errors), done.stderr


@needs_mujoco
def test_a_symlinked_entry_reads_its_files_from_where_the_link_is(model, tmp_path):
    linked = tmp_path / "linked"
    linked.mkdir()
    try:
        (linked / "arm.xml").symlink_to(model)
    except OSError:
        pytest.skip("no symlinks here")
    shutil.copytree(model.parent / "assets", linked / "assets")
    shutil.copy(model.parent / "tool.xml", linked / "tool.xml")
    shutil.rmtree(model.parent / "assets")
    done = check(linked / "arm.xml")
    assert done.returncode == 0, done.stderr


@needs_mujoco
def test_a_model_with_no_body_is_no_robot(tmp_path):
    done = check(write(tmp_path, "keyframes.xml", "<mujoco><worldbody/></mujoco>"))
    assert done.returncode == 1
    assert "error: keyframes.xml has no body in its world: nothing to import" in \
        done.stderr.splitlines()


def test_without_an_argument_it_says_how_to_run_it():
    done = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, text=True,
                          check=False)
    assert done.returncode == 2
    assert "usage: mjcf_check.py model.xml" in done.stderr


def test_without_mujoco_it_says_so_with_its_own_status(model, tmp_path):
    shadow = write(tmp_path / "shadow", "mujoco/__init__.py", "raise ImportError('none')")
    done = check(model, PYTHONPATH=str(shadow.parents[1]))
    assert done.returncode == 3
    assert "error: MuJoCo is not installed here" in done.stderr


@needs_mujoco
def test_the_catalog_mjcf_entries_load_when_cloned():
    import json

    catalog = json.loads((REPO / "catalog.json").read_text(encoding="utf-8"))
    entries = [e for e in catalog["entries"] if e["format"] == "mjcf"]
    assert entries, "the catalog has an MJCF entry"
    cloned = [e for e in entries if (REPO / e["entry"]).is_file()]
    if not cloned:
        pytest.skip("no MJCF entry's submodule is cloned")
    for entry in cloned:
        done = check(REPO / entry["entry"])
        assert done.returncode == 0, (entry["id"], done.stderr)
