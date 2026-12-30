import json
from pathlib import Path

BASE = Path("artifacts/remediation_memory")
BASE.mkdir(parents=True, exist_ok=True)

FILE = BASE / "recommendation_stats.json"


def load_stats():
    if FILE.exists():
        with open(FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_stats(stats):
    with open(FILE, "w", encoding="utf-8") as f:
        json.dump(stats, f, indent=2)


def record_recommendation_result(action: str, success: bool):
    stats = load_stats()
    row = stats.get(action, {"success": 0, "failure": 0})

    if success:
        row["success"] += 1
    else:
        row["failure"] += 1

    stats[action] = row
    save_stats(stats)


def get_recommendation_score(action: str):
    stats = load_stats()
    row = stats.get(action)

    if not row:
        return 0.5

    success = row.get("success", 0)
    failure = row.get("failure", 0)
    total = success + failure

    if total == 0:
        return 0.5

    return round(success / total, 3)
