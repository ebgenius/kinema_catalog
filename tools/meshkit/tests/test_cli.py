"""Bad input to the command line is an error message, never a traceback."""

import pytest

import meshkit._vendor
from meshkit.cli import main


def test_file_outside_the_catalog_is_refused_with_out(tmp_path):
    # --out mirrors paths under the catalog root; this one has none to mirror.
    root = tmp_path / "catalog"
    root.mkdir()
    elsewhere = tmp_path / "elsewhere.dae"
    elsewhere.write_text("", encoding="utf-8")
    with pytest.raises(SystemExit, match="outside it"):
        main(["--root", str(root), "convert", "--file", str(elsewhere),
              "--out", str(tmp_path / "out")])


@pytest.mark.parametrize("size", ["0", "-1", "two"])
def test_batch_size_must_be_at_least_one(size, capsys):
    with pytest.raises(SystemExit) as exit_info:
        main(["convert", "--file", "x.dae", "--batch-size", size])
    assert exit_info.value.code == 2
    assert "--batch-size" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [
    ["convert", "--fork", "arm_fork", "--file", "x.dae"],   # one selection would be dropped
    ["scan", "--json", "--list", "visual"],                  # one format would be ignored
])
def test_options_that_would_silently_lose_each_other_are_refused(argv, capsys):
    with pytest.raises(SystemExit) as exit_info:
        main(argv)
    assert exit_info.value.code == 2
    assert "not allowed with" in capsys.readouterr().err


def test_unreadable_catalog_is_an_error_not_a_skip(tmp_path):
    # Skipped, its robots' rendered references would vanish without a word.
    (tmp_path / "src").mkdir()
    (tmp_path / "catalog.json").write_text('{"schema_version": 2, "entries": [{"id": "fer"}]}',
                                           encoding="utf-8")
    with pytest.raises(SystemExit, match=r"entry 1 is incomplete"):
        main(["--root", str(tmp_path), "scan"])


@pytest.mark.blender
def test_doctor_reports_drift_without_running_the_importer(tmp_path, monkeypatch, capsys):
    # The probe only reports the environment. It has no use for the importer,
    # and must not execute one that doctor is about to report as drifted.
    marker = tmp_path / "importer-ran"
    drifted = tmp_path / "dae.py"
    drifted.write_text(f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\n",
                       encoding="utf-8")
    pinned = meshkit._vendor.FILES[meshkit._vendor.VENDORED_FILE]
    files = {drifted if path == meshkit._vendor.VENDORED_FILE else path: pins
             for path, pins in meshkit._vendor.FILES.items()}
    assert files[drifted] == pinned
    monkeypatch.setattr(meshkit._vendor, "FILES", files)
    monkeypatch.setattr(meshkit._vendor, "VENDORED_FILE", drifted)

    assert main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert "DIFFERS from the pinned copy" in out and "NOT ready" in out
    assert not marker.exists()


@pytest.mark.parametrize("angle", ["0", "180", "-5", "flat"])
def test_smooth_angle_must_be_a_real_angle(angle, capsys):
    with pytest.raises(SystemExit) as exit_info:
        main(["convert", "--file", "x.stl", "--smooth-angle", angle])
    assert exit_info.value.code == 2
    assert "--smooth-angle" in capsys.readouterr().err


def test_convert_refuses_a_format_it_does_not_take(tmp_path):
    root = tmp_path / "catalog"
    (root / "src").mkdir(parents=True)
    (root / "catalog").mkdir()
    ply = root / "src" / "part.ply"
    ply.write_text("", encoding="utf-8")
    with pytest.raises(SystemExit, match="convert takes .dae, .stl, .obj files, not"):
        main(["--root", str(root), "convert", "--file", str(ply)])
