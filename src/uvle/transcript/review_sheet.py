"""Static, local transcript review sheets (ADR-037).

One HTML file per episode plus an index, written under ``<workspace>/reports/transcript-review/``. Opened from disk
in a browser: there is no server, no network request and no external resource (a Content-Security-Policy forbids
them). The page plays the local video, jumps to a cue, shows findings and your earlier cue decisions, and builds
the exact ``uvle`` command for a decision. It records nothing itself: decisions are made with ``--yes`` on the CLI.
All transcript text is HTML-escaped data.
"""
from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

from .assess import assess, cue_decisions, earlier_reviews_not_carried
from .revisions import compare, current_revision, revision_cues, revisions
from .subtitles import format_ts

CSP = ("default-src 'none'; media-src file: data:; img-src file: data:; style-src 'unsafe-inline'; "
       "script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'")
STYLE = """
body{font:14px/1.45 system-ui,Segoe UI,sans-serif;margin:0;color:#1d232a;background:#f6f7f9}
header{padding:12px 18px;background:#fff;border-bottom:1px solid #d9dde3}
h1{font-size:17px;margin:0 0 4px} .muted{color:#5b6672} .warn{color:#8a4b00}
main{display:grid;grid-template-columns:minmax(300px,32%) 1fr;gap:14px;padding:14px}
.panel{background:#fff;border:1px solid #d9dde3;border-radius:6px;padding:10px}
video{width:100%;max-height:52vh;background:#000;border-radius:4px}
table{border-collapse:collapse;width:100%} td,th{border-bottom:1px solid #eceff2;padding:4px 6px;vertical-align:top}
th{text-align:left;font-weight:600;background:#fafbfc;position:sticky;top:0}
button.t{font:12px ui-monospace,Consolas,monospace;border:1px solid #c4cbd3;background:#fff;border-radius:4px;
cursor:pointer;padding:1px 5px} tr.now{background:#fff6d6}
.b{display:inline-block;font-size:11px;border-radius:9px;padding:0 6px;margin:1px;border:1px solid}
.structural{color:#9b1c1c;border-color:#e3a3a3}.heuristic{color:#7a4a00;border-color:#e6c48a}
.info{color:#36506b;border-color:#b8c7d6}.confirmed{color:#fff;background:#9b1c1c;border-color:#9b1c1c}
.dec{font-size:12px} textarea{width:100%;height:64px;font:12px ui-monospace,Consolas,monospace}
.cap{overflow:hidden;position:relative;background:#000;border-radius:3px} .cap img{position:absolute;display:block}
mark{background:#ffd9d9;border-radius:2px} .ok{color:#1c6b35;border-color:#a5d3b3} .prop{color:#1c4f8a}
.ev{font-size:12px;margin-top:3px} .scroll{max-height:72vh;overflow:auto} label{margin-right:10px}
"""
SCRIPT = """
const v=document.getElementById('v');const rows=[...document.querySelectorAll('tr[data-s]')];
document.querySelectorAll('button.t').forEach(b=>b.addEventListener('click',()=>{if(!v)return;
v.currentTime=parseFloat(b.dataset.t);v.play();}));
if(v){v.addEventListener('timeupdate',()=>{const t=v.currentTime*1000;rows.forEach(r=>r.classList.toggle('now',
+r.dataset.s<=t&&t<+r.dataset.e));});}
const G={material:['numerical_conflict','numerical_uncertain','semantic_conflict','timing_mismatch'],
numerical:['numerical_conflict','numerical_uncertain'],
typo:['possible_typo'],term:['terminology_difference'],missing:['caption_unavailable','caption_unreadable',
'audio_uncertain','unresolved'],match:['exact_match','normalized_match']};
function shown(r){const f=document.getElementById('ff').checked,u=document.getElementById('fu').checked,
o=document.getElementById('fo').value,k=r.dataset.o;if((f&&!r.dataset.f)||(u&&r.dataset.d))return false;
if(o==='reviewed')return !!r.dataset.d;if(o==='open')return !!k&&!G.match.includes(k);if(o==='proposal')return !!r.dataset.p;
return !o||G[o].includes(k);}
function filt(){let n=0;rows.forEach(r=>{const s=shown(r);n+=s;r.style.display=s?'':'none';});
document.getElementById('n').textContent=n+' cues shown';}
['ff','fu','fo'].forEach(i=>document.getElementById(i).addEventListener('change',filt));filt();
document.getElementById('pa').addEventListener('click',()=>{rows.forEach(r=>{r.querySelector('input.pick').checked=
r.style.display!=='none';});cmd();});
document.getElementById('pn').addEventListener('click',()=>{rows.forEach(r=>{r.querySelector('input.pick').checked=false;});
cmd();});
function cmd(){const c=[...document.querySelectorAll('input.pick:checked')].map(x=>x.value);
const d=document.getElementById('dec').value;const n=document.getElementById('note').value.replace(/"/g,"'");
document.getElementById('out').value=c.length?`${BASE} --cues ${c.join(',')} --decision ${d} --note "${n}" --yes`:
'select cues first';}
document.querySelectorAll('input.pick,#dec,#note').forEach(x=>x.addEventListener('input',cmd));
"""


def _e(text: Any) -> str:
    return html.escape("" if text is None else str(text), quote=True)


def _badge(f: dict) -> str:
    cls = "confirmed" if f["category"] == "confirmed" else ("info" if f["severity"] == "info" else f["category"])
    return f'<span class="b {cls}" title="{_e(f["detail"])}">{_e(f["code"])}</span>'


def _crop(ws, e: dict, width: int = 300) -> str:
    """The caption region of a stored image, shown by CSS cropping (no copy of the frame is made)."""
    from ..workspace import WorkspaceError
    from ..util.paths import PathIsolationError
    try:
        path = ws.resolve(e["image"])
    except (WorkspaceError, PathIsolationError):
        return ""
    if not path.is_file():
        return ""
    x, y, w, h = (int(v) for v in e["crop"])
    k = width / w
    if e["origin"] == "targeted":
        x = y = 0
        size = f"width:{width}px"
    else:
        full = ws.store.one("SELECT width FROM frames WHERE id=?", (e["frame_id"],))
        size = f"width:{(full['width'] if full else w) * k:.0f}px"
    src = _e(path.as_uri())
    return (f'<a href="{src}" target="_blank" title="{_e(e["origin"])} {_e(e["frame_id"] or "")} at {e["t"] / 1000:.2f} s">'
            f'<div class="cap" style="width:{width}px;height:{h * k:.0f}px"><img loading="lazy" alt="caption" src="{src}" '
            f'style="{size};left:{-x * k:.0f}px;top:{-y * k:.0f}px"></div></a>')


def _marked(text: str, differences: list[dict]) -> str:
    out, pos = "", 0
    for a, b in sorted(tuple(d["span"]) for d in differences if d.get("span") and d["kind"] != "formatting"):
        if a >= pos:
            out += _e(text[pos:a]) + "<mark>" + _e(text[a:b]) + "</mark>"
            pos = b
    return out + _e(text[pos:])


def _evidence(ws, c: dict | None) -> str:
    if c is None:
        return '<span class="muted">not compared</span>'
    good = c["outcome"] in ("exact_match", "normalized_match")
    parts = [f'<span class="b {"ok" if good else ("structural" if "conflict" in c["outcome"] or c["outcome"] == "numerical_uncertain" else "heuristic")}" '
             f'title="{_e(c["reason"])}">{_e(c["outcome"])}</span>']
    numeric = [d for d in c["differences"] if d["kind"] in ("numerical_conflict", "numerical_uncertain")]
    parts += [_crop(ws, e) for e in c["evidence"][:2 if numeric else 1]]
    if c["caption_text"]:
        parts.append(f'<div class="ev"><b>caption:</b> {_e(c["caption_text"])}</div>')
    if c.get("audio_text"):
        parts.append(f'<div class="ev"><b>audio (machine):</b> {_e(c["audio_text"])}</div>')
    if not good:
        parts.append(f'<div class="ev muted">{_e(c["reason"])}</div>')
    for d in numeric:
        parts.append(f'<div class="ev warn"><b>number to check</b>: transcript <mark>{_e(d["transcript"] or "nothing")}</mark>, '
                     f'machine reading of the caption <mark>{_e(d["caption"] or "nothing")}</mark> ({d["readings"]} reading(s); '
                     f'{d.get("agreeing_readings", 0)} agree with the transcript). Look at the picture and listen. '
                     f'Neither value is proposed.</div>')
    if not numeric:
        for r in c.get("caption_number_readings", []):
            others = ", ".join(f"{k} ({n}x)" for k, n in r["other_readings"].items())
            parts.append(f'<div class="ev muted">the caption number {_e(r["shown"])} was also read as {_e(others)}</div>')
    if c.get("ambiguous_numbers"):
        parts.append(f'<div class="ev muted">ambiguous separator, meaning not decided: '
                     f'{_e(", ".join(c["ambiguous_numbers"]))}</div>')
    if c.get("proposal"):
        p = c["proposal"]
        parts.append(f'<div class="ev prop"><b>proposal</b> ({_e(p["certainty"])}): {_e(p["suggested_text"])}</div>')
    return "".join(parts)


def episode_sheet(ws, episode_id: str, *, label: str, video_path: Path | None,
                  comparison: dict | None = None) -> tuple[str, dict]:
    store = ws.store
    rev = current_revision(store, episode_id)
    if rev is None:
        body = f"<header><h1>{_e(label)}</h1><p>No transcript is registered for this episode.</p></header>"
        return _page(label, body, ""), {"state": None}
    a = assess(store, rev, ws.config)
    cues = revision_cues(store, rev.id)
    decisions = cue_decisions(store, rev)
    compared = {c["seq"]: c for c in (comparison or {}).get("cues", [])}
    by_seq: dict[int, list[dict]] = {}
    general = []
    for f in a["findings"]:
        (by_seq.setdefault(f["seq"], []) if "seq" in f else general).append(f)
    trs = []
    for c in cues:
        fs = by_seq.get(c["seq"], [])
        d = decisions.get(c["seq"])
        dec = (f'<span class="dec">{_e(d["decision"])}' + ((": " + _e(d["note"])) if d["note"] else "") + "</span>"
               if d and d["decision"] != "cleared" else "")
        flagged = any(f["severity"] != "info" for f in fs)
        cmp_ = compared.get(c["seq"])
        shown = _marked(c["text"], cmp_["differences"]) if cmp_ and cmp_["text"] == c["text"] else _e(c["text"])
        trs.append(f'<tr data-o="{_e(cmp_["outcome"]) if cmp_ else ""}" data-p="{1 if cmp_ and cmp_.get("proposal") else ""}" '
                   f'data-s="{c["start_ms"]}" data-e="{c["end_ms"]}" data-f="{1 if flagged else ""}" '
                   f'data-d="{1 if dec else ""}"><td><input class="pick" type="checkbox" value="{c["seq"]}"> '
                   f'{c["seq"]}</td><td><button class="t" data-t="{c["start_ms"] / 1000:.3f}">'
                   f'{_e(format_ts(c["start_ms"]))}</button><br><span class="muted">{_e(format_ts(c["end_ms"]))}'
                   f'</span></td><td>{shown}</td><td>{_evidence(ws, cmp_)}</td>'
                   f'<td>{"".join(_badge(f) for f in fs)}</td><td>{dec}</td></tr>')
    older = [r for r in revisions(store, episode_id) if r.revision < rev.revision]
    diff = ""
    if older:
        cmp = compare(store, older[-1], rev)
        items = "".join(f"<li>cue {ch['seq']}: <s>{_e(ch.get('old_text'))}</s> → {_e(ch.get('new_text'))}</li>"
                        for ch in cmp["changes"][:200])
        diff = (f'<div class="panel"><h3>Changes since revision {older[-1].revision}</h3><p class="muted">'
                f'{cmp["cues_changed"]} cue(s) changed ({cmp["text_changed"]} text, {cmp["timing_changed"]} timing). '
                f'Earlier cue decisions are not carried over ({earlier_reviews_not_carried(store, episode_id, rev)} '
                f'on older revisions).</p><ul>{items}</ul></div>')
    token = f"{episode_id}@{rev.revision}:{rev.sha256[:12]}"
    cr = a["cue_review"]
    video = (f'<video id="v" controls preload="metadata" src="{_e(video_path.resolve().as_uri())}"></video>'
             if video_path is not None else '<p class="warn">The source video is not reachable right now.</p>')
    gen = "".join(f"<li>{_badge(f)} {_e(f['detail'])}</li>" for f in general) or "<li>none</li>"
    vis = ""
    if comparison:
        s = comparison["summary"]
        vis = (f'<div class="panel"><b>Captions</b>: style <b>{_e(s["caption_style"])}</b>; {s["cues_with_caption"]} of '
               f'{s["cues"]} cues have a visible caption; {s["to_review"]} need your attention; audio compared: '
               f'{"yes" if s["audio_compared"] else "no"}.<p class="muted">'
               + ("These captions shorten the speech, so they cannot confirm every word: listen to the unresolved cues. "
                  if s["caption_style"] == "summary" else "")
               + "A match with the caption is not a check of the audio, and captions can be wrong too.</p></div>")
    base = f"uvle transcript cue-review -w {ws.name} -e {episode_id} --revision {rev.revision}"
    body = f"""
<header><h1>{_e(label)}</h1>
<div class="muted">{_e(episode_id)} · transcript revision {rev.revision} · content {_e(rev.sha256[:12])} ·
state <b>{_e(rev.review_state)}</b> · rules {_e(a["rules_version"])}</div>
<div class="warn">Findings show where to look. They are not an accuracy score and never a verification.</div></header>
<main><section>
<div class="panel">{video}</div>
<div class="panel"><b>Review progress</b>: {cr["reviewed"]} of {cr["cues"]} cues have a decision
({cr["checked_ok"]} ok, {cr["needs_correction"]} need correction, {cr["uncertain"]} uncertain); flagged cues
reviewed {cr["flagged_reviewed"]} of {cr["flagged_cues"]}. Status: <b>{_e(cr["status"])}</b>.
<p class="muted">Reviewing every flagged cue does not verify a transcript. Only you decide that.</p></div>
{vis}<div class="panel"><b>Whole-transcript findings</b><ul>{gen}</ul></div>
<div class="panel"><b>Record a cue decision</b> (copy and run it yourself)<br>
<select id="dec"><option>checked_ok</option><option>needs_correction</option><option>uncertain</option>
<option>cleared</option></select> <input id="note" placeholder="note" size="40"><textarea id="out" readonly>
select cues first</textarea>
<b>Verify this exact revision</b>, only after you reviewed it against the video:
<textarea readonly>uvle transcript verify -w {_e(ws.name)} -e {_e(episode_id)} --revision {rev.revision} --note "checked against the video" --yes
# or, with other episodes: uvle collection transcript-verify -w {_e(ws.name)} {_e(token)} --note "..." --yes</textarea></div>
{diff}</section>
<section class="panel"><label>show <select id="fo"><option value="">all cues</option><option value="open">needs
attention</option><option value="proposal">with a proposal</option><option value="material">material conflicts</option>
<option value="numerical">numerical conflicts</option><option value="typo">possible typos</option>
<option value="term">technical terms</option><option value="missing">missing or unresolved evidence</option>
<option value="match">exact or normalized matches</option><option value="reviewed">already reviewed</option></select></label>
<label><input id="ff" type="checkbox"> only cues with concerns</label>
<label><input id="fu" type="checkbox"> hide cues with a decision</label>
<button id="pa">select shown</button> <button id="pn">select none</button> <span id="n" class="muted"></span>
<div class="scroll"><table><tr><th>#</th><th>time</th><th>text (as in the file)</th><th>caption evidence</th><th>findings</th>
<th>your decision</th></tr>{''.join(trs)}</table></div></section></main>"""
    script = f"const BASE={json.dumps(base)};" + SCRIPT
    return _page(label, body, script), {"state": rev.review_state, "assessment": a}


def _page(title: str, body: str, script: str) -> str:
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
            f'<meta http-equiv="Content-Security-Policy" content="{CSP}"><meta name="referrer" content="no-referrer">'
            f'<title>{_e(title)}</title><style>{STYLE}</style></head><body>{body}'
            + (f"<script>{script}</script>" if script else "") + "</body></html>\n")


def index_page(ws, collection: dict, rows: list[dict], totals: dict) -> str:
    trs = []
    for r in rows:
        link = f'<a href="{_e(r["sheet"])}">{_e(r["label"])}</a>' if r.get("sheet") else _e(r["label"])
        trs.append(f'<tr data-k="{_e(r["filter"])}"><td>{r["position"]}</td><td>{link}</td><td>{_e(r["state"])}</td>'
                   f'<td>{_e(r["review_status"])}</td><td>{r["cues"]}</td><td>{r["structural"]}</td>'
                   f'<td>{r["heuristic"]}</td><td>{r["points"]}</td><td>{_e(r.get("caption_style") or "-")}</td>'
                   f'<td>{_e(r.get("caption_open", "-"))}</td><td>{_e(r.get("caption_material", "-"))}</td>'
                   f'<td>{_e(r["learning"])}</td></tr>')
    tot = "".join(f"<li>{_e(k.replace('_', ' '))}: <b>{_e(v)}</b></li>" for k, v in totals.items())
    body = f"""<header><h1>Transcript review: {_e(collection["name"])}</h1>
<div class="warn">Priority points rank where to look first (structural problems, concerns, numbers). A low score does
not mean a transcript is correct, and nothing here verifies anything.</div></header>
<main style="grid-template-columns:260px 1fr"><section class="panel"><ul>{tot}</ul>
<p>Show: <select id="k"><option value="">all</option><option>RAW</option><option>HUMAN_VERIFIED</option>
<option>flagged</option><option>unavailable</option></select></p></section>
<section class="panel scroll"><table><tr><th>pos</th><th>episode</th><th>state</th><th>review</th><th>cues</th>
<th>structural</th><th>concerns</th><th>priority</th><th>captions</th><th>cues to check</th><th>material</th><th>learning</th></tr>{''.join(trs)}</table></section></main>"""
    script = """const s=document.getElementById('k');s.addEventListener('change',()=>{document.querySelectorAll(
'tr[data-k]').forEach(r=>{r.style.display=(!s.value||r.dataset.k.split(' ').includes(s.value))?'':'none';});});"""
    return _page(f"Transcript review: {collection['name']}", body, script)


__all__ = ["episode_sheet", "index_page", "CSP"]
