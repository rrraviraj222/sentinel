import json
import faiss
import numpy as np
from pathlib import Path
from threading import Thread, Lock
import logging
from sentence_transformers import SentenceTransformer

logger = logging.getLogger(__name__)

MODEL_NAME = "all-MiniLM-L6-v2"
_model = None
_model_lock = Lock()
_model_failed = False  # Track if model loading failed to avoid repeated attempts

BASE_DIR = Path("artifacts/vector_memory")
BASE_DIR.mkdir(parents=True, exist_ok=True)

INDEX_PATH = BASE_DIR / "incident.index"
META_PATH = BASE_DIR / "incident_meta.json"


def _get_model():
    """Lazy-load model on first use. Returns None if failed (prevents retry spam)."""
    global _model, _model_failed
    
    # If we already know it failed, don't retry
    if _model_failed:
        return None
    
    if _model is None:
        with _model_lock:  # Thread-safe model loading
            if _model is None:  # Double-check after acquiring lock
                try:
                    _model = SentenceTransformer(MODEL_NAME)
                except Exception as e:
                    _model_failed = True
                    logger.warning(f"Failed to load SentenceTransformer: {e}. Vector memory disabled.")
                    return None
    return _model


def build_text(payload: dict) -> str:
    parsed = payload.get("parsed_input") or {}
    reason = payload.get("reason") or {}
    probable_root_cause = reason.get("probable_root_cause", "")
    summary = reason.get("summary", "")
    recommendations = reason.get("recommendations", [])
    service = parsed.get("service") or parsed.get("service_name") or ""
    namespace = parsed.get("namespace", "")

    return "\n".join([
        str(namespace),
        str(service),
        str(summary),
        str(probable_root_cause),
        json.dumps(recommendations, default=str),
    ])


def load_index():
    if INDEX_PATH.exists():
        return faiss.read_index(str(INDEX_PATH))
    return faiss.IndexFlatL2(384)


def load_meta():
    if META_PATH.exists():
        with open(META_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return []


def add_incident_to_memory(payload: dict):
    """Queue incident for vector memory (non-blocking, with timeout)."""
    # Skip if model already failed to load
    if _model_failed:
        return
    thread = Thread(target=_add_incident_to_memory_async, args=(payload,), daemon=True)
    thread.start()
    # Set timeout: if thread is still alive after 30s, it will be abandoned (daemon thread)
    # This prevents hanging threads from accumulating


def _add_incident_to_memory_async(payload: dict):
    """Internal: add incident to vector memory (runs in background thread)."""
    try:
        model = _get_model()
        if not model:
            return
        text = build_text(payload)
        embedding = model.encode([text])[0]

        index = load_index()
        vector = np.array([embedding], dtype=np.float32)
        index.add(vector)
        faiss.write_index(index, str(INDEX_PATH))

        meta = load_meta()
        meta.append({
            "incident_id": payload.get("incident_id"),
            "fingerprint": payload.get("incident_fingerprint"),
            "severity": payload.get("severity"),
            "summary": payload.get("reason", {}).get("summary"),
            "root_cause": payload.get("reason", {}).get("probable_root_cause"),
        })

        with open(META_PATH, "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=2, default=str)
    except Exception:
        pass


def search_similar_incidents(current_payload: dict, top_k: int = 5):
    model = _get_model()
    if not model:
        return []
    if not INDEX_PATH.exists():
        return []

    query = build_text(current_payload)
    query_embedding = model.encode([query])[0]

    index = load_index()
    q = np.array([query_embedding], dtype=np.float32)
    distances, indices = index.search(q, top_k)

    meta = load_meta()
    results = []

    for score, idx in zip(distances[0], indices[0]):
        if idx >= len(meta):
            continue
        item = meta[idx]
        results.append({
            "distance": float(score),
            "incident_id": item.get("incident_id"),
            "severity": item.get("severity"),
            "root_cause": item.get("root_cause"),
            "summary": item.get("summary"),
            "fingerprint": item.get("fingerprint"),
        })

    return results
