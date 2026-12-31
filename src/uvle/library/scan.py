"""Deterministic discovery of a local video collection (ADR-033).

``scan`` walks one user-selected directory and writes a reviewable discovery manifest into the workspace. It
registers nothing and never writes, renames or moves a source file.

Safety policy:

* The root must be an existing directory. A drive or filesystem root and the user's home directory itself are
  refused, so a whole drive or an unrelated personal tree is never scanned by accident.
* Symbolic links and junctions/mount points are not followed (files or directories); they are listed as skipped.
  Other reparse points (for example cloud-synced placeholders) are treated as ordinary entries. A directory is
  visited at most once (device, inode), so loops are impossible.
* UVLE workspaces (directories holding ``workspace.json`` with ``uvle_workspace``) and ``.git`` are skipped.
* Paths are recorded relative to the root (POSIX separators); the root itself is stored only in the private
  workspace. Windows long paths use the ``\\\\?\\`` form for file access.

Episode numbers detected from names are a *proposal*: the manifest records how each was found, and nothing is
treated as authoritative until the owner confirms the import. Missing numbers are informational gaps.

Transcripts: ``.srt`` and ``.vtt`` are supported as timed evidence. Other transcript-like files (``.txt``, ``.json``,
``.ass``, ...) are recognised and reported as unsupported; untimed text never receives fabricated timestamps.
"""
from __future__ import annotations

import json
import os
import re
import stat as stat_mod
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..orchestration.store import now
from ..transcript.subtitles import parse_text, decode
from ..util.hashing import canonical_json, sha256_bytes, sha256_file
from ..util.paths import long_path, match_key

SCAN_FORMAT = "uvle.library-scan/1"
SCANNER_VERSION = "library-scan-v1"
SUPPORTED_TRANSCRIPTS = (".srt", ".vtt")
UNSUPPORTED_TRANSCRIPTS = (".txt", ".json", ".ass", ".ssa", ".sbv", ".ttml", ".dfxp", ".lrc", ".sub", ".md")
MAX_ENTRIES = 200_000
DURATION_TOLERANCE = (1.10, 3000)          # transcript may end at most 10 % + 3 s after the video
_REPARSE_SYMLINK = 0xA000000C
_REPARSE_MOUNT_POINT = 0xA0000003

_KEYWORD = re.compile(r"(?i)(?<![a-z])(?:episode|episod|eps|ep|part|pt|chapter|lesson|bagian)[\s._#:-]*0*(\d{1,4})"
                      r"(?!\d)")
_PREFIX = re.compile(r"^\s*[\[(]?0*(\d{1,4})(?!\d)[\])]?(?=[\s._-]|$)")
_LANG_TAG = re.compile(r"^[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,8})?$")


class ScanError(ValueError):
    pass


# -- names ------------------------------------------------------------------------------------------------------
def detect_number(name: str) -> tuple[int | None, str | None]:
    """Episode number proposed by one name: (number, how) with how in filename_keyword | filename_prefix."""
    text = unicodedata.normalize("NFKC", name)
    m = _KEYWORD.search(text)
    if m:
        return int(m.group(1)), "keyword"
    m = _PREFIX.match(text)
    if m:
        return int(m.group(1)), "prefix"
    return None, None


def propose_number(rel: str) -> dict[str, Any]:
    """Number for a file from its stem, else from the nearest enclosing directory name."""
    parts = rel.split("/")
    stem = Path(parts[-1]).stem
    number, how = detect_number(stem)
    dir_number = dir_how = None
    for d in reversed(parts[:-1]):
        dir_number, dir_how = detect_number(d)
        if dir_number is not None:
            break
    out: dict[str, Any] = {"episode_number": number, "number_source": f"filename_{how}" if how else None,
                           "number_conflict": None}
    if number is None and dir_number is not None:
        out.update(episode_number=dir_number, number_source=f"directory_{dir_how}")
    elif number is not None and dir_number is not None and dir_number != number and dir_how == "keyword" \
            and how == "keyword":
        out["number_conflict"] = {"filename": number, "directory": dir_number}
    return out


def _stem_key(name: str) -> str:
    return match_key(Path(name).stem)


def _normalized(stem: str) -> str:
    key = match_key(stem)
    head, _, tail = key.rpartition(".")
    if head and _LANG_TAG.fullmatch(tail):
        key = head
    return "".join(ch for ch in unicodedata.normalize("NFKD", key) if ch.isalnum())


# -- walking ----------------------------------------------------------------------------------------------------
def check_root(root: Path) -> Path:
    root = Path(root)
    if not root.is_absolute():
        raise ScanError("give the collection directory as an absolute path")
    if not root.is_dir():
        raise ScanError(f"not a directory: {root}")
    resolved = root.resolve()
    if resolved == Path(resolved.anchor):
        raise ScanError("refusing to scan a whole drive or filesystem root; choose the collection's own directory")
    try:
        if resolved == Path.home().resolve():
            raise ScanError("refusing to scan your whole home directory; choose the collection's own directory")
    except RuntimeError:
        pass
    return resolved


def _is_link(entry: os.DirEntry) -> str | None:
    try:
        if entry.is_symlink():
            return "symlink"
        st = entry.stat(follow_symlinks=False)
    except OSError:
        return "unreadable"
    tag = getattr(st, "st_reparse_tag", 0)
    attrs = getattr(st, "st_file_attributes", 0)
    if attrs & getattr(stat_mod, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400) and tag in (_REPARSE_SYMLINK,
                                                                                    _REPARSE_MOUNT_POINT):
        return "junction" if tag == _REPARSE_MOUNT_POINT else "symlink"
    isjunction = getattr(os.path, "isjunction", None)
    if isjunction is not None and isjunction(entry.path):
        return "junction"
    return None


def _is_workspace(path: Path) -> bool:
    marker = path / "workspace.json"
    if not marker.is_file():
        return False
    try:
        return bool(json.loads(marker.read_text(encoding="utf-8")).get("uvle_workspace"))
    except (OSError, ValueError):
        return False


def walk(root: Path, video_exts: set[str], exclude: list[Path] | None = None,
         max_entries: int = MAX_ENTRIES) -> dict[str, Any]:
    """Classify every file under ``root``: videos, transcripts (supported or not), ignored, skipped."""
    root = check_root(root)
    excluded = [e.resolve() for e in (exclude or [])]
    found: dict[str, list] = {"videos": [], "transcripts": [], "skipped": []}
    ignored = 0
    seen: set[tuple[int, int]] = set()
    stack = [root]
    entries = 0
    while stack:
        current = stack.pop()
        try:
            st = current.stat()
            ident = (st.st_dev, st.st_ino)
        except OSError as exc:
            found["skipped"].append({"path": _rel(root, current), "reason": f"unreadable: {exc.strerror}"})
            continue
        if ident in seen and ident != (0, 0):
            found["skipped"].append({"path": _rel(root, current), "reason": "directory already visited"})
            continue
        seen.add(ident)
        try:
            with os.scandir(long_path(current)) as it:
                children = sorted(it, key=lambda e: e.name)
        except OSError as exc:
            found["skipped"].append({"path": _rel(root, current), "reason": f"unreadable: {exc.strerror}"})
            continue
        subdirs = []
        for entry in children:
            entries += 1
            if entries > max_entries:
                raise ScanError(f"more than {max_entries} entries under {root}; choose a narrower directory")
            path = current / entry.name
            link = _is_link(entry)
            if link:
                found["skipped"].append({"path": _rel(root, path), "reason": f"{link} not followed"})
                continue
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                found["skipped"].append({"path": _rel(root, path), "reason": "unreadable"})
                continue
            if is_dir:
                if entry.name == ".git" or any(path.resolve() == e for e in excluded) or _is_workspace(path):
                    found["skipped"].append({"path": _rel(root, path), "reason": "UVLE workspace or excluded"
                                             if entry.name != ".git" else "version-control directory"})
                    continue
                subdirs.append(path)
                continue
            suffix = Path(entry.name).suffix.lower()
            if suffix in video_exts:
                found["videos"].append(path)
            elif suffix in SUPPORTED_TRANSCRIPTS or suffix in UNSUPPORTED_TRANSCRIPTS:
                found["transcripts"].append(path)
            else:
                ignored += 1
        stack.extend(reversed(subdirs))
    found["videos"].sort(key=lambda p: _rel(root, p))
    found["transcripts"].sort(key=lambda p: _rel(root, p))
    found["ignored_files"] = ignored
    found["root"] = root
    return found


def _rel(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix() or "."
    except ValueError:
        return path.as_posix()


# -- hashing with a cache ---------------------------------------------------------------------------------------
def file_digest(store, path: Path) -> tuple[str, int, int]:
    """SHA-256, size and mtime of a source file; re-hashed only when size or mtime changed (cache)."""
    io_path = Path(long_path(path))
    st = io_path.stat()
    key = os.path.normcase(str(path))
    row = store.one("SELECT size_bytes, mtime_ns, sha256 FROM library_hash_cache WHERE path_key=?", (key,))
    if row is not None and row["size_bytes"] == st.st_size and row["mtime_ns"] == st.st_mtime_ns:
        return row["sha256"], st.st_size, st.st_mtime_ns
    digest = sha256_file(io_path)
    with store.transaction():
        store.conn.execute("INSERT OR REPLACE INTO library_hash_cache(path_key, size_bytes, mtime_ns, sha256, "
                           "hashed_at) VALUES (?,?,?,?,?)", (key, st.st_size, st.st_mtime_ns, digest, now()))
    return digest, st.st_size, st.st_mtime_ns


# -- transcripts ------------------------------------------------------------------------------------------------
def inspect_transcript(path: Path) -> dict[str, Any]:
    """Structural facts of a transcript file. Never modifies or converts it."""
    suffix = path.suffix.lower()
    data = Path(long_path(path)).read_bytes()
    out: dict[str, Any] = {"format": suffix.lstrip("."), "sha256": sha256_bytes(data), "size_bytes": len(data),
                           "supported": suffix in SUPPORTED_TRANSCRIPTS}
    if not out["supported"]:
        out["reason"] = ("untimed text: no cue timing, so it cannot be aligned to frames and is not used as evidence "
                         "(no timestamps are fabricated)" if suffix in (".txt", ".md") else
                         f"transcript format .{out['format']} is not supported for learning; convert it yourself to "
                         ".srt or .vtt if you want it used")
        return out
    text, encoding, issues = decode(data)
    parsed = parse_text(text, "vtt" if suffix == ".vtt" else "srt", encoding)
    issues = issues + parsed.issues
    cues = parsed.cues
    out.update(encoding=encoding, cues=len(cues),
               first_ms=min((c.start_ms for c in cues), default=None),
               last_ms=max((c.end_ms for c in cues), default=None),
               untimed_blocks=sum(1 for i in issues if i.code == "UNTIMED_BLOCK"),
               errors=sum(1 for i in issues if i.severity == "error"),
               warnings=sum(1 for i in issues if i.severity == "warning"),
               issue_codes=sorted({i.code for i in issues}),
               replacement_characters="\ufffd" in text)
    if not cues:
        out["invalid"] = "no timed cues could be parsed"
    return out


# -- pairing ----------------------------------------------------------------------------------------------------
@dataclass
class Pairing:
    status: str = "transcript_missing"   # exact_match | unique_inferred | ambiguous | transcript_missing |
    transcript: str | None = None        # invalid_transcript | duplicate_candidate | explicit
    method: str | None = None
    candidates: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)


def pair(videos: list[dict], transcripts: list[dict], overrides: dict[str, dict]) -> None:
    """Assign transcripts to videos in priority order (explicit, exact stem, episode number, unique pair in
    directory, normalised name). Never silently chooses among several plausible transcripts."""
    by_dir: dict[str, list[dict]] = {}
    for t in transcripts:
        by_dir.setdefault(t["dir"], []).append(t)
    vids_by_dir: dict[str, list[dict]] = {}
    for v in videos:
        vids_by_dir.setdefault(v["dir"], []).append(v)
    claims: dict[str, list[str]] = {}
    known = {t["path"] for t in transcripts}

    def claim(v: dict, p: Pairing) -> None:
        v["pairing"] = p
        if p.transcript:
            claims.setdefault(p.transcript, []).append(v["path"])

    pending = []
    for v in videos:
        ov = overrides.get(v["path"], {})
        if "transcript" in ov:
            t = ov["transcript"]
            if t is not None and t not in known:
                claim(v, Pairing("ambiguous", None, "explicit", [], [f"override names an unknown transcript {t}"]))
            else:
                claim(v, Pairing("explicit" if t else "transcript_missing", t, "explicit_override"))
            continue
        key = _stem_key(v["name"])
        exact = []
        for t in by_dir.get(v["dir"], []):
            tk = _stem_key(t["name"])
            if tk == key or (tk.startswith(key + ".") and _LANG_TAG.fullmatch(tk[len(key) + 1:])):
                exact.append(t)
        supported = [t for t in exact if t["info"]["supported"]]
        unsupported = [t["path"] for t in exact if not t["info"]["supported"]]
        p = Pairing()
        if unsupported:
            p.issues.append("unsupported transcript next to this video (not used): " + ", ".join(unsupported))
        if len(supported) == 1:
            p.status, p.transcript, p.method = "exact_match", supported[0]["path"], "exact_stem"
            claim(v, p)
        elif len(supported) > 1:
            p.status, p.method, p.candidates = "ambiguous", "exact_stem", [t["path"] for t in supported]
            p.issues.append("several transcripts share this video's name (languages or formats); choose one")
            claim(v, p)
        else:
            v["pairing"] = p
            pending.append(v)

    def free(t: dict) -> bool:
        return t["info"]["supported"] and t["path"] not in claims

    for v in pending:
        p: Pairing = v["pairing"]
        siblings = [t for t in by_dir.get(v["dir"], []) if free(t)]
        num = v.get("episode_number")
        if num is not None:
            same_num_videos = [o for o in vids_by_dir[v["dir"]] if o.get("episode_number") == num]
            cands = [t for t in siblings if t.get("episode_number") == num]
            if cands and len(same_num_videos) == 1:
                if len(cands) == 1:
                    p.status, p.transcript, p.method = "unique_inferred", cands[0]["path"], "episode_number"
                else:
                    p.status, p.method, p.candidates = "ambiguous", "episode_number", [t["path"] for t in cands]
                claim(v, p)
                continue
        all_supported = [t for t in by_dir.get(v["dir"], []) if t["info"]["supported"]]
        if len(vids_by_dir[v["dir"]]) == 1 and len(all_supported) == 1 and free(all_supported[0]):
            p.status, p.transcript, p.method = "unique_inferred", all_supported[0]["path"], "single_pair_in_directory"
            claim(v, p)
            continue
        norm = _normalized(Path(v["name"]).stem)
        cands = [t for t in siblings if _normalized(Path(t["name"]).stem) == norm]
        if len(cands) == 1:
            p.status, p.transcript, p.method = "unique_inferred", cands[0]["path"], "normalized_name"
            claim(v, p)
        elif len(cands) > 1:
            p.status, p.method, p.candidates = "ambiguous", "normalized_name", [t["path"] for t in cands]
            claim(v, p)

    for t, owners in claims.items():
        if len(owners) > 1:
            for v in videos:
                if v["path"] in owners:
                    p = v["pairing"]
                    p.status, p.candidates = "ambiguous", sorted({*p.candidates, t})
                    p.transcript = None
                    p.issues.append(f"transcript {t} matches several videos: {', '.join(owners)}")


def validate_pairs(videos: list[dict], transcripts: dict[str, dict]) -> None:
    """Check each proposed pair against the transcript's structure and the video's duration."""
    for v in videos:
        p: Pairing = v["pairing"]
        if not p.transcript:
            continue
        info = transcripts[p.transcript]["info"]
        if not info["supported"]:
            p.status = "invalid_transcript"
            p.issues.append(info.get("reason", "unsupported transcript"))
            continue
        if info.get("invalid"):
            p.status = "invalid_transcript"
            p.issues.append(info["invalid"])
            continue
        dur = v.get("duration_seconds")
        last = info.get("last_ms")
        if dur and last is not None and last > dur * 1000 * DURATION_TOLERANCE[0] + DURATION_TOLERANCE[1]:
            p.issues.append(f"transcript ends at {last / 1000:.1f} s but the video lasts {dur:.1f} s")
            if p.status == "unique_inferred":
                p.status = "ambiguous"
                p.candidates = [p.transcript]
                p.transcript = None


# -- manifest ---------------------------------------------------------------------------------------------------
def sequence(numbers: list[int | None]) -> dict[str, Any]:
    present = sorted({n for n in numbers if n is not None})
    counts: dict[int, int] = {}
    for n in numbers:
        if n is not None:
            counts[n] = counts.get(n, 0) + 1
    gaps = [n for n in range(1, present[-1] + 1) if n not in set(present)] if present else []
    return {"available_numbers": present, "gaps": gaps, "highest_number": present[-1] if present else None,
            "unnumbered": sum(1 for n in numbers if n is None),
            "shared_numbers": {str(n): c for n, c in sorted(counts.items()) if c > 1},
            "note": "gaps are informational: they block nothing, nothing is fabricated for them, and the highest "
                    "number is not the file count"}


def build(ws, root: Path, *, overrides: dict[str, dict] | None = None, probe_media: bool = True) -> dict[str, Any]:
    """Discover, hash, probe and pair. Returns the manifest (not yet saved)."""
    from ..orchestration.pipeline import tools_from
    from ..preprocess.media import MediaError, probe
    overrides = overrides or {}
    video_exts = set(ws.config.get("sources", "video_extensions"))
    found = walk(root, video_exts, exclude=[ws.root])
    root = found["root"]
    store = ws.store
    tools = tools_from(ws) if probe_media else None
    registered = {r["sha256"]: dict(r) for r in store.query("SELECT id, sha256, episode_number FROM episodes")}
    paths_of: dict[str, set] = {}
    for r in store.query("SELECT episode_id, path FROM source_files WHERE kind='video'"):
        paths_of.setdefault(r["episode_id"], set()).add(os.path.normcase(r["path"]))
    videos = []
    for path in found["videos"]:
        rel = _rel(root, path)
        entry: dict[str, Any] = {"path": rel, "name": path.name, "dir": rel.rpartition("/")[0]}
        try:
            entry["sha256"], entry["size_bytes"], entry["mtime_ns"] = file_digest(store, path)
        except OSError as exc:
            found["skipped"].append({"path": rel, "reason": f"unreadable: {exc.strerror}"})
            continue
        entry["episode_id"] = f"SRC-{entry['sha256'][:12]}"
        num = propose_number(rel)
        ov = overrides.get(rel, {})
        if "episode_number" in ov:
            num.update(episode_number=ov["episode_number"], number_source="explicit_override")
        entry.update(num)
        if ov.get("exclude"):
            entry["excluded"] = True
        if tools is not None:
            try:
                entry["duration_seconds"] = round(probe(tools, Path(long_path(path))).duration_seconds, 3)
            except MediaError as exc:
                entry["probe_error"] = str(exc)[:300]
        reg = registered.get(entry["sha256"])
        if reg is not None:
            moved = os.path.normcase(str(path)) not in paths_of.get(reg["id"], set())
            entry["registered"] = {"episode_id": reg["id"], "new_location": moved}
        videos.append(entry)
    transcripts = []
    for path in found["transcripts"]:
        rel = _rel(root, path)
        try:
            info = inspect_transcript(path)
        except OSError as exc:
            found["skipped"].append({"path": rel, "reason": f"unreadable: {exc.strerror}"})
            continue
        t = {"path": rel, "name": path.name, "dir": rel.rpartition("/")[0], "info": info}
        t.update({k: v for k, v in propose_number(rel).items() if k == "episode_number"})
        transcripts.append(t)
    first_of: dict[str, str] = {}
    for v in videos:
        if v["sha256"] in first_of:
            v["duplicate_of"] = first_of[v["sha256"]]
        else:
            first_of[v["sha256"]] = v["path"]
    pair([v for v in videos if not v.get("duplicate_of")], transcripts, overrides)
    for v in videos:
        if v.get("duplicate_of"):
            v["pairing"] = Pairing("duplicate_candidate", None, "identical_content",
                                   issues=[f"same content as {v['duplicate_of']}: one episode, not two"])
    t_index = {t["path"]: t for t in transcripts}
    validate_pairs(videos, t_index)
    used = {v["pairing"].transcript for v in videos if v["pairing"].transcript}
    candidate_refs = {c for v in videos for c in v["pairing"].candidates}
    for v in videos:
        p = v.pop("pairing")
        v["pairing"] = {"status": p.status, "transcript": p.transcript, "method": p.method,
                        "candidates": p.candidates, "issues": p.issues}
        v.pop("dir", None)
    out_transcripts = []
    for t in transcripts:
        state = ("paired" if t["path"] in used else "candidate" if t["path"] in candidate_refs else
                 "unsupported" if not t["info"]["supported"] else "video_missing")
        out_transcripts.append({"path": t["path"], "episode_number": t.get("episode_number"), "state": state,
                                **t["info"]})
    active = [v for v in videos if not v.get("duplicate_of") and not v.get("excluded")]
    status_counts: dict[str, int] = {}
    for v in videos:
        status_counts[v["pairing"]["status"]] = status_counts.get(v["pairing"]["status"], 0) + 1
    manifest = {
        "format": SCAN_FORMAT, "scanner_version": SCANNER_VERSION, "root": str(root),
        "options": {"probe_media": probe_media, "overrides": overrides},
        "videos": videos, "transcripts": out_transcripts, "skipped": found["skipped"],
        "ignored_files": found["ignored_files"],
        "sequence": sequence([v.get("episode_number") for v in active]),
        "totals": {"videos": len(videos), "distinct_videos": len(first_of), "transcripts": len(transcripts),
                   "supported_transcripts": sum(1 for t in transcripts if t["info"]["supported"]),
                   "pairing": dict(sorted(status_counts.items())),
                   "duration_seconds": round(sum(v.get("duration_seconds") or 0 for v in active), 1),
                   "size_bytes": sum(v["size_bytes"] for v in active),
                   "already_registered": sum(1 for v in active if v.get("registered")),
                   "new": sum(1 for v in active if not v.get("registered")),
                   "videos_without_duration": sum(1 for v in active if v.get("duration_seconds") is None)},
    }
    return manifest


def save(ws, manifest: dict[str, Any]) -> dict[str, Any]:
    """Store the manifest under ``<ws>/library/scans/`` and record it. Identical content gets the same id."""
    body = canonical_json(manifest)
    scan_id = "SCN-" + sha256_bytes(body.encode("utf-8"))[:12]
    folder = ws.path("library")
    folder.mkdir(exist_ok=True)
    scans = ws.path("library", "scans")
    scans.mkdir(exist_ok=True)
    target = ws.path("library", "scans", f"{scan_id}.json")
    text = json.dumps(manifest | {"scan_id": scan_id}, indent=1, ensure_ascii=False) + "\n"
    if not target.is_file():
        tmp = target.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, target)
    with ws.store.transaction():
        ws.store.conn.execute("INSERT OR IGNORE INTO library_scans(id, root_path, manifest_path, manifest_sha256, "
                              "summary_json, created_at) VALUES (?,?,?,?,?,?)",
                              (scan_id, manifest["root"], ws.relative(target), sha256_bytes(body.encode("utf-8")),
                               json.dumps({"totals": manifest["totals"], "sequence": manifest["sequence"]}), now()))
    return manifest | {"scan_id": scan_id, "manifest_path": ws.relative(target)}


def load(ws, scan_id: str) -> dict[str, Any]:
    row = ws.store.one("SELECT manifest_path, manifest_sha256 FROM library_scans WHERE id=?", (scan_id,))
    if row is None:
        raise ScanError(f"unknown scan {scan_id}")
    data = json.loads(ws.resolve(row["manifest_path"]).read_text(encoding="utf-8"))
    body = canonical_json({k: v for k, v in data.items() if k != "scan_id"})
    if sha256_bytes(body.encode("utf-8")) != row["manifest_sha256"]:
        raise ScanError(f"scan manifest {scan_id} was modified after it was written; scan again")
    return data
