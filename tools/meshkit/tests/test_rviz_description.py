"""docker/rviz_description.py: GLBs turned back for RViz from Lyrical on (ros2/rviz#1482)."""

import importlib.util
import math
import random
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "docker" / "rviz_description.py"

_spec = importlib.util.spec_from_file_location("rviz_description", SCRIPT)
rd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rd)

#: RViz's turn on load: Rx(+90 degrees), (x, y, z) -> (x, -z, y).
RVIZ_TURN = [[1.0, 0.0, 0.0], [0.0, 0.0, -1.0], [0.0, 1.0, 0.0]]


def times(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def diag(s):
    return [[s[0], 0, 0], [0, s[1], 0], [0, 0, s[2]]]


def close(a, b, tol=1e-9):
    return all(abs(x - y) < tol for ra, rb in zip(a, b) for x, y in zip(ra, rb))


def floats(text):
    return [float(v) for v in text.split()]


def visual(filename, origin='<origin xyz="0.1 0.2 0.3" rpy="0.4 -0.5 0.6"/>', scale=None):
    scale = f' scale="{scale}"' if scale else ""
    return ET.fromstring(f'<visual>{origin}<geometry><mesh filename="{filename}"{scale}/>'
                         f'</geometry></visual>')


def test_the_turn_is_what_rviz_does():
    assert close(RVIZ_TURN, rd.rpy_matrix(math.pi / 2, 0, 0))
    assert close(times(rd.UNTURN, RVIZ_TURN), diag([1, 1, 1]))


@pytest.mark.parametrize("seed", range(200))
def test_rpy_round_trips(seed):
    rng = random.Random(seed)
    rpy = [rng.uniform(-math.pi, math.pi), rng.uniform(-math.pi / 2, math.pi / 2),
           rng.uniform(-math.pi, math.pi)]
    m = rd.rpy_matrix(*rpy)
    assert close(rd.rpy_matrix(*rd.matrix_rpy(m)), m)


@pytest.mark.parametrize("pitch", [math.pi / 2, -math.pi / 2])
def test_rpy_round_trips_at_gimbal_lock(pitch):
    m = rd.rpy_matrix(0.3, pitch, -1.1)
    assert close(rd.rpy_matrix(*rd.matrix_rpy(m)), m)


@pytest.mark.parametrize("seed", range(50))
def test_rviz_shows_the_mesh_where_the_description_puts_it(seed):
    """What RViz draws from the copy, R' S' Rx(90), is what the description
    means, R S, for any origin and scale."""
    rng = random.Random(seed)
    rpy = [rng.uniform(-3, 3) for _ in range(3)]
    scale = [rng.uniform(0.1, 3) for _ in range(3)]
    v = visual("package://p/m.glb", f'<origin xyz="1 2 3" rpy="{" ".join(map(str, rpy))}"/>',
               " ".join(map(str, scale)))
    assert rd.unturn(v) == 1
    shown = times(times(rd.rpy_matrix(*floats(v.find("origin").get("rpy"))),
                        diag(floats(v.find("geometry/mesh").get("scale")))), RVIZ_TURN)
    assert close(shown, times(rd.rpy_matrix(*rpy), diag(scale)), 1e-9)
    assert v.find("origin").get("xyz") == "1 2 3"


def test_a_visual_without_an_origin_gets_one():
    v = visual("package://p/m.glb", origin="")
    rd.unturn(v)
    origin = v.find("origin")
    assert origin.get("xyz") == "0 0 0"
    assert close([floats(origin.get("rpy"))], [[-math.pi / 2, 0, 0]], 1e-9)
    assert list(v)[0] is origin


@pytest.mark.parametrize("name", ["m.gltf", "m.vrm"])
def test_every_extension_rviz_turns_is_turned_back(name):
    assert rd.unturn(visual(f"package://p/{name}")) == 1


@pytest.mark.parametrize("name", ["m.dae", "m.stl", "m.STL", "m.obj", "m.GLB", "m.glb.dae"])
def test_meshes_rviz_does_not_turn_are_left_alone(name):
    v = visual(f"package://p/{name}", scale="1 2 3")
    before = ET.tostring(v)
    assert rd.unturn(v) == 0
    assert ET.tostring(v) == before


def test_a_uniform_scale_stays_as_it_is():
    v = visual("package://p/m.glb", scale="0.001 0.001 0.001")
    rd.unturn(v)
    assert floats(v.find("geometry/mesh").get("scale")) == [0.001, 0.001, 0.001]


def test_the_script_turns_visuals_and_collisions_and_counts(tmp_path):
    src = tmp_path / "robot.urdf"
    src.write_text(
        '<robot name="r"><link name="a">'
        '<visual><geometry><mesh filename="package://p/a.glb"/></geometry></visual>'
        '<collision><geometry><mesh filename="package://p/a.glb"/></geometry></collision>'
        '</link><link name="b">'
        '<visual><geometry><mesh filename="package://p/b.stl"/></geometry></visual>'
        '<visual><geometry><box size="1 1 1"/></geometry></visual>'
        '</link></robot>', encoding="utf-8")
    out = tmp_path / "robot_rviz.urdf"
    run = subprocess.run([sys.executable, str(SCRIPT), str(src), str(out)],
                         capture_output=True, text=True, check=True)
    assert run.stdout.strip() == "2"
    robot = ET.parse(out).getroot()
    assert len(robot.findall("link/*/origin")) == 2
    assert robot.find("link[@name='b']/visual/origin") is None


def test_the_script_says_when_it_cannot_read(tmp_path):
    run = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path / "nope.urdf"),
                          str(tmp_path / "out.urdf")], capture_output=True, text=True)
    assert run.returncode == 2
    assert "cannot read" in run.stderr
