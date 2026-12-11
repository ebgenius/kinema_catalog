"""GLB triangle primitives over 65,535 faces, split into primitives under it (#68).

RViz on Jazzy up to 14.1.24 (and Kilted up to 15.0.16) crashes on a mesh
primitive with more than 65,535 faces and fewer than 65,536 vertices: it
gives such a mesh 16-bit indices, and counted faces with a 16-bit integer too,
so past 65,535 the count wraps and the loop that fills the buffer writes past
its end (ros2/rviz#1914). Its Assimp loader reads ``.glb``, so a GLB must not
carry such a primitive.

``split_primitives`` cuts each triangle primitive over ``LIMIT`` faces into consecutive
runs of at most ``LIMIT`` faces, in the order they are stored, each its own
primitive of the same mesh with the same material and only the vertices its
faces use. No triangle is added, dropped or moved, and every vertex keeps its
attributes, normals included, so the mesh looks and shades as before: the
checks that hold a GLB to its source (``glb_geometry``'s digest is over the
triangles as a set, and ``smoothing_error`` joins a mesh's primitives) read it
the same. The buffer is rewritten with only what is still used.

Standard glTF 2.0, as Blender writes it: triangle lists, no sparse accessors or
morph targets on a primitive to split, and no extension that can point at
buffer data (``SAFE_EXTENSIONS``). Anything else is refused, not split, and
the gate fails it.
"""

from __future__ import annotations

import json
import os
import struct
import tempfile
from pathlib import Path

import numpy as np

#: The most faces a triangle primitive may have: RViz's 16-bit face counter.
LIMIT = 65535
#: glTF's triangle modes: a list, a strip and a fan.
TRIANGLES, STRIP, FAN = 4, 5, 6
#: Extensions that never point at an accessor or buffer view: the materials' and
#: texture transforms. Any other (instancing, compression, ...) may, and the
#: repack, which keeps only what it knows is used, would drop or misnumber it.
SAFE_EXTENSIONS = ("KHR_materials_", "KHR_texture_transform")

_DTYPE = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16,
          5125: np.uint32, 5126: np.float32}
_WIDTH = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT2": 4, "MAT3": 9, "MAT4": 16}
_ARRAY_BUFFER, _ELEMENT_ARRAY_BUFFER = 34962, 34963


class SplitError(ValueError):
    """A GLB this cannot read or split."""


def _read(path: Path) -> tuple[dict, bytes]:
    data = path.read_bytes()
    if len(data) < 20:
        raise SplitError(f"{path.name} is too short to be a binary glTF")
    magic, version, _ = struct.unpack_from("<4sII", data, 0)
    if magic != b"glTF" or version != 2:
        raise SplitError(f"{path.name} is not a binary glTF 2.0")
    offset, document, binary = 12, None, b""
    while offset + 8 <= len(data):
        length, kind = struct.unpack_from("<I4s", data, offset)
        chunk = data[offset + 8:offset + 8 + length]
        if kind == b"JSON":
            document = json.loads(chunk)
        elif kind == b"BIN\0":
            binary = chunk
        offset += 8 + length
    if document is None:
        raise SplitError(f"{path.name} has no JSON chunk")
    return document, binary


def _faces(document: dict, primitive: dict) -> int:
    """A triangle primitive's faces: a third of a list's indices, two fewer than a
    strip's or fan's."""
    if "indices" in primitive:
        count = document["accessors"][primitive["indices"]]["count"]
    else:
        count = document["accessors"][primitive["attributes"]["POSITION"]]["count"]
    if primitive.get("mode", TRIANGLES) == TRIANGLES:
        return count // 3
    return max(count - 2, 0)


def _triangle_primitives(document: dict):
    for mesh in document.get("meshes", []):
        for primitive in mesh.get("primitives", []):
            if primitive.get("mode", TRIANGLES) in (TRIANGLES, STRIP, FAN):
                yield primitive


def largest_primitive(path: Path) -> int:
    """The most faces in any triangle primitive -- list, strip or fan -- of the GLB."""
    document, _ = _read(path)
    return max((_faces(document, p) for p in _triangle_primitives(document)), default=0)


def primitive_problem(path: Path) -> str | None:
    """Why the GLB at ``path`` would crash RViz on Jazzy before 14.1.25, or None: the
    rule the gate and ``verify`` hold every GLB to."""
    try:
        largest = largest_primitive(path)
    except (SplitError, OSError, KeyError, TypeError, ValueError) as exc:
        return f"primitives: could not count their faces: {type(exc).__name__}: {exc}"
    if largest > LIMIT:
        return (f"primitives: one has {largest:,} faces, over the {LIMIT:,} at which RViz on "
                f"Jazzy before 14.1.25 crashes (ros2/rviz#1914); convert splits them")
    return None


def _accessor_array(document: dict, binary: bytes, index: int) -> np.ndarray:
    accessor = document["accessors"][index]
    if "sparse" in accessor:
        raise SplitError(f"accessor {index} is sparse")
    dtype = np.dtype(_DTYPE[accessor["componentType"]]).newbyteorder("<")
    width, count = _WIDTH[accessor["type"]], accessor["count"]
    if "bufferView" not in accessor:
        return np.zeros((count, width), dtype=dtype)
    view = document["bufferViews"][accessor["bufferView"]]
    start = view.get("byteOffset", 0) + accessor.get("byteOffset", 0)
    element = dtype.itemsize * width
    stride = view.get("byteStride") or element
    raw = np.frombuffer(binary, dtype=np.uint8, count=stride * (count - 1) + element
                        if count else 0, offset=start)
    rows = np.lib.stride_tricks.as_strided(raw, shape=(count, element), strides=(stride, 1))
    return np.ascontiguousarray(rows).view(dtype).reshape(count, width)


def _new_accessor(document: dict, chunks: list[bytes], like: dict, array: np.ndarray,
                  target: int, bounds: bool) -> int:
    data = np.ascontiguousarray(array).tobytes()
    chunks.append(data)
    document["bufferViews"].append({"buffer": 0, "byteLength": len(data), "target": target,
                                    "_chunk": len(chunks) - 1})
    accessor = {key: like[key] for key in ("componentType", "type", "normalized") if key in like}
    accessor.update(bufferView=len(document["bufferViews"]) - 1, count=int(len(array)))
    if bounds:
        accessor["min"] = [v.item() for v in array.min(axis=0)]
        accessor["max"] = [v.item() for v in array.max(axis=0)]
    document["accessors"].append(accessor)
    return len(document["accessors"]) - 1


def _split_primitive(document: dict, binary: bytes, chunks: list[bytes],
                     primitive: dict) -> list[dict]:
    if primitive.get("targets"):
        raise SplitError("a primitive with morph targets")
    attributes = {name: _accessor_array(document, binary, index)
                  for name, index in primitive["attributes"].items()}
    if "indices" in primitive:
        indices = _accessor_array(document, binary, primitive["indices"]).reshape(-1)
    else:
        indices = np.arange(len(attributes["POSITION"]), dtype=np.uint32)
    triangles = indices[:len(indices) // 3 * 3].astype(np.int64).reshape(-1, 3)
    pieces = []
    for start in range(0, len(triangles), LIMIT):
        run = triangles[start:start + LIMIT]
        used, local = np.unique(run.reshape(-1), return_inverse=True)
        piece = {key: value for key, value in primitive.items()
                 if key not in ("attributes", "indices")}
        piece["attributes"] = {
            name: _new_accessor(document, chunks,
                                document["accessors"][primitive["attributes"][name]],
                                values[used], _ARRAY_BUFFER, name == "POSITION")
            for name, values in attributes.items()}
        kind = np.uint16 if len(used) <= 65535 else np.uint32
        piece["indices"] = _new_accessor(
            document, chunks, {"componentType": 5123 if kind is np.uint16 else 5125,
                               "type": "SCALAR"},
            local.astype(kind).reshape(-1, 1), _ELEMENT_ARRAY_BUFFER, False)
        pieces.append(piece)
    return pieces


def _used_accessors(document: dict) -> set[int]:
    used = set()
    for mesh in document.get("meshes", []):
        for primitive in mesh.get("primitives", []):
            used.update(primitive.get("attributes", {}).values())
            if "indices" in primitive:
                used.add(primitive["indices"])
            for target in primitive.get("targets", []):
                used.update(target.values())
    for skin in document.get("skins", []):
        if "inverseBindMatrices" in skin:
            used.add(skin["inverseBindMatrices"])
    for animation in document.get("animations", []):
        for sampler in animation.get("samplers", []):
            used.update((sampler["input"], sampler["output"]))
    return used


def _remap_accessors(document: dict, new_index: dict[int, int]) -> None:
    for mesh in document.get("meshes", []):
        for primitive in mesh.get("primitives", []):
            primitive["attributes"] = {k: new_index[v] for k, v in primitive["attributes"].items()}
            if "indices" in primitive:
                primitive["indices"] = new_index[primitive["indices"]]
            if "targets" in primitive:
                primitive["targets"] = [{k: new_index[v] for k, v in t.items()}
                                        for t in primitive["targets"]]
    for skin in document.get("skins", []):
        if "inverseBindMatrices" in skin:
            skin["inverseBindMatrices"] = new_index[skin["inverseBindMatrices"]]
    for animation in document.get("animations", []):
        for sampler in animation.get("samplers", []):
            sampler["input"] = new_index[sampler["input"]]
            sampler["output"] = new_index[sampler["output"]]


def _repack(document: dict, binary: bytes, chunks: list[bytes]) -> bytes:
    """Drop accessors and buffer views nothing uses; one buffer holding the rest."""
    used = sorted(_used_accessors(document))
    new_index = {old: new for new, old in enumerate(used)}
    document["accessors"] = [document["accessors"][i] for i in used]
    _remap_accessors(document, new_index)

    views_used = sorted({a["bufferView"] for a in document["accessors"] if "bufferView" in a}
                        | {a["sparse"][part]["bufferView"] for a in document["accessors"]
                           if "sparse" in a for part in ("indices", "values")}
                        | {i["bufferView"] for i in document.get("images", [])
                           if "bufferView" in i})
    out = bytearray()
    new_view = {}
    views = []
    for old in views_used:
        view = dict(document["bufferViews"][old])
        if "_chunk" in view:
            data = chunks[view.pop("_chunk")]
        else:
            start = view.get("byteOffset", 0)
            data = binary[start:start + view["byteLength"]]
        out += b"\0" * (-len(out) % 4)
        view.update(buffer=0, byteOffset=len(out), byteLength=len(data))
        out += data
        new_view[old] = len(views)
        views.append(view)
    document["bufferViews"] = views
    for accessor in document["accessors"]:
        if "bufferView" in accessor:
            accessor["bufferView"] = new_view[accessor["bufferView"]]
        for part in ("indices", "values"):
            if part in accessor.get("sparse", {}):
                sparse = accessor["sparse"][part]
                sparse["bufferView"] = new_view[sparse["bufferView"]]
    for image in document.get("images", []):
        if "bufferView" in image:
            image["bufferView"] = new_view[image["bufferView"]]
    out += b"\0" * (-len(out) % 4)
    document["buffers"] = [{"byteLength": len(out)}]
    return bytes(out)


def _write(path: Path, document: dict, binary: bytes) -> None:
    text = json.dumps(document, separators=(",", ":")).encode("utf-8")
    text += b" " * (-len(text) % 4)
    body = struct.pack("<I4s", len(text), b"JSON") + text
    if binary:
        body += struct.pack("<I4s", len(binary), b"BIN\0") + binary
    data = struct.pack("<4sII", b"glTF", 2, 12 + len(body)) + body
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def split_primitives(path: Path) -> int:
    """Split each triangle primitive of the GLB at ``path`` over ``LIMIT`` faces, in
    place. Returns how many it split; a GLB with none is left untouched."""
    document, binary = _read(path)
    oversized = [p for p in _triangle_primitives(document) if _faces(document, p) > LIMIT]
    if not oversized:
        return 0
    unknown = sorted(e for e in document.get("extensionsUsed", [])
                     if not e.startswith(SAFE_EXTENSIONS))
    if unknown:
        raise SplitError(f"{path.name} uses {', '.join(unknown)}, which may point at buffer "
                         f"data the repack would lose")
    if any(p.get("mode", TRIANGLES) != TRIANGLES for p in oversized):
        raise SplitError(f"{path.name} has a triangle strip or fan over {LIMIT:,} faces")
    if len(document.get("buffers", [])) > 1 or any(
            "uri" in b for b in document.get("buffers", [])):
        raise SplitError(f"{path.name} has a buffer outside the file")
    chunks: list[bytes] = []
    count = 0
    for mesh in document.get("meshes", []):
        primitives = []
        for primitive in mesh.get("primitives", []):
            if any(primitive is p for p in oversized):
                primitives += _split_primitive(document, binary, chunks, primitive)
                count += 1
            else:
                primitives.append(primitive)
        mesh["primitives"] = primitives
    if count:
        _write(path, document, _repack(document, binary, chunks))
    return count
