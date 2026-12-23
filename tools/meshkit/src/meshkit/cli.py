"""The ``meshkit`` command line."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
from collections import Counter
from datetime import datetime
from functools import partial
from pathlib import Path

from meshkit import __version__
from meshkit._vendor import COMMIT, FILES, importer_provenance
from meshkit.blender import ENV_VAR, BlenderNotFound, find_blender, run_script
from meshkit.gate import SMOOTH_ANGLE, Tolerance


def find_root(start: Path) -> Path:
    """The catalog checkout: the nearest ancestor with src/ and catalog/."""
    for candidate in (start, *start.parents):
        if (candidate / "src").is_dir() and (candidate / "catalog").is_dir():
            return candidate
    raise SystemExit(f"meshkit: {start} is not inside a kinema_catalog checkout (use --root)")


def _root(args) -> Path:
    return (args.root or find_root(Path.cwd())).resolve()


def _scan(root: Path, suffixes: tuple[str, ...] | None = None):
    from meshkit.catalog import CatalogError
    from meshkit.scan import MESH_SUFFIX, scan

    try:
        return scan(root, suffixes=suffixes or (MESH_SUFFIX,))
    except CatalogError as exc:
        raise SystemExit(f"meshkit: {exc}") from None


# ------------------------------------------------------------------------ index

def cmd_index(args) -> int:
    from meshkit import catalog

    root = _root(args)
    if args.check:
        problems = catalog.check(root)
        for problem in problems:
            print(f"  {problem}")
        print(f"{len(problems)} problem(s)" if problems else "catalog ok")
        return 1 if problems else 0
    try:
        path = catalog.write(root)
    except catalog.CatalogError as exc:
        raise SystemExit(f"meshkit: {exc}") from None
    entries = catalog.load(root)
    print(f"wrote {path.name}: {len(entries)} entries in "
          f"{len({e['family'] for e in entries})} families")
    problems = catalog.check(root)
    for problem in problems:
        print(f"  {problem}")
    return 1 if problems else 0


def _drifted(provenance: dict) -> list[str]:
    """The vendored files, by upstream path, that differ from their pinned copy."""
    return [upstream for upstream, pinned in FILES.values()
            if provenance["files"].get(upstream) != pinned]


# ----------------------------------------------------------------------- doctor

def cmd_doctor(args) -> int:
    from meshkit.convert import JOB_SCRIPT, site_packages
    from meshkit._vendor import VENDORED_FILE

    ok = True
    print(f"meshkit {__version__}")
    try:
        blender = find_blender()
        print(f"  blender   {blender.describe()}")
    except BlenderNotFound as exc:
        print(f"  blender   NOT FOUND -- {exc}")
        return 2

    provenance = importer_provenance()
    drift = "" if provenance["matches_pinned"] else "   <-- DIFFERS from the pinned copy"
    print(f"  importer  kinema {COMMIT[:12]} {provenance['path']}{drift}")
    ok &= bool(provenance["matches_pinned"])

    with tempfile.TemporaryDirectory(prefix="meshkit-doctor-") as tmp:
        results = Path(tmp) / "probe.json"
        code = run_script(blender, JOB_SCRIPT,
                          ["--importer", str(VENDORED_FILE), "--site", str(site_packages()),
                           "--probe", "--results", str(results)],
                          log_path=Path(tmp) / "probe.log")
        if code != 0 or not results.is_file():
            print(f"  probe     FAILED (Blender exited {code})")
            print((Path(tmp) / "probe.log").read_text(encoding="utf-8", errors="replace")[-2000:])
            return 1
        env = json.loads(results.read_text(encoding="utf-8"))["environment"]

    print(f"  python    {env['python']} (numpy {env['numpy']})")
    print(f"  pycollada {env['collada_version']} from {env['collada_path']}")
    print(f"  glTF      export={env['gltf_export']} import={env['gltf_import']}")
    ok &= env["gltf_export"] and env["gltf_import"]
    print("ready" if ok else "NOT ready")
    return 0 if ok else 1


# ------------------------------------------------------------------------- scan

def cmd_scan(args) -> int:
    from meshkit.scan import MESH_SUFFIXES

    root = _root(args)
    # .dae by default, as scan has always reported; --all-formats takes what
    # convert does, which is how an MJCF fork's .obj and .stl show.
    inventory = _scan(root, MESH_SUFFIXES if args.all_formats else None)
    forks = args.fork or inventory.forks()

    if args.json:
        payload = {
            fork: {
                "visual": [str(m.path) for m in inventory.visual(fork)],
                "meshes": [{"path": str(m.path), "roles": sorted(m.roles), "up_axis": m.up_axis}
                           for m in inventory.in_fork(fork)],
                "unresolved": [{"source": str(r.source), "line": r.line, "raw": r.raw,
                                "role": r.role, "problem": r.problem}
                               for r in inventory.unresolved(fork)],
            }
            for fork in forks
        }
        json.dump(payload, sys.stdout, indent=2)
        print()
        return 0

    if args.list:
        for fork in forks:
            for mesh in inventory.in_fork(fork):
                wanted = {
                    "visual": mesh.is_visual,
                    "collision": mesh.is_collision and not mesh.is_visual,
                    "unreferenced": not mesh.roles,
                }[args.list]
                if wanted:
                    print(mesh.path.relative_to(root).as_posix())
        return 0

    kind = "mesh" if args.all_formats else ".dae"
    header = f"{'fork':36} {kind:>5} {'visual':>7} {'coll.':>6} {'both':>5} {'unref':>6} {'Y_UP':>5} {'unres.':>7}"
    print(header)
    print("-" * len(header))
    totals: Counter = Counter()
    for fork in forks:
        meshes = inventory.in_fork(fork)
        row = Counter(
            dae=len(meshes),
            visual=sum(m.is_visual for m in meshes),
            collision=sum(m.is_collision and not m.is_visual for m in meshes),
            both=sum(m.is_visual and m.is_collision for m in meshes),
            unreferenced=sum(not m.roles for m in meshes),
            y_up=sum(m.up_axis == "Y_UP" for m in meshes),
            unresolved=len(inventory.unresolved(fork)),
        )
        totals.update(row)
        if row["dae"] or row["unresolved"]:
            print(f"{fork:36} {row['dae']:>5} {row['visual']:>7} {row['collision']:>6} "
                  f"{row['both']:>5} {row['unreferenced']:>6} {row['y_up']:>5} {row['unresolved']:>7}")
    print("-" * len(header))
    print(f"{'total':36} {totals['dae']:>5} {totals['visual']:>7} {totals['collision']:>6} "
          f"{totals['both']:>5} {totals['unreferenced']:>6} {totals['y_up']:>5} {totals['unresolved']:>7}")

    if args.unresolved:
        print()
        for fork in forks:
            for ref in inventory.unresolved(fork):
                print(f"{ref.source.relative_to(root).as_posix()}:{ref.line}  [{ref.role}]  "
                      f"{ref.raw!r}  -- {ref.problem}")
    return 0


# ---------------------------------------------------------------------- convert

def cmd_convert(args) -> int:
    from meshkit.convert import convert, plan
    from meshkit.scan import MESH_SUFFIXES

    root = _root(args)
    if args.file:
        sources = [Path(f).resolve() for f in args.file]
        missing = [s for s in sources if not s.is_file()]
        if missing:
            raise SystemExit("meshkit: no such file: " + ", ".join(map(str, missing)))
        other = [s for s in sources if s.suffix.lower() not in MESH_SUFFIXES]
        if other:
            raise SystemExit("meshkit: convert takes " + ", ".join(MESH_SUFFIXES)
                             + " files, not: " + ", ".join(map(str, other)))
        if args.out:
            # --out mirrors each source's path under the catalog root.
            outside = [s for s in sources if not s.is_relative_to(root)]
            if outside:
                raise SystemExit(f"meshkit: --out mirrors paths inside {root}, and these "
                                 "are outside it: " + ", ".join(map(str, outside)))
    else:
        if not args.fork:
            raise SystemExit("meshkit convert: name at least one --fork, or --file")
        inventory = _scan(root, MESH_SUFFIXES)
        unknown = sorted(set(args.fork) - set(inventory.forks()))
        if unknown:
            raise SystemExit("meshkit: unknown fork(s): " + ", ".join(unknown))
        sources = [m.path for fork in args.fork for m in inventory.visual(fork)]
        # What the scan could not read -- a model MuJoCo refuses, a xacro that
        # does not render -- names no visual mesh, so it would go unseen here.
        # Counted: a visual reference, and a file not read at all (no raw
        # reference), whose visual meshes are unknown. A collision or other
        # mesh reference is left out: convert takes neither.
        for fork in args.fork:
            if unresolved := [r for r in inventory.unresolved(fork)
                              if r.role == "visual" or not r.raw]:
                print(f"note: {fork}: {len(unresolved)} reference(s) the scan could not "
                      "resolve, so the meshes they name are not converted: see "
                      f"`meshkit scan --all-formats --fork {fork} --unresolved`")

    if not sources:
        print("nothing to convert")
        return 0

    try:
        blender = find_blender()
    except BlenderNotFound as exc:
        raise SystemExit(f"meshkit: {exc}")

    provenance = importer_provenance()
    if not provenance["matches_pinned"] and not args.allow_importer_drift:
        raise SystemExit(
            f"meshkit: the vendored importer no longer matches kinema {COMMIT[:12]} "
            f"({', '.join(sorted(_drifted(provenance)))} changed). Re-vendor it, or pass "
            "--allow-importer-drift to convert with the modified copy knowingly.")

    out_dir = args.out.resolve() if args.out else None
    targets = plan(sources, root, out_dir)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    report_path = (args.report or root / "out" / "meshkit" / f"convert-{stamp}.json").resolve()

    print(f"{len(targets)} mesh(es); {blender.describe()}")
    print("writing next to each source" if out_dir is None else f"writing under {out_dir}")
    report = convert(
        targets, blender,
        report_path=report_path,
        batch_size=args.batch_size,
        force=args.force,
        dry_run=args.dry_run,
        tolerance=Tolerance(position=args.tolerance_position, area=args.tolerance_area,
                            normals=args.tolerance_normals),
        smooth_angle=args.smooth_angle,
        keep_dae_normals=args.keep_dae_normals,
    )
    summary = ", ".join(f"{count} {status}" for status, count in sorted(report["summary"].items()))
    print(f"{summary}\nreport: {report_path}")
    for error in report.get("lock_errors", []):
        print(f"meshkit: {error}")
    return 1 if report["summary"].get("failed") or report.get("lock_errors") else 0


# ------------------------------------------------------------------------- wire

def cmd_wire(args) -> int:
    from meshkit.catalog import CatalogError
    from meshkit.wire import WireError, changed_files, rows, wire

    root = _root(args)
    try:
        chosen = rows(root, entries=args.entry, forks=args.fork)
        reports = wire(root, chosen, undo=args.unwire, dry_run=args.dry_run)
    except (WireError, CatalogError) as exc:
        raise SystemExit(f"meshkit: {exc}") from None

    def where(ref) -> str:
        try:
            name = ref.file.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            name = str(ref.file)
        return f"{name}:{ref.line}" if ref.line else name

    action = "unwire" if args.unwire else "wire"
    verb = f"would {action}" if args.dry_run else f"{action}d"
    for report in reports:
        print(f"{report.entry} (src/{report.fork})")
        if report.error:
            print(f"  FAILED  {report.error}")
            continue
        for ref in report.changed:
            print(f"  {verb:12} {where(ref)}  {ref.raw} -> {ref.new}")
        for ref in report.left:
            # A mesh no reference names (line 0) is shown by its path alone.
            print(f"  {'left':12} {where(ref)}" + (f"  {ref.raw}" if ref.line else ""))
            print(f"  {'':12} {ref.reason}")
        shared = f", {len(report.shared)} {verb} above" if report.shared else ""
        print(f"  {len(report.changed)} {verb}{shared}, {len(report.done)} already "
              f"{action}d, {len(report.left)} left alone")
    changed = changed_files(reports)
    if changed and not args.dry_run:
        forks = sorted({r.fork for r in reports if r.changed})

        def here(fork: str) -> str:
            # From wherever this was run: tools/meshkit, as the README has it, is not the root.
            try:
                return Path(os.path.relpath(root / "src" / fork)).as_posix()
            except ValueError:    # another drive
                return (root / "src" / fork).as_posix()

        print(f"changed {len(changed)} file(s); nothing is committed. Review with "
              + ", ".join(f'git -C "{here(fork)}" diff' for fork in forks)
              + ", then commit on a fix/ or feat/ branch there")
    return 1 if any(r.error for r in reports) else 0


# ---------------------------------------------------------------- verify, edit

def _verify_tolerance(args) -> Tolerance:
    return Tolerance(position=args.tolerance_position, area=args.tolerance_area,
                     normals=args.tolerance_normals)


def _print_checked(result) -> None:
    mark = {"unchanged": "same", "verified": "ok  "}.get(result.status, "FAIL")
    print(f"{mark} {result.glb}" + (f"  [{result.materials}]" if result.materials else ""))
    for line in result.problems:
        print(f"       {line}")
    for line in result.notes:
        print(f"       note: {line}")


def cmd_verify(args) -> int:
    from meshkit.lock import LockError
    from meshkit.verify import fork_glbs, verify

    glbs = list(args.glb)
    if not glbs and not args.fork:
        # Checked here, not left to the argument group: a positional that takes
        # any number of arguments counts as given with none, on some Pythons.
        raise SystemExit("meshkit verify: name at least one GLB, or --fork")
    if args.fork:
        root = _root(args)
        try:
            for fork in args.fork:
                found = fork_glbs(root, fork)
                if not found:
                    raise SystemExit(f"meshkit: src/{fork} has no meshkit.lock.json, or it "
                                     "records no GLB")
                glbs += found
        except LockError as exc:
            raise SystemExit(f"meshkit: {exc}") from None
    results = verify(glbs, record=not args.no_record, tolerance=_verify_tolerance(args))
    for result in results:
        _print_checked(result)
    counts = Counter(r.status for r in results)
    print(", ".join(f"{n} {status}" for status, n in sorted(counts.items())))
    return 1 if counts.get("failed") else 0


def cmd_edit(args) -> int:
    from meshkit.lock import LockError
    from meshkit.verify import EditError, default_workdir, edit

    glb = args.glb.resolve()
    if not glb.is_file():
        raise SystemExit(f"meshkit: no such file: {glb}")
    if args.script and not args.script.is_file():
        raise SystemExit(f"meshkit: no such script: {args.script}")
    try:
        blender = find_blender()
    except BlenderNotFound as exc:
        raise SystemExit(f"meshkit: {exc}")
    workdir = (args.workdir or default_workdir(_root(args), glb)).resolve()
    try:
        result = edit(glb, blender, workdir=workdir, script=args.script)
    except (EditError, OSError, LockError) as exc:
        raise SystemExit(f"meshkit: {exc}") from None
    _print_checked(result)
    return 1 if result.status == "failed" else 0


# --------------------------------------------------------------------- upstream

def cmd_upstream(args) -> int:
    from meshkit import upstream
    from meshkit.catalog import CatalogError

    root = _root(args)
    # One file for both would leave the Markdown pointing at a JSON it overwrote.
    if args.json and args.markdown and _same_file(args.json, args.markdown):
        raise SystemExit(f"meshkit: --json and --markdown are the same file: {args.json}")
    previous_text = ""
    if args.previous:
        # Only a file that is not there is a first run. Anything else that
        # cannot be read (a directory, no permission) is an error: taken for a
        # first run, it would reset the baseline and lose what is new.
        try:
            previous_text = args.previous.read_text(encoding="utf-8")
        except FileNotFoundError:
            pass
        except (OSError, UnicodeDecodeError) as exc:
            raise SystemExit(f"meshkit: cannot read {args.previous}: {exc}") from None
    try:
        previous = upstream.read_previous(previous_text)
        report = upstream.run(root, upstream.GitHub(upstream.token()), only=args.fork,
                              previous=previous, lists=not args.no_lists)
    except (upstream.GitHubError, CatalogError) as exc:
        raise SystemExit(f"meshkit: {exc}") from None
    # The JSON first: it has no size limit, so it survives a Markdown that cannot fit.
    if args.json:
        args.json.write_text(json.dumps(report.as_json(), indent=2) + "\n", encoding="utf-8")
    try:
        markdown = upstream.render_markdown(report, json_url=args.json_url,
                                            json_written=bool(args.json))
    except upstream.GitHubError as exc:
        raise SystemExit(f"meshkit: {exc}") from None
    if args.markdown:
        args.markdown.write_text(markdown, encoding="utf-8")
        level = sum(f.level for f in report.forks)
        print(f"wrote {args.markdown}: {level} of {len(report.forks)} forks level with upstream")
    else:
        sys.stdout.write(markdown)
    return 0


# ------------------------------------------------------------------------ audit

def cmd_audit(args) -> int:
    from meshkit import audit, upstream
    from meshkit.catalog import CatalogError

    root = _root(args)
    # A narrowed run measures only part of what the committed audit covers:
    # written over audit/audit.md, it would replace every other row with these
    # few. So it writes only where it is told to.
    narrowed = ("--repo" if args.repo else "--only" if args.only
                else "--forks-only" if args.forks_only else None)
    if narrowed and not (args.markdown and args.json):
        raise SystemExit(f"meshkit: {narrowed} audits only part of the catalog and its "
                         "candidates; give --markdown and --json, so audit/audit.md is "
                         "not replaced")
    markdown_path = args.markdown or root / "audit" / "audit.md"
    json_path = args.json or root / "audit" / "audit.json"
    if _same_file(markdown_path, json_path):
        raise SystemExit(f"meshkit: --json and --markdown are the same file: {json_path}")
    cache = (args.cache or audit.default_cache()).absolute()
    # Before the clones, not after: a first run fetches about 10 GB, and a
    # folder that cannot be made should say so first.
    for path in (markdown_path, json_path):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise SystemExit(f"meshkit: cannot write {path}: {exc}") from None
    print(f"cache: {cache}")
    try:
        report = audit.run(root, upstream.GitHub(upstream.token()), cache,
                           lists=not args.forks_only, only=args.only, repos=args.repo,
                           update=not args.no_fetch, workers=args.workers,
                           timeout=args.timeout * 60)
    except (upstream.GitHubError, CatalogError, audit.SelectionError) as exc:
        raise SystemExit(f"meshkit: {exc}") from None
    json_path.write_text(json.dumps(report.as_json(), indent=1) + "\n", encoding="utf-8")
    # The Markdown links to the JSON written with it, wherever that is. On
    # another drive no relative path reaches it, and an absolute one would put
    # this machine's paths in the report: it is named, not linked.
    try:
        link = Path(os.path.relpath(json_path.absolute(),
                                    markdown_path.absolute().parent)).as_posix()
    except ValueError:
        link = None
    markdown_path.write_text(audit.render_markdown(report, json_link=link,
                                                   json_name=json_path.name),
                             encoding="utf-8")
    robots = sum(len(r.robots) for r in report.repos)
    failed = sum(1 for r in report.repos if r.error)
    print(f"wrote {markdown_path} and {json_path}: {robots} robots in "
          f"{len(report.repos)} repositories; {failed} could not be audited")
    return 0


def _same_file(a: Path, b: Path) -> bool:
    """Whether two paths name one file: by spelling, or as links to it."""
    if a.resolve() == b.resolve():
        return True
    try:
        return a.exists() and b.exists() and os.path.samefile(a, b)
    except OSError:
        return False


# ------------------------------------------------------------------------- main

def _smooth_angle(text: str) -> float:
    """Between 0 and 180 degrees, ends excluded: 0 smooths nothing and 180 everything,
    and neither is a choice anyone means."""
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None
    if not 0 < value < 180:
        raise argparse.ArgumentTypeError(f"must be between 0 and 180 degrees, not {value:g}")
    return value


def _tolerance(text: str) -> float:
    """A finite number, not below 0. NaN compares false with everything, so it would
    pass any measurement; a negative one would fail every mesh."""
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError(f"must be a finite number, 0 or more, not {text}")
    return value


def _batch_size(text: str) -> int:
    """At least 1: a zero step crashes the batching, and a negative one converts
    nothing and reports success."""
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a whole number: {text!r}") from None
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, not {value}")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="meshkit",
        description="Convert and verify robot description meshes in the kinema catalog.")
    parser.add_argument("--version", action="version", version=f"meshkit {__version__}")
    parser.add_argument("--root", type=Path, help="catalog checkout (default: found from cwd)")
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor", help=f"check Blender ({ENV_VAR}), importer and glTF support")
    doctor.set_defaults(func=cmd_doctor)

    index = sub.add_parser("index", help="build catalog.json from catalog/*.yaml")
    index.add_argument("--check", action="store_true",
                       help="write nothing; fail if catalog.json is stale or the catalog "
                            "has problems")
    index.set_defaults(func=cmd_index)

    up = sub.add_parser("upstream", help="report how far each fork is behind its upstream")
    up.add_argument("--fork", action="append", help="limit to a submodule (repeatable)")
    up.add_argument("--previous", type=Path,
                    help="the last report, Markdown or JSON: what is new is measured "
                         "against it (a missing file is a first run)")
    up.add_argument("--markdown", type=Path, help="write the report here (default: print it)")
    up.add_argument("--json", type=Path, help="also write the report as JSON")
    up.add_argument("--json-url", help="where the JSON report will be published; the "
                                       "Markdown links there for what it leaves out")
    up.add_argument("--no-lists", action="store_true",
                    help="skip the lists of candidate descriptions")
    up.set_defaults(func=cmd_upstream)

    au = sub.add_parser("audit", help="measure and score every robot, the catalog's and the "
                                      "candidates'")
    au.add_argument("--only", action="append",
                    help="limit to a fork, a repository (owner/name) or a list key "
                         "(repeatable)")
    au.add_argument("--repo", action="append",
                    help="audit a GitHub repository (owner/name or URL), listed or not; "
                         "only what --repo and --only name is measured (repeatable; "
                         "needs --markdown and --json)")
    au.add_argument("--forks-only", action="store_true",
                    help="the catalog's forks alone, no candidates")
    au.add_argument("--cache", type=Path,
                    help="where candidates are cloned (default: outside the repository, "
                         "in the user cache)")
    au.add_argument("--no-fetch", action="store_true",
                    help="measure the clones as they are; clone only what is missing")
    au.add_argument("--workers", type=_batch_size, default=4,
                    help="repositories cloned and measured at once (default 4)")
    au.add_argument("--timeout", type=_batch_size, default=20,
                    help="minutes one repository may take to measure (default 20)")
    au.add_argument("--markdown", type=Path, help="default: audit/audit.md")
    au.add_argument("--json", type=Path, help="default: audit/audit.json")
    au.set_defaults(func=cmd_audit)

    scan_p = sub.add_parser("scan", help="classify .dae files as visual / collision")
    scan_p.add_argument("--fork", action="append", help="limit to a submodule (repeatable)")
    scan_p.add_argument("--all-formats", action="store_true",
                        help="every format convert takes (.dae, .stl, .obj), not .dae alone")
    output = scan_p.add_mutually_exclusive_group()
    output.add_argument("--list", choices=["visual", "collision", "unreferenced"])
    scan_p.add_argument("--unresolved", action="store_true",
                        help="also list references that could not be resolved")
    output.add_argument("--json", action="store_true")
    scan_p.set_defaults(func=cmd_scan)

    conv = sub.add_parser("convert", help="convert visual .dae, .stl and .obj meshes to "
                          "verified .glb")
    # One or the other: given both, one selection would be silently dropped.
    which = conv.add_mutually_exclusive_group()
    which.add_argument("--fork", action="append", help="convert a submodule's visual meshes")
    which.add_argument("--file", action="append",
                       help="convert specific .dae, .stl or .obj files")
    conv.add_argument("--out", type=Path, help="write under this directory instead of in place")
    conv.add_argument("--report", type=Path, help="report path (default: out/meshkit/)")
    conv.add_argument("--batch-size", type=_batch_size, default=25)
    conv.add_argument("--force", action="store_true",
                      help="redo meshes whose .glb exists -- but never one meshkit.lock.json "
                           "records as yours, or one changed since meshkit wrote it")
    conv.add_argument("--dry-run", action="store_true")
    conv.add_argument("--tolerance-position", type=_tolerance, default=Tolerance().position)
    conv.add_argument("--tolerance-area", type=_tolerance, default=Tolerance().area)
    conv.add_argument("--tolerance-normals", type=_tolerance, default=Tolerance().normals,
                      help="degrees: a smoothed mesh's normals (p99.9) from what smoothing "
                           "by angle makes; a kept .dae's from the file's, per percentile")
    conv.add_argument("--smooth-angle", type=_smooth_angle, default=SMOOTH_ANGLE,
                      help="degrees: every mesh (but a .dae kept with --keep-dae-normals) "
                           "is smoothed where faces meet at under "
                           f"this (default {SMOOTH_ANGLE:g})")
    conv.add_argument("--keep-dae-normals", action="store_true",
                      help="keep a .dae's own normals instead of smoothing it, for "
                           "shading it means; checked against the file's")
    conv.add_argument("--allow-importer-drift", action="store_true")
    conv.set_defaults(func=cmd_convert)

    wi = sub.add_parser("wire", help="point a catalog entry's visual meshes at the GLBs "
                        "convert wrote, in its fork's description files")
    wi_which = wi.add_mutually_exclusive_group(required=True)
    wi_which.add_argument("--entry", action="append",
                          help="a catalog entry id (repeatable)")
    wi_which.add_argument("--fork", action="append",
                          help="every catalog entry of a submodule (repeatable)")
    wi.add_argument("--unwire", action="store_true",
                    help="point them back at the meshes the GLBs were converted from")
    wi.add_argument("--dry-run", action="store_true", help="report; change nothing")
    wi.set_defaults(func=cmd_wire)

    ver = sub.add_parser("verify", help="check GLBs you coloured against what meshkit wrote, "
                         "and record those that pass as yours")
    ver_which = ver.add_mutually_exclusive_group(required=True)
    ver_which.add_argument("glb", nargs="*", type=Path, default=[])
    ver_which.add_argument("--fork", action="append",
                           help="every GLB a submodule's meshkit.lock.json records")
    ver.add_argument("--no-record", action="store_true",
                     help="check only; leave the lock as it is")
    ver.add_argument("--tolerance-position", type=_tolerance, default=Tolerance().position)
    ver.add_argument("--tolerance-area", type=_tolerance, default=Tolerance().area)
    ver.add_argument("--tolerance-normals", type=_tolerance, default=Tolerance().normals)
    ver.set_defaults(func=cmd_verify)

    ed = sub.add_parser("edit", help="colour a GLB in Blender; it is put back only if it "
                        "passes verify")
    ed.add_argument("glb", type=Path)
    ed.add_argument("--script", type=Path,
                    help="run this Python script on it in a headless Blender, instead of "
                         "opening a window")
    ed.add_argument("--workdir", type=Path,
                    help="where the .blend and the logs go (default: out/meshkit/edit-*)")
    ed.set_defaults(func=cmd_edit)

    bu = sub.add_parser("build", help="a family of the catalog as a release zip: "
                        "<family>-glb.zip, a ROS 2 package for RViz and Gazebo, or with "
                        "--blend <family>-blend.zip, rigged assets for Blender")
    # Not required=True: an empty list of families satisfies it. cmd_build
    # gives the usage error itself.
    bu_which = bu.add_mutually_exclusive_group()
    bu_which.add_argument("family", nargs="*", default=[])
    bu_which.add_argument("--all", action="store_true", help="every family in catalog.json")
    bu.add_argument("--out", type=Path, help="where the zips go (default: dist/, which "
                    "git ignores)")
    bu.add_argument("--version", default="0.0.0", type=_package_version,
                    help="the packages' version, MAJOR.MINOR.PATCH (default: 0.0.0)")
    bu.add_argument("--blend", action="store_true",
                    help="build <family>-blend.zip instead: one asset .blend per robot, "
                         "rigged by Kinema and shaded by Mesh Polish. Needs Blender")
    bu.add_argument("--kinema", type=Path, metavar="ZIP",
                    help="Kinema's release zip for this system (default: $KINEMA_ZIP)")
    bu.add_argument("--mesh-polish", type=Path, metavar="ZIP",
                    help="Mesh Polish's release zip (default: $MESH_POLISH_ZIP)")
    bu.set_defaults(func=cmd_build, usage_error=bu.error)
    return parser


def _package_version(text: str) -> str:
    from meshkit.build import BuildError, check_version

    try:
        return check_version(text)
    except BuildError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def cmd_build(args) -> int:
    from meshkit.build import MESH_SUFFIXES, BuildError, build_glb, families
    from meshkit.catalog import CatalogError
    from meshkit.scan import Scanner

    if not args.all and not args.family:
        args.usage_error("name a family, or --all")
    if not args.blend and (args.kinema or args.mesh_polish):
        args.usage_error("--kinema and --mesh-polish go with --blend")
    root = _root(args)
    try:
        known = families(root)
    except CatalogError as exc:
        raise SystemExit(f"meshkit: {exc}") from None
    chosen = known if args.all else list(dict.fromkeys(args.family))
    if not chosen:
        raise SystemExit("meshkit: catalog.json has no families to build")
    unknown = [f for f in chosen if f not in known]
    if unknown:
        raise SystemExit(f"meshkit build: no such family: {', '.join(unknown)} "
                         f"(families: {', '.join(sorted(known))})")
    out = args.out or root / "dist"
    make = build_glb
    if args.blend:
        from meshkit.blend import build_blend, find_addons

        try:
            addons = find_addons({"kinema": args.kinema, "mesh_polish": args.mesh_polish})
            make = partial(build_blend, blender=find_blender(), addons=addons)
        except (BuildError, BlenderNotFound) as exc:
            raise SystemExit(f"meshkit: {exc}") from None
    scanner = Scanner(root, suffixes=MESH_SUFFIXES)
    scanner.index()
    failed = []
    for family in chosen:
        try:
            make(root, family, out, version=args.version, scanner=scanner)
        except (BuildError, OSError) as exc:     # OSError: a file that cannot be read
            print(f"meshkit: {exc}")
            failed.append(family)
    if failed:
        print(f"not built: {', '.join(failed)}")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
