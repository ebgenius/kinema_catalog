# meshkit

Convert the catalog's visual meshes (`.dae`, `.stl` and `.obj`) to glTF binary (`.glb`),
through the Blender installed on your machine, and refuse to write any file that doesn't
measure the same as its source.

A `.dae` converts through **kinema's own COLLADA importer**, so a GLB made here is the
robot kinema shows, placed and coloured as the file has it (an instance whose
material fails to bind comes in without it; see *Lost placement* below). Every mesh,
whatever its format, is then welded and **smoothed by angle**, the rule Kinema applies on
import: CAD exports mostly come faceted, `.dae` files included. A `.dae` whose shading
is meant can keep its own normals (`--keep-dae-normals`). Every GLB is checked several
ways before it leaves staging.

It also builds the catalog's index, `catalog.json`, from `catalog/*.yaml` (see
[`catalog/README.md`](../../catalog/README.md)).

```
uv run meshkit doctor                          # find Blender, check the importer
uv run meshkit index                           # rebuild catalog.json from catalog/*.yaml
uv run meshkit scan                            # which .dae files are visual meshes
uv run meshkit upstream                        # how far each fork is behind upstream
uv run meshkit audit                           # measure and score every robot, ours and candidates
uv run meshkit convert --fork franka_description
uv run meshkit wire --fork franka_description    # point the descriptions at the GLBs
uv run meshkit edit path/to/link.glb             # colour a GLB; put back only if it verifies
uv run meshkit verify --fork franka_description  # GLBs coloured by hand, against what meshkit wrote
uv run meshkit build kuka                        # a family as a release zip: dist/kuka-glb.zip
uv run meshkit build --blend abb                 # the same robots rigged for Blender: dist/abb-blend.zip
```

Run these from `tools/meshkit`. `uv` looks for the project in the current directory
and the ones above it, never below, so from the catalog root it finds no `meshkit` and
fails with `program not found`. From anywhere else in the checkout, name the project:

```
uv run --project tools/meshkit meshkit doctor  # from the catalog root
```

`uv` creates the environment on first use. The catalog itself is found by walking up
from the current directory, or given with `--root`.

## Blender

meshkit needs **Blender 5.2 or newer**, the same minimum as kinema. It doesn't ship a
`bpy` wheel. It runs your installed Blender headless
(`--background --factory-startup`), and looks for it in this order:

1. **`KINEMA_BLENDER`**, the path to the executable. When it's set, meshkit uses it
   and nothing else: if it's wrong, you get an error, not a silent fallback to some
   other Blender.
2. `blender` on `PATH`.
3. A [Blender Launcher](https://github.com/Victor-IX/Blender-Launcher-V2) library at
   `~/blender/blender_releases/{stable,lts}/*/`.
4. The usual system install locations.

```powershell
$env:KINEMA_BLENDER = "C:\path\to\blender.exe"   # PowerShell
```
```bash
export KINEMA_BLENDER=/path/to/blender           # bash
```

`meshkit doctor` shows which Blender it found and how. Blender 5 has no built-in
COLLADA importer any more. The job loads pycollada from meshkit's own environment
(pinned by `uv.lock`), so it doesn't matter whether kinema is installed in that
Blender.

## scan

A mesh's role comes from where it's **referenced**, not where it sits on disk. Only a
third of the catalog's `.dae` files live under a `visual/` directory. Two passes:

- **Static:** `<visual>`/`<collision>` blocks in URDF and xacro, plus mesh paths in
  YAML (Universal Robots). xacro variables become wildcards. A reference that is
  nothing but variables is reported as unresolved and never allowed to claim files.
- **Rendered:** every entry in `catalog.json` is evaluated with xacrodoc, the
  engine kinema uses, and gives exact references. An MJCF entry is read as MuJoCo
  reads it (below).

### MJCF

MJCF is read only in the forks the catalog takes MJCF entries from; today that is
`mujoco_menagerie`. There, MuJoCo itself reads every `<mujoco>` model as an `MjSpec`.
It parses the model, so default classes, includes, attached models and compiler
settings are MuJoCo's own. It doesn't compile it, so a missing mesh is reported rather
than refused. A file that another model includes or attaches is read through that
model, not on its own: alone, it lacks the classes it is written against.

Like every reference, a missing mesh is reported only for the formats the scan covers:
plain `meshkit scan` covers `.dae`, so an MJCF fork's `.stl` and `.obj` meshes, missing
or not, show only with `--all-formats`. `convert` always takes all three.

MJCF has no `<visual>`, so a geom's role comes from its `group`, with its default class
applied:

| geom | role |
|---|---|
| group 3, 4 or 5 | collision |
| any other group | visual |
| `contype` or `conaffinity` not 0 | collision too |

Groups 3 to 5 are MuJoCo Menagerie's convention for collision geometry, and the rule
Kinema's MJCF reader draws by. A mesh a geom only fits a primitive to, or that no geom
uses, is still loaded by MuJoCo: it is *other*. A mesh's file is its compiler's
`meshdir` (or `assetdir`) under its model's folder, an attached model's being its own.

MJCF files in a fork the catalog reads as URDF (`unitree_ros`, `doosan-robot2`) are left
out: they are simulation material, often with every geom in group 0, and would turn
collision meshes visual.

A relative path in a URDF or xacro, with no `package://` or `$(find)`, is read from a
folder, each leading `../` climbing one, and a path with no `../` is tried from the
package's root too. That folder is the one the launcher rewrites it against:

- in a rendered robot, the entry's `mesh_base` in the catalog, else its entry
  point's folder, whichever file declared the path;
- statically, the folder of the file that names it.

Unitree's `a2` and `as2` name their meshes `../meshes/…` from `urdf/` (#76). A
YAML reference with a `package:` key resolves from that package, and an absolute
path is never read relative to anything.

```
uv run meshkit scan                       # table per fork
uv run meshkit scan --unresolved          # plus every reference it could not pin down
uv run meshkit scan --fork abb_ros2 --list visual
uv run meshkit scan --json
uv run meshkit scan --all-formats --fork mujoco_menagerie   # .stl and .obj too, as convert takes
```

Unresolved references are mostly upstream problems worth fixing in the fork: a mesh
that doesn't exist, a package the catalog doesn't carry, or a checked-in URDF with
absolute paths from someone's workspace.

## upstream

How far each fork is behind the repository it was forked from, on the branch
`.gitmodules` says the catalog tracks. That is not always upstream's default branch:
xArm's is `humble`, Clearpath's `jazzy`. It reports, and never syncs, merges or
pushes.

```
uv run meshkit upstream                         # Markdown on stdout
uv run meshkit upstream --fork unitree_ros      # one fork (repeatable)
uv run meshkit upstream --previous last.md --markdown report.md --json report.json
```

Per fork it compares three commits through the GitHub API: the pin this repository
records, the fork's branch, and upstream's branch. From those it suggests:

| Action | When |
| --- | --- |
| sync | the fork's branch is behind and has no commits of its own: `gh repo sync` |
| bump | the pin is behind: update the submodule in a pull request, then `--check` |
| reconvert | upstream changed meshes |
| recolour | upstream changed the source of a GLB you coloured, which `convert` keeps as it is (see *Colouring a GLB*) |
| review | the fork has its own commits and is behind, so it needs a merge; the pin has commits the fork's branch no longer has, which a bump would drop; upstream added robot files (`.urdf`, `.urdf.xacro`); or upstream was archived, renamed or moved, or changed its licence, or names a licence the catalog's entries do not; or either side lacks the branch, or the two share no history |
| fork | a repository new in one of the lists below: a candidate for the next audit |

Changed files are sorted into **description** (URDF, xacro, SRDF, SDF),
**meshes** and **config** (YAML under `config/`, or named for limits). GitHub lists
at most 300 files per comparison, and the report says when it has hit that limit.
The Markdown names up to 25 files per kind and 50 new candidates per list, counting
the rest; the JSON has them all. An issue holds at most 65,536 characters, so a
report that would not fit drops the file names, then the candidates' names. The
state is never cut.

The lists are awesome-robot-descriptions, robot_descriptions.py's repositories, and
fiveages-sim/robot_descriptions (its README's robots, and its submodules). The report
names what each gained since the previous report and that the catalog doesn't carry.
The first run has nothing to compare with, so it records a baseline.

The Markdown ends with the run's state in an HTML comment. Passing that report back as
`--previous` is all a later run needs, and is how the weekly workflow works
(`.github/workflows/upstream.yml`): it reads the open issue labelled `upstream-report`,
runs this, and writes the issue back. The JSON report carries the same state; the
workflow keeps it for 90 days as the run's `upstream-report` artifact, and passes the
run's address as `--json-url`, so the issue links to it wherever it leaves names out.

A token comes from `GITHUB_TOKEN` or `GH_TOKEN`, else from `gh auth token`.

## audit

Every robot the catalog has, and every robot it could have, measured the same way and
scored out of 100: what step 5 forks from. It writes `audit/audit.md` and
`audit/audit.json` at the catalog root, which are committed. They are refreshed by hand
with a full run at the end of each plan step, in a PR of their own: a PR that adds
entries doesn't refresh them, since a full run fetches every candidate.

```
uv run meshkit audit                            # the forks and every candidate
uv run meshkit audit --forks-only --markdown f.md --json f.json   # the catalog's own entries, no cloning
uv run meshkit audit --only unitreerobotics/unitree_mujoco --markdown u.md --json u.json
uv run meshkit audit --no-fetch                 # measure the clones as they are
uv run meshkit audit --repo kuka-ros/kuka_robot_descriptions --markdown k.md --json k.json
```

**A narrowed run** (`--forks-only`, `--only` or `--repo`) measures only part of what the
committed report covers, so it needs `--markdown` and `--json`, and is refused without
them: written over `audit/audit.md`, it would replace every other row with its few. A
PR that adds entries can check them with `--forks-only` this way, into files it doesn't
commit.

**`--repo`** scores a repository the lists don't name, before choosing it as a source:
an `owner/name` or a GitHub URL, repeatable. It is measured like any candidate, its
source shown as `--repo`. One already in the audit as a whole repository (a fork, by its
own name or its upstream's, or a candidate a list names) is marked, not added twice. A
repository the lists name only by folder (fiveages' README rows) gets a whole-repository
row beside those folder rows. `--repo` audits only what it and `--only` name. What it
doesn't measure still supplies packages, as with `--only`. A name GitHub doesn't know
is refused. A candidate list that can't be read stops a full audit, but
not a `--repo` one: the report names the list, whose candidates then supply no packages.

**What is audited.** Every entry in `catalog.json`, rendered with its own arguments;
every other robot in the catalog's forks, a candidate still (a file an entry includes,
as a wrapper under `descriptions/` includes its fork's, is that entry's robot); and every
repository the upstream report's lists name that the catalog doesn't carry (fiveages'
README rows are folders of its one repository). A fork's other robots are measured
from the submodule as pinned, shown as the fork's repository marked *(the catalog's
fork)*: a list that names a forked repository adds its name to that row's sources rather
than cloning it again. They are candidates, so `--forks-only` leaves them out; `--only <fork>` takes
both the fork's entries and its other robots. Every other candidate is shallow-cloned
into a cache outside the repository: `~/.cache/kinema_catalog/audit` (under
`$XDG_CACHE_HOME` if set), or `--cache`. Not `%LOCALAPPDATA%`, which a packaged Windows
app has redirected to a folder of its own. The first run clones about
10 GB; later runs fetch only what changed. Git LFS files are not fetched, and are
reported as such.

**A robot** is a `.urdf`, a `.xacro` whose `<robot>` does more than define macros (and
isn't an SRDF, MoveIt's `<robot>` of groups and collision pairs), or
an MJCF `.xml` with a body of its own (a `scene.xml` that only includes the robot isn't
a second one). A candidate is one row per robot file, evaluated with its default
arguments. The catalog is one row per entry, evaluated with the entry's own arguments,
so two entries rendering one xacro differently are two rows. xacro is evaluated with
xacrodoc, as Kinema does, using the ROS packages of every repository audited. With
`--only`, that is the repositories named, every fork, and every candidate clone
already in the cache: one not yet cloned is not fetched for a narrowed run, so after
a full run the two resolve alike, and before one they may not. Any `--only` name that
matches nothing is refused before anything is written. An MJCF's `<default>` classes are applied, and an
include it lacks is an error. SDF is counted, not measured.

| Part | Points | Full marks when |
| --- | --: | --- |
| licence | 15 | a licence is named (the catalog's for an entry; for a candidate GitHub's, or where GitHub names none, the `<license>` tags of the robot's `package.xml`, joined with AND, each name whole and at most ten, then a count of the rest) and a licence text is beside the robot or above it in its repository: `LICENSE`, `LICENCE` or `COPYING` (also `LICENSE-MIT` and the like), or a REUSE `LICENSES/` folder with a file in it; half for one of the two. The text's presence is checked, not what it says |
| alive | 10 | upstream committed to in the last year; half within three; none when archived |
| flattens | 20 | the xacro evaluates, or the MJCF parses, and every visual mesh exists and can be read (one left in Git LFS cannot). Without this, the parts below score nothing |
| limits | 15 | revolute and prismatic joints have position and velocity limits (MJCF: position only; continuous joints need none) |
| inertia | 10 | every link with geometry has a mass (MJCF: every body with geometry or a joint has an inertial, or geoms to derive one from; a bare frame is not asked) |
| look | 20 | half for visual meshes with authored normals, half for materials: a mesh's own count whole, a whole-part colour in the description half |
| weight | 10 | visual meshes under 200,000 triangles and 50 MB; none from 2,000,000 or 500 MB. Triangles are counted as drawn, once per visual that uses a mesh; megabytes as downloaded, once per file |

The weights are `WEIGHTS` in `audit.py`. Meshes are read from their own structure, not
loaded, and streamed rather than held whole: STL has no normals or materials, a DAE's
polygons count one triangle each, and a `.gltf` weighs what its buffers do too (a
buffer several meshes share, once).

The audit resets, replaces or deletes only what it made, and marks what it makes:
`.git/meshkit-audit` in a clone, `meshkit-audit` in the staging folder a clone is made
in before it is moved into place. Anything unmarked at a clone's place is refused and
left as it is, a clone of the same repository included, since it may be someone's
checkout with changes in it; `--no-fetch` measures such a clone without touching it.
`--no-fetch` refuses a clone with nothing checked out though its commit has files,
whoever made it: that is what a checkout Windows refused leaves (a file name with `:` in
it), and measured, it would pass for a repository with no robot. One missing only a few files, a path too long, is
measured as it stands.
A run removes its own staging folder however it fails. One is left only by a run that
was killed, and is cleared once its mark is older than the clone time limit (30
minutes) plus ten: a younger one may be another audit's, sharing the cache, still
cloning. Two audits that clone the same repository at once both succeed; the first to
finish puts its clone in place, and the other uses it.

**Not measured:** whether Kinema imports the robot, and whether two sources of the same
robot have the same kinematics. Those are checked by hand in step 5, for the robots the
audit puts forward.

Each repository is measured in a subprocess with a time limit (`--timeout`, default 20
minutes), so one that hangs xacro or holds a pathological mesh costs only its own rows.

## convert

```
uv run meshkit convert --fork franka_description            # next to each .dae
uv run meshkit convert --fork franka_description --out ../../out/try   # a mirror, for review
uv run meshkit convert --file path/to/one.dae --force
uv run meshkit convert --file path/to/link.stl --smooth-angle 20
uv run meshkit convert --fork mujoco_menagerie --out ../../out/try   # an MJCF fork's visuals
```

An MJCF fork's GLBs come out uncoloured for now. Menagerie's OBJs name an `mtllib` but
ship no `.mtl`: their colours are the MJCF's materials (`<geom material="black">`), which
`wire` will have to carry over when it takes MJCF entries.

Each `.glb` is written next to its source mesh in the fork, or with `--out`, at the same
place under that mirror. The source is never modified or
deleted, and existing `.glb` files are skipped unless you pass `--force` -- but never one
you coloured, `--force` or not (see *Colouring a GLB*). Every GLB written is recorded in
a `meshkit.lock.json`: its fork's, as *Colouring a GLB* says where. Pointing the
descriptions at the new files is a separate step, `wire` (below), reviewed as its own PR
in each fork.
A JSON report (default `out/meshkit/convert-<time>.json`) records the Blender version,
the importer, every measurement and every problem. Blender's log for each batch sits
next to it. If Blender is still on a batch after an hour, it is stopped, and the meshes
it hadn't finished are reported as failed.

### The gate

A GLB is promoted out of staging only if every check below passes: seven for a smoothed
`.dae`, six for one kept with `--keep-dae-normals`, which is not welded:

| check | compares | catches |
|---|---|---|
| round trip | kinema's import of the `.dae`, after the weld, against Blender's re-import of the `.glb`: triangles (exact), area, centroid, bounds | lost node transforms, units, axis rotations, dropped primitives |
| trimesh | the `.glb` read by trimesh, no Blender, against kinema's import after the weld: triangles, area, centroid, bounds | an exporter bug that Blender's own importer would mirror, and a GLB that is not Z-up -- unless the turn leaves the mesh's centroid and bounds where they were, as for a part symmetric about X |
| count | the raw `.dae` read by pycollada against kinema's import, before the weld: triangles, counted as Blender keeps them | geometry the import loses or invents, which every other check inherits |
| placement | the raw `.dae` read by pycollada, placed as RViz and Gazebo place it (its `<unit>` and nodes, no turn for its `<up_axis>`), against kinema's import: bounds, and the centroid within the larger of `--tolerance-position` and 1e-3 of the diagonal | an import that turned or moved the file, which every other check inherits -- unless the turn maps both the bounds and the centroid onto themselves |
| textures | each step against the one before: the image files the `.dae`'s placed materials take their diffuse from, resolved as kinema's importer resolves them, against kinema's import (both before the weld); the welded mesh against the `.glb` and Blender's reading of it back, by the number of images and of materials with one (materials that keep a face only, as the exporter writes no other); and each welded material's image file, by the material's name, against the image the `.glb` gives that material, by its bytes (PNG and JPEG, which the exporter embeds as they are) | a texture lost or swapped anywhere on the way, leaving the part grey or wrong |
| weld | kinema's import before the weld against after: triangles (less those the weld dropped as doubled or collapsed), bounds (of the faces with area, if one collapsed: it can reach past the surface), and area and centroid unless a doubled face was dropped, whose copy takes its area with it | a weld that moved or lost geometry |
| shading | the `.glb`'s corner normals against what smoothing by angle makes of its own triangles, as for an STL (below) | normals averaged across sharp edges, and smoothing lost |

With `--keep-dae-normals` there is no weld, and the shading check is the one from before
smoothing: the raw `.dae` read by pycollada against the `.glb` read by trimesh, the spread
of angles between each corner normal and its face. It exists because the geometry checks
passed while kinema's importer was averaging away every file's normals (see below).

**Up axis.** RViz loads a description's meshes through Assimp with the up direction
ignored, and Gazebo reads no up axis at all, so a `Y_UP`-tagged `.dae` is shown as its
numbers say, as URDF authors placed it. `convert` imports it the same way
(`import_dae(..., apply_up_axis=False)`, kinema#187). Before that it was turned 90°
about X, and the placement check is what would have caught it: every other check starts
from the import.

**Textures** (#45). A diffuse that is a texture comes through kinema's import as an Image
Texture on Base Color, with the image loaded from beside the `.dae`; the exporter embeds
it in the GLB as `baseColorTexture`, so RViz and Gazebo need no file beside the GLB. An
image the `.dae` names but that is not there imports grey, with an importer warning; the
report records it under `textures.missing`, and the gate does not fail it.

The placement check holds the centroid more loosely than the bounds because pycollada
and Blender triangulate a non-planar polygon differently, which moves the area-weighted
centroid but not the box: across the 1,330 `.dae` files the catalog had converted, the
bounds agreed exactly and the centroid by up to 3.4e-4 of the diagonal.

Every check reads the GLB's own normals: a triangle primitive with no `NORMAL` attribute
fails the mesh, since trimesh would make up normals for it, and a viewer shades it flat.
Tolerances are flags: `--tolerance-position`, `--tolerance-area`, `--tolerance-normals`.

**No triangle primitive over 65,535 faces** (a list, strip or fan). RViz on Jazzy up to 14.1.24 (Kilted up to 15.0.16)
crashes on a primitive with more faces than that and fewer than 65,536 vertices: it counted
faces in 16 bits, the count wrapped, and the buffer overflowed
([ros2/rviz#1914](https://github.com/ros2/rviz/pull/1914)). A welded mesh has about half
as many vertices as faces, so a visual of 65,536 to about 131,000 faces lands there once it
is a GLB, even when its STL loads. Before the checks, convert splits each such triangle
list into consecutive runs of at most 65,535 faces (`split.py`), each its own primitive of the
same mesh, with the same material and only the vertices its faces use. No triangle is
added, dropped or moved, and every vertex keeps its normal, so the geometry and the
shading are as before; only the number of primitives grows. On the Hand-E 100 base
(77,680 faces) the digest, triangles, area, normal deviation and smoothing are identical,
and Jazzy's RViz 14.1.22, which segfaults on the unsplit GLB, loads it. A strip or fan that
large, and a GLB using an extension that may point at buffer data (anything but the
material and texture-transform ones), is refused rather than split. The gate then fails a
GLB that still has such a primitive.

**Axes: the GLB is Z-up,** not glTF's Y-up: it holds the link frame's own coordinates, as
an STL does (Blender's glTF export with *+Y Up* off). No one way is read the same
everywhere:

| reads a GLB | Z-up, as meshkit writes it |
|---|---|
| RViz on Jazzy and Kilted, Gazebo on every release | as it is: right |
| kinema (glTF Up Axis *Z*, its default) | right |
| RViz from Lyrical on ([ros2/rviz#1482](https://github.com/ros2/rviz/pull/1482)) | turned 90° about X, as it turns every GLB; the launcher turns them back in RViz's copy of the description (`docker/rviz_description.py`) |

Blender's glTF importer always turns a file from Y-up, with no option not to, so the round
trip and `edit` turn it back (`job.unturn`). A lock written before this (schema 1)
records Y-up GLBs, and is refused.

### Smoothing a .dae

A UR5e link's `.dae` has about 95% of its corners on their own face's normal, and kinema's
importer marks nearly every edge sharp where they differ: a curved housing shows
every facet. The repair by hand in Blender is Merge by Distance, Set Sharpness by
Angle, Reset Vectors, Shade Smooth. meshkit does the same, after the import:

1. **One object per mesh.** kinema's importer makes an object of each material's
   triangles, so a surface that changes colour is two objects, and smoothing does not
   cross objects: each side's last row of normals would stay flat, a seam. So a `.dae`'s
   objects are joined into one first, a material slot each (`joined_parts`), when they
   share one placement and no two of them share a mesh. The importer bakes each node's
   transform into the vertices, so its objects do, the parts it recovers after a
   material fails to bind included: it reads the file again for those, walking the scene
   the same way. Only its last resort, for a file where no instance can be read at all,
   places each library geometry by its node's transform. Its parts still join when those
   transforms are one and no mesh is shared; otherwise they stay apart (`joined_parts`
   0), and where they meet on a curved surface a seam can remain.
2. **Welded** exactly, as an STL is (below): vertices at one position are joined, and a
   face on the same corners as an earlier one is dropped (`doubled_faces`), first in
   the import kept, with its material. Joined first, so the material seams close: on the
   UR5e links the parts share 8 to 158 positions each. Parts that merely touch join too,
   which changes no shape: where they meet at an edge the angle decides as anywhere
   else, and where two faces lie on one another, which a viewer shows flickering
   between them, the first is kept. ANYmal B's hip has 460 such triangles, each in two
   materials at once. A face the weld leaves with
   two corners at one point has no area and goes (`collapsed_triangles`, counted in
   triangles, as is what the weld splits off a polygon at a repeated position).
   Not *nearly* the same position: a CAD export's faces already share their vertices,
   and Merge by Distance's default 0.1 mm would also collapse edges as short as 1 µm,
   which the UR5e links have, for no visible difference.
3. **The file's normals cleared** (`dropped_normals`), with the sharp edges the importer
   marked from them, which is Reset Vectors for every corner. On the UR5e links, Blender's
   own Reset Vectors with Set Sharpness by Angle leaves the same share of corners flat;
   the two differ only at edges within rounding of the angle, up to 25 of 61,000.
4. **Smoothed by angle** at `--smooth-angle`, 30 degrees by default: Set Sharpness by
   Angle and Shade Smooth in one.

Materials, colours, UVs and placement are unchanged, but for the copies of doubled
faces; only the normals are new. Every
`.dae` is smoothed unless the run says `--keep-dae-normals`, which converts it as before,
its normals the file's: for a mesh whose shading is meant, converted on its own with
`--file`.

### STL and OBJ

These carry no shading worth keeping: an STL has one normal per face and no material,
and an OBJ has whatever its exporter wrote. So instead of being copied, they are
smoothed on the way:

1. **Imported as the numbers say**, in metres, axes untouched (Y forward, Z up), because
   ROS reads both formats raw in the link's frame. The OBJ importer's default would
   rotate every mesh from Y-up.
2. **Welded:** corners at exactly the same position are joined, so faces share edges.
   Not *nearly* the same: KUKA's KR 16 R2010-2 has 0.1 nm edges that a 1 nm weld
   collapsed. (Blender 5.2's STL importer already shares identical corners.) A
   face on the same corners as an earlier one in its object, in any winding or
   starting corner, is dropped whole, as the `.dae` path drops it; this is done
   before the weld, which would otherwise settle such a pair itself and keep the
   later face. Blender alone is not consistent here: its STL importer drops them,
   its OBJ importer keeps them. An OBJ's quads and larger polygons are then split into triangles, so the
   smoothing works on the faces the GLB holds, and a triangle on the same corners
   as an earlier one is dropped too, such as one the file also writes on its own.
   Always the first in the file stays, with its material. The report counts what
   went in triangles (`doubled_faces`): a doubled quad is two.
3. **Smoothed by angle:** Blender's Shade Smooth by Angle at 30 degrees
   (`--smooth-angle`), so faces meeting at less than that shade as one surface and
   sharper edges stay sharp. Geometry is unchanged; only the normals are new. An OBJ's
   own normals (`vn`) are cleared first, with the sharp edges its importer marks from
   them, and the report says so (`dropped_normals`): otherwise they outrank the
   smoothing, and a faceted OBJ leaves faceted. The angle alone decides.
4. **A material:** an OBJ keeps its own. An STL, having none, gets one named
   `meshkit_neutral` (mid-grey, roughness 0.5), so it can be found and replaced. It is
   always a new material: an OBJ's own material of that name stays as it is, and the
   new one takes Blender's next free suffix (`meshkit_neutral.001`, say).

Two sources that would write the same GLB, a `part.dae` beside a `part.stl`, are both
refused, and the report names the other. Otherwise the second would replace the first.

An OBJ face that names one vertex twice is repaired by Blender's importer before
anything else. Where its loops share one corner and meet nowhere else
(`f 1 2 3 1 4 5`, two triangles), the import check reads it the same way. Otherwise
Blender rebuilds the face with its own constrained triangulation. A loop inside
another becomes a hole, crossing loops can come out as no face at all, and a corner
lying on another loop's edge splits that edge. meshkit's reader does not reproduce
that, so the mesh fails and the report says why, rather than being checked against a
guess. Loops that share two corners or more are refused with them. A face left with no
loop (`f 1 2 1 3`), or with loops that all lie along a line, is dropped, as Blender
drops it, and the rest of the mesh converts. A face naming a vertex the file does not
have is not dropped: the reader refuses the whole mesh, since a file that broken is
not one to trust the rest of. The report names the reader that failed: meshkit's own
for an OBJ, trimesh for an STL.

The gate is the same, except that the file is read again without Blender:

| check | compares | catches |
|---|---|---|
| round trip, trimesh, shading | as for `.dae` | as for `.dae` |
| import | the raw file, read without Blender (an STL by trimesh, an OBJ object by object by meshkit's own reader) and welded the same way, against Blender's import: triangles (exact), area, centroid, bounds | a rotated or rescaled import, triangles lost in the weld |

The shading check holds the 99.9th percentile within `--tolerance-normals`.

Smoothing by angle is a rule, so the shading check runs it again, from the GLB read by
trimesh. An edge is sharp where its faces meet at more than the angle, or where it is
not shared by exactly two faces wound alike. At each vertex the faces joined by the
other edges form a fan, and each corner's normal is the fan's face normals weighted by
their angles at the vertex, which is Blender's rule. Each corner is measured against
that. Normals averaged across a sharp edge fail, and so do flat normals wherever
smoothing would have changed them: on a curved surface. On a flat one the two are the
same, so there is nothing to lose there and nothing to see. A cone's tip
passes: its normal points up the axis, 84 degrees from every face, which is what the
rule gives it.

Three allowances, all for float32. An edge within 0.01 degrees of the angle may go
either way, and further by as much as float32 rounding can turn its two faces' normals:
on thin triangles a metre from the origin, a FANUC wrist's or an LBR iisy link's, a
tenth of a degree or more. A corner whose fan turns on such edges must match them all
smooth or all sharp; one that matches neither, perhaps a mix, is not checked. Corners
beside a face whose normal float32 rounding leaves uncertain by more than 5 degrees are
not checked: next to such slivers, Blender's own choice of sharp edges is noise, down to
marking sharp an edge between coplanar faces. And a corner whose normal float32 leaves
to chance is not checked. Blender weights each face of a fan by its angle at the
corner, taken as the arccos of a float32 dot product: under 7e-4 radians that angle
may come out 0. A lone corner of 1e-5 radians gets a zero normal, and of two faces
at 2e-4 and 6e-4 radians, only the second counts, which turns the normal 18 degrees.
So a fan whose angles may all be 0 is not checked, nor one whose uncertain angles, on
faces turned away from the rest, could turn its normal more than a degree: needles
folded on one another, on a Unitree B2 thigh a hundredth of a square millimetre. A fan
of faces that face one way is checked however small its angles, once one of them is
surely above 0. Angles near 180 degrees are as uncertain, since arccos is as steep
there, and count the same way. The
report counts the corners left out (`smoothing.unchecked`); under half checked fails the
mesh. Across G1's 49 links and the KR 16's 7 it is 1.9% of corners, and the 99.9th
percentile is at most 0.33 degrees. Across the catalog's 1,596 visual `.dae` files that
convert smoothed, it is at most 0.83 degrees, with at least 56% of corners checked.
KUKA's KR 20 R1820-2 `link_3` is the exception: half its faces are finer than float32
resolves where they sit, so under half its corners can be checked, and it converts with
`--keep-dae-normals`.

## Colouring a GLB

meshkit gives a GLB the materials its source has: KUKA's colours, or one neutral
material for an STL. More is done by hand, in Blender, and kept from then on.

```
uv run meshkit edit ../../src/kuka_robot_descriptions/.../link_1.glb
uv run meshkit edit link_1.glb --script recolour.py   # the same, by code, headless
uv run meshkit verify link_1.glb                       # coloured some other way
uv run meshkit verify --fork kuka_robot_descriptions   # every GLB the fork's lock records
```

`edit` opens the GLB in Blender as a `.blend`. Colour it, save, and close Blender.
meshkit then exports it with the conversion's own glTF options -- the same axes,
normals and names -- checks it, and only then puts it in place of the GLB and records it
as yours. If the check fails, the GLB is as it was, and your `.blend` and the export
that failed are in the work directory (`out/meshkit/edit-*`, one per edit). So is a GLB
that something else changed while Blender was open: it is left as it now is.

A Blender missing any of those glTF options -- one renamed in a later release -- is
refused before you colour anything: the check below does not read materials, so an
export without `export_materials` would pass with your colours gone. A Blender that
exits with an error before you saved is reported as such, not as "nothing to put back";
where no window can open (no display), `--script` colours without one.

**The lock.** `meshkit.lock.json` records every GLB `convert` wrote. It sits at the root
of the GLB's fork (`src/<fork>/`); under `--out`, at that root's mirror there
(`<out>/src/<fork>/`); and for a `--file` outside every fork, beside the GLB. `verify`
and `edit` take the nearest one above the GLB that records it; one above it that cannot
be read stops them, rather than being passed over for another. For each GLB it holds
its source and that file's hash (with CRLF read as LF, so a Windows checkout and a
Linux one agree; a lock from before that, written on Windows, still counts), the GLB's own hash, whose materials it has (`meshkit`,
or `user` once you coloured it), and what an edit is held to. `convert`
never replaces a GLB whose materials are `user`, nor one whose hash is no longer the
recorded one: a change not yet recorded may be yours too. `verify` records it.

**What verify checks** is geometry and shading, not colour:

- **The triangles, exactly.** The lock holds a digest of the GLB's triangles as a set,
  each one its three corners in world space: the file's float32 positions through its
  node transforms, in float64, not rounded back. Assigning materials splits a
  mesh into one primitive per material and re-orders and re-splits its vertices, and
  leaves the digest as it is: measured on a UR5e, a KUKA and a G1 link, repainted in
  Blender and exported again. Moving any corner by any amount changes it, and so does
  adding, dropping or flipping a face. When it differs, the count, area and bounds
  say by how much, where they can.
- **The normals,** by the gate's rules: smoothing at the conversion's angle (p99.9
  within 2 degrees) for a smoothed mesh, and the spread of normals from their faces
  against the conversion's, for every mesh. Blender stores normals compressed, so a
  round trip turns them by up to 0.03 degrees. Shading a mesh flat fails.
- **Every triangle primitive stores normals.** One with none is shaded flat by any viewer.
- **No triangle primitive over 65,535 faces,** the gate's rule (above), even in a GLB
  that is byte for byte as recorded: one converted before the rule may have one.
- **Placed where RViz and Gazebo put its `.dae`,** for a `.dae` that declares an up axis
  other than `Z_UP` (none declared is COLLADA's `Y_UP`), even when the GLB is byte for
  byte as recorded: one converted before the placement check was turned 90° about X.
  The lock's geometry -- the welded mesh -- is held against the file read by
  pycollada, by the gate's placement rule: the bounds at the position tolerance, the
  centroid within 1e-3 of the diagonal -- the bounds alone where the weld dropped
  triangles, since a doubled face's copy takes its area, and so the centroid, with it
  (as the gate's weld check allows). Across the 1,330 `.dae` files converted, the
  bounds matched exactly and the centroid by at most 3.4e-4. To fix one, `convert
  --force` it; a GLB that is yours, or has changed since it was recorded, `convert`
  keeps, so delete it first. `edit` will not colour such a GLB. Blender's glTF importer
  joins a mesh's primitives, and its exporter writes one per material, so `edit` splits
  the export again before it checks it.

Materials, UVs and names are not checked. No Blender is needed: trimesh reads the GLB.

**When upstream changes the mesh** under a GLB you coloured, the upstream report says
so (*recolour*) and `verify` notes it. The GLB holds the old mesh until you delete it,
convert again and colour the new one.

**Material names:** give the same finish the same name across a robot -- `KUKA orange`,
`black plastic` -- so Kinema can merge them at import.

## wire

```
uv run meshkit wire --fork spot_description --dry-run   # what it would change, and what not
uv run meshkit wire --fork spot_description             # every catalog entry of the fork
uv run meshkit wire --entry ur5e                        # one entry
uv run meshkit wire --entry ur5e --unwire               # back to the source meshes
```

`convert` writes the GLBs and leaves the description alone, so RViz, Gazebo and Kinema
keep loading the `.dae`, `.stl` or `.obj`. `wire` changes the description's visual
references to `.glb`, in the fork, for the catalog entries you name. It edits URDF and
xacro: an MJCF entry named with `--entry` is refused, and `--fork` wires the fork's other
entries and leaves its MJCF ones out (a fork with only MJCF entries is refused, having
nothing to wire).

- **Only what the entry uses.** The entry is rendered with its catalog arguments, and xacro
  reports every file it read: macros, and YAML such as Universal Robots'
  `visual_parameters.yaml`. Only those files are changed. In them, only a `filename`
  inside `<visual>`, or a mesh path under a `visual` key in YAML, whose mesh the rendered
  robot shows. Other variants' files, and every collision, stay as they are.
- **Only where the GLB is good.** The fork's `meshkit.lock.json` must record the GLB.
  convert records only what passed the gate. The GLB must also be as recorded (else
  `verify` it), and its source unchanged since (else convert again). A reference with
  `${...}` in its path can mean several files, and another variant renders the same
  text, so it changes only if every file it can mean has a good GLB. A YAML value
  is read as YAML loads it, `<<` merge keys included, and one an anchor puts in
  several visuals needs a good GLB in each of their packages.
- **Only the extension.** `.dae`, `.stl` and `.obj` are four characters, as `.glb` is.
  Nothing else in the file changes, line endings and encoding included.
- **Checked after.** Each file is replaced whole; if one cannot be written, those
  already written are put back. Each entry is then rendered again. If its collision
  meshes are not exactly what they were, or it no longer renders, every file is put
  back. An entry that fails part-way writes none of its changes.

It reports each reference it changed, by file and line, and each visual it left, with
one of these reasons:

- no GLB;
- a GLB the fork's lock doesn't record (not meshkit's, or it failed the gate), or a
  lock that can't be read, or that isn't the fork's;
- a GLB the lock records from another source;
- a GLB changed since recorded (`verify` it), or a source changed since converted
  (convert again);
- for `--unwire`, a GLB whose source is gone or unknown, or GLBs of one reference
  converted from different formats;
- an extension a variable decides (xArm's `${mesh_suffix}`);
- a mesh no reference names in full: built from macro parameters or a property;
- a YAML value an anchor also puts in a collision, or in a package where it means no
  file;
- a reference in a file outside the fork, or one meaning a mesh outside it;
- a YAML file that can't be read.

`--unwire` points each reference back at the mesh its GLB's lock entry names. Both
directions are idempotent, and entries that share a macro change it once.

Nothing is committed. Review the change with `git -C src/<fork> diff`, then commit it
on a `fix/` or `feat/` branch in the fork and open a pull request there.

## build

```
uv run meshkit build kuka                 # dist/kuka-glb.zip
uv run meshkit build --all --version 0.1.0 # every family, the packages at 0.1.0
uv run meshkit build kuka --out somewhere # elsewhere than dist/
```

A release carries each family as zips (#26). `build` writes the `-glb` one:
`<family>-glb.zip`, a ROS 2 package named `kinema_catalog_<family>` for RViz, Gazebo
and the other ROS tools. Unzip it into a workspace's `src/` and `colcon build`. An
MJCF entry is left out, since those tools can't read one, and a family of MJCF entries
alone has no `-glb` zip (`--all` skips it). It holds:

- **One flat URDF per entry** in `urdf/`, rendered with the entry's own arguments, as
  `--check` renders it.
- **The same, for RViz from Lyrical on**, in `urdf/rviz_lyrical/`. That RViz turns every
  glTF mesh 90 degrees as it loads it (ros2/rviz#1482), so in these copies each one is
  turned back, by the launcher's own `docker/rviz_description.py`. Gazebo, and RViz on
  Jazzy and Kilted, read `urdf/`.
- **Every file the URDFs name**, kept where its fork keeps it, under a folder named for
  the fork: `src/kuka_robot_descriptions/x` is `kuka_robot_descriptions/x` (one kept
  beside the forks, under `descriptions/`, is `catalog/descriptions/x`). That is the
  `.glb` visuals with their smoothing baked in, collision meshes as they were, the files a
  mesh reads (a `.dae`'s images, a `.gltf`'s or a `.glb`'s external buffers and images,
  an `.obj`'s material libraries and their maps), and anything else a URDF points at, such as a ros2_control `<parameters>` YAML. Every reference to one becomes
  `package://kinema_catalog_<family>/...`. `gz_ros2_control` reads `<parameters>` as a
  plain path, so the zip's README says to pass the installed file instead.
- **The LICENSE files** (`LICENSE`, `LICENCE`, `COPYING`, with any extension) in the
  folder of each of those files and every folder above it, up to its fork's root. One
  that is a link is carried as the file it links to, in its own place.
- **The family's slice of `catalog.json`**, in the catalog's own shape (its paths are
  kinema_catalog's, as the schema has them; a robot's URDF is `urdf/<id>.urdf`), a
  `package.xml` naming each entry's licence, and a `CMakeLists.txt` that installs it all
  under `share/`.

A flat URDF rendered here names files by this machine's absolute paths, and those must
never ship. A family is **refused, and no zip written**, when one of its entries doesn't
render, or names something the package can't carry whole:

- a mesh that isn't there or could be several files;
- a path that names a file but is outside the catalog, or under it and not there. A value
  is taken for a file when it is a `file://` URI, a drive path, a `<parameters>`, or an
  absolute path whose last part has a suffix; `/camera/points` and `/dev/ttyUSB0` are a
  topic and a device, and are left as they are. A relative `<parameters>` is read from the
  entry's folder;
- a `package://` that no fork has, or that several forks have and none is the entry's own
  (the entry's own fork wins, as it does for a mesh);
- a file a mesh reads (a `.dae`'s images, a `.gltf`'s or a `.glb`'s external buffers and
  images, an `.obj`'s material libraries and their maps) that isn't there, is
  named by an absolute path, or whose copy the mesh's copy would not reach by the path it
  writes; or a mesh that can't be read for them;
- a LICENSE that links outside the catalog, or to a file that isn't there.
- a mount frame (`flange_link`, `mount_link`, `tcp_link`) that names no link of the
  rendered description, or a `tcp_link` that isn't below its `mount_link`.

The last zip stays as it was. `--all` builds the families it can and names the ones it
refused. `--version` takes `MAJOR.MINOR.PATCH`, as `package.xml` does.
A zip is written beside its target and moved over it whole, and its entries carry a fixed
date, so building the same tree twice gives the same bytes.

Built files never go into git: `dist/` is ignored.

### Assets for Blender

```powershell
$env:KINEMA_ZIP = "C:\path\to\kinema-windows_x64.zip"
$env:MESH_POLISH_ZIP = "C:\path\to\mesh_polish.zip"
uv run meshkit build --blend abb          # dist/abb-blend.zip
```

`--blend` writes `<family>-blend.zip` instead: one asset `.blend` per robot. It needs
Blender and the release zips of two of its add-ons, given as above or with `--kinema` and
`--mesh-polish`. They are installed in a Blender profile made for the build and deleted
after it, so your own preferences and add-ons are neither used nor changed. Kinema has to
be newer than the 0.6.0 release, which can't read a Z-up GLB. The zip holds, in one folder:

- **`<id>.blend`**: the rig as Kinema imports it, with its capsules (a tool with no joints
  has none) and a thumbnail, marked as a collection asset. Each visual's vertices are
  welded where they coincide, and it is shaded by a Weighted Normal modifier, not applied.
  Its edges are sharp above the angle its GLB's `meshkit.lock.json` records
  (`weighted_normals`, else `smooth_angle`), or 30 degrees. A link has one angle: where
  its files record several, the smallest.
- **`<id>.urdf`** beside it, the `-glb` zip's own, which Kinema's solver reads. The rig
  records it by name, relative to the `.blend`.
- **`build.json`**: the build's version, the Blender that made it, each add-on's version and
  checksum, and each robot's `.blend`, checksum, triangles, capsules and angles. An entry
  that isn't in it has no `.blend`. The rig carries `catalog_id` and `catalog_version`, so
  one appended to another file still says which build it came from.
- **The LICENSE files and the family's slice of `catalog.json`**, as in the `-glb` zip.

Each `.blend` is then opened again in a Blender with neither add-on. The family is refused,
and no zip written, if one of its robots doesn't build, or if its `.blend`:

- lost a link, a triangle or its place, against Kinema's import;
- has a visual without its live modifier, or one that rides on no bone;
- isn't one asset holding the whole robot, with a thumbnail;
- reads another `.blend` or an image that isn't packed;
- holds a path of this machine: the catalog's, the build's or your home folder's.

The logs are in `out/meshkit/blend-<family>/`. MJCF entries are left out, as in the `-glb`
zip. A `.blend` isn't the same bytes twice, so neither is the zip. Releases don't carry it
yet: CI has no Blender, and Mesh Polish isn't public. A `joint_limits.yaml` isn't carried
either: the catalog doesn't say which entry one belongs to.

### Releases

Pushing a tag `vMAJOR.MINOR.PATCH` runs `.github/workflows/release.yml`. It checks out
the forks at their pinned commits (MuJoCo Menagerie left out, since no `-glb` zip
carries MJCF), runs `index --check`, then `build --all --version MAJOR.MINOR.PATCH`. The
tag's release gets every zip, the whole `catalog.json` and `SHA256SUMS`. A release you
made for the tag beforehand gets the files; otherwise a **draft** release is made, for
you to read and publish. A family that is refused fails the run, and nothing is
attached. Neither Blender nor ROS is needed: the `.glb` visuals are committed in the
forks, and xacro is rendered by meshkit itself.

```
git tag v0.1.0 && git push origin v0.1.0
```

A pull request that changes the build's inputs builds the zips the same way and releases
nothing; the run's summary lists them. Those are the workflow, meshkit's source and
lock file, `docker/rviz_description.py`, `catalog.json` and `catalog/`, `descriptions/`,
`.gitmodules`, and a fork's pin under `src/`.

## The vendored importer

`src/meshkit/blender_side/kinema_io/` holds kinema's `src/kinema/io/dae.py` and the
`resolve.py` it imports from, at the commit pinned in `_vendor.py`, unchanged. Inside
Blender they are loaded by path as a package of their own. `convert` refuses to run if
either differs from the pin (`--allow-importer-drift` overrides). A fix to the importer
goes to kinema first; then re-vendor from the commit that has it and update `COMMIT` and
`FILES`.

The pin is the merge of [kinema#189](https://github.com/ebgenius/kinema/pull/189), which
wires a texture diffuse to Base Color (#45). Since the previous pin it also brings
[kinema#187](https://github.com/ebgenius/kinema/pull/187), the switch to read a mesh
without its up-axis turn, and [kinema#176](https://github.com/ebgenius/kinema/pull/176),
one material per finish.

The pin before, the merge of [kinema#126](https://github.com/ebgenius/kinema/pull/126),
fixed four importer bugs that meshkit's checks found. Until then meshkit carried
them as patches:

- **Normals averaged away.** kinema set each mesh's custom normals and *then* marked
  its faces smooth. That merges Blender's smoothing fans, and the authored normals got
  averaged across every hard edge: the dark smearing at panel seams and edges. The
  geometry checks all passed, which is why the shading check exists.
- **Lost placement.** When a material fails to bind (a texture whose image the file
  never declares, common in CAD exports), pycollada drops that `<instance_geometry>`
  and the node placing it. If other instances survived, kinema imported those and
  silently lost the rest; if none did, its fallback imported the library geometry
  alone, at the origin, once however many nodes instanced it. No check could see
  either, because they all start from the import. kinema now reads the document again
  without bindings and imports each lost instance where its node puts it, without
  material.
- **`<lines>` as triangles.** Every primitive's indices were read three at a time, so
  franka's `link7.dae`, which has three edges, gained two triangles. The count check
  caught it.
- **Shifted corners.** `mesh.validate()` removes a face that repeats a vertex, and all
  but one of the faces on the same three vertices. CAD exports carry both. kinema read
  the normals and UVs by position after that, so each face after a removed one took the
  next face's. Of the checks, only shading can see it. The count and shading checks
  leave out the same faces Blender does.

## Tests

```
uv run pytest
```

The `blender`-marked tests convert a generated mesh through a real Blender. They're
skipped when no Blender 5.2+ can be found.
