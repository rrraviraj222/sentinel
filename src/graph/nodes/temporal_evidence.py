from datetime import datetime
from collections import defaultdict
from src.state.incident_state import IncidentState


def parse_ts(ts: str):
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except Exception:
        return None


def temporal_evidence_node(state: IncidentState) -> dict:
    evidence = state.get("normalized_evidence", [])

    windows = defaultdict(list)

    for ev in evidence:
        ts = parse_ts(ev.get("timestamp"))

        if not ts:
            windows["unknown"].append(ev)
            continue

        bucket = ts.strftime("%Y-%m-%d %H:%M")
        windows[bucket].append(ev)

    timeline = []

    for bucket in sorted(windows.keys()):
        timeline.append({
            "window": bucket,
            "events": windows[bucket],
            "count": len(windows[bucket]),
        })

    return {
        "evidence_timeline": timeline
    }
