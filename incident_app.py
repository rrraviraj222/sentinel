"""
RCA Management - Incident Investigation Copilot
=================================================
Run: streamlit run incident_app.py
"""

import os
import sys
import time
import json
import traceback
from pathlib import Path

os.environ.setdefault("TRANSFORMERS_NO_ADVISORY_WARNINGS", "1")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

sys.path.insert(0, str(Path(__file__).resolve().parent))

from dotenv import load_dotenv
load_dotenv()

# Initialize OpenTelemetry → GCP Cloud Trace + Cloud Monitoring
try:
    from src.observability.otel_setup import init_otel
    from src.observability.otel_metrics import investigation_started, investigation_finished
    init_otel()
except Exception:
    def investigation_started(): pass
    def investigation_finished(): pass

# Ship any log files left behind by interrupted previous investigations
try:
    from src.core.log_shipper import cleanup_stale_logs
    cleanup_stale_logs(max_age_minutes=60)
except Exception:
    pass

import streamlit as st

from src.ui.session_store import (
    create_session, delete_session, list_sessions,
    load_session, rename_session, save_message, cleanup_old_local_sessions,
    load_rca_from_disk,
)
from src.core.investigation_id import gen_investigation_id, set_investigation_id, get_investigation_id
from src.ui.components import (
    PIPELINE_STAGES,
    render_investigation_result,
    render_plain_response,
    render_progress_tracker,
    render_streaming_stages,
)
from src.ui.execution_trace import (
    render_compact_pipeline,
    render_escalation_card,
    render_live_status,
)
from src.ui.result_renderer import (
    render_mode_badge,
    render_investigation_progress,
    render_full_incident_result,
    render_direct_result,
    render_metadata_panel,
    render_debug_panel,
)
from src.core.execution_events import get_events, reset_events
from src.ui.icons import ICONS
from src.auth.user_context import extract_user_context
from src.core.user_limits import acquire_investigation, release_investigation
from src.core.audit_log import log_investigation

# Page config

st.set_page_config(
    page_title="Sentinel",
    page_icon="🧿",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Bootstrap: if local registry is missing, pull from S3 (instant startup with prior config)
if not Path("data/service_registry.json").exists():
    try:
        from src.pipeline.registry_s3 import download_registry
        download_registry()
    except Exception:
        pass

# Bootstrap: sync incident_config from S3 (preserves user signal edits across deploys)
# Only sync once per process start, not on every Streamlit rerun
if not os.environ.get("_SENTINEL_CONFIG_SYNCED"):
    try:
        from src.pipeline.config_s3 import sync_config
        sync_config()
    except Exception:
        pass
    os.environ["_SENTINEL_CONFIG_SYNCED"] = "1"

# Custom CSS

st.markdown("""
<style>
    .stChatMessage { max-width: 100% !important; }
    [data-testid="stExpander"] { border: 1px solid #21262d; border-radius: 8px; }
    .stTabs [data-baseweb="tab-list"] { gap: 4px; }
    .stTabs [data-baseweb="tab"] { padding: 8px 16px; border-radius: 6px 6px 0 0; }
    .stMetric { text-align: center; }
    .block-container { padding-top: 2rem; }
</style>
""", unsafe_allow_html=True)


# Lazy graph build (no caching — ensures code changes take effect immediately)

def _get_graph():
    from src.graph.builders.chat_graph import build_chat_graph
    return build_chat_graph()


def _save_feedback(fb_type: str, investigation_id: str = "", expected: str = "") -> None:
    """Save anonymous feedback to local file + S3 (non-blocking)."""
    import datetime
    import threading
    feedback_dir = Path("artifacts/feedback")
    feedback_dir.mkdir(parents=True, exist_ok=True)
    entry = {
        "timestamp": datetime.datetime.utcnow().isoformat() + "Z",
        "type": fb_type,
        "investigation_id": investigation_id or None,
        "expected": expected,
    }
    # Append to local JSONL (instant)
    feedback_file = feedback_dir / "user_feedback.jsonl"
    with open(feedback_file, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    # Upload to S3 in background thread (non-blocking)
    def _upload():
        try:
            import boto3
            bucket = os.environ.get("S3_LOG_BUCKET", "")
            if bucket:
                s3 = boto3.client("s3", region_name=os.environ.get("S3_LOG_REGION", "eu-west-1"))
                s3.put_object(
                    Bucket=bucket,
                    Key=f"rca-feedback/{entry['timestamp'][:10]}/{entry['timestamp']}.json",
                    Body=json.dumps(entry, ensure_ascii=False).encode(),
                    ContentType="application/json",
                )
        except Exception:
            pass
    threading.Thread(target=_upload, daemon=True).start()


# Auth: require JWT before app access

if "user_context" not in st.session_state:
    st.session_state.user_context = None

if not st.session_state.user_context:
    # Check query param first (e.g. redirect from gateway)
    token_from_param = st.query_params.get("token") or st.query_params.get("X-Auth-Token")
    if token_from_param:
        ctx = extract_user_context(token_from_param)
        if ctx["authenticated"]:
            st.session_state.user_context = ctx
            st.rerun()

    # Show login gate - centered card layout
    st.markdown("""<div style="height: 15vh;"></div>""", unsafe_allow_html=True)
    col_l, col_m, col_r = st.columns([1, 2, 1])
    with col_m:
        st.markdown(
            f"""<div style="text-align:center; margin-bottom:1.5rem;">
                <span style="font-size:3rem;">{ICONS['lock']}</span>
                <h2 style="margin:0.5rem 0 0.2rem;">Sentinel</h2>
                <p style="color:#888;">Paste your MAF token to continue</p>
            </div>""",
            unsafe_allow_html=True,
        )
        st.markdown(
            "<div style='font-size:0.75em;color:#8b949e;background:#f0f2f6;padding:10px 12px;"
            "border-radius:6px;border:1px solid #d0d7de;margin-bottom:12px;'>"
            "<b>Why a token?</b> Your token maintains your user session and preserves your chat history. "
            "All your investigations and service configurations are kept secure and private using this authentication."
            "</div>",
            unsafe_allow_html=True,
        )
        token_input = st.text_input("Token", type="password", placeholder="eyJhbGciOi...", label_visibility="collapsed")
        if st.button("Login", type="primary", use_container_width=True):
            if token_input:
                ctx = extract_user_context(token_input.strip())
                if ctx["authenticated"]:
                    st.session_state.user_context = ctx
                    st.rerun()
                else:
                    st.error("Invalid or expired token.")
            else:
                st.warning("Please paste your token.")
    st.stop()

_user_ctx = st.session_state.user_context
_user_id = _user_ctx["user_id"]
_user_email = _user_ctx.get("email", "")

# Clean up old local sessions (> 2 hours old) to save disk space
# Old sessions remain in S3 backup
try:
    from src.ui.session_store import _user_dir
    cleanup_old_local_sessions(_user_dir(_user_id, _user_email), keep_recent=20, age_minutes=120)
except Exception:
    pass

# Session state init

if "current_session_id" not in st.session_state:
    st.session_state.current_session_id = None
if "backend_state" not in st.session_state:
    st.session_state.backend_state = {}
if "last_duration" not in st.session_state:
    st.session_state.last_duration = None
if "view_mode" not in st.session_state:
    st.session_state.view_mode = "engineer"
if "chat_input_key" not in st.session_state:
    st.session_state.chat_input_key = 0
if "messages" not in st.session_state:
    st.session_state.messages = []
if "welcome_shown" not in st.session_state:
    st.session_state.welcome_shown = False


# Helper: Get time-based greeting
def _get_greeting():
    import datetime
    ist = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
    hour = datetime.datetime.now(ist).hour
    if hour < 12:
        return "Good Morning"
    elif hour < 17:
        return "Good Afternoon"
    else:
        return "Good Evening"


# Show welcome popup on first login
if _user_ctx["authenticated"] and not st.session_state.welcome_shown:
    greeting = _get_greeting()
    name = _user_ctx.get("name", "there").split()[0]  # First name only
    
    st.markdown(
        f"<div style='text-align:center;padding:40px 20px;'>"
        f"<div style='font-size:2em;font-weight:600;margin-bottom:8px;'>"
        f"{greeting}, <b>{name}</b>! 👋</div>"
        f"<div style='font-size:1.1em;color:#8b949e;margin-bottom:32px;'>"
        f"Welcome to Sentinel</div>"
        f"</div>",
        unsafe_allow_html=True,
    )
    
    col1, col2, col3 = st.columns([1, 1, 1])
    
    with col1:
        st.markdown(
            f"<div style='background:#f0f2f6;border-left:3px solid #0d6efd;border-radius:6px;padding:16px;'>"
            f"<div style='font-weight:600;margin-bottom:8px;color:#1f2328;'>⚙️ Service Configuration</div>"
            f"<div style='font-size:0.9em;color:#656d76;'>"
            f"Update your service mappings (GCP names, GitLab repos, K8s deployments) in <b>Service Config</b> for better results."
            f"</div>"
            f"</div>",
            unsafe_allow_html=True,
        )
    
    with col2:
        st.markdown(
            f"<div style='background:#f0f2f6;border-left:3px solid #198754;border-radius:6px;padding:16px;'>"
            f"<div style='font-weight:600;margin-bottom:8px;color:#1f2328;'>📊 Signal Configuration</div>"
            f"<div style='font-size:0.9em;color:#656d76;'>"
            f"Tune how the agent classifies failure signals (weights, priorities, roles) in <b>Signal Config</b> to improve RCA accuracy."
            f"</div>"
            f"</div>",
            unsafe_allow_html=True,
        )

    with col3:
        st.markdown(
            f"<div style='background:#f0f2f6;border-left:3px solid #dc3545;border-radius:6px;padding:16px;'>"
            f"<div style='font-weight:600;margin-bottom:8px;color:#1f2328;'>💬 Share Feedback</div>"
            f"<div style='font-size:0.9em;color:#656d76;'>"
            f"This is a POC. Found bugs? Have ideas? Click <b>Feedback</b> in the sidebar—we prioritize based on your input."
            f"</div>"
            f"</div>",
            unsafe_allow_html=True,
        )
    
    st.markdown("<div style='text-align:center;margin:24px 0;'></div>", unsafe_allow_html=True)
    
    if st.button("Click here to continue →", key="welcome_close", use_container_width=True, type="primary"):
        st.session_state.welcome_shown = True
        st.rerun()
    
    st.stop()


# ============================================================
# SIDEBAR
# ============================================================

with st.sidebar:
    st.markdown("## 🧿 Sentinel")
    if _user_ctx["authenticated"]:
        st.caption(f"{ICONS['user']} {_user_ctx['name']} ({_user_ctx['email']})")
    else:
        st.caption("Incident Investigation Assistant")
    st.divider()

    # View mode selector with better UX
    from src.ui.view_mode_utils import render_mode_selector
    st.session_state.view_mode = render_mode_selector()

    # Service Config toggle
    if "_show_config" not in st.session_state:
        st.session_state._show_config = False
    if "_show_signal_config" not in st.session_state:
        st.session_state._show_signal_config = False

    _config_label = f"{ICONS['search']} Back to Chat" if st.session_state._show_config else f"{ICONS['config']} Service Config"
    if st.button(_config_label, use_container_width=True):
        st.session_state._show_config = not st.session_state._show_config
        st.session_state._show_signal_config = False

    _signal_label = f"{ICONS['search']} Back to Chat" if st.session_state._show_signal_config else f"{ICONS.get('chart', '📊')} Signal Config"
    if st.button(_signal_label, use_container_width=True):
        st.session_state._show_signal_config = not st.session_state._show_signal_config
        st.session_state._show_config = False

    # Config health panel
    try:
        from src.core.healthcheck import run_healthcheck
        _health = run_healthcheck()
        with st.expander("Config Health", expanded=not _health.is_ready):
            _STATUS_ICON = {"ok": "OK", "warning": "WARN", "error": "ERR", "missing": "--"}
            _STATUS_COLOR = {"ok": "green", "warning": "orange", "error": "red", "missing": "gray"}
            for _c in _health.checks:
                _icon = _STATUS_ICON.get(_c.status, "?")
                _color = _STATUS_COLOR.get(_c.status, "gray")
                st.markdown(
                    f"<span style='color:{_color};font-size:0.8em;'>[{_icon}]</span> "
                    f"<span style='font-size:0.8em;'><b>{_c.component.upper()}</b>: {_c.message}</span>",
                    unsafe_allow_html=True,
                )
        if not _health.is_ready:
            st.error("Investigation disabled  required config missing. Check Config Health above.")
    except Exception:
        pass

    st.divider()

    # Service config note
    st.markdown(
        f"<div style='font-size:0.72em;color:#8b949e;background:#f0f2f6;padding:8px 10px;"
        f"border-radius:6px;border:1px solid #d0d7de;margin-bottom:8px;'>"
        f"{ICONS['config']} <b>Tip:</b> For better results, update your service mappings "
        f"(GCP names, GitLab repos) using the <b>Service Config</b> button above."
        f"</div>",
        unsafe_allow_html=True,
    )
    st.markdown(
        "<div style='font-size:0.72em;color:#d4a017;background:#fffbeb;padding:8px 10px;"
        "border-radius:6px;border:1px solid #f0d060;margin-bottom:8px;'>"
        "⚠️ <b>Note:</b> Please avoid clicking sidebar buttons while an investigation is running. "
        "It may interrupt the query and you'll need to re-submit."
        "</div>",
        unsafe_allow_html=True,
    )

    # Anonymous feedback
    with st.expander("\U0001f4ac Feedback", expanded=False):
        st.markdown(
            "<div style='font-size:0.75em;color:#8b949e;margin-bottom:8px;'>"
            "This is a <b>POC</b> — your feedback helps improve the agent. "
            "Completely anonymous."
            "</div>",
            unsafe_allow_html=True,
        )
        fb_type = st.radio(
            "Type",
            ["Bug / Wrong result", "Feature idea", "General feedback"],
            horizontal=True,
            label_visibility="collapsed",
        )
        with st.form(key="feedback_form", clear_on_submit=True):
            if fb_type == "Bug / Wrong result":
                inv_id = st.text_input(
                    "Investigation ID (mandatory)",
                    placeholder="e.g. a1b2c3d4 (from the badge above)",
                    help="Copy the investigation ID from the response badge"
                )
                expected = st.text_area(
                    "What did you expect?",
                    placeholder="What should have happened instead?",
                    height=80
                )
                if st.form_submit_button("Send (anonymous)"):
                    if not inv_id.strip():
                        st.error("Please provide an Investigation ID.")
                    elif not expected.strip():
                        st.warning("Please tell us what you expected.")
                    else:
                        _save_feedback(fb_type, inv_id.strip(), expected)
                        st.success("Thanks! Bug report saved.")
            elif fb_type == "Feature idea":
                feature_desc = st.text_area(
                    "What feature would help you?",
                    placeholder="e.g. ability to compare two time windows side by side",
                    height=80
                )
                if st.form_submit_button("Send (anonymous)"):
                    if feature_desc.strip():
                        _save_feedback(fb_type, "", feature_desc)
                        st.success("Thanks! Feature idea saved.")
                    else:
                        st.warning("Please describe your feature idea.")
            else:
                general_text = st.text_area(
                    "Your thoughts",
                    placeholder="Anything you'd like to share...",
                    height=80
                )
                if st.form_submit_button("Send (anonymous)"):
                    if general_text.strip():
                        _save_feedback(fb_type, "", general_text)
                        st.success("Thanks! Feedback saved.")
                    else:
                        st.warning("Please write something.")

    if st.button("New Chat", use_container_width=True, type="primary"):
        session = create_session(user_id=_user_id, email=_user_email)
        st.session_state.current_session_id = session["id"]
        st.session_state.backend_state = {}
        st.session_state.last_duration = None
        st.session_state.messages = []
        st.rerun()

    st.markdown("**History**")
    sessions = list_sessions(user_id=_user_id, email=_user_email)

    for s in sessions[:20]:
        col1, col2 = st.columns([5, 1])
        with col1:
            is_active = s["id"] == st.session_state.current_session_id
            label = f"{'▶ ' if is_active else ''}{s['title'][:32]}"
            btn_type = "primary" if is_active else "secondary"
            if st.button(label, key=f"sess_{s['id']}", use_container_width=True, type=btn_type):
                st.session_state.current_session_id = s["id"]
                loaded = load_session(s["id"], user_id=_user_id, email=_user_email)
                st.session_state.backend_state = (loaded.get("states") or [{}])[-1] if loaded else {}
                st.session_state.last_duration = None
                # Rebuild in-memory messages from disk (text only  no live result replay)
                st.session_state.messages = [
                    {"role": m["role"], "content": m["content"], "result": m.get("result_state"), "investigation_id": m.get("investigation_id")}
                    for m in (loaded.get("messages") or [])
                ] if loaded else []
                st.rerun()
        with col2:
            if st.button("🗑️", key=f"del_{s['id']}", help="Delete this chat"):
                delete_session(s["id"], user_id=_user_id, email=_user_email)
                if st.session_state.current_session_id == s["id"]:
                    st.session_state.current_session_id = None
                    st.session_state.backend_state = {}
                st.rerun()

    if st.session_state.current_session_id:
        st.divider()
        new_title = st.text_input(
            "Rename", key="rename_input",
            label_visibility="collapsed",
            placeholder="Rename this chat...",
        )
        if new_title:
            rename_session(st.session_state.current_session_id, new_title, user_id=_user_id, email=_user_email)
            st.rerun()


# ============================================================
# MAIN AREA
# ============================================================

if not st.session_state.current_session_id:
    session = create_session(user_id=_user_id, email=_user_email)
    st.session_state.current_session_id = session["id"]
    st.session_state.messages = []

current_session = load_session(st.session_state.current_session_id, user_id=_user_id, email=_user_email)
if not current_session:
    current_session = create_session(user_id=_user_id, email=_user_email)
    st.session_state.current_session_id = current_session["id"]
    st.session_state.messages = []

# Sync in-memory messages from disk on first load (empty = fresh page load)
if not st.session_state.messages and current_session.get("messages"):
    st.session_state.messages = [
        {"role": m["role"], "content": m["content"], "result": m.get("result_state"), "investigation_id": m.get("investigation_id")}
        for m in current_session["messages"]
    ]

# Restore backend_state from last saved state if empty (critical for deployment)
if not st.session_state.backend_state and current_session.get("states"):
    st.session_state.backend_state = current_session["states"][-1]

# Render chat history from in-memory messages
# st.session_state.messages holds {role, content, result}  result is the raw graph output.
# On rerun (follow-up), all previous turns are replayed with full structured rendering.

# Show Service Config view if toggled
if st.session_state.get("_show_config"):
    from src.ui.service_config import render_service_config
    render_service_config()
    st.stop()

# Show Signal Config view if toggled
if st.session_state.get("_show_signal_config"):
    from src.ui.signal_config import render_signal_config
    render_signal_config()
    st.stop()

# Welcome message when chat is empty
if not st.session_state.messages:
    from src.ui.view_mode_utils import show_mode_guide
    st.markdown(
        f"<div style='text-align:center;margin:3rem 0;color:#8b949e;'>"
        f"<div style='font-size:2rem;margin-bottom:0.5rem;'>🧿</div>"
        f"<div style='font-size:1.1em;font-weight:600;color:#1f2328;'>Sentinel</div>"
        f"<div style='font-size:0.85em;margin-top:0.5rem;'>Ask about service health, logs, metrics, deployments, or start a full investigation.</div>"
        f"<div style='font-size:0.75em;margin-top:1rem;padding:8px 12px;background:#f0f2f6;"
        f"border-radius:6px;border:1px solid #d0d7de;display:inline-block;'>"
        f"{ICONS['config']} For better results, configure your service mappings using the "
        f"<b>Service Config</b> button in the sidebar"
        f"</div></div>",
        unsafe_allow_html=True,
    )
    show_mode_guide(st.session_state.view_mode)
    st.markdown("---")

for msg in st.session_state.messages:
    _avatar = "🧑‍💻" if msg["role"] == "user" else "🧿"
    with st.chat_message(msg["role"], avatar=_avatar):
        if msg["role"] == "user":
            st.markdown(msg["content"])
        else:
            # Show investigation_id badge for assistant messages
            inv_id = msg.get("investigation_id")
            if inv_id:
                short_id = inv_id[:8]
                st.markdown(
                    f"<div style='font-size:0.75em;color:#888;margin-bottom:6px;'>"
                    f"🔍 Investigation ID: <code>{short_id}</code></div>",
                    unsafe_allow_html=True,
                )
            
            result = msg.get("result")
            # If result is empty but we have investigation_id, try to load RCA from disk
            if not result and inv_id:
                result = load_rca_from_disk(inv_id)
                if result:
                    msg["result"] = result
            
            if result:
                import logging
                logger = logging.getLogger(__name__)
                logger.info(f"[incident_app] Rendering message with result keys: {list(result.keys())[:10]}")
                # Replay full structured rendering for assistant messages
                _replay_direct = result.get("direct_answer") or result.get("final_answer")
                _replay_rca    = result.get("rca_report") or result.get("final_rca")
                _replay_md     = result.get("final_markdown") or result.get("final_md") or ""
                _replay_escalation = result.get("needs_escalation") and result.get("reason")
                logger.info(f"[incident_app] Replay checks: direct={bool(_replay_direct)}, rca={bool(_replay_rca)}, md={bool(_replay_md)}, escalation={bool(_replay_escalation)}")
                if _replay_rca:
                    render_mode_badge(result)
                    render_full_incident_result(result, st.session_state.view_mode)
                elif _replay_direct:
                    render_mode_badge(result)
                    from src.ui.response_renderer import render_agent_response
                    render_agent_response(result, st.session_state.view_mode)
                elif _replay_escalation:
                    # Escalation results — render the reason summary as markdown
                    render_mode_badge(result)
                    reason = result.get("reason", {})
                    if isinstance(reason, dict):
                        summary = reason.get("summary", "")
                        if summary:
                            st.markdown(summary)
                            root_cause = reason.get("probable_root_cause", "")
                            if root_cause:
                                st.markdown(f"**Root Cause:** {root_cause}")
                        else:
                            st.markdown(msg.get("content", "Investigation completed.")[:2000])
                    else:
                        st.markdown(str(reason)[:2000] if reason else "Investigation completed.")
                elif _replay_md:
                    render_mode_badge(result)
                    st.markdown(_replay_md if len(_replay_md) < 15000 else _replay_md[:10000] + "\n\n*[truncated]*")
                else:
                    # Fallback: render the saved text content (clean markdown, not raw dict)
                    content = msg.get("content", "")
                    # Guard against accidentally rendering a raw dict/json dump
                    if content and not content.startswith("{") and not content.startswith("{'") and len(content) < 10000:
                        st.markdown(content)
                    elif content and (content.startswith("{") or content.startswith("{'") or content.startswith("{")):
                        # Raw dict was saved — extract just a summary or show truncated
                        st.markdown("*Investigation completed. See above for details.*")
                    elif content:
                        st.markdown(content[:2000] + "\n\n..." if len(content) > 2000 else content)
            else:
                # Disk-loaded session — text only
                st.markdown(msg["content"])

# Show last structured result below history
# Only render if this is a page reload (not a fresh response render)

_just_rendered = st.session_state.get("_just_rendered_result", False)
st.session_state["_just_rendered_result"] = False

state = st.session_state.backend_state
if state and current_session.get("messages") and not _just_rendered:
    import logging
    logger = logging.getLogger(__name__)
    logger.info(f"[incident_app] Checking backend_state for RCA: has_rca_report={bool(state.get('rca_report'))}, has_final_rca={bool(state.get('final_rca'))}")
    last_msg = current_session["messages"][-1] if current_session["messages"] else {}
    if last_msg.get("role") == "assistant":
        if state.get("rca_report") or state.get("final_rca"):
            logger.info(f"[incident_app] Rendering RCA from backend_state")
            with st.container():
                events = get_events()
                render_investigation_result(
                    state, events, st.session_state.last_duration,
                    st.session_state.view_mode,
                )
        elif state.get("escalation_card_shown") and not state.get("user_approved_investigation"):
            # Show persistent escalation card for pending approval
            with st.container():
                action = render_escalation_card(state)
                if action == "investigate":
                    st.session_state["_pending_escalation_approve"] = True
                    st.rerun()
                elif action == "dismiss":
                    from src.graph.builders.chat_graph import PENDING_CONFIRMATION
                    PENDING_CONFIRMATION.clear()
                    st.session_state.backend_state.pop("escalation_card_shown", None)
                    st.session_state.backend_state.pop("direct_escalation_required", None)
                    st.session_state.chat_input_key += 1
                    st.rerun()


# ============================================================
# ROUTE LABEL HELPER
# ============================================================

_ROUTE_LABELS = {
    "direct_k8s": "Querying Kubernetes cluster",
    "direct_gcp": "Searching GCP logs & metrics",
    "direct_code": "Analyzing recent code changes",
    "direct_knowledge": "Searching knowledge base",
    "investigate": "Running full investigation — collecting evidence from K8s, GCP, GitLab, and messaging systems",
    "logs": "Fetching logs",
    "summary": "Generating summary",
    "recommendations": "Generating recommendations",
}


def _get_route_label(raw_input: str) -> str:
    prev = st.session_state.backend_state or {}
    prev_domain = prev.get("previous_domain") or prev.get("target_domain", "")
    if prev.get("previous_route") == "direct" and prev_domain:
        return _ROUTE_LABELS.get(f"direct_{prev_domain}", "Running investigation")

    lower = raw_input.lower()
    if any(kw in lower for kw in ("pod", "k8s", "kubernetes", "deploy", "restart", "oom", "container")):
        return _ROUTE_LABELS["direct_k8s"]
    if any(kw in lower for kw in ("log", "gcp", "cloud", "stackdriver", "error rate")):
        return _ROUTE_LABELS["direct_gcp"]
    if any(kw in lower for kw in ("code", "gitlab", "commit", "merge", "pipeline")):
        return _ROUTE_LABELS["direct_code"]
    if any(kw in lower for kw in ("similar", "knowledge", "previous incident", "runbook")):
        return _ROUTE_LABELS["direct_knowledge"]
    return "Investigating — analyzing evidence across all systems"


# ============================================================
# ESCALATION APPROVAL HANDLER
# ============================================================

if st.session_state.get("_pending_escalation_approve"):
    del st.session_state["_pending_escalation_approve"]
    user_input = "yes"
    save_message(st.session_state.current_session_id, "user", f"{ICONS['check']} Approved full investigation", user_id=_user_id, email=_user_email)

    with st.chat_message("user", avatar="🧑‍💻"):
        st.markdown(f"{ICONS['check']} Approved full investigation")

    with st.chat_message("assistant", avatar="🧿"):
        status_placeholder = st.empty()
        response_container = st.container()

        start_time = time.time()
        result = None
        error_occurred = False
        error_details = ""

        if not acquire_investigation(_user_id, timeout=10.0):
            status_placeholder.empty()
            st.warning("You have too many active investigations. Please wait.")
        else:
            try:
                reset_events()
                render_live_status(status_placeholder, "Running full investigation — collecting evidence across all systems...")
                investigation_started()

                graph = _get_graph()
                chat_history = [
                    {"role": m["role"], "content": m["content"]}
                    for m in current_session.get("messages", [])
                ]

                inv_id = gen_investigation_id()
                set_investigation_id(inv_id)
                thread_id = f"{_user_id}:{st.session_state.current_session_id}"
                invoke_state = {
                    "raw_input": user_input,
                    "chat_history": chat_history,
                    "user_id": _user_id,
                    "user_email": _user_email,
                    "investigation_id": inv_id,
                }

                prev = st.session_state.backend_state or {}
                for key in ("active_service", "active_namespace", "active_incident_id",
                           "active_time_range", "conversation_context", "enriched_trace"):
                    if prev.get(key):
                        invoke_state[key] = prev[key]

                # Inject established facts from prior investigations (prevents contradictions)
                if prev.get("established_facts"):
                    invoke_state["established_facts"] = prev["established_facts"]

                from src.core.perf_tracker import start_tracking, stop_tracking
                from src.observability import trace_investigation
                start_tracking(inv_id)

                with trace_investigation(inv_id, user_id=_user_id, query="escalation_approved"):
                    result = graph.invoke(invoke_state)

                stop_tracking()

                duration = time.time() - start_time
                st.session_state.last_duration = duration
                status_placeholder.empty()

                log_investigation(
                    user_id=_user_id, email=_user_ctx.get("email", ""),
                    service=prev.get("active_service", ""),
                    namespace=prev.get("active_namespace", ""),
                    time_window=str(prev.get("active_time_range", "")),
                    thread_id=thread_id, action="escalation_approved",
                )

            except Exception as e:
                error_occurred = True
                error_details = traceback.format_exc()
                duration = time.time() - start_time
                st.session_state.last_duration = duration
                status_placeholder.empty()
            finally:
                investigation_finished()
                release_investigation(_user_id)

        with response_container:
            if error_occurred:
                st.error(f"Investigation failed ({duration:.1f}s)")
                with st.expander("Error details", expanded=False):
                    st.code(error_details, language="text")
                save_message(st.session_state.current_session_id, "assistant",
                           f"Error: investigation failed after {duration:.1f}s", user_id=_user_id, email=_user_email)
            elif result:
                persist_state = {k: v for k, v in result.items() if k != "message"}
                import logging
                logger = logging.getLogger(__name__)
                logger.info(f"[incident_app] Result keys: {list(result.keys())}")
                logger.info(f"[incident_app] Has rca_report: {bool(result.get('rca_report'))}")
                logger.info(f"[incident_app] Has final_rca: {bool(result.get('final_rca'))}")
                if result.get('rca_report'):
                    logger.info(f"[incident_app] rca_report type: {type(result.get('rca_report'))}")

                # Build and merge established facts from this investigation
                try:
                    from src.state.established_facts import build_facts_from_investigation, merge_facts
                    new_facts = build_facts_from_investigation(persist_state)
                    existing_facts = persist_state.get("established_facts") or []
                    persist_state["established_facts"] = merge_facts(existing_facts, new_facts)
                except Exception:
                    pass  # Non-critical — don't break investigation on facts failure

                st.session_state.backend_state = persist_state
                exec_events = get_events()

                rca = result.get("rca_report")
                direct = result.get("direct_answer") or result.get("final_answer")
                final_md = result.get("final_markdown")

                # Show investigation_id badge
                short_inv_id = inv_id[:8] if inv_id else "unknown"
                st.markdown(
                    f"<div style='font-size:0.75em;color:#888;margin-bottom:6px;'>"
                    f"🔍 Investigation ID: <code>{short_inv_id}</code></div>",
                    unsafe_allow_html=True,
                )
                
                if rca:
                    render_investigation_result(
                        result, exec_events, duration,
                        st.session_state.view_mode,
                    )
                    response_text = final_md or rca.get("summary") or "RCA generated."
                elif direct:
                    # Ensure direct is a clean string, not a raw dict
                    if isinstance(direct, dict):
                        # Escalation result — render as a structured card
                        reason = direct.get("reason", {})
                        if isinstance(reason, dict) and reason.get("summary"):
                            summary = reason["summary"]
                            root_cause = reason.get("probable_root_cause", "")
                            confidence = reason.get("confidence", "")
                            impact = reason.get("customer_impact", "")
                            recommendations = reason.get("recommendations", [])

                            st.markdown(f"### 🔍 {direct.get('message', 'Investigation Result')}")
                            st.markdown(summary)

                            if root_cause:
                                st.markdown(f"**Root Cause:** {root_cause}")
                            if impact:
                                st.markdown(f"**Customer Impact:** {impact}")
                            if confidence:
                                st.markdown(f"**Confidence:** {confidence}")

                            if recommendations:
                                st.markdown("**Recommendations:**")
                                for rec in recommendations[:5]:
                                    if isinstance(rec, dict):
                                        priority = rec.get("priority", "").upper()
                                        action = rec.get("action", "")
                                        st.markdown(f"- **{priority}** {action}")
                                    else:
                                        st.markdown(f"- {rec}")

                            direct_text = summary
                        else:
                            # Fallback for other dict formats
                            direct_text = direct.get("summary") or direct.get("message") or str(direct)[:2000]
                            st.markdown(direct_text)
                    else:
                        direct_text = str(direct)
                        st.markdown(direct_text)
                    response_text = direct_text
                elif final_md:
                    st.markdown(final_md)
                    response_text = final_md
                else:
                    st.info("Investigation completed but no structured output.")
                    response_text = "Investigation completed."

                _save_text_esc = str(response_text or "")[:5000]
                save_message(
                    st.session_state.current_session_id, "assistant",
                    _save_text_esc,
                    state=persist_state,
                    metrics={"duration_s": duration, "nodes": result.get("completed_nodes", [])},
                    user_id=_user_id,
                    email=_user_email,
                )
                # Append to in-memory messages for history replay on next rerun
                st.session_state.messages.append({
                    "role": "assistant",
                    "content": _save_text_esc,
                    "result": persist_state,
                    "investigation_id": inv_id,
                })
                st.session_state["_just_rendered_result"] = True
            else:
                st.warning("No response received.")


# ============================================================
# CHAT INPUT & INVESTIGATION
# ============================================================

if user_input := st.chat_input("Describe the incident or ask a question...", key=f"chat_{st.session_state.chat_input_key}"):
    with st.chat_message("user", avatar="🧑‍💻"):
        st.markdown(user_input)

    st.session_state.messages.append({"role": "user", "content": user_input, "result": None})
    save_message(st.session_state.current_session_id, "user", user_input, user_id=_user_id, email=_user_email)

    with st.chat_message("assistant", avatar="🧿"):
        status_placeholder = st.empty()
        response_container = st.container()

        start_time = time.time()
        result = None
        error_occurred = False
        error_details = ""

        if not acquire_investigation(_user_id, timeout=10.0):
            status_placeholder.empty()
            st.warning("You have too many active investigations. Please wait.")
        else:
            try:
                reset_events()
                render_live_status(status_placeholder, "Analyzing query...")
                time.sleep(0.2)
                investigation_started()

                graph = _get_graph()

                chat_history = [
                    {"role": m["role"], "content": m["content"]}
                    for m in current_session.get("messages", [])
                ]

                inv_id = gen_investigation_id()
                set_investigation_id(inv_id)
                thread_id = f"{_user_id}:{st.session_state.current_session_id}"
                invoke_state = {
                    "raw_input": user_input,
                    "chat_history": chat_history,
                    "user_id": _user_id,
                    "user_email": _user_email,
                    "investigation_id": inv_id,
                }

                # Carry forward context
                prev = st.session_state.backend_state or {}
                for key in ("active_service", "active_namespace", "active_incident_id",
                           "active_time_range", "conversation_context", "enriched_trace"):
                    if prev.get(key):
                        invoke_state[key] = prev[key]

                # Resolve follow-up pod references from conversation context
                conv_ctx = st.session_state.get("conversation_context") or {}
                if conv_ctx:
                    invoke_state["conversation_context"] = conv_ctx
                    raw_lower = user_input.lower()
                    last_pod = conv_ctx.get("last_selected_pod") or ""
                    last_ns  = conv_ctx.get("last_namespace") or ""
                    if last_pod and any(ph in raw_lower for ph in (
                        "this pod", "first pod", "that pod", "the pod",
                    )):
                        # Rewrite the query to use the actual pod name
                        for ph in ("this pod", "first pod", "that pod", "the pod"):
                            if ph in raw_lower:
                                invoke_state["raw_input"] = user_input.replace(ph, last_pod)
                                break
                    if last_ns and not invoke_state.get("active_namespace"):
                        invoke_state["active_namespace"] = last_ns

                route_label = _get_route_label(user_input)
                render_live_status(status_placeholder, f"{route_label}...")

                from src.core.perf_tracker import start_tracking, stop_tracking
                from src.observability import trace_investigation
                start_tracking(inv_id)

                with trace_investigation(inv_id, user_id=_user_id, query=user_input[:200]):
                    result = graph.invoke(invoke_state)

                stop_tracking()

                duration = time.time() - start_time
                st.session_state.last_duration = duration
                status_placeholder.empty()

                # Audit log
                log_investigation(
                    user_id=_user_id, email=_user_ctx.get("email", ""),
                    service=result.get("active_service", ""),
                    namespace=result.get("active_namespace", ""),
                    time_window=str(result.get("active_time_range", "")),
                    thread_id=thread_id, action="query",
                    extra={"query": user_input[:200]},
                )

            except Exception as e:
                error_occurred = True
                error_details = traceback.format_exc()
                duration = time.time() - start_time
                st.session_state.last_duration = duration
                status_placeholder.empty()
            finally:
                investigation_finished()
                release_investigation(_user_id)

        # Render response
        with response_container:
            if error_occurred:
                st.error(f"Investigation failed ({duration:.1f}s)")
                with st.expander("Error details", expanded=False):
                    st.code(error_details, language="text")

                if result:
                    render_plain_response(result)

                save_message(
                    st.session_state.current_session_id, "assistant",
                    f"Error: investigation failed after {duration:.1f}s",
                    user_id=_user_id,
                    email=_user_email,
                )

            elif result:
                persist_state = {k: v for k, v in result.items() if k != "message"}
                import logging
                logger = logging.getLogger(__name__)
                logger.info(f"[incident_app] Result keys: {list(result.keys())}")
                logger.info(f"[incident_app] Has rca_report: {bool(result.get('rca_report'))}")
                logger.info(f"[incident_app] Has final_rca: {bool(result.get('final_rca'))}")
                if result.get('rca_report'):
                    logger.info(f"[incident_app] rca_report type: {type(result.get('rca_report'))}")

                # Build and merge established facts from this investigation
                try:
                    from src.state.established_facts import build_facts_from_investigation, merge_facts
                    new_facts = build_facts_from_investigation(persist_state)
                    existing_facts = persist_state.get("established_facts") or []
                    persist_state["established_facts"] = merge_facts(existing_facts, new_facts)
                except Exception:
                    pass  # Non-critical — don't break investigation on facts failure

                st.session_state.backend_state = persist_state

                rca = result.get("rca_report")
                direct = result.get("direct_answer") or result.get("final_answer")
                final_md = result.get("final_markdown")
                env_confirm = result.get("environment_confirmation_required")
                entity_confirm = result.get("entity_confirmation_required")

                response_text = ""
                exec_events = get_events()

                if env_confirm or entity_confirm:
                    render_plain_response(result)
                    if env_confirm:
                        namespaces = result.get("available_namespaces", [])
                        response_text = "Please select a namespace:\n" + "\n".join(
                            f"{i}. {ns}" for i, ns in enumerate(sorted(set(namespaces)), 1)
                        )
                    else:
                        canonical = result.get("canonical_service_name", "")
                        response_text = f"Did you mean **{canonical}**?"

                elif rca or result.get("final_rca"):
                    # FULL_INCIDENT result
                    render_mode_badge(result)
                    render_investigation_progress(exec_events, result.get("investigation_mode", ""))
                    render_full_incident_result(result, st.session_state.view_mode)
                    render_metadata_panel(result, duration)
                    if st.session_state.view_mode == "debug":
                        render_debug_panel(result)
                    # Legacy full render for engineer/debug (charts, tabs, etc.)
                    if st.session_state.view_mode in ("engineer", "debug"):
                        render_investigation_result(
                            result, exec_events, duration,
                            st.session_state.view_mode,
                        )
                    response_text = (
                        final_md
                        or (result.get("final_rca") or {}).get("what_happened")
                        or (rca or {}).get("summary")
                        or "RCA generated."
                    )

                elif direct:
                    # Direct agent result
                    render_mode_badge(result)
                    render_investigation_progress(exec_events, result.get("investigation_mode", ""))
                    # Use unified response renderer
                    from src.ui.response_renderer import render_agent_response
                    render_agent_response(result, st.session_state.view_mode)
                    render_metadata_panel(result, duration)
                    if st.session_state.view_mode == "debug":
                        render_debug_panel(result)

                    # Render metric charts if available
                    metrics = result.get("metrics") or {}
                    if isinstance(metrics, dict) and any(
                        isinstance(v, list) and v
                        for k, v in metrics.items()
                        if k != "source"
                    ):
                        from src.ui.charts import render_metric_charts
                        st.markdown("---")
                        render_metric_charts(result)

                    # Escalation card if flagged
                    if result.get("direct_escalation_required") or result.get("escalation_card_shown"):
                        action = render_escalation_card(result)
                        if action == "investigate":
                            st.session_state["_pending_escalation_approve"] = True
                            st.rerun()
                        elif action == "dismiss":
                            from src.graph.builders.chat_graph import PENDING_CONFIRMATION
                            PENDING_CONFIRMATION.clear()
                            st.session_state.backend_state.pop("escalation_card_shown", None)
                            st.session_state.backend_state.pop("direct_escalation_required", None)
                            st.session_state.chat_input_key += 1
                            st.rerun()

                    # Update conversation context for follow-up resolution
                    domain = result.get("target_domain") or result.get("router_classified_domain") or ""
                    finding = result.get(f"{domain}_findings") if domain else None
                    if finding and finding.get("_query_type") == "pod_inventory":
                        inv = finding.get("_pod_inventory") or {}
                        all_pods = (
                            [p["name"] for p in (inv.get("affected") or [])]
                            + [p["name"] for p in (inv.get("restarting") or [])]
                        )
                        st.session_state["conversation_context"] = {
                            "last_namespace": inv.get("namespace", ""),
                            "last_pods": all_pods,
                            "last_selected_pod": all_pods[0] if all_pods else "",
                            "last_agent": "k8s",
                        }

                    response_text = direct

                elif final_md:
                    st.markdown(final_md if len(final_md) < 15000 else final_md[:10000] + "\n\n*[truncated]*")
                    if exec_events and st.session_state.view_mode != "simple":
                        render_compact_pipeline(exec_events, st.session_state.view_mode)
                    response_text = final_md[:5000]

                else:
                    fallback = "Investigation completed but no structured output was generated."
                    rendered = render_plain_response(result)
                    if not rendered:
                        # Try to extract any useful text from result before showing generic fallback
                        any_text = (
                            result.get("final_markdown")
                            or result.get("response")
                            or result.get("summary")
                            or ""
                        )
                        if any_text and isinstance(any_text, str) and not any_text.startswith("{"):
                            st.markdown(any_text[:5000])
                            response_text = any_text[:5000]
                        else:
                            st.info(fallback)
                            response_text = fallback

                _save_text = str(response_text or "")[:5000]
                # Guard: if response_text is a raw dict (shouldn't happen but can), extract summary
                if _save_text.startswith("{") or _save_text.startswith("{'"):
                    try:
                        if isinstance(response_text, dict):
                            _save_text = (
                                response_text.get("summary")
                                or response_text.get("reason", {}).get("summary", "")
                                or "Investigation completed."
                            )[:5000]
                        else:
                            _save_text = "Investigation completed."
                    except Exception:
                        _save_text = "Investigation completed."
                save_message(
                    st.session_state.current_session_id, "assistant",
                    _save_text,
                    state=persist_state,
                    metrics={"duration_s": duration, "nodes": result.get("completed_nodes", [])},
                    user_id=_user_id,
                    email=_user_email,
                )
                st.session_state.messages.append({
                    "role": "assistant",
                    "content": _save_text,
                    "result": persist_state,
                    "investigation_id": inv_id,
                })
                st.session_state["_just_rendered_result"] = True
            else:
                st.warning("No response received from backend.")
                save_message(
                    st.session_state.current_session_id, "assistant",
                    "No response received.",
                    user_id=_user_id,
                    email=_user_email,
                )

