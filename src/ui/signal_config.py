"""
Signal Configuration UI
========================
Renders the signal classification config editor.
Users can view/edit signal weights, priorities, and role classifications.
Changes persist to config/incident_config.json.
"""
import json
from pathlib import Path

import streamlit as st

from src.ui.icons import ICONS
from src.incidents.incident_config import (
    _DEFAULT_SIGNAL_WEIGHTS,
    _DEFAULT_SIGNAL_PRIORITY,
    _DEFAULT_ROOT_CAUSE_SIGNALS,
    _DEFAULT_SYMPTOM_SIGNALS,
    get_root_cause_signals,
    get_symptom_signals,
    reload as reload_config,
)

_CONFIG_PATH = Path("config/incident_config.json")


def _load_config() -> dict:
    """Load the incident config file (overrides defaults)."""
    if not _CONFIG_PATH.exists():
        return {}
    try:
        return json.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_config(config: dict) -> None:
    """Save config to disk, reload caches, and persist to S3."""
    _CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    _CONFIG_PATH.write_text(json.dumps(config, indent=2, ensure_ascii=False), encoding="utf-8")
    reload_config()
    # Persist to S3 in background so edits survive redeployments
    try:
        import threading
        from src.pipeline.config_s3 import upload_config
        threading.Thread(target=upload_config, daemon=True).start()
    except Exception:
        pass


def render_signal_config():
    """Render the signal configuration UI."""
    st.title(f"{ICONS.get('chart', '📊')} Signal Configuration")
    st.caption(
        "Configure how the agent classifies and weighs different failure signals. "
        "These determine T0 detection, dependency pivoting, and confidence scoring."
    )

    # Info box
    st.info(
        "**How signals work:** When the agent finds evidence (logs, metrics, events), "
        "it classifies each item into a signal type. The weight determines how strongly "
        "that signal indicates a root cause. Higher weight = stronger root-cause indicator."
    )

    config = _load_config()

    # ──────────────────────────────────────────────────────────────────────
    # SIGNAL WEIGHTS TABLE
    # ──────────────────────────────────────────────────────────────────────
    st.subheader("Signal Weights")
    st.caption(
        "Weight 0.0–1.0 indicates how strongly a signal suggests root cause. "
        "Override defaults by editing below. Empty = use default."
    )

    # Merge: show defaults with any overrides highlighted
    user_weights = config.get("signal_weights", {})
    all_signals = sorted(set(list(_DEFAULT_SIGNAL_WEIGHTS.keys()) + list(user_weights.keys())))

    # Group signals by role (dynamic — includes user-defined roles)
    root_cause_set = get_root_cause_signals()
    symptom_set = get_symptom_signals()

    root_sigs = [s for s in all_signals if s in root_cause_set]
    symptom_sigs = [s for s in all_signals if s in symptom_set and s != ""]
    other_sigs = [s for s in all_signals if s not in root_cause_set and s not in symptom_set and s != ""]

    tab_root, tab_symptom, tab_other, tab_add = st.tabs([
        f"🔴 Root Cause ({len(root_sigs)})",
        f"🟡 Symptom ({len(symptom_sigs)})",
        f"⚪ Other ({len(other_sigs)})",
        "➕ Add Signal",
    ])

    with tab_root:
        st.markdown("**Root-cause signals** — these indicate the initiating failure.")
        _render_signal_table(root_sigs, user_weights, "root")

    with tab_symptom:
        st.markdown("**Symptom signals** — downstream effects, not the root cause.")
        _render_signal_table(symptom_sigs, user_weights, "symptom")

    with tab_other:
        st.markdown("**Other signals** — propagation or context signals.")
        _render_signal_table(other_sigs, user_weights, "other")

    with tab_add:
        st.markdown("**Add a new signal type**")
        st.caption("Use this when your system produces a signal type not yet recognized.")
        with st.form(key="add_signal_form"):
            new_signal = st.text_input(
                "Signal name",
                placeholder="e.g. disk_full, certificate_expired, quota_exceeded",
            )
            new_weight = st.slider("Weight", 0.0, 1.0, 0.50, 0.05)
            new_role = st.selectbox("Role", ["root_cause", "symptom", "propagation"])
            new_priority = st.number_input("Priority (1=strongest root cause, 99=weakest)", 1, 99, 5)

            if st.form_submit_button(f"{ICONS.get('add', '➕')} Add Signal"):
                if new_signal and new_signal.strip():
                    sig_name = new_signal.strip().lower().replace(" ", "_")
                    if "signal_weights" not in config:
                        config["signal_weights"] = {}
                    if "signal_priority" not in config:
                        config["signal_priority"] = {}
                    if "signal_roles" not in config:
                        config["signal_roles"] = {}
                    config["signal_weights"][sig_name] = new_weight
                    config["signal_priority"][sig_name] = new_priority
                    config["signal_roles"][sig_name] = new_role
                    _save_config(config)
                    st.success(f"Added signal: `{sig_name}` (weight={new_weight}, priority={new_priority}, role={new_role})")
                    st.rerun()

    st.divider()

    # ──────────────────────────────────────────────────────────────────────
    # SIGNAL PRIORITY TABLE
    # ──────────────────────────────────────────────────────────────────────
    st.subheader("Signal Priority")
    st.caption(
        "Priority determines which signal 'wins' when multiple signals compete for T0. "
        "Lower number = stronger root-cause signal. 1 = highest priority (OOM, crash)."
    )

    user_priorities = config.get("signal_priority", {})

    # Display as sorted table
    priority_data = []
    for sig in sorted(_DEFAULT_SIGNAL_PRIORITY.keys(), key=lambda s: _DEFAULT_SIGNAL_PRIORITY[s]):
        default_p = _DEFAULT_SIGNAL_PRIORITY[sig]
        user_p = user_priorities.get(sig)
        priority_data.append({
            "Signal": sig,
            "Priority": user_p if user_p is not None else default_p,
            "Default": default_p,
            "Overridden": "✏️" if user_p is not None else "",
        })

    st.dataframe(
        priority_data,
        width="stretch",
        hide_index=True,
        column_config={
            "Signal": st.column_config.TextColumn("Signal", width="medium"),
            "Priority": st.column_config.NumberColumn("Priority", width="small"),
            "Default": st.column_config.NumberColumn("Default", width="small"),
            "Overridden": st.column_config.TextColumn("", width="small"),
        },
    )

    # Edit priority form
    with st.expander(f"{ICONS.get('edit', '✏️')} Edit Priorities", expanded=False):
        with st.form(key="edit_priority_form"):
            st.caption("Change priority for a specific signal. Lower number = stronger root cause.")
            edit_sig = st.selectbox(
                "Signal",
                sorted(_DEFAULT_SIGNAL_PRIORITY.keys()),
                key="priority_edit_sig",
            )
            edit_pri = st.number_input(
                "New priority",
                min_value=1,
                max_value=99,
                value=_DEFAULT_SIGNAL_PRIORITY.get(edit_sig, 5),
                key="priority_edit_val",
            )
            if st.form_submit_button(f"{ICONS.get('save', '💾')} Save Priority"):
                if "signal_priority" not in config:
                    config["signal_priority"] = {}
                config["signal_priority"][edit_sig] = edit_pri
                _save_config(config)
                st.success(f"Priority for `{edit_sig}` set to {edit_pri}")
                st.rerun()

    st.divider()

    # ──────────────────────────────────────────────────────────────────────
    # RESET TO DEFAULTS
    # ──────────────────────────────────────────────────────────────────────
    with st.expander("⚠️ Reset to Defaults", expanded=False):
        st.warning("This will reset all signal config to built-in defaults (weight, priority, and role).")
        if st.button("Reset All Signal Config", type="secondary"):
            # Write full defaults into the config file so everything is visible and editable
            default_config = {
                "_comment": "Signal configuration for Sentinel RCA agent. Reset to defaults.",
                "signal_weights": dict(_DEFAULT_SIGNAL_WEIGHTS),
                "signal_priority": dict(_DEFAULT_SIGNAL_PRIORITY),
                "signal_roles": {
                    sig: "root_cause" for sig in _DEFAULT_ROOT_CAUSE_SIGNALS
                } | {
                    sig: "symptom" for sig in _DEFAULT_SYMPTOM_SIGNALS if sig
                },
            }
            # Preserve non-signal sections (metric_thresholds, t0_detection, etc.)
            existing = _load_config()
            for key in ("metric_thresholds", "t0_detection", "adaptive_window", "range_thresholds", "source_weights", "fusion", "boost_overrides"):
                if key in existing:
                    default_config[key] = existing[key]
            _save_config(default_config)
            st.success("Reset to defaults. All signals restored to built-in weights, priorities, and roles.")
            st.rerun()

    st.divider()

    # Raw config view
    with st.expander("Raw Config JSON", expanded=False):
        if config:
            st.json(config)
        else:
            st.caption("No overrides configured. Using built-in defaults.")


def _render_signal_table(signals: list[str], user_weights: dict, group: str):
    """Render a signal weight table with inline editing."""
    if not signals:
        st.caption("No signals in this category.")
        return

    # Build table data
    rows = []
    for sig in sorted(signals, key=lambda s: _DEFAULT_SIGNAL_WEIGHTS.get(s, 0), reverse=True):
        default_w = _DEFAULT_SIGNAL_WEIGHTS.get(sig, 0.10)
        user_w = user_weights.get(sig)
        effective = user_w if user_w is not None else default_w
        priority = _DEFAULT_SIGNAL_PRIORITY.get(sig, 99)

        rows.append({
            "Signal": sig,
            "Weight": effective,
            "Default": default_w,
            "Priority": priority,
            "Custom": "✏️" if user_w is not None else "",
        })

    st.dataframe(
        rows,
        width="stretch",
        hide_index=True,
        column_config={
            "Signal": st.column_config.TextColumn("Signal", width="medium"),
            "Weight": st.column_config.ProgressColumn("Weight", min_value=0, max_value=1, format="%.2f", width="medium"),
            "Default": st.column_config.NumberColumn("Default", format="%.2f", width="small"),
            "Priority": st.column_config.NumberColumn("Priority", width="small"),
            "Custom": st.column_config.TextColumn("", width="small"),
        },
    )

    # Quick edit form
    col_edit, col_delete = st.columns(2)

    with col_edit:
        with st.form(key=f"edit_weight_{group}"):
            col_sig, col_val = st.columns([2, 1])
            with col_sig:
                edit_signal = st.selectbox("Signal to edit", signals, key=f"sig_select_{group}")
            with col_val:
                current = user_weights.get(edit_signal, _DEFAULT_SIGNAL_WEIGHTS.get(edit_signal, 0.10))
                edit_weight = st.number_input(
                    "New weight",
                    min_value=0.0,
                    max_value=1.0,
                    value=float(current),
                    step=0.05,
                    key=f"weight_input_{group}",
                )
            if st.form_submit_button(f"{ICONS.get('save', '💾')} Save"):
                config = _load_config()
                if "signal_weights" not in config:
                    config["signal_weights"] = {}
                config["signal_weights"][edit_signal] = round(edit_weight, 3)
                _save_config(config)
                st.success(f"`{edit_signal}` weight set to {edit_weight:.2f}")
                st.rerun()

    with col_delete:
        # Only allow deleting user-added signals (not built-in defaults)
        user_added = [s for s in signals if s not in _DEFAULT_SIGNAL_WEIGHTS]
        if user_added:
            with st.form(key=f"delete_signal_{group}"):
                del_signal = st.selectbox("Signal to delete", user_added, key=f"del_select_{group}")
                if st.form_submit_button("🗑️ Delete Signal"):
                    config = _load_config()
                    for section in ("signal_weights", "signal_priority", "signal_roles"):
                        if section in config and del_signal in config[section]:
                            del config[section][del_signal]
                    _save_config(config)
                    st.success(f"Deleted signal: `{del_signal}`")
                    st.rerun()
        else:
            st.caption("ℹ️ Only user-added signals can be deleted.")
