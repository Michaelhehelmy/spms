from __future__ import annotations

import difflib
import json
import logging
import os
import time
from datetime import datetime
from pathlib import Path

from .common import (
    FEEDBACK_JSONL,
    INTENT_DATA_DIR,
    DEFAULT_ONNX_MODEL_DIR,
    DEFAULT_SETFIT_MODEL_DIR,
    DEFAULT_SKLEARN_MODEL_PATH,
    _norm_text,
    _token_set,
)
from .. import services

logger = logging.getLogger(__name__)


# ── Feedback & exemplar memory ───────────────────────────────────────────────
def _ensure_nlu_dirs():
    try:
        INTENT_DATA_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        logger.warning("assistant._ensure_nlu_dirs: failed to create %s", INTENT_DATA_DIR, exc_info=True)


def record_feedback(
    message: str,
    predicted_intent: str = "",
    corrected_intent: str = "",
    rating: int = 0,
    confidence: float | None = None,
    slots: dict | None = None,
    corrected_slots: dict | None = None,
    tools_used: list | None = None,
    answer: str = "",
    user_note: str = "",
    source: str = "",
    status: str = "new",
):
    _ensure_nlu_dirs()
    payload = {
        "created_at": datetime.now().strftime(getattr(services, "DATETIME_FMT", "%Y-%m-%d %H:%M:%S")),
        "message": message or "",
        "predicted_intent": predicted_intent or "",
        "corrected_intent": corrected_intent or "",
        "confidence": confidence,
        "slots": slots or {},
        "corrected_slots": corrected_slots or {},
        "tools_used": tools_used or [],
        "answer_preview": (answer or "")[:500],
        "rating": int(rating or 0),
        "user_note": user_note or "",
        "status": status or "new",
        "source": source or "",
    }
    fid = None
    try:
        from ..db import connect

        cur = connect().execute(
            """INSERT INTO assistant_feedback (message,predicted_intent,corrected_intent,confidence,slots_json,corrected_slots_json,tools_used_json,answer_preview,rating,user_note,status,source)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                payload["message"],
                payload["predicted_intent"],
                payload["corrected_intent"],
                payload["confidence"],
                json.dumps(payload["slots"], ensure_ascii=False, default=str),
                json.dumps(payload["corrected_slots"], ensure_ascii=False, default=str),
                json.dumps(payload["tools_used"], ensure_ascii=False, default=str),
                payload["answer_preview"],
                payload["rating"],
                payload["user_note"],
                payload["status"],
                payload["source"],
            ),
        )
        connect().commit()
        fid = cur.lastrowid
    except Exception:
        fid = None
    try:
        with FEEDBACK_JSONL.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"id": fid, **payload}, ensure_ascii=False, default=str) + "\n")
    except OSError:
        logger.warning("assistant.record_feedback: failed to append feedback JSONL %s", FEEDBACK_JSONL, exc_info=True)
    global _EXEMPLAR_CACHE
    _EXEMPLAR_CACHE = None
    return fid


def list_feedback(limit: int = 100, status: str | None = None):
    try:
        from ..db import connect

        q = "SELECT * FROM assistant_feedback"
        args = []
        if status:
            q += " WHERE status=?"
            args.append(status)
        q += " ORDER BY id DESC LIMIT ?"
        args.append(int(limit or 100))
        rows = connect().execute(q, args).fetchall()
        out = []
        for r in rows:
            d = {k: r[k] for k in r.keys()}
            for j in ("slots_json", "corrected_slots_json", "tools_used_json"):
                try:
                    d[j.replace("_json", "")] = json.loads(d.get(j) or ("{}" if "slots" in j else "[]"))
                except (json.JSONDecodeError, TypeError, ValueError):
                    logger.debug(
                        "assistant.list_feedback: failed to decode %s for feedback id=%s", j, d.get("id"), exc_info=True
                    )
                    d[j.replace("_json", "")] = {}
            out.append(d)
        return out
    except Exception:
        logger.warning("assistant.list_feedback: failed to read assistant feedback", exc_info=True)
        return []


def get_correction_exemplars(limit: int = 800):
    out = []
    try:
        from ..db import connect

        rows = (
            connect()
            .execute(
                """SELECT message, corrected_intent, corrected_slots_json, predicted_intent, slots_json
               FROM assistant_feedback WHERE (corrected_intent != '' OR rating = 1) AND message != ''
               ORDER BY id DESC LIMIT ?""",
                (int(limit or 800),),
            )
            .fetchall()
        )
        for r in rows:
            intent = r["corrected_intent"] or r["predicted_intent"] or ""
            if not intent:
                continue
            try:
                slots = json.loads(r["corrected_slots_json"] or r["slots_json"] or "{}")
            except (json.JSONDecodeError, TypeError, ValueError):
                logger.debug(
                    "assistant.get_correction_exemplars: failed to decode slots for message=%r",
                    (r["message"] or "")[:80],
                    exc_info=True,
                )
                slots = {}
            out.append({"text": r["message"], "label": intent, "slots": slots})
    except Exception:
        logger.debug("assistant.get_correction_exemplars: failed to load correction exemplars", exc_info=True)
    return out


_EXEMPLAR_CACHE = None


def _jaccard(a, b):
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    return inter / union if union else 0.0


def exemplar_match(text: str, threshold: float = 0.70):
    global _EXEMPLAR_CACHE
    if _EXEMPLAR_CACHE is None:
        _EXEMPLAR_CACHE = get_correction_exemplars(limit=1000)
    if not _EXEMPLAR_CACHE:
        return None
    qn = _norm_text(text)
    qset = _token_set(qn)
    best = None
    best_score = 0.0
    for ex in _EXEMPLAR_CACHE:
        tn = _norm_text(ex.get("text") or "")
        if not tn:
            continue
        if tn == qn:
            return {
                "intent": ex["label"],
                "confidence": 0.99,
                "slots": ex.get("slots") or {},
                "source": "exemplar_exact",
            }
        score = max(_jaccard(qset, _token_set(tn)), difflib.SequenceMatcher(None, qn, tn).ratio() * 0.95)
        if len(qn) >= 8 and (qn in tn or tn in qn):
            score = max(score, 0.9)
        if score > best_score:
            best_score = score
            best = ex
    if best and best_score >= threshold:
        return {
            "intent": best["label"],
            "confidence": min(0.96, 0.55 + best_score * 0.45),
            "slots": best.get("slots") or {},
            "source": "exemplar_similar",
            "score": best_score,
        }
    return None


# ── ML routers (optional, local/no external API) ─────────────────────────────
_SKLEARN_CACHE = None
_SKLEARN_CACHE_PATH = None
_SETFIT_CACHE = None
_SETFIT_CACHE_PATH = None
_ONNX_CACHE = None
_ONNX_CACHE_PATH = None

# P5-10: failed optional-model loads are never cached forever. A failure is
# retried after an exponential backoff, or immediately when the path changes.
_ML_LOAD_BACKOFF_BASE = 30.0
_ML_LOAD_BACKOFF_MAX = 600.0
_SKLEARN_FAILED_AT: float | None = None
_SKLEARN_FAILURES = 0
_SETFIT_FAILED_AT: float | None = None
_SETFIT_FAILURES = 0
_ONNX_FAILED_AT: float | None = None
_ONNX_FAILURES = 0


def _ml_backoff_seconds(failures: int) -> float:
    return min(_ML_LOAD_BACKOFF_MAX, _ML_LOAD_BACKOFF_BASE * (2 ** max(0, int(failures) - 1)))


def _should_retry_model_load(
    cache: object, cache_path: str | None, path: str, failed_at: float | None, failures: int
) -> bool:
    """True when a cached model failure should be retried now."""
    if cache is not False:
        return False
    if cache_path != path:
        # Configured path changed: invalidate the failure cache immediately.
        return True
    if failed_at is None:
        return False
    return (time.monotonic() - failed_at) >= _ml_backoff_seconds(failures)


def _bundle_model_paths() -> dict[str, str]:
    try:
        from .bundles import resolve_bundle_paths

        return resolve_bundle_paths()
    except Exception:
        return {}


def clear_ml_caches() -> None:
    global _SKLEARN_CACHE, _SKLEARN_CACHE_PATH, _SETFIT_CACHE, _SETFIT_CACHE_PATH, _ONNX_CACHE, _ONNX_CACHE_PATH
    global _SKLEARN_FAILED_AT, _SKLEARN_FAILURES, _SETFIT_FAILED_AT, _SETFIT_FAILURES, _ONNX_FAILED_AT, _ONNX_FAILURES
    _SKLEARN_CACHE = None
    _SKLEARN_CACHE_PATH = None
    _SETFIT_CACHE = None
    _SETFIT_CACHE_PATH = None
    _ONNX_CACHE = None
    _ONNX_CACHE_PATH = None
    _SKLEARN_FAILED_AT = None
    _SKLEARN_FAILURES = 0
    _SETFIT_FAILED_AT = None
    _SETFIT_FAILURES = 0
    _ONNX_FAILED_AT = None
    _ONNX_FAILURES = 0


def _load_sklearn_router():
    global _SKLEARN_CACHE, _SKLEARN_CACHE_PATH, _SKLEARN_FAILED_AT, _SKLEARN_FAILURES
    try:
        import joblib  # type: ignore

        bp = _bundle_model_paths()
        path = Path(
            services.get_setting("assistant_sklearn_model_path", "")
            or os.environ.get("ASSISTANT_SKLEARN_MODEL", "")
            or bp.get("sklearn_path", "")
            or str(DEFAULT_SKLEARN_MODEL_PATH)
        )
        pstr = str(path)
        if _SKLEARN_CACHE is not None and _SKLEARN_CACHE_PATH == pstr:
            if _SKLEARN_CACHE is not False:
                return _SKLEARN_CACHE
            if not _should_retry_model_load(
                _SKLEARN_CACHE, _SKLEARN_CACHE_PATH, pstr, _SKLEARN_FAILED_AT, _SKLEARN_FAILURES
            ):
                return None
            logger.info("assistant: retrying sklearn router load from %s", pstr)
        _SKLEARN_CACHE_PATH = pstr
        if not path.exists():
            logger.warning(
                "assistant: optional sklearn intent model not found at %s; will retry with backoff", pstr
            )
            _SKLEARN_CACHE = False
            _SKLEARN_FAILED_AT = time.monotonic()
            _SKLEARN_FAILURES += 1
            return None
        _SKLEARN_CACHE = joblib.load(path)
        _SKLEARN_FAILED_AT = None
        _SKLEARN_FAILURES = 0
        return _SKLEARN_CACHE
    except Exception:
        logger.warning("assistant: optional sklearn intent model failed to load; will retry with backoff", exc_info=True)
        _SKLEARN_CACHE = False
        _SKLEARN_FAILED_AT = time.monotonic()
        _SKLEARN_FAILURES += 1
        return None


def _load_setfit_router():
    global _SETFIT_CACHE, _SETFIT_CACHE_PATH, _SETFIT_FAILED_AT, _SETFIT_FAILURES
    try:
        # Resolve the model dir BEFORE importing setfit (heavy torch-adjacent
        # import): with no local SetFit model present this stays cheap.
        bp = _bundle_model_paths()
        path = Path(
            services.get_setting("assistant_setfit_model_dir", "")
            or os.environ.get("ASSISTANT_SETFIT_MODEL_DIR", "")
            or bp.get("setfit_dir", "")
            or str(DEFAULT_SETFIT_MODEL_DIR)
        )
        pstr = str(path)
        if _SETFIT_CACHE is not None and _SETFIT_CACHE_PATH == pstr:
            if _SETFIT_CACHE is not False:
                return _SETFIT_CACHE
            if not _should_retry_model_load(
                _SETFIT_CACHE, _SETFIT_CACHE_PATH, pstr, _SETFIT_FAILED_AT, _SETFIT_FAILURES
            ):
                return None
            logger.info("assistant: retrying setfit router load from %s", pstr)
        _SETFIT_CACHE_PATH = pstr
        if not path.exists():
            logger.warning("assistant: optional setfit intent model not found at %s; will retry with backoff", pstr)
            _SETFIT_CACHE = False
            _SETFIT_FAILED_AT = time.monotonic()
            _SETFIT_FAILURES += 1
            return None
        from setfit import SetFitModel  # type: ignore

        _SETFIT_CACHE = SetFitModel.from_pretrained(str(path))
        _SETFIT_FAILED_AT = None
        _SETFIT_FAILURES = 0
        return _SETFIT_CACHE
    except Exception:
        logger.warning("assistant: optional setfit intent model failed to load; will retry with backoff", exc_info=True)
        _SETFIT_CACHE = False
        _SETFIT_FAILED_AT = time.monotonic()
        _SETFIT_FAILURES += 1
        return None


def _safe_setting(key: str, default: str = "") -> str:
    """Read a setting without letting an unavailable DB break model loading."""
    try:
        return str(services.get_setting(key, default) or default)
    except Exception:
        return default


def _load_onnx_router():
    """ONNX DeBERTa intent router (onnxruntime + tokenizers, artifact dir).

    Artifact layout (produced by scripts/train_assistant_router_deberta.py):
    ``<dir>/model.onnx``, ``<dir>/tokenizer.json``, ``<dir>/labels.json``.
    Fully optional: returns None when the runtime or artifact is absent.
    """
    global _ONNX_CACHE, _ONNX_CACHE_PATH, _ONNX_FAILED_AT, _ONNX_FAILURES
    try:
        path = Path(
            _safe_setting("assistant_onnx_model_dir", "")
            or os.environ.get("ASSISTANT_ONNX_MODEL_DIR", "")
            or str(DEFAULT_ONNX_MODEL_DIR)
        )
        pstr = str(path)
        if _ONNX_CACHE is not None and _ONNX_CACHE_PATH == pstr:
            if _ONNX_CACHE is not False:
                return _ONNX_CACHE
            if not _should_retry_model_load(_ONNX_CACHE, _ONNX_CACHE_PATH, pstr, _ONNX_FAILED_AT, _ONNX_FAILURES):
                return None
            logger.info("assistant: retrying onnx router load from %s", pstr)
        _ONNX_CACHE_PATH = pstr
        model_file = path if path.is_file() else path / "model.onnx"
        base = model_file.parent
        tokenizer_file = base / "tokenizer.json"
        labels_file = base / "labels.json"
        if not (model_file.exists() and tokenizer_file.exists() and labels_file.exists()):
            logger.warning("assistant: optional onnx intent model not found at %s; will retry with backoff", pstr)
            _ONNX_CACHE = False
            _ONNX_FAILED_AT = time.monotonic()
            _ONNX_FAILURES += 1
            return None
        import onnxruntime  # type: ignore
        from tokenizers import Tokenizer  # type: ignore

        session = onnxruntime.InferenceSession(
            str(model_file), providers=["CPUExecutionProvider"]
        )
        labels = json.loads(labels_file.read_text(encoding="utf-8"))
        _ONNX_CACHE = {
            "session": session,
            "tokenizer": Tokenizer.from_file(str(tokenizer_file)),
            "labels": labels,
        }
        _ONNX_FAILED_AT = None
        _ONNX_FAILURES = 0
        return _ONNX_CACHE
    except Exception:
        logger.warning("assistant: optional onnx intent model failed to load; will retry with backoff", exc_info=True)
        _ONNX_CACHE = False
        _ONNX_FAILED_AT = time.monotonic()
        _ONNX_FAILURES += 1
        return None


def _first_prediction(labels):
    """Extract the single predicted label from a SetFitModel.predict() result.

    SetFitModel.predict returns a numpy.ndarray of labels (older versions may
    return a list/tuple, some paths a plain string). Returns the label string
    or None.
    """
    if isinstance(labels, str):
        return labels or None
    if isinstance(labels, (list, tuple)):
        return labels[0] if labels else None
    tolist = getattr(labels, "tolist", None)
    if callable(tolist):
        values = tolist()
        if isinstance(values, str):
            return values or None
        if isinstance(values, (list, tuple)):
            return values[0] if values else None
        if values is None:
            return None
        try:
            return _first_prediction(values)
        except Exception:
            return None
    try:
        return labels[0] if len(labels) > 0 else None
    except Exception:
        return None


def _predict_intent_ml(text: str):
    mode = (os.environ.get("ASSISTANT_NLU") or "auto").strip().lower()
    if mode in ("auto", "onnx"):
        router = _load_onnx_router()
        if router is not None:
            try:
                import numpy as np

                encoded = router["tokenizer"].encode(text)
                ids = list(encoded.ids)[:64] or [0]
                expected = {i.name for i in router["session"].get_inputs()}
                feed = {}
                if "input_ids" in expected:
                    feed["input_ids"] = np.array([ids], dtype=np.int64)
                if "attention_mask" in expected:
                    feed["attention_mask"] = np.ones((1, len(ids)), dtype=np.int64)
                if "token_type_ids" in expected:
                    feed["token_type_ids"] = np.zeros((1, len(ids)), dtype=np.int64)
                logits = np.asarray(router["session"].run(None, feed)[0])[0]
                shifted = logits - logits.max()
                probs = np.exp(shifted) / np.exp(shifted).sum()
                idx = int(probs.argmax())
                labels = router["labels"]
                if idx < len(labels):
                    return {"intent": str(labels[idx]), "confidence": float(probs[idx]), "router": "onnx"}
            except Exception:
                logger.debug("assistant._predict_intent_ml: onnx prediction failed", exc_info=True)
        if mode == "onnx":
            return None
    if mode in ("auto", "setfit"):
        model = _load_setfit_router()
        if model is not None:
            try:
                labels = model.predict([text])
                label = _first_prediction(labels)
                if not label:
                    return None
                conf = 0.7
                try:
                    probs = model.predict_proba([text])
                    p = probs[0] if hasattr(probs, "__len__") else probs
                    arr = list(p.tolist() if hasattr(p, "tolist") else p)
                    conf = float(max(arr)) if arr else conf
                except Exception:
                    logger.debug(
                        "assistant._predict_intent_ml: setfit predict_proba unavailable; using default confidence",
                        exc_info=True,
                    )
                return {"intent": str(label), "confidence": float(conf), "router": "setfit"}
            except Exception:
                logger.debug("assistant._predict_intent_ml: setfit prediction failed", exc_info=True)
        if mode == "setfit":
            return None
    if mode in ("auto", "sklearn"):
        obj = _load_sklearn_router()
        if obj is not None:
            try:
                vec = obj.get("vectorizer") or obj.get("vec")
                clf = obj.get("classifier") or obj.get("clf") or obj.get("model")
                if vec is not None and clf is not None:
                    X = vec.transform([text])
                    pred = clf.predict(X)[0]
                    conf = 0.65
                    try:
                        if hasattr(clf, "predict_proba"):
                            conf = float(max(clf.predict_proba(X)[0]))
                        elif hasattr(clf, "decision_function"):
                            import math

                            df = clf.decision_function(X)
                            vals = df[0] if getattr(df, "ndim", 1) > 1 else df
                            exps = [
                                math.exp(float(v)) for v in (vals.tolist() if hasattr(vals, "tolist") else list(vals))
                            ]
                            s = sum(exps) or 1.0
                            conf = float(max(exps) / s)
                    except Exception:
                        logger.debug(
                            "assistant._predict_intent_ml: sklearn confidence estimation failed", exc_info=True
                        )
                    return {"intent": str(pred), "confidence": float(conf), "router": "sklearn"}
            except Exception:
                logger.debug("assistant._predict_intent_ml: sklearn prediction failed", exc_info=True)
    return None
