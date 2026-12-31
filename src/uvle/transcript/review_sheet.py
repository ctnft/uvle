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

CSP = ("default-src 'none'; media-src file: data:; img-src data:; style-src 'unsafe-inline'; "
       "script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'")
STYLE = """
body{font:14px/1.45 system-ui,Segoe UI,sans-serif;margin:0;color:#1d232a;background:#f6f7f9}
header{padding:12px 18px;background:#fff;border-bottom:1px solid #d9dde3}
h1{font-size:17px;margin:0 0 4px} .muted{color:#5b6672} .warn{color:#8a4b00}
main{display:grid;grid-template-columns:minmax(320px,44%) 1fr;gap:14px;padding:14px}
.panel{background:#fff;border:1px solid #d9dde3;border-radius:6px;padding:10px}
video{width:100%;background:#000;border-radius:4px}
table{border-collapse:collapse;width:100%} td,th{border-bottom:1px solid #eceff2;padding:4px 6px;vertical-align:top}
th{text-align:left;font-weight:600;background:#fafbfc;position:sticky;top:0}
button.t{font:12px ui-monospace,Consolas,monospace;border:1px solid #c4cbd3;background:#fff;border-radius:4px;
cursor:pointer;padding:1px 5px} tr.now{background:#fff6d6}
.b{display:inline-block;font-size:11px;border-radius:9px;padding:0 6px;margin:1px;border:1px solid}
.structural{color:#9b1c1c;border-color:#e3a3a3}.heuristic{color:#7a4a00;border-color:#e6c48a}
.info{color:#36506b;border-color:#b8c7d6}.confirmed{color:#fff;background:#9b1c1c;border-color:#9b1c1c}
.dec{font-size:12px} textarea{width:100%;height:64px;font:12px ui-monospace,Consolas,monospace}
.scroll{max-height:72vh;overflow:auto} label{margin-right:10px}
"""
SCRIPT = """
const v=document.getElementById('v');const rows=[...document.querySelectorAll('tr[data-s]')];
document.querySelectorAll('button.t').forEach(b=>b.addEventListener('click',()=>{if(!v)return;
v.currentTime=parseFloat(b.dataset.t);v.play();}));
if(v){v.addEventListener('timeupdate',()=>{const t=v.currentTime*1000;rows.forEach(r=>r.classList.toggle('now',
+r.dataset.s<=t&&t<+r.dataset.e));});}
function filt(){const f=document.getElementById('ff').checked,u=document.getElementById('fu').checked;
rows.forEach(r=>{r.style.display=((f&&!r.dataset.f)||(u&&r.dataset.d))?'none':'';});}
['ff','fu'].forEach(i=>document.getElementById(i).addEventListener('change',filt));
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


def episode_sheet(ws, episode_id: str, *, label: str, video_path: Path | None) -> tuple[str, dict]:
    store = ws.store
    rev = current_revision(store, episode_id)
    if rev is None:
        body = f"<header><h1>{_e(label)}</h1><p>No transcript is registered for this episode.</p></header>"
        return _page(label, body, ""), {"state": None}
    a = assess(store, rev, ws.config)
    cues = revision_cues(store, rev.id)
    decisions = cue_decisions(store, rev)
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
        trs.append(f'<tr data-s="{c["start_ms"]}" data-e="{c["end_ms"]}" data-f="{1 if flagged else ""}" '
                   f'data-d="{1 if dec else ""}"><td><input class="pick" type="checkbox" value="{c["seq"]}"> '
                   f'{c["seq"]}</td><td><button class="t" data-t="{c["start_ms"] / 1000:.3f}">'
                   f'{_e(format_ts(c["start_ms"]))}</button><br><span class="muted">{_e(format_ts(c["end_ms"]))}'
                   f'</span></td><td>{_e(c["text"])}</td><td>{"".join(_badge(f) for f in fs)}</td><td>{dec}</td></tr>')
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
<div class="panel"><b>Whole-transcript findings</b><ul>{gen}</ul></div>
<div class="panel"><b>Record a cue decision</b> (copy and run it yourself)<br>
<select id="dec"><option>checked_ok</option><option>needs_correction</option><option>uncertain</option>
<option>cleared</option></select> <input id="note" placeholder="note" size="40"><textarea id="out" readonly>
select cues first</textarea>
<b>Verify this exact revision</b>, only after you reviewed it against the video:
<textarea readonly>uvle transcript verify -w {_e(ws.name)} -e {_e(episode_id)} --revision {rev.revision} --note "checked against the video" --yes
# or, with other episodes: uvle collection transcript-verify -w {_e(ws.name)} {_e(token)} --note "..." --yes</textarea></div>
{diff}</section>
<section class="panel"><label><input id="ff" type="checkbox"> only cues with concerns</label>
<label><input id="fu" type="checkbox"> hide cues with a decision</label>
<div class="scroll"><table><tr><th>#</th><th>time</th><th>text (as in the file)</th><th>findings</th>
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
                   f'<td>{r["heuristic"]}</td><td>{r["points"]}</td><td>{_e(r["learning"])}</td></tr>')
    tot = "".join(f"<li>{_e(k.replace('_', ' '))}: <b>{_e(v)}</b></li>" for k, v in totals.items())
    body = f"""<header><h1>Transcript review: {_e(collection["name"])}</h1>
<div class="warn">Priority points rank where to look first (structural problems, concerns, numbers). A low score does
not mean a transcript is correct, and nothing here verifies anything.</div></header>
<main style="grid-template-columns:260px 1fr"><section class="panel"><ul>{tot}</ul>
<p>Show: <select id="k"><option value="">all</option><option>RAW</option><option>HUMAN_VERIFIED</option>
<option>flagged</option><option>unavailable</option></select></p></section>
<section class="panel scroll"><table><tr><th>pos</th><th>episode</th><th>state</th><th>review</th><th>cues</th>
<th>structural</th><th>concerns</th><th>priority</th><th>learning</th></tr>{''.join(trs)}</table></section></main>"""
    script = """const s=document.getElementById('k');s.addEventListener('change',()=>{document.querySelectorAll(
'tr[data-k]').forEach(r=>{r.style.display=(!s.value||r.dataset.k.split(' ').includes(s.value))?'':'none';});});"""
    return _page(f"Transcript review: {collection['name']}", body, script)


__all__ = ["episode_sheet", "index_page", "CSP"]
