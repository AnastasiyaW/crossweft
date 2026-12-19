"""Command line: `crossweft <command>` (also `python -m crossweft`)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__, discover, engine, harness, hooks, importers, mcp, runner


def _config(args: argparse.Namespace) -> engine.Config:
    root = Path(args.root).resolve() if args.root else engine.find_repo_root(Path.cwd())
    return engine.load_config(root)


def _declare_agent(root: Path, launcher: str, set_harness: bool, dry_run: bool) -> list[str]:
    """Record in crossweft.json what the installed harness relies on:
    agent.command, the one declared way the hooks start crossweft (what `check`
    compares them with), and agent.harness = true unless it is explicitly
    false. Returns the notes; raises OSError when the file cannot be written."""
    config_path = root / engine.CONFIG_FILE
    data = json.loads(config_path.read_text(encoding="utf-8"))   # load_config validated it
    agent = data.setdefault("agent", {})
    notes = []
    if agent.get("harness") is False:
        # an explicit opt-out is a decision, not a gap to fill in
        engine.out(f"[NOTE] {engine.CONFIG_FILE}: agent.harness is false, so `crossweft check` "
                   "does not guard the harness; left as it is (set it to true to guard it)")
    elif set_harness and agent.get("harness") is not True:
        agent["harness"] = True
        notes.append(f"{engine.CONFIG_FILE}: set agent.harness = true, so `crossweft check` "
                     "fails when the harness goes missing")
    if launcher != agent.get("command", harness.DEFAULT_COMMAND):
        agent["command"] = launcher
        notes.append(f"{engine.CONFIG_FILE}: agent.command = `{launcher}` -- how the hooks start "
                     "crossweft; `crossweft check` accepts only hooks that start it this way")
    if notes and not dry_run:
        harness.write_text(config_path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    for note in notes:
        engine.out(f"[{'DRY' if dry_run else 'OK'}] {note}")
    return notes


def run_agents(cfg: engine.Config, command: str | None, dry_run: bool) -> int:
    try:
        # --command replaces the declared launcher (and is recorded below)
        launcher = command.strip() if command is not None else \
            harness.configured_command(cfg.root)
        if not launcher:
            raise harness.HarnessError("--command must not be empty")
        changes = harness.install(cfg.root, cfg.model_dir.as_posix(), launcher, dry_run)
    except harness.HarnessWriteError as exc:
        engine.out(f"[ERR] {exc}")     # says itself what was written before the failure
        return 2
    except harness.HarnessError as exc:
        engine.out(f"[ERR] {exc} -- nothing was written")
        return 2
    for change in changes:
        engine.out(f"[{'DRY' if dry_run else 'OK'}] {change}")
    try:
        changes += _declare_agent(cfg.root, launcher, True, dry_run)
    except OSError as exc:
        engine.out(f"[ERR] could not write {engine.CONFIG_FILE} ({exc}); the harness files "
                   "above were written")
        return 2
    if not changes:
        engine.out("[OK] the agent harness is already in place")
    else:
        engine.out(f"{len(changes)} change(s) {'would be made' if dry_run else 'made'}. Commit "
                   "them: every agent that opens this repository gets the seam hooks, the rules "
                   "and the skill.")
    return 0


def _positive_int(text: str) -> int:
    """--limit 0 would print "no candidates" without looking: refuse it."""
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number") from None
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, not {value}")
    return value


def _skip_hook(message: str) -> None:
    """argparse's error() for a `crossweft hook` call. Its default exits 2, which
    blocks an agent at Stop: skip the hook with exit 1 instead, which the agent
    shows as a non-blocking notice (see hooks.run_hook)."""
    sys.stderr.write(f"crossweft hook: {message} -- skipped (is the hook configuration "
                     "newer than crossweft?)\n")
    sys.exit(1)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="crossweft",
        description="Every hand-written seam needs a guard: keep the places where components "
                    "meet in agreement across languages.")
    parser.add_argument("--version", action="version", version=f"crossweft {__version__}")
    parser.add_argument("--root", help="repository root (default: walk up to crossweft.json)")
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    init = sub.add_parser("init", help="create crossweft.json, an empty model and the agent "
                                       "harness",
        description="Create crossweft.json, an empty model and the agent harness.",
        epilog="Example: crossweft init --example && crossweft check")
    init.add_argument("--language", default="en", help="generated docs language (en, ru)")
    init.add_argument("--no-agents", action="store_true",
                      help="do not install the agent harness (see `crossweft agents`)")
    init.add_argument("--example", action="store_true",
                      help="also write a tiny working two-file example (Python + TypeScript) "
                           "that `crossweft check` guards; refuses if crossweft-example/ exists")
    init.add_argument("--command", dest="launcher", default=harness.DEFAULT_COMMAND,
                      help="how the hooks start crossweft, recorded as agent.command "
                           "(default: crossweft)")

    agents = sub.add_parser("agents", help="make the repository carry its agent harness: "
                                           "hooks, AGENTS.md rules, skill",
        description="Write or repair the agent harness: Claude Code hooks, the AGENTS.md "
                    "block and the crossweft skill.",
        epilog="Example: crossweft agents --command 'python -m crossweft'")
    agents.add_argument("--command", dest="launcher", default=None,
                        help="how the hooks start crossweft, recorded as agent.command in "
                             "crossweft.json (default: agent.command, else crossweft; e.g. "
                             "'python -m crossweft' for a vendored copy)")
    agents.add_argument("--dry-run", action="store_true", help="print what would change")

    check = sub.add_parser("check", help="verify the model against the code",
        description="Verify every guard, anchor, route and finding in the model against the "
                    "code.",
        epilog="exit codes: 0 = consistent; 1 = problems (each printed with its key); "
               "2 = no verdict: the config or model could not be read or validated, or "
               "nothing was scanned -- never a pass. "
               "Example: crossweft check --format github")
    check.add_argument("--format", choices=("text", "json", "github", "sarif"), default="text",
                       help="output: text (default), json, github annotations, or SARIF 2.1.0")
    check.add_argument("--json", action="store_true", help="same as --format json")
    check.add_argument("--changed", metavar="REV",
                       help="run only the guards that read a file changed since REV (committed, "
                            "staged, unstaged or untracked); the full check runs instead when "
                            "the map, the lock, a joint plugin or the change set itself changed "
                            "or cannot be read. Output says `changed-only: N of M guards`")
    check.add_argument("--incremental", action="store_true",
                       help="--changed against the last commit at which the check passed on a "
                            "clean work tree (kept in the git directory), else the full check; "
                            "a pass on a clean tree moves that commit forward. For hooks and "
                            "pre-commit on large repositories; a release still runs `check`")

    render = sub.add_parser("render", help="write the generated docs and viewer",
        description="Write the generated Markdown pages and viewer.html into output_dir.",
        epilog="Example: crossweft render --check")
    render.add_argument("--check", action="store_true", help="only verify they are up to date")

    show = sub.add_parser("show", help="print one entity and its neighbours",
        description="Print one block, link, flow, data item, guard or finding, and what "
                    "it connects to.",
        epilog="Example: crossweft show join:api-version")
    show.add_argument("id", help="an id, bare or as kind:id the way check, impact and hooks "
                                 "print it (a problem key works too)")

    actions = sub.add_parser("actions", help="trace every UI control to its handler",
        description="Print, for each control of the model's ui_actions, every hop that takes "
                    "it (a dispatch table, a registry, a handler's route) and where. A click "
                    "smoke test can read --json to know what to press and what to expect.",
        epilog="Example: crossweft actions --json ui:admin-buttons")
    actions.add_argument("id", nargs="?", help="one ui_actions id (bare or ui:<id>)")
    actions.add_argument("--json", action="store_true", help="machine-readable output")
    actions.add_argument("--map", metavar="FILE",
                         help="write the button map (Markdown: what each control does by its "
                              "help, the code, the help section, the attest state) to FILE; "
                              "'-' prints it")

    fb = sub.add_parser("fallbacks", help="map every place the code carries on after a failure, "
                                          "and the owner's decision on each",
        description="Without an action: list every fallback site in fallbacks.include with its "
                    "registry status (unregistered, proposed, approved, rejected). `propose` "
                    "registers sites for a decision (the agent's step); `decide` approves or "
                    "rejects one (the owner's step, signed when fallbacks.signers is set).",
        epilog="Examples: crossweft fallbacks --status proposed | crossweft fallbacks propose "
               "--all --reason 'inventory' | crossweft fallbacks decide FB-0003 reject "
               "--reason 'let it fail' --by owner")
    fb.add_argument("action", nargs="?", choices=["propose", "decide"])
    fb.add_argument("targets", nargs="*", help="propose: site keys or ids; decide: <id> "
                                               "approve|reject")
    fb.add_argument("--status", choices=["unregistered", "proposed", "approved", "rejected"])
    fb.add_argument("--json", action="store_true", help="machine-readable output")
    fb.add_argument("--md", metavar="PATH", help="also write the map as Markdown (repo-relative)")
    fb.add_argument("--all", action="store_true", help="propose: every unregistered site")
    fb.add_argument("--behavior", help="propose: what the code does when it fails here")
    fb.add_argument("--reason", default="", help="why (propose) / the decision's reason (decide)")
    fb.add_argument("--by", help="who proposes / decides")
    fb.add_argument("--wrapper", action="store_true",
                    help="propose: the site's function is a fallback wrapper; list its calls")
    fb.add_argument("--key", help="decide: the owner's SSH key when fallbacks.signers is set")

    ct = sub.add_parser("contracts", help="list every weakened contract (requires, ensures, "
                                          "tolerance, assumption) since the base, and its decision",
        description="Without an action: compare the claims of the tree with the base commit "
                    "(merge base with contracts.base, or HEAD^1 on the base itself) and list each "
                    "weakening with its decision. `propose` puts them up (the agent's step); "
                    "`decide` approves or rejects one (the owner's step, signed when "
                    "contracts.signers is set). `check` fails on every one not approved.",
        epilog="Examples: crossweft contracts --base origin/master | crossweft contracts propose "
               "'contracts/x.json#/tolerance/abs' --reason 'measured 3e-6 on ARM' | crossweft "
               "contracts decide CT-0001 approve --reason 'ok' --by owner")
    ct.add_argument("action", nargs="?", choices=["propose", "decide"])
    ct.add_argument("targets", nargs="*", help="propose: path#pointer keys; decide: <id> "
                                               "approve|reject")
    ct.add_argument("--base", help="git ref to compare with (default contracts.base, or "
                                   "$CROSSWEFT_CONTRACTS_BASE)")
    ct.add_argument("--json", action="store_true", help="machine-readable output")
    ct.add_argument("--all", action="store_true", help="propose: every undecided weakening")
    ct.add_argument("--reason", default="", help="why (propose) / the decision's reason (decide)")
    ct.add_argument("--by", help="who proposes / decides")
    ct.add_argument("--key", help="decide: the owner's SSH key when contracts.signers is set")

    impact = sub.add_parser("impact", help="which seams a change touches, and where the other "
                                           "side of each lives",
        description="List the seams that run through the changed (or given) files, the file "
                    "on the other side of each, and the guard that compares them.",
        epilog="Example: crossweft impact server/main.go")
    impact.add_argument("--base", help="also count committed work since the merge-base with "
                                       "this ref (e.g. origin/main)")
    impact.add_argument("--json", action="store_true", help="machine-readable output")
    impact.add_argument("paths", nargs="*", help="explicit files/dirs instead of git changes")

    attest = sub.add_parser("attest", help="record that the regions of a pair were read and "
                                           "agree",
        description="Record in the lock file that every region of a pair was re-read and "
                    "agrees.",
        epilog='Example: crossweft attest price-rounding --reason "both round half-up"')
    attest.add_argument("ids", nargs="*", help="pair ids (with --ui: control ids)")
    attest.add_argument("--ui", metavar="ID",
                        help="a ui_action with 'docs': attest the help section of each named "
                             "control against the code behind it")
    attest.add_argument("--reason", help="what you compared (required, lands in the lock file)")
    attest.add_argument("--all", action="store_true", help="every changed or unattested pair")
    attest.add_argument("--prune", action="store_true",
                        help="drop lock entries for pairs the model no longer declares")
    attest.add_argument("--other-side-unchanged", dest="other_side_unchanged",
                        action="store_true",
                        help="only some regions changed and you re-read the others: they are "
                             "already equivalent (otherwise attest refuses)")

    base = sub.add_parser("baseline",
                          help="record every current problem as open findings (adopting in a "
                               "repo with existing drift); new drift still fails",
        description="Record every current problem as open findings, one per category, when "
                    "adopting crossweft in a repository with existing drift.",
        epilog='Example: crossweft baseline --owner platform --next-step "fix before 1.0"')
    base.add_argument("--owner", help="who owns the recorded drift (required)")
    base.add_argument("--next-step", dest="next_step", help="what happens next (required)")
    base.add_argument("--file", default="90-baseline.json",
                      help="model file to create (default: 90-baseline.json)")

    disc = sub.add_parser("discover", help="list seams that exist in the code but not on the map",
        description="List values typed into two languages that no guard reads yet, each with "
                    "a ready-to-paste guard whose regexes were tried on the files.",
        epilog="Example: crossweft discover --limit 5")
    disc.add_argument("--json", action="store_true", help="machine-readable output")
    disc.add_argument("--limit", type=_positive_int, default=20,
                      help="how many candidates to list (at least 1)")

    imp = sub.add_parser("import", help="print guards for a seam whose one side is a schema "
                                        "(OpenAPI JSON or .proto) and the other hand-written",
        description="Print ready-to-paste sets and joins that compare a schema with a "
                    "hand-written file. Exit 0 = guards printed, 1 = nothing matched, "
                    "2 = schema unreadable.",
        epilog="Example: crossweft import openapi api/openapi.json --against web/src/api.ts")
    imp.add_argument("format", choices=("openapi", "proto"),
                     help="schema format (OpenAPI 3.x as JSON only: no YAML parser in stdlib)")
    imp.add_argument("spec", help="the schema file (OpenAPI 3.x .json, or .proto)")
    imp.add_argument("--against", required=True, help="the hand-written file on the other side")
    imp.add_argument("--link", help="link id to put on every suggested guard")
    imp.add_argument("--json", action="store_true", help="machine-readable output")

    val = sub.add_parser("validators", help="run every validate_*.py and prove each did work",
        description="Run every validate_*.py; fail any that scanned nothing, lacks a real "
                    "self-test, or reports a finding.",
        epilog="Example: crossweft validators --self-test")
    val.add_argument("--dir", help="validators directory (default: validators.dir in "
                                   "crossweft.json)")
    val.add_argument("--self-test", action="store_true", help="prove the runner itself works")
    val.add_argument("--incremental", action="store_true",
                     help="reuse a phase that passed last time when nothing it read changed "
                          "(for the stop hook; CI runs everything)")
    val.add_argument("--report", metavar="FILE",
                     help="also write every row (verdict, detail, the validators.ci entry) as "
                          "JSON to FILE once the suite ran")

    hook = sub.add_parser("hook", help="agent hook adapter (reads the agent's JSON on stdin)",
        description="Agent hook adapter: read the agent's JSON on stdin and answer in that "
                    "agent's format. Never exits 2.",
        epilog="Example: crossweft hook claude-code stop < payload.json")
    # validated by hooks.run_hook, not by argparse: a usage error exits 2, which
    # blocks an agent at Stop (see run_hook)
    hook.add_argument("agent", nargs="?", help=f"one of {', '.join(hooks.AGENTS)}")
    hook.add_argument("event", nargs="?", help=f"one of {', '.join(hooks.EVENTS)}")
    hook.add_argument("--from-plugin", action="store_true",
                      help="called by the Claude Code plugin: stay quiet when the project's "
                           "own hooks already run crossweft")
    hook.error = _skip_hook   # type: ignore[method-assign]

    sub.add_parser("mcp", help="read-only MCP server on stdio for coding agents",
        description="Serve check, impact, show, discover and other_side as tools of a "
                    "read-only MCP server on stdio.",
        epilog="Example: claude mcp add crossweft -- crossweft mcp")

    sub.add_parser("self-test", help="run the engine and runner self-tests (planted fixtures)",
        description="Run the engine and validator-runner self-tests on planted fixtures.")

    report = sub.add_parser("report", help="write the map with what the check found on it (HTML)",
        description="Run the full check and write the map page with every problem placed on its "
                    "link or block, a routes table (on the map / served / called) and the button "
                    "chains. Not compared by `render --check`: it shows the code as it is now. "
                    "Exit code as `check`.",
        epilog="Example: crossweft report --out build/crossweft-report.html")
    report.add_argument("--out", help="file to write (default: <output_dir>/report.html)")
    report.add_argument("--json", action="store_true", help="print the report data instead")

    sig = sub.add_parser("signals", help="print the alarm rules the map implies (JSON catalog)",
        description="Turn meta.signals and the signals of blocks, links and flows into a catalog "
                    "of alarm rules for the ops alert router: health checks, heartbeats, "
                    "request/error/latency per HTTP link, queue depth and age, dead letters, "
                    "synthetic probes per flow and the always-firing watchdog. Exit 1 when a "
                    "current entry lacks a signal it needs, 2 when the map has no meta.signals.",
        epilog="Examples: crossweft signals --out build/signals.json; "
               "crossweft signals --format loki --selector-default "
               "'{service_name=\"{service}\"}' --out rules/shop.yaml")
    sig.add_argument("--out", help="file to write (default: print to stdout)")
    sig.add_argument("--format", choices=("json", "loki", "grafana"), default="json",
                     help="json: the catalog; loki: Loki ruler rule groups; grafana: Grafana "
                          "alerting provisioning (log-based rules only, see docs/signals.md)")
    sig.add_argument("--selector", action="append", default=[], metavar="SERVICE=SELECTOR",
                     help="LogQL stream selector of one service's logs (repeatable)")
    sig.add_argument("--selector-default", metavar="TEMPLATE",
                     help="selector for services without --selector, with a {service} placeholder")
    sig.add_argument("--parser", choices=("json", "logfmt"), default="json",
                     help="how the log lines are parsed (default json)")
    sig.add_argument("--status-field", default="status", help="HTTP status field (default status)")
    sig.add_argument("--route-field", default="route", help="route pattern field (default route)")
    sig.add_argument("--latency-field", help="request duration field; p95 rules only when given")
    sig.add_argument("--latency-unit", choices=("ns", "us", "ms", "s"), default="ms",
                     help="unit of --latency-field (default ms)")
    sig.add_argument("--datasource-uid", help="Grafana Loki data source uid (--format grafana)")

    sub.add_parser("doctor", help="show which installed copy runs and whether another shadows it",
        description="Print the version, the package path and the interpreter, and list every "
                    "crossweft installed on this interpreter's path. Exit 1 when copies of "
                    "different versions are installed side by side.",
        epilog="Example: python -m crossweft doctor")
    return parser


def _doctor() -> int:
    """Two installs (site-packages and the user site) shadow each other silently:
    `--version` names only the copy that won. List them all."""
    import importlib.metadata

    running = Path(__file__).resolve().parent
    print(f"crossweft {__version__}")
    print(f"running: {running}")
    print(f"python:  {sys.executable}")
    seen: list[tuple[str, Path]] = []
    for dist in importlib.metadata.distributions():
        if (dist.metadata["Name"] or "").lower() != "crossweft":
            continue
        location = Path(str(dist.locate_file(""))).resolve()
        # one location may hold leftover metadata of several versions (an upgrade
        # interrupted by a locked file): each is listed, it is part of the mess
        if (dist.version, location) not in seen:
            seen.append((dist.version, location))
    if not seen:
        print("installs: none found by package metadata (run from a source tree?)")
        return 0
    print("installs (first on the path is the one `import crossweft` loads):")
    for version, location in seen:
        mark = "  <- running" if running.parent == location else ""
        print(f"  {version:<10} {location}{mark}")
    versions = {version for version, _ in seen} | {__version__}
    if len(versions) > 1:
        print(f"WARNING: {len(seen)} installs of different versions ({', '.join(sorted(versions))}); "
              "the interpreter and the working directory decide which one runs. "
              "Remove every copy (python -m pip uninstall -y crossweft, repeated until pip finds "
              "none), then install once.")
        return 1
    return 0


def _hook_stdin() -> bytes | str:
    """The agent's payload as bytes, so run_hook decodes it as UTF-8 whatever the
    console code page is. A stdin replaced in-process by a text stream (no
    .buffer) is already decoded; no stdin at all is an empty payload."""
    if sys.stdin is None:
        return b""
    stream = getattr(sys.stdin, "buffer", None)
    return stream.read() if stream is not None else sys.stdin.read()


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    if "hook" in (sys.argv[1:] if argv is None else argv):
        # a usage mistake before the subcommand (`--root` without its value)
        # is still a hook call: never exit 2
        parser.error = _skip_hook   # type: ignore[method-assign]
    args, unknown = parser.parse_known_args(argv)
    command = args.command
    if unknown:
        if command != "hook":
            parser.error(f"unrecognized arguments: {' '.join(unknown)}")
        # a hook configured by a newer crossweft must not be blocked by usage
        sys.stderr.write(f"crossweft hook: ignoring unknown argument(s) {' '.join(unknown)} "
                         "(is the hook configuration newer than crossweft?)\n")
    if command is None:
        parser.print_help()
        return 2
    if command == "doctor":
        return _doctor()
    if command == "self-test":
        code = engine.self_test() or runner._run_self_test()
        plugins = engine.run_joint_self_tests(Path(args.root).resolve() if args.root else None)
        return code or plugins
    if command == "hook":
        return hooks.run_hook(args.agent, args.event, _hook_stdin(),
                              from_plugin=args.from_plugin)
    if command == "mcp":
        # the root is resolved per tool call, so a missing crossweft.json is a
        # tool error the client sees, not a server that never starts
        return mcp.serve(args.root)
    if command == "init":
        root = Path(args.root).resolve() if args.root else Path.cwd()
        launcher = args.launcher.strip()
        if not launcher:
            engine.out("[ERR] --command must not be empty -- nothing written")
            return 2
        code = engine.run_init(root, args.language, agents=not args.no_agents,
                               command=launcher, example=args.example)
        if code == 0 and not args.no_agents:
            try:
                _declare_agent(root, launcher, False, dry_run=False)
            except OSError as exc:
                engine.out(f"[ERR] could not record agent.command in {engine.CONFIG_FILE} "
                           f"({exc}); `crossweft check` fails until it matches the hooks")
                return 2
        return code
    if command == "validators" and args.self_test:
        return runner._run_self_test()
    try:
        cfg = _config(args)
    except engine.ModelError as exc:
        fmt = "json" if command == "check" and args.json else getattr(args, "format", None)
        if command == "check" and fmt in ("json", "sarif"):
            # a machine format owns stdout: still one document, ok false, exit 2
            print(engine.config_error_document(str(exc), fmt))
        else:
            engine.out(f"[ERR] {exc}")
        return 2
    if command == "check":
        if args.incremental and args.changed:
            engine.out("[ERR] --incremental and --changed are exclusive: --incremental picks "
                       "the revision itself")
            return 2
        return engine.run_check(cfg, "json" if args.json else args.format, args.changed,
                                incremental=args.incremental)
    if command == "render":
        return engine.run_render(cfg, check_only=args.check)
    if command == "report":
        from . import report as report_module
        return report_module.run_report(cfg, args.out, args.json)
    if command == "signals":
        from . import signals as signals_module
        from . import signals_export
        selectors = {}
        for item in args.selector:
            service, sep, selector = item.partition("=")
            if not sep or not service.strip():
                engine.out(f"[ERR] --selector '{item}': expected SERVICE=SELECTOR")
                return 2
            selectors[service.strip()] = selector.strip()
        options = signals_export.LogOptions(
            selectors=selectors, selector_default=args.selector_default, parser=args.parser,
            status_field=args.status_field, route_field=args.route_field,
            latency_field=args.latency_field, latency_unit=args.latency_unit,
            datasource_uid=args.datasource_uid)
        return signals_module.run_signals(cfg, args.out, args.format, options)
    if command == "show":
        return engine.run_show(cfg, args.id)
    if command == "actions":
        return engine.run_actions(cfg, args.id, as_json=args.json, map_out=args.map)
    if command == "fallbacks":
        if args.action is None:
            return engine.run_fallbacks(cfg, args.status, as_json=args.json, markdown=args.md)
        if args.action == "propose":
            return engine.run_fallback_propose(cfg, args.targets, args.all, args.behavior,
                                               args.reason, args.by, args.wrapper)
        if len(args.targets) != 2:
            engine.out("[ERR] decide <id> approve|reject --reason '...' --by <name>")
            return 2
        return engine.run_fallback_decide(cfg, args.targets[0], args.targets[1], args.reason,
                                          args.by or "", args.key)
    if command == "contracts":
        if args.action is None:
            return engine.run_contracts(cfg, args.base, as_json=args.json)
        if args.action == "propose":
            return engine.run_contract_propose(cfg, args.targets, args.all, args.reason, args.by,
                                               args.base)
        if len(args.targets) != 2:
            engine.out("[ERR] decide <id> approve|reject --reason '...' --by <name>")
            return 2
        return engine.run_contract_decide(cfg, args.targets[0], args.targets[1], args.reason,
                                          args.by or "", args.key)
    if command == "impact":
        if args.base and args.paths:
            engine.out("[ERR] impact takes either --base or explicit paths, not both")
            return 2
        # paths on the command line are relative to where you are, not to the root
        paths = [p if Path(p).is_absolute() else str((Path.cwd() / p).resolve())
                 for p in args.paths]
        return engine.run_impact(cfg, args.base, paths, as_json=args.json)
    if command == "agents":
        return run_agents(cfg, args.launcher, args.dry_run)
    if command == "attest":
        return engine.run_attest(cfg, args.ids, args.reason, args.all, args.prune,
                                 args.other_side_unchanged, args.ui)
    if command == "baseline":
        return engine.run_baseline(cfg, args.owner, args.next_step, args.file)
    if command == "discover":
        return discover.run_discover(cfg, args.limit, args.json)
    if command == "import":
        return importers.run_import(cfg, args.format, args.spec, args.against, args.link,
                                    args.json)
    if command == "validators":
        directory = Path(args.dir) if args.dir else cfg.validators_dir
        if directory is None:
            engine.out("[ERR] no validators directory: pass --dir or set validators.dir in "
                       "crossweft.json")
            return 2
        if not directory.is_absolute():
            directory = cfg.root / directory
        return runner.run_validators(cfg.root, directory, cfg.validator_timeout,
                                     cfg.validator_timeouts, cfg.validator_exclude,
                                     incremental=args.incremental, ci=cfg.validator_ci,
                                     report=Path(args.report) if args.report else None)
    parser.print_help()
    return 2
