"""docker/mjcf_check.py: --check for an MJCF entry, the model read whole (#42)."""

import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "docker" / "mjcf_check.py"

ARM = """<mujoco model="arm">
  <compiler meshdir="assets"/>
  <default><geom mesh="only_in_a_default"/></default>
  <asset>
    <mesh file="base.obj"/>
    <mesh name="link" file="link_v2.stl"/>
    <texture name="skin" type="2d" file="skin.png"/>
  </asset>
  <worldbody>
    <body name="base"><geom type="mesh" mesh="base"/>
      <body name="link"><geom type="mesh" mesh="link"/></body>
    </body>
  </worldbody>
  <include file="parts/tool.xml"/>
</mujoco>
"""

TOOL = """<mujoco>
  <asset><mesh name="tool" file="../tool_meshes/tool.stl"/></asset>
  <worldbody><body name="tool"><geom type="mesh" mesh="tool"/></body></worldbody>
</mujoco>
"""


def write(root: Path, relative: str, text: str = "x") -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def model(tmp_path: Path) -> Path:
    # No texturedir: a texture is read from the model's folder, not meshdir.
    for name in ("assets/base.obj", "assets/link_v2.stl", "skin.png",
                 "tool_meshes/tool.stl"):
        write(tmp_path, name)
    write(tmp_path, "parts/tool.xml", TOOL)
    return write(tmp_path, "arm.xml", ARM)


def check(path: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPT), str(path)], capture_output=True,
                          text=True, check=False)


def test_a_model_that_reads_whole_passes(model):
    # A mesh named in a <default> class and never used is not a problem; an
    # included file's asset may be named from that file's own folder.
    done = check(model)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "3 bodies, 4 asset files"


@pytest.mark.parametrize(("spoil", "message"), [
    (lambda root: (root / "assets" / "link_v2.stl").unlink(),
     'error: <mesh file="link_v2.stl"> is not there: assets/link_v2.stl'),
    (lambda root: (root / "parts" / "tool.xml").unlink(),
     "error: arm.xml includes parts/tool.xml, which is not there"),
    (lambda root: write(root, "arm.xml", ARM.replace('mesh="link"/>', 'mesh="lnk"/>')),
     "error: a geom names mesh 'lnk', which the model does not define"),
    (lambda root: write(root, "arm.xml", '<mujoco><worldbody/></mujoco>'),
     "error: arm.xml has no body in its world: nothing to import"),
    (lambda root: write(root, "arm.xml", '<robot name="arm"/>'),
     "error: arm.xml is not an MJCF model: its root is <robot>"),
])
def test_a_model_that_does_not_read_whole_fails_with_its_reason(model, spoil, message):
    spoil(model.parent)
    done = check(model)
    assert done.returncode == 1
    assert message in done.stderr.splitlines()


def test_the_catalog_mjcf_entry_reads_whole_when_cloned():
    entry = REPO / "src" / "mujoco_menagerie" / "universal_robots_ur5e" / "ur5e.xml"
    if not entry.is_file():
        pytest.skip("mujoco_menagerie is not cloned")
    done = check(entry)
    assert done.returncode == 0, done.stderr
