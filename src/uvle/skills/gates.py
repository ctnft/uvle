"""Structural release gates and local export of compiled Skills (ADR-035).

The gates establish structure and provenance only: valid frontmatter, resolvable relative links, the declared file
set, citations on every instruction line, no excluded or unknown knowledge, anchored parameters only, disclosed
contradictions and coverage, no instruction-like source text, no private filesystem paths, no tampering, and whether
the sources changed since compilation. Passing them never establishes real-world effectiveness.

Export copies a verified package to a local folder (or a ZIP built with the standard library). Nothing is installed
into an agent or uploaded. Drafts are exported only with ``allow_draft``.
"""
from __future__ import annotations

import json
import re
import shutil
import zipfile
from pathlib import Path
from typing import Any

from ..util.hashing import fingerprint, sha256_bytes

_FRONT = re.compile(r"\A---\n(.*?)\n---\n", re.S)
_LINK = re.compile(r"\]\(([^)\s]+)\)")
_CITE = re.compile(r"KNW-[0-9A-Za-z_-]+")
_PRIVATE_PATH = re.compile(r"(?i)(?<![a-z0-9])[a-z]:[\\/]|\\\\[a-z0-9._-]+\\|/home/[a-z]|/users/[a-z]")
_NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
RULE_MODULES = ("references/terminology.md", "references/concepts.md", "references/procedures.md",
                "references/decision-rules.md", "references/numerical-parameters.md", "references/examples.md",
                "references/exceptions.md")


class GateError(ValueError):
    pass


def frontmatter(text: str) -> dict[str, str]:
    m = _FRONT.match(text)
    if not m:
        raise GateError("SKILL.md must start with YAML frontmatter between '---' lines")
    out = {}
    for line in m.group(1).split("\n"):
        if not line.strip():
            continue
        key, sep, value = line.partition(":")
        if not sep:
            raise GateError(f"frontmatter line without a key: {line[:60]!r}")
        out[key.strip()] = value.strip()
    return out


def package_files(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def validate(ws, root: Path, *, build_fp: str | None, current_fp: str | None,
             package_sha: str | None = None) -> dict[str, Any]:
    from ..kb.index import AUTHORITATIVE_CLAIMS  # noqa: F401  (documented dependency of the citation rule)
    from .compiler import suspicious
    errors: list[str] = []
    warnings: list[str] = []
    files = package_files(root)
    texts = {k: v.decode("utf-8", errors="replace") for k, v in files.items()}
    checks: dict[str, Any] = {}
    # tamper
    if package_sha is not None:
        actual = fingerprint(sorted((k, sha256_bytes(v)) for k, v in files.items()))
        checks["unchanged_since_build"] = actual == package_sha
        if not checks["unchanged_since_build"]:
            errors.append("package files differ from the recorded build (modified after compilation)")
    # frontmatter
    skill = texts.get("SKILL.md")
    if skill is None:
        errors.append("SKILL.md is missing")
    else:
        try:
            fm = frontmatter(skill)
            if not _NAME.fullmatch(fm.get("name", "")) or len(fm["name"]) > 64:
                errors.append("frontmatter name must be lowercase letters, digits and hyphens (max 64)")
            elif fm["name"] != root.name:
                errors.append(f"frontmatter name {fm['name']!r} differs from the folder name {root.name!r}")
            desc = fm.get("description", "")
            if not desc or len(desc) > 1024 or "<" in desc or ">" in desc:
                errors.append("frontmatter description must be 1-1024 characters without angle brackets")
            checks["frontmatter"] = sorted(fm)
        except GateError as exc:
            errors.append(str(exc))
        if len(skill.splitlines()) > 500:
            warnings.append("SKILL.md is longer than 500 lines; move detail into references")
    # declared file set and links
    try:
        manifest = json.loads(texts.get("manifest.json", "{}"))
    except ValueError:
        manifest = {}
        errors.append("manifest.json is not valid JSON")
    declared = set(manifest.get("files", []))
    present = set(files)
    if declared != present:
        if declared - present:
            errors.append("declared but missing: " + ", ".join(sorted(declared - present)))
        if present - declared:
            errors.append("present but not declared: " + ", ".join(sorted(present - declared)))
    broken = []
    for name, text in texts.items():
        if not name.endswith(".md"):
            continue
        for target in _LINK.findall(text):
            if re.match(r"^[a-z][a-z0-9+.-]*:", target, re.I) or target.startswith(("/", "\\")):
                broken.append(f"{name}: non-relative link {target}")
                continue
            resolved = (root / Path(name).parent / target.split("#")[0]).resolve()
            try:
                resolved.relative_to(root.resolve())
            except ValueError:
                broken.append(f"{name}: link leaves the package: {target}")
                continue
            if not resolved.is_file():
                broken.append(f"{name}: missing reference {target}")
    errors += broken
    checks["links_checked"] = sum(len(_LINK.findall(t)) for n, t in texts.items() if n.endswith(".md"))
    # citations and leakage
    roles = {r["knowledge_id"]: r["role"] for r in ws.store.query("SELECT knowledge_id, role FROM global_knowledge")}
    kmap = json.loads(texts.get("provenance/knowledge-map.json", "{}") or "{}")
    uncited, leaked, unknown = [], [], []
    for name in RULE_MODULES:
        text = texts.get(name)
        if text is None:
            continue
        for line in text.splitlines():
            if line.startswith("- ") and not line.startswith("- None"):
                ids = _CITE.findall(line)
                if not ids:
                    uncited.append(f"{name}: {line[:80]}")
                for k in ids:
                    if k not in roles:
                        unknown.append(k)
                    elif roles[k] != "authoritative":
                        leaked.append(f"{k} ({roles[k]})")
    for k, v in kmap.items():
        if roles.get(k) != "authoritative":
            leaked.append(f"{k} in knowledge map ({roles.get(k, 'not indexed')})")
    if uncited:
        errors.append(f"{len(uncited)} instruction line(s) without a knowledge citation")
    if leaked:
        errors.append("non-authoritative knowledge used as instructions: " + ", ".join(sorted(set(leaked))[:20]))
    if unknown:
        errors.append("cited knowledge not in the index: " + ", ".join(sorted(set(unknown))[:20]))
    excluded = [k for k, r in roles.items() if r == "excluded"]
    for name, text in texts.items():
        hits = [k for k in excluded if k in text]
        if hits:
            errors.append(f"{name} mentions excluded knowledge: {', '.join(hits[:10])}")
    # numbers
    num = texts.get("references/numerical-parameters.md")
    if num:
        params = num.split("## Unresolved")[0]
        bad = [ln for ln in params.splitlines() if ln.startswith("- **") and "anchor:" not in ln]
        if bad:
            errors.append(f"{len(bad)} numerical parameter(s) without a measurement anchor")
    # contradictions, limitations, coverage
    if manifest.get("contradiction_relations") and "references/contradictions.md" not in files:
        errors.append("contradiction candidates exist but references/contradictions.md is missing")
    if "references/limitations.md" not in files:
        errors.append("references/limitations.md is missing")
    cov = manifest.get("coverage") or {}
    for key in ("episodes_used", "episodes_not_yet_learned", "sequence_gaps", "collection_status"):
        if key not in cov:
            errors.append(f"coverage report lacks {key}")
    if manifest.get("practical_validation") != "not_validated":
        errors.append("practical validation must be reported as not_validated")
    if cov.get("episodes_not_yet_learned") or cov.get("sequence_gaps"):
        warnings.append("partial collection draft: not every registered or numbered episode contributes")
    # injection and private paths
    for name, text in texts.items():
        body = text
        if name == "references/limitations.md":
            body = text.split("## Quarantined source text")[0]
        if suspicious(body):
            errors.append(f"{name} contains text resembling an instruction to an AI agent")
        if _PRIVATE_PATH.search(text):
            errors.append(f"{name} contains what looks like a local filesystem path")
    stale = bool(build_fp and current_fp and build_fp != current_fp)
    if stale:
        warnings.append("stale: knowledge, coverage or the spec changed since this build; compile again")
    return {"passed": not errors, "stale": stale, "errors": errors, "warnings": warnings, "checks": checks}


def export(ws, build: dict, *, to: Path | None, as_zip: bool, allow_draft: bool) -> dict[str, Any]:
    if build["status"] in ("generated_draft", "withdrawn"):
        raise GateError(f"{build['id']} is {build['status']}; it cannot be exported")
    if build["status"] == "source_grounded_draft" and not allow_draft:
        raise GateError(f"{build['id']} is an unreviewed draft; pass --allow-draft to export it anyway, or review it "
                        "first (`uvle skill review --yes`)")
    src = ws.resolve(build["package_path"])
    report = validate(ws, src, build_fp=None, current_fp=None, package_sha=build["package_sha256"])
    if not report["passed"]:
        raise GateError("the package does not pass its gates: " + "; ".join(report["errors"]))
    base = Path(to) if to else ws.path("exports")
    base.mkdir(parents=True, exist_ok=True)
    stem = f"{build['skill_name']}-v{build['version']}"
    if as_zip:
        target = base / f"{stem}.zip"
        if target.exists():
            raise GateError(f"{target} already exists; nothing overwritten")
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for rel, data in package_files(src).items():
                info = zipfile.ZipInfo(f"{build['skill_name']}/{rel}", date_time=(2000, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                zf.writestr(info, data)
    else:
        target = base / stem / build["skill_name"]
        if target.exists():
            raise GateError(f"{target} already exists; nothing overwritten")
        shutil.copytree(src, target)
    return {"build": build["id"], "status": build["status"], "exported_to": str(target),
            "note": "a local copy only: nothing was installed into an agent or uploaded"}
