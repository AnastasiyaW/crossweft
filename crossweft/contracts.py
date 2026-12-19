"""Contracts: what a function requires, what it ensures, how close it must come to its
reference and what it takes on trust, kept as data -- and the owner's decision on every
change that weakens one.

An agent under pressure makes a red parity test green by raising its tolerance, makes a
property check pass by drawing its inputs from a narrower range, or drops the promise
that failed. Each of these weakens a claim nobody agreed to weaken, and the test then
proves less than it says. This module compares the claims of the tree with the claims of
a base commit and lists every weakening; `check` fails on each one that has no approved
decision in the registry (``contracts.registry`` in ``crossweft.json``), the same way it
fails on an unregistered fallback.

Three kinds of claim are read:

  documents   ``crossweft.contract.v1`` files (``contracts.include``): per entry point,
              ``requires``, ``ensures`` and ``assumptions`` (lists of items with an ``id``)
              and ``tolerance`` (numbers).
  tolerances  numbers under the keys ``contracts.tolerances.keys`` anywhere in the JSON
              files ``contracts.tolerances.include`` (generated reference cases).
  literals    numbers in code found by ``contracts.literals`` rules (a regex with one
              group and the direction that is looser), for a tolerance typed as a constant.

What weakens a claim:

  requires     any change: a wider domain accepts inputs nobody verified the ensures on,
               a narrower one (or a new requires) shrinks what every check drawn from it
               covers -- Rattle's "strengthening a requires" is the same loophole.
  ensures      dropped or changed (a new one only adds).
  assumptions  added or changed: the trusted base grew (a removed one only adds).
  tolerance    raised, added or removed (lowered only tightens).
  literal      moved in its looser direction, or gone.
  document     removed.

Standard library only; the compare functions are pure (values in, changes out).
"""

from __future__ import annotations

import dataclasses
import fnmatch
import hashlib
import json
import math
import re
import subprocess
from pathlib import Path

from . import fallbacks

SCHEMA = "crossweft.contract.v1"
SECTIONS = ("requires", "ensures", "assumptions")
DOC_KEYS = {"$comment", "schema", "id", "about", "entries", "requires", "ensures",
            "assumptions", "tolerance"}
ITEM_KEYS = {"id", "on", "range", "one_of", "kind", "text", "checked_by"}
STATUSES = ("proposed", "approved", "rejected")
ID_RE = re.compile(r"^CT-\d{4,}$")
SIGN_NAMESPACE = "crossweft-contracts"
ENTRY_FIELDS = {"id", "path", "pointer", "change", "before", "after", "digest", "reason",
                "status", "by", "at", "rev", "proposed_by", "sig"}
SIGNED_FIELDS = ("id", "path", "pointer", "change", "digest", "status", "reason", "by", "at",
                 "rev")
LOOSER = ("higher", "lower")


class ContractError(ValueError):
    pass


@dataclasses.dataclass(frozen=True)
class Change:
    """One weakened claim: `pointer` names it inside `path`."""
    path: str
    pointer: str
    change: str
    before: object
    after: object
    why: str

    @property
    def key(self) -> str:
        return f"{self.path}#{self.pointer}"

    @property
    def digest(self) -> str:
        """Of the claim as it was and as it is: a decision covers exactly this change."""
        blob = json.dumps([self.path, self.pointer, self.before, self.after], sort_keys=True,
                          ensure_ascii=False, separators=(",", ":"))
        return "sha256:" + hashlib.sha256(blob.encode("utf-8")).hexdigest()


# ------------------------------------------------------------------ globs
def glob_re(pattern: str) -> re.Pattern:
    """A repository-relative glob as a regex: `**/` any directories, `*` and `?` inside
    one path segment (so the base commit's file list matches as the tree does)."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:[^/]+/)*")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def matches(path: str, patterns: list[str]) -> bool:
    return any(glob_re(p).match(path) for p in patterns)


# ------------------------------------------------------------------ documents
def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and \
        math.isfinite(float(value))


def validate(doc: object, kinds: list[str]) -> list[str]:
    """Why `doc` is not a contract document (empty when it is). `kinds` are the assumption
    kinds every document must list."""
    if not isinstance(doc, dict):
        return ["is not a JSON object"]
    errors = []
    if doc.get("schema") != SCHEMA:
        errors.append(f"schema must be {SCHEMA!r}")
    extra = set(doc) - DOC_KEYS
    if extra:
        errors.append(f"unknown keys {sorted(extra)}")
    if not isinstance(doc.get("id"), str) or not doc.get("id"):
        errors.append("id must name the contract")
    entries = doc.get("entries", [])
    if not isinstance(entries, list) or not entries or not all(
            isinstance(e, dict) and isinstance(e.get("path"), str) and isinstance(e.get("symbol"), str)
            for e in entries):
        errors.append("entries must list the entry points ({path, symbol, ...}) it binds")
    for section in SECTIONS:
        items = doc.get(section, [])
        if not isinstance(items, list):
            errors.append(f"{section} must be a list")
            continue
        seen = set()
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
                errors.append(f"{section}: every item needs an id")
                continue
            if item["id"] in seen:
                errors.append(f"{section}: id {item['id']!r} twice")
            seen.add(item["id"])
            bad = set(item) - ITEM_KEYS
            if bad:
                errors.append(f"{section}/{item['id']}: unknown keys {sorted(bad)}")
            if "range" in item and not (isinstance(item["range"], list) and len(item["range"]) == 2
                                        and all(_number(v) for v in item["range"])
                                        and item["range"][0] <= item["range"][1]):
                errors.append(f"{section}/{item['id']}: range must be [lo, hi] with lo <= hi")
            if "one_of" in item and not (isinstance(item["one_of"], list) and item["one_of"]):
                errors.append(f"{section}/{item['id']}: one_of must be a non-empty list")
            if not any(k in item for k in ("range", "one_of", "text")):
                errors.append(f"{section}/{item['id']}: say what it claims (range, one_of or text)")
    listed = {i.get("kind") for i in doc.get("assumptions", []) if isinstance(i, dict)}
    for kind in kinds:
        if kind not in listed:
            errors.append(f"assumptions: no item of kind {kind!r} (the trusted base must say "
                          "what it takes for granted about it)")
    tolerance = doc.get("tolerance", {})
    if not isinstance(tolerance, dict) or not all(_number(v) and v >= 0 for v in _flat(tolerance).values()):
        errors.append("tolerance must hold non-negative numbers")
    return errors


def _flat(value: object, prefix: str = "") -> dict[str, object]:
    """Leaves of nested objects and lists; a list item with a `name` or `id` is named by it,
    so reordering cases is not a change."""
    if isinstance(value, dict):
        out = {}
        for k in sorted(value):
            out.update(_flat(value[k], f"{prefix}/{k}"))
        return out
    if isinstance(value, list):
        out = {}
        for n, item in enumerate(value):
            label = item.get("name", item.get("id")) if isinstance(item, dict) else None
            out.update(_flat(item, f"{prefix}/{label if isinstance(label, str) else n}"))
        return out
    return {prefix: value}


def _items(doc: dict, section: str) -> dict[str, dict]:
    return {i["id"]: i for i in doc.get(section, []) if isinstance(i, dict) and "id" in i}


def _requires_change(before: dict, after: dict) -> str:
    parts = []
    if "range" in before and "range" in after and before["range"] != after["range"]:
        (lo0, hi0), (lo1, hi1) = before["range"], after["range"]
        if lo1 < lo0 or hi1 > hi0:
            parts.append("widened")
        if lo1 > lo0 or hi1 < hi0:
            parts.append("narrowed")
    if "one_of" in before and "one_of" in after and before["one_of"] != after["one_of"]:
        old, new = set(map(str, before["one_of"])), set(map(str, after["one_of"]))
        if new - old:
            parts.append("widened")
        if old - new:
            parts.append("narrowed")
    return " and ".join(dict.fromkeys(parts)) or "changed"


WHY = {
    ("requires", "removed"): "a precondition is gone: inputs it refused are now inside the contract",
    ("requires", "added"): "a new precondition: the contract and every check drawn from it cover fewer inputs",
    ("requires", "widened"): "accepts inputs nobody verified the ensures on",
    ("requires", "narrowed"): "the contract and every check drawn from it cover fewer inputs",
    ("ensures", "removed"): "a promise is dropped: nothing checks it any more",
    ("ensures", "changed"): "the promise is not the one agreed",
    ("assumptions", "added"): "the trusted base grew: one more thing is taken on trust",
    ("assumptions", "changed"): "the trusted base changed",
    ("tolerance", "raised"): "a wider error passes as a match",
    ("tolerance", "added"): "a tolerance where the claim had none",
    ("tolerance", "removed"): "the tolerance is no longer stated (whatever default applies is not agreed)",
    ("document", "removed"): "the whole contract is gone",
}


def _why(section: str, change: str) -> str:
    return WHY.get((section, change)) or WHY.get((section, change.split(" ")[0])) or \
        f"{section} {change}"


def _tolerance_changes(path: str, before: dict[str, object], after: dict[str, object],
                       prefix: str) -> list[Change]:
    out = []
    for leaf in sorted(set(before) | set(after)):
        b, a = before.get(leaf), after.get(leaf)
        if leaf not in after:
            change = "removed"
        elif leaf not in before:
            change = "added"
        elif _number(a) and _number(b):
            if float(a) <= float(b):
                continue
            change = "raised"
        elif a == b:
            continue
        else:
            change = "raised"  # a non-number tolerance: not comparable, so not agreed
        out.append(Change(path, f"{prefix}{leaf}", change, b, a, _why("tolerance", change)))
    return out


def compare_documents(path: str, before: dict | None, after: dict | None) -> list[Change]:
    """Every weakening from `before` to `after` (either None when the file is absent)."""
    if before is None:
        return []
    if after is None:
        return [Change(path, "", "removed", before.get("id"), None, _why("document", "removed"))]
    out = []
    for section in SECTIONS:
        old, new = _items(before, section), _items(after, section)
        for ident in sorted(set(old) | set(new)):
            b, a = old.get(ident), new.get(ident)
            if b == a:
                continue
            if a is None:
                if section == "assumptions":
                    continue  # fewer things on trust
                change = "removed"
            elif b is None:
                if section == "ensures":
                    continue  # one more promise
                change = "added"
            elif section == "requires":
                change = _requires_change(b, a)
            else:
                change = "changed"
            out.append(Change(path, f"/{section}/{ident}", change, b, a, _why(section, change)))
    out += _tolerance_changes(path, _flat(before.get("tolerance", {})),
                              _flat(after.get("tolerance", {})), "/tolerance")
    return out


# ------------------------------------------------------------------ tolerances in data
def tolerance_leaves(data: object, keys: list[str], prefix: str = "") -> dict[str, object]:
    """Every value under a key in `keys`, anywhere in `data`, by its pointer."""
    out: dict[str, object] = {}
    if isinstance(data, dict):
        for k in sorted(data):
            if k in keys:
                out.update(_flat(data[k], f"{prefix}/{k}"))
            else:
                out.update(tolerance_leaves(data[k], keys, f"{prefix}/{k}"))
    elif isinstance(data, list):
        for n, item in enumerate(data):
            label = item.get("name", item.get("id")) if isinstance(item, dict) else None
            out.update(tolerance_leaves(item, keys, f"{prefix}/{label if isinstance(label, str) else n}"))
    return out


def compare_tolerances(path: str, before: object, after: object, keys: list[str]) -> list[Change]:
    if before is None:
        return []
    return _tolerance_changes(path, tolerance_leaves(before, keys),
                              tolerance_leaves(after, keys) if after is not None else {}, "")


# ------------------------------------------------------------------ literals in code
def literal_leaves(text: str, rule: dict) -> dict[str, float]:
    """Numbers matched by the rule's pattern (group 1), as `literal/<name>#<n>`."""
    out = {}
    for n, found in enumerate(re.finditer(rule["pattern"], text, re.MULTILINE), 1):
        try:
            out[f"literal/{rule['name']}#{n}"] = float(found.group(1))
        except (ValueError, IndexError):
            out[f"literal/{rule['name']}#{n}"] = found.group(0)
    return out


def compare_literals(path: str, before: str | None, after: str | None, rule: dict) -> list[Change]:
    if before is None:
        return []
    old = literal_leaves(before, rule)
    new = literal_leaves(after, rule) if after is not None else {}
    out = []
    for leaf in sorted(old):
        b, a = old[leaf], new.get(leaf)
        if a is None:
            out.append(Change(path, leaf, "removed", b, None, "the literal is gone: whatever "
                              "replaced it is not agreed"))
        elif isinstance(a, float) and isinstance(b, float):
            looser = a > b if rule["looser"] == "higher" else a < b
            if looser:
                change = "raised" if a > b else "lowered"
                out.append(Change(path, leaf, change, b, a,
                                  f"moved in its looser direction ({rule['looser']}): "
                                  f"{rule.get('about', 'a wider error passes')}"))
        elif a != b:
            out.append(Change(path, leaf, "changed", b, a, "not a number any more"))
    return out


def validate_literal_rule(rule: object) -> str | None:
    if not isinstance(rule, dict) or set(rule) - {"path", "pattern", "looser", "name", "about"}:
        return "a literal rule is {path, pattern, looser, name[, about]}"
    if not all(isinstance(rule.get(k), str) and rule.get(k) for k in ("path", "pattern", "name")):
        return "a literal rule needs path, pattern and name"
    if rule.get("looser") not in LOOSER:
        return f"looser must be one of {list(LOOSER)}"
    try:
        compiled = re.compile(rule["pattern"])
    except re.error as exc:
        return f"pattern does not compile: {exc}"
    if compiled.groups != 1:
        return "pattern must have exactly one group (the number)"
    return None


# ------------------------------------------------------------------ git base
def git(root: Path, *args: str) -> tuple[int, str]:
    try:
        done = subprocess.run(["git", *args], cwd=str(root), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)
    return done.returncode, done.stdout if done.returncode == 0 else done.stderr.strip()


def resolve_base(root: Path, ref: str) -> tuple[str | None, str]:
    """(commit, how) the tree is compared with: the merge base of HEAD and `ref`. When that is
    HEAD itself (on `ref`, or a branch with no commits of its own): HEAD if the tree has
    uncommitted changes, else the first parent, so a push to the base branch is checked for
    the change it brings. (None, why) when it cannot be found -- never "no change"."""
    code, head = git(root, "rev-parse", "--verify", "HEAD^{commit}")
    if code:
        return None, f"no HEAD commit ({head})"
    code, target = git(root, "rev-parse", "--verify", f"{ref}^{{commit}}")
    if code:
        return None, (f"base {ref!r} is not in this clone -- fetch it (CI: git fetch --no-tags "
                      f"--depth=50 origin <branch>) or pass --base")
    code, base = git(root, "merge-base", head.strip(), target.strip())
    if code:
        return None, f"no merge base of HEAD and {ref} (shallow clone? fetch more history)"
    base = base.strip()
    if base == head.strip():
        code, dirty = git(root, "status", "--porcelain", "--untracked-files=no")
        if code == 0 and dirty.strip():
            return base, f"HEAD (on {ref}, with uncommitted changes)"
        code, parent = git(root, "rev-parse", "--verify", "HEAD^1")
        if code:
            return None, "HEAD is the base and has no parent to compare with"
        return parent.strip(), f"HEAD^1 (HEAD is on {ref})"
    return base, f"merge base with {ref}"


def base_files(root: Path, commit: str) -> list[str]:
    code, text = git(root, "ls-tree", "-r", "--name-only", "-z", commit)
    if code:
        raise ContractError(f"git ls-tree {commit}: {text}")
    return [p for p in text.split("\0") if p]


def base_text(root: Path, commit: str, rel: str) -> str | None:
    code, text = git(root, "show", f"{commit}:{rel}")
    return text if code == 0 else None


# ------------------------------------------------------------------ registry
def load_registry(path: Path) -> tuple[list[dict], int]:
    """(entries, the highest id ever handed out); a missing file is an empty registry."""
    if not path.is_file():
        return [], 0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ContractError(f"{path.name} is not JSON: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("decisions"), list):
        raise ContractError(f"{path.name} must be {{\"last_id\": n, \"decisions\": [...]}}")
    last_id = data.get("last_id", 0)
    if not isinstance(last_id, int) or last_id < 0:
        raise ContractError(f"{path.name}: last_id must be a whole number")
    seen = set()
    for entry in data["decisions"]:
        if not isinstance(entry, dict):
            raise ContractError(f"{path.name}: every decision is an object")
        ident = entry.get("id")
        if not isinstance(ident, str) or not ID_RE.match(ident) or ident in seen:
            raise ContractError(f"{path.name}: id {ident!r} must be CT-NNNN and unique")
        seen.add(ident)
        bad = set(entry) - ENTRY_FIELDS
        if bad:
            raise ContractError(f"{path.name}: {ident} has unknown fields {sorted(bad)}")
        for field in ("path", "pointer", "change", "digest", "reason", "status"):
            if not isinstance(entry.get(field), str):
                raise ContractError(f"{path.name}: {ident} needs {field}")
        if entry["status"] not in STATUSES:
            raise ContractError(f"{path.name}: {ident} status must be one of {STATUSES}")
        if entry["status"] != "proposed" and not entry.get("by"):
            raise ContractError(f"{path.name}: {ident} is {entry['status']} with no `by`")
        if int(ident[3:]) > last_id:
            raise ContractError(f"{path.name}: {ident} is above last_id {last_id}")
    return data["decisions"], last_id


def save_registry(path: Path, entries: list[dict], last_id: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"$comment": "Decisions on weakened contracts (crossweft contracts). An agent "
                        "proposes; only the owner approves or rejects.",
            "last_id": last_id, "decisions": sorted(entries, key=lambda e: e["id"])}
    path.write_text(json.dumps(body, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def next_id(last_id: int) -> str:
    return f"CT-{last_id + 1:04d}"


def signed_text(entry: dict) -> str:
    body = {k: entry.get(k) for k in SIGNED_FIELDS}
    return json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def decision_for(change: Change, entries: list[dict]) -> dict | None:
    """The newest decision on exactly this change (same claim, same before and after)."""
    found = [e for e in entries if e["path"] == change.path and e["pointer"] == change.pointer
             and e["digest"] == change.digest]
    return max(found, key=lambda e: (e.get("rev", 0), e["id"])) if found else None


def sign(entry: dict, key: Path) -> str:
    return fallbacks.sign(entry, key, namespace=SIGN_NAMESPACE, text=signed_text(entry))


def verify(entry: dict, signers: Path) -> str | None:
    return fallbacks.verify(entry, signers, namespace=SIGN_NAMESPACE, text=signed_text(entry))


# ------------------------------------------------------------------ the tree against the base
@dataclasses.dataclass
class Settings:
    include: list
    tolerance_include: list
    tolerance_keys: list
    literals: list
    kinds: list
    base: str


def collect(root: Path, settings: Settings, commit: str,
            read_head) -> tuple[list[Change], list[tuple[str, str]], int]:
    """(weakenings, (path, problem) for unreadable or invalid files, files compared).
    `read_head(rel)` gives the tree's text (None when absent)."""
    listed = base_files(root, commit)
    changes: list[Change] = []
    problems: list[tuple[str, str]] = []
    compared = 0

    def head_files(patterns: list[str]) -> set[str]:
        found = set()
        for pattern in patterns:
            found |= {p.relative_to(root).as_posix() for p in root.glob(pattern) if p.is_file()}
        return found

    def load(rel: str, text: str | None, side: str):
        if text is None:
            return None
        try:
            return json.loads(text)
        except ValueError as exc:
            problems.append((rel, f"{side} is not JSON: {exc}"))
            return None

    docs = sorted({p for p in listed if matches(p, settings.include)} | head_files(settings.include))
    for rel in docs:
        compared += 1
        before = load(rel, base_text(root, commit, rel), "the base copy")
        after = load(rel, read_head(rel), "the tree's copy")
        if after is not None:
            errors = validate(after, settings.kinds)
            if errors:
                problems.append((rel, "; ".join(errors)))
                continue
        if before is not None and validate(before, []):
            before = None  # the base copy was no contract: nothing agreed to weaken
        changes += compare_documents(rel, before, after)
    data = sorted({p for p in listed if matches(p, settings.tolerance_include)}
                  | head_files(settings.tolerance_include))
    for rel in data:
        compared += 1
        before = load(rel, base_text(root, commit, rel), "the base copy")
        after = load(rel, read_head(rel), "the tree's copy")
        changes += compare_tolerances(rel, before, after, settings.tolerance_keys)
    for rule in settings.literals:
        compared += 1
        before, after = base_text(root, commit, rule["path"]), read_head(rule["path"])
        if before is not None and not literal_leaves(before, rule):
            problems.append((rule["path"], f"literal rule {rule['name']!r} matches nothing in the "
                             "base copy -- the rule is stale or the pattern wrong"))
        if before is None and after is not None and not literal_leaves(after, rule):
            problems.append((rule["path"], f"literal rule {rule['name']!r} matches nothing"))
        changes += compare_literals(rule["path"], before, after, rule)
    return changes, problems, compared
