"""The global knowledge index (ADR-034).

Roles (one per knowledge record, recomputed on every build):

* ``authoritative`` - the record is eligible (ADR-032 gate: episode technically learned with a verified
  transcript, no blocking review item, ``supported``, no open or decided review item) **and** it is an instructor
  claim or an evidence-derived conclusion. Only these may become Skill instructions.
* ``clarification_only`` - indexed and retrievable, never an instruction: flagged records, records under review or
  kept flagged by your adjudication, AI inferences, unknown or contradiction claims, and supported records of an
  episode that is not (yet) eligible.
* ``excluded`` - not retrievable as knowledge: rejected by validation, rejected as operational by your
  adjudication, superseded, unvalidated or needing revalidation.

Relationships: ``depends_on`` and ``defines`` stated by the records themselves are ``source_stated``. Everything
derived by similarity or ordering is a ``candidate`` with its method and score; only you confirm or reject a
candidate (``knowledge relation-decide --yes``). A changed record turns the relations built on it ``stale``. Records
are never merged; contradictions are never resolved by episode order.

Incremental: a record whose digest and role are unchanged is not touched; candidate generation runs only for new or
changed records, against a bounded set retrieved through shared terms.
"""
from __future__ import annotations

import json
import re
import unicodedata
from typing import Any, Iterable

from ..learning import adjudication
from ..learning.provisional import is_provisional_record
from ..orchestration.store import now
from ..util.hashing import fingerprint, sha256_bytes

INDEX_VERSION = "global-index-v2"
HUMAN_REVIEWED = "confirmed as supported by your adjudication"
AUTHORITATIVE_CLAIMS = ("explicit_narrated_claim", "direct_visual_observation", "evidence_derived_conclusion")
RELATIONS = ("introduces", "defines", "explains", "demonstrates", "extends", "clarifies", "reinforces",
             "contradicts", "qualifies", "supersedes", "depends_on", "example_of", "possible_duplicate")
DUPLICATE_JACCARD = 0.6
REINFORCE_JACCARD = 0.4
CANDIDATE_POOL = 50
_STOP = set("""a an the and or of to in on at for by with from is are was were be been it this that these those as
into than then there their its not no yes if but so such can may might will would should could also only more most
very just over under about which who whom whose what when where while how all any each other same some
yang dan di ke dari ini itu untuk dengan atau pada adalah akan juga tidak bisa ada dalam oleh karena jika
maka sudah lebih saat kita kamu anda saya mereka sebagai agar""".split())


class IndexError_(ValueError):
    pass


# -- text -------------------------------------------------------------------------------------------------------
def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", text.casefold()).strip()


def terms(text: str) -> list[str]:
    return sorted({t for t in re.findall(r"[0-9a-z]+(?:[.,][0-9]+)?", normalize(text))
                   if (len(t) >= 3 or t.isdigit()) and t not in _STOP})


def record_text(rec: dict) -> str:
    parts = [rec.get("statement", ""), rec.get("term", ""), rec.get("condition", ""), rec.get("consequence", ""),
             rec.get("explanation", "")]
    num = rec.get("numeric") or {}
    parts += [num.get("measured_quantity", ""), " ".join(num.get("values_text") or [])]
    for s in rec.get("steps") or []:
        parts.append(s.get("action", "") if isinstance(s, dict) else str(s))
    return "\n".join(p for p in parts if p)


def jaccard(a: Iterable[str], b: Iterable[str]) -> float:
    a, b = set(a), set(b)
    return len(a & b) / len(a | b) if a and b else 0.0


# -- roles ------------------------------------------------------------------------------------------------------
def roles_for_episode(ws, episode_id: str, learned: bool) -> dict[str, tuple[str, str]]:
    from ..collection import review
    store = ws.store
    elig = set(review.eligibility(store, episode_id, learned)["eligible"])
    decided = adjudication.latest(store, episode_id, "knowledge_record")
    open_subjects = {r["subject_id"] for r in review.items(store, episode_ids=[episode_id], states=("open",))
                     if r["subject_kind"] == "knowledge_record"}
    out = {}
    for row in store.query("SELECT * FROM knowledge_records WHERE episode_id=?", (episode_id,)):
        status = row["validation_status"]
        dec = decided.get(row["id"])
        if dec and dec.get("subject_sha256") != adjudication.record_digest(row):
            dec = None                         # a stale decision is never applied; the review queue reopens it
        if dec and dec["decision"] in adjudication.EXCLUDING_DECISIONS:
            out[row["id"]] = ("excluded", f"rejected as operational by your adjudication ({dec['adjudication_set']})")
        elif status == "rejected":
            out[row["id"]] = ("excluded", "rejected by deterministic validation")
        elif status in ("superseded", "unvalidated", "needs_revalidation"):
            out[row["id"]] = ("excluded", f"validation status {status}")
        elif status == "flagged":
            reason = "flagged by deterministic validation"
            if dec and dec["decision"] == "keep_flagged":
                reason += f"; kept flagged by your adjudication ({dec['adjudication_set']})"
            out[row["id"]] = ("clarification_only", reason)
        elif row["id"] in open_subjects:
            out[row["id"]] = ("clarification_only", "open review item")
        elif row["id"] not in elig:
            out[row["id"]] = ("clarification_only", "episode not eligible yet (not technically learned with a "
                                                    "verified transcript, or blocked by a review item)")
        elif row["claim_class"] not in AUTHORITATIVE_CLAIMS:
            out[row["id"]] = ("clarification_only", f"{row['claim_class']}: not an instructor claim or an "
                                                    "evidence-derived conclusion")
        elif is_provisional_record(row["record_json"]):
            out[row["id"]] = ("clarification_only", "provisional multimodal learning: never authoritative (ADR-039)")
        else:
            reason = "eligible " + row["claim_class"]
            if dec and dec["decision"] == "confirm_supported":
                reason += f"; {HUMAN_REVIEWED} ({dec['adjudication_set']})"
            out[row["id"]] = ("authoritative", reason)
    return out


# -- FTS --------------------------------------------------------------------------------------------------------
def fts_available(store) -> bool:
    """FTS5 index present or creatable. Only "unsupported" is cached: inside a view (ADR-025) a created table is
    rolled back, so existence is checked each time."""
    if getattr(store, "_kb_no_fts", False):
        return False
    if store.one("SELECT 1 FROM sqlite_master WHERE name='knowledge_fts'"):
        return True
    try:
        with store.transaction():
            store.conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts USING fts5(knowledge_id UNINDEXED, "
                               "body, tokenize='unicode61 remove_diacritics 2')")
            rows = store.query("SELECT g.knowledge_id, k.record_json FROM global_knowledge g JOIN knowledge_records k "
                               "ON k.id = g.knowledge_id WHERE g.role<>'excluded'")
            store.conn.executemany("INSERT INTO knowledge_fts(knowledge_id, body) VALUES (?,?)",
                                   [(r["knowledge_id"], record_text(json.loads(r["record_json"]))) for r in rows])
        return True
    except Exception:                                                      # noqa: BLE001 - SQLite built without FTS5
        store._kb_no_fts = True
        return False


# -- build ------------------------------------------------------------------------------------------------------
def _episodes(ws, collection_ref: str | None) -> list[tuple[str, bool, int]]:
    """(episode, eligible-for-authority, collection position) for the collection, or every collection."""
    from ..collection import manifest as cm, planner
    store = ws.store
    cols = [cm.get(store, collection_ref)] if collection_ref else [dict(r) for r in store.query(
        "SELECT id FROM collections ORDER BY created_at")]
    out, seen = [], set()
    for col in cols:
        plan = planner.plan(ws, col["id"])
        for e in plan["entries"]:
            if e["episode_id"] in seen:
                continue
            seen.add(e["episode_id"])
            f = e["flags"]
            out.append((e["episode_id"], bool(f["technically_learned"] and f["transcript_verified"]), e["position"]))
    return out


def build(ws, collection_ref: str | None = None) -> dict[str, Any]:
    store = ws.store
    fts = fts_available(store)
    stats = {"indexed": 0, "updated": 0, "unchanged": 0, "removed": 0, "role_changes": 0,
             "relations": {"new": 0, "stale": 0, "rederived": 0}, "fts5": fts}
    changed: list[str] = []
    episodes = _episodes(ws, collection_ref)
    position = {ep: pos for ep, _, pos in episodes}
    stamp = now()
    for ep, learned, _ in episodes:
        roles = roles_for_episode(ws, ep, learned)
        rows = {r["id"]: r for r in store.query("SELECT * FROM knowledge_records WHERE episode_id=?", (ep,))}
        existing = {r["knowledge_id"]: r for r in store.query("SELECT * FROM global_knowledge WHERE episode_id=?",
                                                              (ep,))}
        with store.transaction():
            for kid, row in rows.items():
                rec = json.loads(row["record_json"])
                role, reason = roles[kid]
                digest = adjudication.record_digest(row)
                fp = fingerprint([INDEX_VERSION, digest, role, reason])
                old = existing.get(kid)
                if old is not None and old["index_fingerprint"] == fp:
                    stats["unchanged"] += 1
                    continue
                toks = terms(record_text(rec))
                values = (kid, ep, row["kind"], rec.get("attribution", "unknown"), row["claim_class"], role, reason,
                          digest, fp, json.dumps(toks), INDEX_VERSION, stamp, stamp)
                if old is None:
                    store.conn.execute("INSERT INTO global_knowledge(knowledge_id, episode_id, kind, attribution, "
                                       "claim_class, role, role_reason, record_sha256, index_fingerprint, terms_json, "
                                       "index_version, indexed_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                       values)
                    _event(store, kid, "indexed", {"role": role, "record_sha256": digest})
                    stats["indexed"] += 1
                else:
                    store.conn.execute("UPDATE global_knowledge SET kind=?, attribution=?, claim_class=?, role=?, "
                                       "role_reason=?, record_sha256=?, index_fingerprint=?, terms_json=?, "
                                       "index_version=?, updated_at=? WHERE knowledge_id=?",
                                       (row["kind"], rec.get("attribution", "unknown"), row["claim_class"], role,
                                        reason, digest, fp, json.dumps(toks), INDEX_VERSION, stamp, kid))
                    kind = "role_changed" if old["role"] != role else "updated"
                    stats["role_changes"] += kind == "role_changed"
                    _event(store, kid, kind, {"from_role": old["role"], "to_role": role, "reason": reason,
                                              "from_sha256": old["record_sha256"], "to_sha256": digest})
                    stats["updated"] += 1
                store.conn.execute("DELETE FROM knowledge_terms WHERE knowledge_id=?", (kid,))
                store.conn.executemany("INSERT INTO knowledge_terms(knowledge_id, term) VALUES (?,?)",
                                       [(kid, t) for t in toks])
                if fts:
                    store.conn.execute("DELETE FROM knowledge_fts WHERE knowledge_id=?", (kid,))
                    if role != "excluded":
                        store.conn.execute("INSERT INTO knowledge_fts(knowledge_id, body) VALUES (?,?)",
                                           (kid, record_text(rec)))
                changed.append(kid)
            for kid in set(existing) - set(rows):
                store.conn.execute("DELETE FROM knowledge_concept_links WHERE knowledge_id=?", (kid,))
                store.conn.execute("DELETE FROM knowledge_terms WHERE knowledge_id=?", (kid,))
                store.conn.execute("DELETE FROM global_knowledge WHERE knowledge_id=?", (kid,))
                if fts:
                    store.conn.execute("DELETE FROM knowledge_fts WHERE knowledge_id=?", (kid,))
                _event(store, kid, "removed", {"reason": "the record no longer exists"})
                stats["removed"] += 1
                changed.append(kid)
    if changed:
        _relations(ws, changed, position, stats)
    stats["totals"] = {r["role"]: r["n"] for r in store.query("SELECT role, COUNT(*) AS n FROM global_knowledge "
                                                              "GROUP BY role")}
    stats["episodes"] = len(episodes)
    stats["changed_records"] = len(changed)
    return stats


def _event(store, kid: str, event: str, detail: dict) -> None:
    store.conn.execute("INSERT INTO knowledge_index_events(knowledge_id, event, detail_json, created_at) VALUES "
                       "(?,?,?,?)", (kid, event, json.dumps(detail, sort_keys=True), now()))


# -- relations --------------------------------------------------------------------------------------------------
def relation_id(from_id: str, to_id: str, relation: str, method: str) -> str:
    return "REL-" + sha256_bytes(f"{from_id}|{to_id}|{relation}|{method}".encode("utf-8"))[:16]


def concept_id(label: str) -> str:
    return "CON-" + sha256_bytes(normalize(label).encode("utf-8"))[:12]


def _upsert_relation(store, stats, from_id, to_id, to_kind, relation, origin, status, method, score, basis,
                     detail) -> None:
    rid = relation_id(from_id, to_id, relation, method)
    row = store.one("SELECT status, basis_fingerprint FROM knowledge_relations WHERE id=?", (rid,))
    stamp = now()
    if row is None:
        store.conn.execute("INSERT INTO knowledge_relations(id, from_id, to_id, to_kind, relation, origin, status, "
                           "method, score, basis_fingerprint, detail_json, created_at, updated_at) VALUES "
                           "(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                           (rid, from_id, to_id, to_kind, relation, origin, status, method, score, basis,
                            json.dumps(detail, sort_keys=True), stamp, stamp))
        store.conn.execute("INSERT INTO knowledge_relation_events(relation_id, from_status, to_status, actor, note, "
                           "created_at) VALUES (?,?,?,?,?,?)", (rid, None, status, "system", method, stamp))
        stats["relations"]["new"] += 1
    elif row["basis_fingerprint"] != basis or row["status"] == "stale":
        new_status = status if row["status"] in ("candidate", "source_stated", "stale") else "stale"
        store.conn.execute("UPDATE knowledge_relations SET status=?, score=?, basis_fingerprint=?, detail_json=?, "
                           "updated_at=? WHERE id=?", (new_status, score, basis, json.dumps(detail, sort_keys=True),
                                                      stamp, rid))
        store.conn.execute("INSERT INTO knowledge_relation_events(relation_id, from_status, to_status, actor, note, "
                           "created_at) VALUES (?,?,?,?,?,?)",
                           (rid, row["status"], new_status, "system",
                            "re-derived after a record changed" + ("; your earlier decision needs renewing"
                                                                   if new_status == "stale" else ""), stamp))
        stats["relations"]["rederived" if new_status != "stale" else "stale"] += 1


def _mark_stale(store, stats, ids: list[str], keep: set[str]) -> None:
    marks = ",".join("?" * len(ids))
    for r in store.query(f"SELECT id, status FROM knowledge_relations WHERE (from_id IN ({marks}) OR to_id IN "
                         f"({marks})) AND status<>'stale'", (*ids, *ids)):
        if r["id"] in keep:
            continue
        store.conn.execute("UPDATE knowledge_relations SET status='stale', updated_at=? WHERE id=?", (now(), r["id"]))
        store.conn.execute("INSERT INTO knowledge_relation_events(relation_id, from_status, to_status, actor, note, "
                           "created_at) VALUES (?,?,?,?,?,?)",
                           (r["id"], r["status"], "stale", "system", "an endpoint changed or left the index", now()))
        stats["relations"]["stale"] += 1


def _relations(ws, changed: list[str], position: dict[str, int], stats: dict) -> None:
    store = ws.store
    gk = {r["knowledge_id"]: dict(r) for r in store.query("SELECT * FROM global_knowledge WHERE role<>'excluded'")}
    recs = {r["id"]: json.loads(r["record_json"]) for r in store.query(
        "SELECT id, record_json FROM knowledge_records WHERE id IN (SELECT knowledge_id FROM global_knowledge WHERE "
        "role<>'excluded')")}
    toks = {k: set(json.loads(v["terms_json"])) for k, v in gk.items()}
    derived: set[str] = set()
    with store.transaction():
        live_changed = [k for k in changed if k in gk]
        # concepts: a term record defines a concept; other records that mention the term link to it
        for kid in live_changed:
            rec = recs[kid]
            if gk[kid]["kind"] == "term" and rec.get("term"):
                cid = concept_id(rec["term"])
                store.conn.execute("INSERT OR IGNORE INTO knowledge_concepts(id, label, normalized, created_at) VALUES "
                                   "(?,?,?,?)", (cid, rec["term"][:120], normalize(rec["term"]), now()))
                store.conn.execute("INSERT OR IGNORE INTO knowledge_concept_links(knowledge_id, concept_id, how) VALUES "
                                   "(?,?,?)", (kid, cid, "term_field"))
                basis = gk[kid]["record_sha256"]
                _upsert_relation(store, stats, kid, cid, "concept", "defines", "source_record", "source_stated",
                                 "term_record", None, basis, {"term": rec["term"][:120]})
                derived.add(relation_id(kid, cid, "defines", "term_record"))
        concepts = [dict(r) for r in store.query("SELECT * FROM knowledge_concepts")]
        for kid in live_changed:
            body = " " + normalize(record_text(recs[kid])) + " "
            for c in concepts:
                if f" {c['normalized']} " in body:
                    store.conn.execute("INSERT OR IGNORE INTO knowledge_concept_links(knowledge_id, concept_id, how) "
                                       "VALUES (?,?,?)", (kid, c["id"], "defined_term_mention"))
        # introduces: the earliest collection position whose record defines the concept (ordering fact only)
        for c in concepts:
            definers = [r["knowledge_id"] for r in store.query(
                "SELECT l.knowledge_id FROM knowledge_concept_links l JOIN global_knowledge g ON g.knowledge_id = "
                "l.knowledge_id WHERE l.concept_id=? AND l.how='term_field' AND g.role<>'excluded'", (c["id"],))]
            if not definers or not set(definers) & set(live_changed):
                continue
            first = min(definers, key=lambda k: (position.get(gk[k]["episode_id"], 10 ** 6), k))
            _upsert_relation(store, stats, first, c["id"], "concept", "introduces", "deterministic_candidate",
                             "candidate", "first_definition_in_collection_order", None,
                             fingerprint([gk[first]["record_sha256"], sorted(definers)]),
                             {"note": "earliest collection position defining this term; not a claim about the "
                                      "series' intent"})
            derived.add(relation_id(first, c["id"], "introduces", "first_definition_in_collection_order"))
        # depends_on stated by the record
        for kid in live_changed:
            for dep in recs[kid].get("dependencies") or []:
                if dep in gk:
                    basis = fingerprint([gk[kid]["record_sha256"], gk[dep]["record_sha256"]])
                    _upsert_relation(store, stats, kid, dep, "knowledge", "depends_on", "source_record",
                                     "source_stated", "record_dependency", None, basis, {})
                    derived.add(relation_id(kid, dep, "depends_on", "record_dependency"))
        # similarity candidates, bounded by shared terms
        for kid in live_changed:
            if not toks[kid]:
                continue
            marks = ",".join("?" * len(toks[kid]))
            pool = [r["knowledge_id"] for r in store.query(
                f"SELECT knowledge_id, COUNT(*) AS n FROM knowledge_terms WHERE term IN ({marks}) AND knowledge_id<>? "
                f"GROUP BY knowledge_id ORDER BY n DESC, knowledge_id LIMIT {CANDIDATE_POOL}", (*toks[kid], kid))]
            for other in pool:
                if other not in gk:
                    continue
                a, b = sorted((kid, other))
                score = round(jaccard(toks[a], toks[b]), 3)
                basis = fingerprint([gk[a]["record_sha256"], gk[b]["record_sha256"]])
                same_kind = gk[a]["kind"] == gk[b]["kind"]
                if same_kind and score >= DUPLICATE_JACCARD:
                    _upsert_relation(store, stats, a, b, "knowledge", "possible_duplicate", "deterministic_candidate",
                                     "candidate", "term_jaccard", score, basis,
                                     {"note": "similar wording only; never merged automatically"})
                    derived.add(relation_id(a, b, "possible_duplicate", "term_jaccard"))
                elif same_kind and score >= REINFORCE_JACCARD and gk[a]["episode_id"] != gk[b]["episode_id"]:
                    _upsert_relation(store, stats, a, b, "knowledge", "reinforces", "deterministic_candidate",
                                     "candidate", "cross_episode_term_overlap", score, basis,
                                     {"note": "candidate only: overlapping terms across episodes"})
                    derived.add(relation_id(a, b, "reinforces", "cross_episode_term_overlap"))
                conflict = _numeric_conflict(recs.get(a, {}), recs.get(b, {}))
                if conflict:
                    _upsert_relation(store, stats, a, b, "knowledge", "contradicts", "deterministic_candidate",
                                     "candidate", "numeric_value_mismatch", score, basis,
                                     conflict | {"note": "different values for the same measured quantity; both "
                                                         "claims and their evidence are kept; not resolved by "
                                                         "episode order"})
                    derived.add(relation_id(a, b, "contradicts", "numeric_value_mismatch"))
        _mark_stale(store, stats, changed, derived | _human_relations(store, changed))


def _human_relations(store, ids: list[str]) -> set[str]:
    marks = ",".join("?" * len(ids))
    rows = store.query(f"SELECT id, basis_fingerprint, from_id, to_id FROM knowledge_relations WHERE origin='human' "
                       f"AND (from_id IN ({marks}) OR to_id IN ({marks}))", (*ids, *ids))
    keep = set()
    for r in rows:
        ends = [store.one("SELECT record_sha256 FROM global_knowledge WHERE knowledge_id=?", (x,)) for x in
                (r["from_id"], r["to_id"])]
        basis = fingerprint([e["record_sha256"] if e else None for e in ends])
        if basis == r["basis_fingerprint"]:
            keep.add(r["id"])
    return keep


def _numeric_conflict(a: dict, b: dict) -> dict | None:
    na, nb = a.get("numeric"), b.get("numeric")
    if not na or not nb:
        return None
    qa, qb = normalize(na.get("measured_quantity", "")), normalize(nb.get("measured_quantity", ""))
    if not qa or jaccard(terms(qa), terms(qb)) < 0.6:
        return None
    va = {normalize(v) for v in na.get("values_text") or []}
    vb = {normalize(v) for v in nb.get("values_text") or []}
    if not va or not vb or va & vb:
        return None
    return {"measured_quantity": na.get("measured_quantity", "")[:200], "values_a": sorted(va), "values_b": sorted(vb)}


# -- human decisions --------------------------------------------------------------------------------------------
def decide_relation(store, relation: str, decision: str, *, note: str, confirmed: bool) -> dict:
    if not confirmed:
        raise IndexError_("a relationship decision is yours: pass --yes")
    if decision not in ("confirm", "reject"):
        raise IndexError_("decision is confirm or reject")
    if not note.strip():
        raise IndexError_("give a --note with the reason (cite the evidence you checked)")
    row = store.one("SELECT * FROM knowledge_relations WHERE id=?", (relation,))
    if row is None:
        raise IndexError_(f"unknown relation {relation}")
    to = "confirmed" if decision == "confirm" else "rejected"
    with store.transaction():
        store.conn.execute("UPDATE knowledge_relations SET status=?, updated_at=? WHERE id=?", (to, now(), relation))
        store.conn.execute("INSERT INTO knowledge_relation_events(relation_id, from_status, to_status, actor, note, "
                           "created_at) VALUES (?,?,?,?,?,?)", (relation, row["status"], to, "user", note, now()))
    return dict(store.one("SELECT * FROM knowledge_relations WHERE id=?", (relation,)))


def assert_relation(store, from_id: str, relation: str, to_id: str, *, note: str, confirmed: bool) -> dict:
    """A relationship you state yourself (for example ``clarifies`` or ``supersedes``), bound to both records."""
    if not confirmed:
        raise IndexError_("a relationship you assert is your decision: pass --yes")
    if relation not in RELATIONS:
        raise IndexError_(f"relation must be one of {', '.join(RELATIONS)}")
    if not note.strip():
        raise IndexError_("give a --note with the evidence for this relationship")
    ends = [store.one("SELECT record_sha256, role FROM global_knowledge WHERE knowledge_id=?", (x,))
            for x in (from_id, to_id)]
    if any(e is None for e in ends):
        raise IndexError_("both ends must be indexed knowledge records (`uvle knowledge build` first)")
    stats = {"relations": {"new": 0, "stale": 0, "rederived": 0}}
    with store.transaction():
        _upsert_relation(store, stats, from_id, to_id, "knowledge", relation, "human", "confirmed", "asserted_by_user",
                         None, fingerprint([e["record_sha256"] for e in ends]), {"note": note})
    return dict(store.one("SELECT * FROM knowledge_relations WHERE id=?",
                          (relation_id(from_id, to_id, relation, "asserted_by_user"),)))


# -- retrieval --------------------------------------------------------------------------------------------------
def search(store, query: str, *, roles: tuple[str, ...] = ("authoritative", "clarification_only"),
           limit: int = 20) -> list[dict]:
    words = terms(query)
    if not words:
        return []
    marks = ",".join("?" * len(roles))
    if fts_available(store):
        expr = " OR ".join('"' + w.replace('"', "") + '"' for w in words)
        rows = store.query(f"SELECT f.knowledge_id, bm25(knowledge_fts) AS score FROM knowledge_fts f JOIN "
                           f"global_knowledge g ON g.knowledge_id = f.knowledge_id WHERE knowledge_fts MATCH ? AND "
                           f"g.role IN ({marks}) ORDER BY score, f.knowledge_id LIMIT ?", (expr, *roles, limit))
        hits = [(r["knowledge_id"], round(-r["score"], 4)) for r in rows]
    else:
        wmarks = ",".join("?" * len(words))
        rows = store.query(f"SELECT t.knowledge_id, COUNT(*) AS n FROM knowledge_terms t JOIN global_knowledge g ON "
                           f"g.knowledge_id = t.knowledge_id WHERE t.term IN ({wmarks}) AND g.role IN ({marks}) GROUP "
                           f"BY t.knowledge_id ORDER BY n DESC, t.knowledge_id LIMIT ?", (*words, *roles, limit))
        hits = [(r["knowledge_id"], float(r["n"])) for r in rows]
    out = []
    for kid, score in hits:
        g = store.one("SELECT g.*, k.statement FROM global_knowledge g JOIN knowledge_records k ON k.id = "
                      "g.knowledge_id WHERE g.knowledge_id=?", (kid,))
        out.append({"knowledge_id": kid, "score": score, "role": g["role"], "kind": g["kind"],
                    "episode_id": g["episode_id"], "statement": g["statement"]})
    return out


def status(store) -> dict[str, Any]:
    return {"records": {r["role"]: r["n"] for r in store.query("SELECT role, COUNT(*) AS n FROM global_knowledge "
                                                               "GROUP BY role")},
            "relations": {f"{r['relation']}:{r['status']}": r["n"] for r in store.query(
                "SELECT relation, status, COUNT(*) AS n FROM knowledge_relations GROUP BY relation, status")},
            "concepts": store.one("SELECT COUNT(*) FROM knowledge_concepts")[0],
            "fts5": fts_available(store), "index_version": INDEX_VERSION}
