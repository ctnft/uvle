"""Optional local speech recognition as comparison evidence (ADR-038).

UVLE itself never needs Whisper or Torch: a separately configured interpreter runs ``asr_helper.py`` in a controlled
subprocess (argv list, timeout, isolated mode, minimal environment) on audio extracted by FFmpeg. The model must be a
local file; nothing is downloaded. One run covers a whole episode and is cached by source content, model content,
settings and helper version, so unchanged audio is never transcribed twice.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from ..orchestration.store import now
from ..util.hashing import fingerprint, sha256_file
from ..util.proc import run
from ..util.redact import redact
from ..util.resources import available_ram_mb

ASR_VERSION = "asr-evidence-v1"
_HELPER = Path(__file__).with_name("asr_helper.py")
_ENV_KEEP = ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH", "NUMBER_OF_PROCESSORS", "HOME", "LANG")
_model_sha: dict[tuple, str] = {}


class AsrUnavailable(RuntimeError):
    pass


def settings(config) -> dict[str, Any]:
    c = {k: config.get("caption_review", k) for k in ("asr_python", "asr_model", "asr_language", "asr_min_ram_mb",
                                                      "asr_timeout_seconds")}
    if not c["asr_python"] or not c["asr_model"]:
        raise AsrUnavailable("local speech recognition is not configured (caption_review.asr_python and asr_model)")
    python, model = Path(c["asr_python"]), Path(c["asr_model"])
    if not python.is_absolute() or not python.is_file():
        raise AsrUnavailable("caption_review.asr_python must be the absolute path of an existing interpreter")
    if not model.is_absolute() or not model.is_file():
        raise AsrUnavailable("caption_review.asr_model must be the absolute path of an existing model file; UVLE never "
                             "downloads one")
    if not re.fullmatch(r"[a-z]{2,3}", c["asr_language"]):
        raise AsrUnavailable("caption_review.asr_language must be a language code such as id or en")
    return c


def _identity(c: dict) -> str:
    st = Path(c["asr_model"]).stat()
    key = (c["asr_model"], st.st_size, st.st_mtime_ns)
    if key not in _model_sha:
        _model_sha[key] = sha256_file(Path(c["asr_model"]))
    return fingerprint({"version": ASR_VERSION, "model": _model_sha[key], "language": c["asr_language"],
                        "python": c["asr_python"], "helper": sha256_file(_HELPER)})


def cached(ws, episode_id: str) -> dict[str, Any] | None:
    """The newest result for the current audio and settings; without a configured recogniser, the newest result for
    the current audio."""
    ep = ws.store.one("SELECT sha256 FROM episodes WHERE id=?", (episode_id,))
    try:
        ident = _identity(settings(ws.config))
    except AsrUnavailable:
        ident = None
    row = ws.store.one("SELECT * FROM asr_runs WHERE episode_id=? AND source_sha256=?" +
                       (" AND config_sha256=?" if ident else "") + " ORDER BY created_at DESC LIMIT 1",
                       (episode_id, ep["sha256"]) + ((ident,) if ident else ()))
    if row is None:
        return None
    return {"config_sha256": row["config_sha256"], "meta": json.loads(row["meta_json"]),
            "segments": json.loads(row["segments_json"])}


def transcribe(ws, episode_id: str, video: Path, ffmpeg: str) -> dict[str, Any]:
    c = settings(ws.config)
    hit = cached(ws, episode_id)
    if hit:
        return hit | {"reused": True}
    ram = available_ram_mb()
    if ram is not None and ram < c["asr_min_ram_mb"]:
        raise AsrUnavailable(f"available RAM {ram:.0f} MB < {c['asr_min_ram_mb']} MB needed for speech recognition; "
                             "close other applications and run again (finished episodes are kept)")
    ep = ws.store.one("SELECT sha256, has_audio FROM episodes WHERE id=?", (episode_id,))
    if not ep["has_audio"]:
        raise AsrUnavailable("this video has no audio track")
    ident = _identity(c)
    env = {k: v for k, v in os.environ.items() if k.upper() in _ENV_KEEP} | {"HF_HUB_OFFLINE": "1"}
    with tempfile.TemporaryDirectory(prefix="uvle-asr-", ignore_cleanup_errors=True) as tmp:
        wav, out = Path(tmp) / "audio.wav", Path(tmp) / "out.json"
        res = run([ffmpeg, "-v", "error", "-nostdin", "-y", "-i", str(video), "-map", "0:a:0", "-vn", "-ac", "1", "-ar",
                   "16000", "-c:a", "pcm_s16le", str(wav)], timeout=600)
        if res.returncode != 0:
            raise AsrUnavailable("audio extraction failed: " + redact(res.stderr.strip()[-300:]))
        res = run([c["asr_python"], "-I", "-X", "utf8", str(_HELPER), "--audio", str(wav), "--model", c["asr_model"],
                   "--language", c["asr_language"], "--out", str(out)], timeout=c["asr_timeout_seconds"], env=env)
        if res.returncode != 0 or not out.is_file():
            raise AsrUnavailable("speech recognition failed: " + redact(res.stderr.strip()[-400:]))
        data = json.loads(out.read_text(encoding="utf-8"))
    segs = data.pop("segments")
    meta = data | {"model_sha256": _model_sha[next(k for k in _model_sha if k[0] == c["asr_model"])],
                   "language": c["asr_language"], "seconds": round(res.stats.wall_seconds, 1)
                   if hasattr(res.stats, "wall_seconds") else None,
                   "peak_rss_mb": round((getattr(res.stats, "peak_rss_bytes", None) or 0) / 2 ** 20) or None,
                   "note": "machine-generated comparison evidence; never a human verification"}
    with ws.store.transaction():
        ws.store.conn.execute("INSERT OR REPLACE INTO asr_runs(episode_id, source_sha256, config_sha256, meta_json, "
                              "segments_json, created_at) VALUES (?,?,?,?,?,?)",
                              (episode_id, ep["sha256"], ident, json.dumps(meta, sort_keys=True),
                               json.dumps(segs, ensure_ascii=False), now()))
    return {"config_sha256": ident, "meta": meta, "segments": segs, "reused": False}


__all__ = ["ASR_VERSION", "AsrUnavailable", "settings", "cached", "transcribe"]
