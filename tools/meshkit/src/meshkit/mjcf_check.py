"""Validate a catalog model with MuJoCo, for meshkit and the Docker launcher."""

from pathlib import Path


def check(path: Path) -> tuple[list[str], str]:
    import mujoco

    try:
        # Absolute: MuJoCo reads an included file's assets beside it, and that
        # lookup goes wrong when it is given a path relative to elsewhere. Not
        # resolved: a symlinked entry reads its files from where the link is.
        model = mujoco.MjModel.from_xml_path(str(path.absolute()))
    except Exception as exc:  # noqa: BLE001 - MuJoCo raises ValueError, among others
        lines = [line.strip() for line in str(exc).splitlines() if line.strip()]
        return [line.removeprefix("Error: ") for line in lines] or [type(exc).__name__], ""
    bodies = model.nbody - 1        # body 0 is the world
    if not bodies:
        return [f"{path.name} has no body in its world: nothing to import"], ""
    return [], (f"{bodies} bodies, {model.nmesh} meshes, {model.ntex} textures; "
                f"MuJoCo {mujoco.__version__}")
