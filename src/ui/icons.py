"""
Centralized icon/emoji constants for the RCA Copilot.

Usage:
    from src.ui.icons import ICONS
    st.markdown(f"## {ICONS['search']} RCA Copilot")
"""

ICONS = {
    # ── App chrome ─────────────────────────────────────────────────────────────
    "app_icon": "\U0001f3ad",         # 🎭 theatrical masks (unmasking root causes)
    "search": "\U0001f50d",           # 🔍 sidebar title
    "lock": "\U0001f510",             # 🔐 auth
    "user": "\U0001f464",             # 👤 user avatar
    "check": "\u2705",                # ✅ approved/success
    "cross": "\u2717",                # ✗ failed
    "triangle_right": "\u25b8",       # ▸ active session
    "close": "\u00d7",                # × close/delete button

    # ── Status indicators ──────────────────────────────────────────────────────
    "status_ok": "\u2714",            # ✔ completed
    "status_fail": "\u2718",          # ✘ failed
    "status_running": "\u25b6",       # ▶ running
    "status_pending": "\u25cb",       # ○ pending
    "status_degraded": "\u25ce",      # ◎ degraded
    "status_warning": "\u26a0\ufe0f", # ⚠️ warning

    # ── Severity badges ────────────────────────────────────────────────────────
    "sev_critical": "\U0001f534",     # 🔴 critical
    "sev_high": "\U0001f7e0",         # 🟠 high
    "sev_medium": "\U0001f7e1",       # 🟡 medium
    "sev_low": "\U0001f7e2",          # 🟢 low/healthy
    "sev_none": "\u26aa",             # ⚪ none
    "sev_purple": "\U0001f7e3",       # 🟣 customer impact

    # ── Confidence badges ──────────────────────────────────────────────────────
    "conf_high": "\u2714",            # ✔ high confidence
    "conf_medium": "\u26a0\ufe0f",    # ⚠️ medium confidence
    "conf_low": "\u2716",             # ✖ low confidence

    # ── Agent/source icons ─────────────────────────────────────────────────────
    "k8s": "\u2638\ufe0f",            # ☸️ kubernetes
    "gcp": "\u2601\ufe0f",            # ☁️ gcp/cloud
    "code": "\U0001f4bb",             # 💻 code/gitlab
    "metrics": "\U0001f4c8",          # 📈 metrics
    "trace": "\U0001f50e",            # 🔎 trace
    "knowledge": "\U0001f4da",        # 📚 knowledge

    # ── Investigation ──────────────────────────────────────────────────────────
    "investigate": "\U0001f50d",       # 🔍 investigation
    "escalation": "\u26a0\ufe0f",     # ⚠️ escalation
    "rocket": "\U0001f680",           # 🚀 quick start
    "clipboard": "\U0001f4cb",        # 📋 report
    "lightbulb": "\U0001f4a1",        # 💡 recommendation
    "memo": "\U0001f4dd",             # 📝 notes

    # ── Metrics/observability ──────────────────────────────────────────────────
    "chart": "\U0001f4ca",            # 📊 chart/metrics
    "fire": "\U0001f525",             # 🥵→🔥 health critical
    "ghost": "\U0001f47b",            # 👻 degraded observability
    "slowest": "\U0001f50d",          # 🔍 slowest calls

    # ── Arrows ─────────────────────────────────────────────────────────────────
    "arrow_right": "\u2192",          # → dependency arrow
    "arrow_double": "\u21d2",         # ⇒ implication

    # ── Config page ──────────────────────────────────────────────────────────────
    "config": "\u2699\ufe0f",             # ⚙️ settings
    "globe": "\U0001f310",             # 🌐 cluster/network
    "add": "\u2795",                    # ➕ add
    "save": "\U0001f4be",              # 💾 save
    "delete": "\U0001f5d1\ufe0f",       # 🗑️ delete
}


# ── Convenience accessors ──────────────────────────────────────────────────────

SEVERITY_ICON = {
    "critical": ICONS["sev_critical"],
    "high": ICONS["sev_high"],
    "medium": ICONS["sev_medium"],
    "low": ICONS["sev_low"],
    "none": ICONS["sev_none"],
}

CONFIDENCE_ICON = {
    "high": ICONS["conf_high"],
    "medium": ICONS["conf_medium"],
    "low": ICONS["conf_low"],
    "none": ICONS["cross"],
}

SOURCE_ICON = {
    "k8s": ICONS["k8s"],
    "kubernetes": ICONS["k8s"],
    "gcp": ICONS["gcp"],
    "code": ICONS["code"],
    "metrics": ICONS["metrics"],
    "trace": ICONS["trace"],
    "knowledge": ICONS["knowledge"],
}

STATUS_ICON = {
    "completed": ICONS["status_ok"],
    "failed": ICONS["status_fail"],
    "running": ICONS["status_running"],
    "pending": ICONS["status_pending"],
    "degraded": ICONS["status_degraded"],
}
