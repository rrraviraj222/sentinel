"""
Service Config UI
==================
Renders the service configuration interface.
Called from incident_app.py when user clicks "Service Config" button.
"""
import json
from pathlib import Path

import streamlit as st

from src.ui.icons import ICONS

REGISTRY_PATH = Path("data/service_registry.json")


def _load_registry() -> dict:
    if not REGISTRY_PATH.exists():
        return {}
    return json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))


def _save_registry(reg: dict) -> None:
    REGISTRY_PATH.write_text(json.dumps(reg, indent=2, ensure_ascii=False), encoding="utf-8")
    # Persist to S3 in background
    try:
        import threading
        from src.pipeline.registry_s3 import upload_registry
        threading.Thread(target=upload_registry, daemon=True).start()
    except Exception:
        pass


def _validate_dependency_bq(source_service: str, target_service: str, namespace: str) -> tuple[bool, str, dict]:
    """Validate a dependency exists via BigQuery shared traces.

    Queries for span parent-child relationships between source and target.
    Returns (is_valid, message, metadata) where metadata includes:
        call_type, endpoints, observations, sample_trace_id, direction
    """
    try:
        from src.core.config import GCP_PROJECTS, BQ_DATASET, BQ_TABLE
        from google.cloud import bigquery

        project_id = GCP_PROJECTS[0] if GCP_PROJECTS else ""
        if not project_id:
            return False, "No GCP project configured. Set GCP_PROJECTS in .env", {}

        table_ref = f"`{project_id}.{BQ_DATASET}.{BQ_TABLE}`"
        client = bigquery.Client(project=project_id)

        # Query for shared traces between source and target (both directions)
        sql = (
            f"WITH caller_spans AS (\n"
            f"  SELECT span_id, trace,\n"
            f"    JSON_VALUE(resource.labels, '$.container_name') AS container\n"
            f"  FROM {table_ref}\n"
            f"  WHERE JSON_VALUE(resource.labels, '$.namespace_name') = '{namespace}'\n"
            f"    AND span_id IS NOT NULL\n"
            f"    AND timestamp > TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 7 DAY)\n"
            f"    AND (\n"
            f"      JSON_VALUE(resource.labels, '$.container_name') LIKE '{source_service}%'\n"
            f"      OR JSON_VALUE(resource.labels, '$.container_name') LIKE '{target_service}%'\n"
            f"    )\n"
            f"),\n"
            f"callee_spans AS (\n"
            f"  SELECT\n"
            f"    JSON_VALUE(json_payload, '$.ParentId') AS parent_span_id,\n"
            f"    trace,\n"
            f"    JSON_VALUE(resource.labels, '$.container_name') AS container,\n"
            f"    JSON_VALUE(json_payload, '$.RequestPath') AS endpoint,\n"
            f"    trace AS sample_trace\n"
            f"  FROM {table_ref}\n"
            f"  WHERE JSON_VALUE(resource.labels, '$.namespace_name') = '{namespace}'\n"
            f"    AND JSON_VALUE(json_payload, '$.ParentId') IS NOT NULL\n"
            f"    AND JSON_VALUE(json_payload, '$.ParentId') != '0000000000000000'\n"
            f"    AND timestamp > TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 7 DAY)\n"
            f"    AND (\n"
            f"      JSON_VALUE(resource.labels, '$.container_name') LIKE '{source_service}%'\n"
            f"      OR JSON_VALUE(resource.labels, '$.container_name') LIKE '{target_service}%'\n"
            f"    )\n"
            f")\n"
            f"SELECT\n"
            f"  cs.container AS caller,\n"
            f"  ce.container AS callee,\n"
            f"  ce.endpoint,\n"
            f"  COUNT(*) AS observations,\n"
            f"  ANY_VALUE(ce.sample_trace) AS sample_trace_id\n"
            f"FROM caller_spans cs\n"
            f"INNER JOIN callee_spans ce ON cs.span_id = ce.parent_span_id AND cs.trace = ce.trace\n"
            f"WHERE cs.container != ce.container\n"
            f"GROUP BY cs.container, ce.container, ce.endpoint\n"
            f"ORDER BY observations DESC\n"
            f"LIMIT 20"
        )

        rows = list(client.query(sql).result())

        if not rows:
            return False, (
                f"**No shared traces found** between `{source_service}` and `{target_service}` in the last 7 days.\n\n"
                "This could mean:\n"
                "- The dependency doesn't exist (no actual calls between them)\n"
                "- The service names don't match container_name labels in BQ\n"
                "- Tracing isn't enabled for this communication path\n"
                "- Traffic volume is too low to have recent spans"
            ), {}

        # Analyze direction: which is caller, which is callee
        source_calls_target = 0
        target_calls_source = 0
        all_endpoints = []
        call_types = []
        sample_trace = ""

        for row in rows:
            caller = row.caller
            callee = row.callee
            endpoint = row.endpoint or ""
            obs = row.observations

            if source_service in caller and target_service in callee:
                source_calls_target += obs
            elif target_service in caller and source_service in callee:
                target_calls_source += obs

            if endpoint and endpoint not in all_endpoints:
                all_endpoints.append(endpoint)

            # Infer call type from endpoint
            if endpoint:
                if endpoint.startswith("/") and "." in endpoint and "/" in endpoint[1:]:
                    parts = endpoint.strip("/").split("/")
                    if len(parts) == 2 and "." in parts[0]:
                        call_types.append("grpc")
                    else:
                        call_types.append("http")
                else:
                    call_types.append("http")

            if not sample_trace and row.sample_trace_id:
                sample_trace = row.sample_trace_id

        # Determine direction
        total_obs = source_calls_target + target_calls_source
        if source_calls_target >= target_calls_source:
            direction = "upstream"  # source calls target → target is upstream of source
        else:
            direction = "downstream"  # target calls source → source is upstream of target

        # Dominant call type
        call_type = "grpc" if call_types.count("grpc") > call_types.count("http") else "http"
        if not call_types:
            call_type = "unknown"

        metadata = {
            "call_type": call_type,
            "endpoints": all_endpoints[:5],
            "observations": total_obs,
            "sample_trace_id": sample_trace,
            "direction": direction,
            "source_calls_target": source_calls_target,
            "target_calls_source": target_calls_source,
        }

        # Build success message
        direction_desc = (
            f"`{source_service}` → `{target_service}`"
            if source_calls_target >= target_calls_source
            else f"`{target_service}` → `{source_service}`"
        )
        ep_list = ", ".join(f"`{e}`" for e in all_endpoints[:3])
        msg = (
            f"✅ **Dependency confirmed** via BigQuery traces.\n\n"
            f"**Direction:** {direction_desc} ({total_obs} observations)\n\n"
            f"**Call type:** `{call_type}`\n\n"
        )
        if ep_list:
            msg += f"**Endpoints:** {ep_list}\n\n"
        if sample_trace:
            msg += f"**Sample trace:** `{sample_trace[:16]}...`"

        return True, msg, metadata

    except Exception as e:
        error_str = str(e)
        if "not found" in error_str.lower() and "dataset" in error_str.lower():
            return False, f"**BQ dataset not found:** Check BQ_DATASET/BQ_TABLE config.\n\n`{error_str[:120]}`", {}
        if "timeout" in error_str.lower() or "connection" in error_str.lower():
            return False, f"**Connection error:** Could not reach BigQuery.\n\n`{error_str[:120]}`", {}
        return False, f"**BQ validation failed:** `{error_str[:150]}`", {}


def _validate_gcp_name(gcp_name: str) -> tuple[bool, str]:
    """Validate a GCP service name exists in Cloud Logging with progressive time widening.

    Checks 1h → 24h → 7d windows. Returns (is_valid, message).
    """
    try:
        from src.core.config import GCP_PROJECTS
        from src.integrations.gcp.gcp_logging import _query_logs_with_retry

        project_id = GCP_PROJECTS[0] if GCP_PROJECTS else ""
        if not project_id:
            return False, "No GCP project configured. Set GCP_PROJECTS in .env"

        windows = [
            ("1h", "hours", 1),
            ("24h", "hours", 24),
            ("7d", "days", 7),
        ]

        from datetime import datetime, timezone, timedelta

        for label, unit, value in windows:
            now = datetime.now(timezone.utc)
            start = now - timedelta(**{unit: value})
            time_filter = f'timestamp>"{start.isoformat()}"'

            log_filter = (
                f'{time_filter}'
                f' AND (resource.labels.container_name="{gcp_name}"'
                f' OR resource.labels.service_name="{gcp_name}"'
                f' OR labels.k8s-pod/app_kubernetes_io/name="{gcp_name}")'
            )

            try:
                result = _query_logs_with_retry(project_id, log_filter, limit=1)
                entries = result.get("entries", [])
                if entries:
                    return True, f"✅ Found logs for `{gcp_name}` within **{label}** window."
            except Exception:
                # API error for this window — try next
                continue

        return False, (
            f"**No logs found** for `{gcp_name}` in any window (1h → 24h → 7d).\n\n"
            "Common reasons:\n"
            "- Service name is misspelled (check exact OTel service.name)\n"
            "- Service is in a different GCP project\n"
            "- Service hasn't emitted logs in the last 7 days\n"
            "- Name uses a different label (try pod prefix instead)"
        )
    except Exception as e:
        error_str = str(e)
        if "timeout" in error_str.lower() or "connection" in error_str.lower():
            return False, f"**Connection error:** Could not reach GCP Logging. Check network/auth.\n\n`{error_str}`"
        return False, f"**Validation failed:** `{error_str}`"


def _validate_metric_query(query: str, namespace: str) -> tuple[bool, str]:
    """Validate a PromQL query against GMP by running an instant query. Returns (is_valid, message)."""
    try:
        from src.core.config import GCP_PROJECTS
        from src.core.rate_limiter import query_gmp_safe
        from datetime import datetime, timezone, timedelta

        project_id = GCP_PROJECTS[0] if GCP_PROJECTS else ""
        if not project_id:
            return False, "No GCP project configured. Set GCP_PROJECTS in .env"

        # Run a short range query (last 10 minutes) to check if metric exists
        now = datetime.now(timezone.utc)
        start = (now - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
        end = now.strftime("%Y-%m-%dT%H:%M:%SZ")

        result = query_gmp_safe(project_id, query, start, end, "5m")

        # Check for API-level errors (bad syntax, invalid metric name)
        if result.get("status") == "error":
            error_type = result.get("errorType", "")
            error_msg = result.get("error", "Unknown error")
            hints = ""
            if "parse" in error_msg.lower() or "syntax" in error_msg.lower():
                hints = "\n\n💡 **Hint:** Check PromQL syntax — missing brackets, quotes, or operators."
            elif "metric" in error_msg.lower() or "not found" in error_msg.lower():
                hints = "\n\n💡 **Hint:** Metric name might not exist. Try checking in GMP Metrics Explorer first."
            return False, f"**GMP error** ({error_type}): `{error_msg}`{hints}"

        series = result.get("data", {}).get("result", [])

        if series:
            total_points = sum(len(s.get("values", [])) for s in series)
            return True, f"✅ Query returned **{len(series)} series**, {total_points} datapoints in last 10 minutes."
        else:
            return False, (
                "**Query returned 0 results** in the last 10 minutes.\n\n"
                "Common reasons:\n"
                "- Metric name is wrong (check exact spelling in GMP)\n"
                "- Label values don't match (namespace, pod, app name)\n"
                "- Service hasn't emitted this metric recently\n"
                "- Rate/histogram queries need `[5m]` window suffix"
            )
    except Exception as e:
        error_str = str(e)
        if "timeout" in error_str.lower() or "connection" in error_str.lower():
            return False, f"**Connection error:** Could not reach GMP. Check network/auth.\n\n`{error_str}`"
        return False, f"**Validation failed:** `{error_str}`"


def render_service_config():
    """Render the full service configuration UI."""
    st.title(f"{ICONS['config']} Service Configuration")
    st.caption("View and edit service registry mappings. Changes are saved immediately.")

    # Show current cluster (reads kubeconfig only — no API call)
    try:
        from kubernetes import config as k8s_config
        _, active_context = k8s_config.list_kube_config_contexts()
        cluster_raw = active_context.get("context", {}).get("cluster", "unknown")
        cluster_name = cluster_raw.split("/")[-1] if "/" in cluster_raw else cluster_raw
        current_ns = active_context.get("context", {}).get("namespace", "")
        st.markdown(f"{ICONS['globe']} **Cluster:** `{cluster_name}`" + (f" · **Context NS:** `{current_ns}`" if current_ns else ""))
    except Exception:
        st.markdown(f"{ICONS['globe']} **Cluster:** in-cluster mode")

    reg = _load_registry()
    if not reg:
        st.error("Registry not found. Run `python scripts/setup_fresh.py` first.")
        return

    # Namespace selector — from registry only (no K8s call on load)
    registry_ns = sorted([k for k in reg.keys() if k != "_unresolved" and isinstance(reg[k], dict) and "services" in reg[k]])

    # Merge any previously discovered namespaces from session
    extra_ns = st.session_state.get("_extra_namespaces") or []
    all_ns = sorted(set(registry_ns + extra_ns))

    if not all_ns:
        st.error("No namespaces found in registry.")
        return

    col_ns, col_btn = st.columns([5, 1])
    with col_ns:
        default_idx = all_ns.index("production") if "production" in all_ns else 0
        namespace = st.selectbox("Namespace", all_ns, index=default_idx)
    with col_btn:
        st.markdown("<div style='height:28px'></div>", unsafe_allow_html=True)
        if st.button(f"{ICONS['globe']}", help="Fetch all namespaces from cluster"):
            with st.spinner("..."):
                try:
                    from src.integrations.kubernetes.kubernetes import _get_core
                    core = _get_core()
                    cluster_ns = sorted([ns.metadata.name for ns in core.list_namespace().items])
                    st.session_state["_extra_namespaces"] = cluster_ns
                    st.rerun()
                except Exception as e:
                    st.error(f"{str(e)[:80]}")

    # Auto-create registry entry if needed
    if namespace not in reg:
        reg[namespace] = {"_meta": {}, "services": {}}
        REGISTRY_PATH.write_text(json.dumps(reg, indent=2, ensure_ascii=False), encoding="utf-8")

    services = reg.get(namespace, {}).get("services", {})

    if not services:
        st.info(f"No services registered in `{namespace}` yet.")
        if st.button(f"{ICONS['search']} Discover services from K8s", key="discover_svcs"):
            with st.spinner("Fetching deployments from cluster..."):
                try:
                    from src.integrations.kubernetes.kubernetes import _get_apps, _ns
                    apps = _get_apps()
                    deps = apps.list_namespaced_deployment(namespace=_ns(namespace))
                    discovered = set()
                    for dep in deps.items:
                        name = dep.metadata.name
                        parts = name.rsplit("-", 1)
                        base = parts[0] if len(parts) > 1 and parts[1] in ("api", "compute", "worker", "outbox", "query", "gateway", "batch") else name
                        discovered.add(base)
                    added = 0
                    for svc_name in sorted(discovered):
                        if svc_name not in services:
                            services[svc_name] = {
                                "canonical": svc_name,
                                "k8s_and_prometheus": svc_name,
                                "gcp": [],
                                "gitlab_service": "",
                                "gitlab_cicd": "",
                                "namespace": namespace,
                                "components": {},
                                "observability": {"metric_profile": {}, "trace_profile": {"enabled": False, "backend": None}},
                            }
                            added += 1
                    if added:
                        _save_registry(reg)
                        st.success(f"Discovered {added} services from {len(deps.items)} deployments")
                        st.rerun()
                    else:
                        st.info("No deployments found in this namespace.")
                except Exception as e:
                    st.error(f"K8s error: {str(e)[:100]}")
        return

    # Service selector
    service_names = sorted(services.keys())
    selected = st.selectbox(
        f"{ICONS['search']} Service (type to search)",
        service_names,
        index=0,
        placeholder="Choose a service...",
    )
    svc = services[selected]

    # Add new service
    with st.expander(f"{ICONS['add']} Add Service", expanded=False):
        with st.form(key="add_svc_form"):
            new_svc = st.text_input("Service canonical name", placeholder="e.g. my-new-service")
            new_k8s = st.text_input("K8s name (usually same)", placeholder="e.g. my-new-service")
            if st.form_submit_button(f"{ICONS['add']} Add"):
                if new_svc and new_svc not in services:
                    services[new_svc] = {
                        "canonical": new_svc,
                        "k8s_and_prometheus": new_k8s or new_svc,
                        "gcp": [],
                        "gitlab_service": "",
                        "gitlab_cicd": "",
                        "namespace": namespace,
                        "components": {},
                        "observability": {"metric_profile": {}, "trace_profile": {"enabled": False, "backend": None}},
                    }
                    _save_registry(reg)
                    st.success(f"Added: {new_svc}")
                    st.rerun()
                elif new_svc in services:
                    st.warning(f"{new_svc} already exists")

    st.divider()

    # Identity (read-only)
    st.subheader("Identity")
    id_cols = st.columns(3)
    id_cols[0].markdown(f"**Canonical:** `{svc.get('canonical', selected)}`")
    id_cols[1].markdown(f"**K8s Name:** `{svc.get('k8s_and_prometheus', '')}`")
    id_cols[2].markdown(f"**Namespace:** `{svc.get('namespace', namespace)}`")

    st.divider()

    # Editable sections in columns
    col1, col2 = st.columns(2)

    with col1:
        st.subheader("GitLab")
        # Show clickable repo URLs if available
        _gitlab_svc_name = svc.get("gitlab_service", "")
        _gitlab_cicd_name = svc.get("gitlab_cicd", "")
        _links = []
        if _gitlab_svc_name:
            try:
                from src.integrations.gitlab.gitlab import get_repo_for_service
                _repo_config = get_repo_for_service(_gitlab_svc_name)
                if _repo_config and _repo_config.get("repo_url"):
                    _links.append(f"📦 [{_gitlab_svc_name}]({_repo_config['repo_url']})")
            except Exception:
                pass
        if _gitlab_cicd_name:
            try:
                from src.integrations.gitlab.gitlab import get_repo_for_service
                _cicd_config = get_repo_for_service(_gitlab_cicd_name)
                if _cicd_config and _cicd_config.get("repo_url"):
                    _links.append(f"🚀 [{_gitlab_cicd_name}]({_cicd_config['repo_url']})")
            except Exception:
                pass
        if _links:
            st.markdown(" &nbsp;|&nbsp; ".join(_links))
        with st.form(key=f"gitlab_form_{selected}"):
            gitlab_svc = st.text_input("GitLab Service Name", value=svc.get("gitlab_service", ""))
            # Show current repo URL for editing
            _current_svc_url = ""
            if gitlab_svc:
                try:
                    from src.integrations.gitlab.gitlab import get_repo_for_service
                    _r = get_repo_for_service(gitlab_svc)
                    if _r:
                        _current_svc_url = _r.get("repo_url", "")
                except Exception:
                    pass
            gitlab_svc_url = st.text_input("Source Repo URL", value=_current_svc_url, placeholder="https://gitlab.com/...")

            gitlab_cicd = st.text_input("GitLab CI/CD Repo", value=svc.get("gitlab_cicd", ""))
            _current_cicd_url = ""
            if gitlab_cicd:
                try:
                    from src.integrations.gitlab.gitlab import get_repo_for_service
                    _r = get_repo_for_service(gitlab_cicd)
                    if _r:
                        _current_cicd_url = _r.get("repo_url", "")
                except Exception:
                    pass
            gitlab_cicd_url = st.text_input("CI/CD Repo URL", value=_current_cicd_url, placeholder="https://gitlab.com/...")

            if st.form_submit_button(f"{ICONS['save']} Save GitLab"):
                svc["gitlab_service"] = gitlab_svc
                svc["gitlab_cicd"] = gitlab_cicd
                _save_registry(reg)
                # Also update service_repos.json with URLs if provided
                try:
                    from src.integrations.gitlab.gitlab import add_service_repo
                    if gitlab_svc and gitlab_svc_url:
                        add_service_repo(gitlab_svc, gitlab_svc_url)
                    if gitlab_cicd and gitlab_cicd_url:
                        add_service_repo(gitlab_cicd, gitlab_cicd_url)
                    # Persist to S3 in background (non-blocking)
                    import threading
                    from src.pipeline.config_s3 import upload_service_repos
                    threading.Thread(target=upload_service_repos, daemon=True).start()
                except Exception:
                    pass
                st.success("GitLab config saved!")

        # ── Service Profile (product.md / tech.md / structure.md) ─────────────
        st.divider()

    # Profile section OUTSIDE columns — full width
    with st.expander("🧠 Service Profile", expanded=False):
        st.caption("AI-generated context used by the Code agent during investigations.")

        _profile_svc = svc.get("gitlab_service", "") or selected
        _profile_dir = Path("cache/service_profiles") / _profile_svc
        _has_profile = (_profile_dir / "_meta.json").exists()

        if _has_profile:
            try:
                import json as _json
                _meta = _json.loads((_profile_dir / "_meta.json").read_text(encoding="utf-8"))
                _gen_at = _meta.get("generated_at", "")[:19]
                _commit = _meta.get("commit_sha", "")[:8]
                st.markdown(
                    f"<div style='font-size:0.75em;color:#1e8e3e;'>✓ Built: {_gen_at} (commit: {_commit})</div>",
                    unsafe_allow_html=True,
                )
                tab_product, tab_tech, tab_structure = st.tabs(["📦 Product", "⚙️ Tech Stack", "🗂️ Structure"])
                with tab_product:
                    _fpath = _profile_dir / "product.md"
                    if _fpath.exists():
                        # Skip first line if it's a duplicate H1 title
                        _content = _fpath.read_text(encoding="utf-8").strip()
                        _lines = _content.split("\n")
                        # Remove duplicate H1 if first two non-empty lines are both H1
                        _non_empty = [l for l in _lines if l.strip()]
                        if len(_non_empty) >= 2 and _non_empty[0].startswith("# ") and _non_empty[1].startswith("# "):
                            _lines = _lines[_lines.index(_non_empty[1]):]
                        st.markdown("\n".join(_lines)[:3000])
                with tab_tech:
                    _fpath = _profile_dir / "tech.md"
                    if _fpath.exists():
                        _content = _fpath.read_text(encoding="utf-8").strip()
                        _lines = _content.split("\n")
                        _non_empty = [l for l in _lines if l.strip()]
                        if len(_non_empty) >= 2 and _non_empty[0].startswith("# ") and _non_empty[1].startswith("# "):
                            _lines = _lines[_lines.index(_non_empty[1]):]
                        st.markdown("\n".join(_lines)[:3000])
                with tab_structure:
                    _fpath = _profile_dir / "structure.md"
                    if _fpath.exists():
                        _content = _fpath.read_text(encoding="utf-8").strip()
                        _lines = _content.split("\n")
                        _non_empty = [l for l in _lines if l.strip()]
                        if len(_non_empty) >= 2 and _non_empty[0].startswith("# ") and _non_empty[1].startswith("# "):
                            _lines = _lines[_lines.index(_non_empty[1]):]
                        st.markdown("\n".join(_lines)[:3000])
            except Exception:
                pass
        else:
            st.markdown(
                "<div style='font-size:0.75em;color:#8b949e;'>No profile yet — will be built automatically on first investigation.</div>",
                unsafe_allow_html=True,
            )
            if st.button("🔄 Build Profile Now", key=f"build_profile_new_{selected}"):
                with st.spinner("Building profile from repo analysis..."):
                    try:
                        from src.pipeline.service_profiler import build_profile
                        result = build_profile(_profile_svc, force=True)
                        if result:
                            st.success("Profile built!")
                            st.rerun()
                        else:
                            st.warning("Could not build — repo not found.")
                    except Exception as e:
                        st.error(f"Build failed: {e}")

        if _has_profile:
            if st.button("🔄 Rebuild", key=f"rebuild_profile_{selected}", help="Force regenerate from latest code"):
                with st.spinner("Rebuilding profile..."):
                    try:
                        from src.pipeline.service_profiler import build_profile
                        result = build_profile(_profile_svc, force=True)
                        if result:
                            st.success("Profile rebuilt!")
                            st.rerun()
                        else:
                            st.warning("Rebuild failed.")
                    except Exception as e:
                        st.error(f"Failed: {e}")

    with col2:
        st.subheader("GCP Names")
        st.caption("OTel service names from traces. Used for log/trace filtering.")
        gcp_names = svc.get("gcp", [])

        if gcp_names:
            for i, name in enumerate(gcp_names):
                c1, c2 = st.columns([5, 1])
                c1.code(name, language=None)
                if c2.button(ICONS["delete"], key=f"del_gcp_{selected}_{i}"):
                    gcp_names.remove(name)
                    svc["gcp"] = gcp_names
                    _save_registry(reg)
                    st.rerun()
        else:
            st.info("Empty — logs use pod_name prefix match as fallback")

        with st.form(key=f"gcp_form_{selected}"):
            new_gcp = st.text_input("New GCP name", placeholder="e.g. order-service-production")
            skip_validation = st.checkbox("Skip validation (add without checking GCP logs)", value=False)
            if st.form_submit_button(f"{ICONS['add']} Validate & Add"):
                if new_gcp and new_gcp not in gcp_names:
                    if skip_validation:
                        gcp_names.append(new_gcp)
                        svc["gcp"] = gcp_names
                        _save_registry(reg)
                        st.success(f"Added: {new_gcp} (unvalidated)")
                        st.rerun()
                    else:
                        with st.spinner("Validating GCP name (checking 1h → 24h → 7d)..."):
                            valid, msg = _validate_gcp_name(new_gcp)
                        if valid:
                            gcp_names.append(new_gcp)
                            svc["gcp"] = gcp_names
                            _save_registry(reg)
                            st.success(f"Added: {new_gcp}\n\n{msg}")
                            st.rerun()
                        else:
                            st.error(f"❌ Not saved.\n\n{msg}")
                elif new_gcp in gcp_names:
                    st.warning(f"`{new_gcp}` already exists in the GCP names list.")

    st.divider()

    # Components section
    st.subheader("Components")
    st.caption("Runtime containers belonging to this service. Used for component-level log/metric isolation during investigations.")
    components = svc.get("components", {})
    if components:
        comp_names = sorted(components.keys())
        tabs = st.tabs(comp_names)
        for tab, comp_name in zip(tabs, comp_names):
            comp = components[comp_name]
            with tab:
                c1, c2, c3, c4 = st.columns([2, 2, 1, 1])
                c1.markdown(f"**Type:** `{comp.get('type', 'unknown')}`")
                c2.markdown(f"**Containers:** `{', '.join(comp.get('containers', []))}`")
                conf = comp.get('confidence', 0)
                conf_str = f"{conf:.0%}" if isinstance(conf, (int, float)) else str(conf)
                c3.markdown(f"**Confidence:** `{conf_str}`")
                if c4.button("🗑️", key=f"del_comp_{selected}_{comp_name}", help=f"Remove {comp_name}"):
                    del components[comp_name]
                    svc["components"] = components
                    _save_registry(reg)
                    st.rerun()

                # Show extra detail if available
                match_reason = comp.get("match_reason", "")
                log_count = comp.get("log_count_7d", 0)
                detail_parts = []
                if match_reason:
                    detail_parts.append(f"Match: `{match_reason}`")
                if log_count:
                    detail_parts.append(f"Logs (7d): `{log_count:,}`")
                if detail_parts:
                    st.caption(" · ".join(detail_parts))

        # Discover / add buttons
        col_k8s, col_bq = st.columns(2)
        with col_k8s:
            if st.button("🔄 Re-discover from K8s", key=f"rediscover_comp_k8s_{selected}"):
                with st.spinner("Resolving components from K8s inventory..."):
                    try:
                        from src.graph.intelligence.service_component_resolver import resolve_service_components
                        resolution = resolve_service_components(selected, namespace)
                        new_comps = {}
                        for comp in resolution.get("components", []):
                            new_comps[comp["name"]] = {
                                "type": comp.get("type", "unknown"),
                                "deployment": comp["name"],
                                "containers": comp.get("containers", [comp["name"]]),
                                "repo_url": comp.get("repo_url", ""),
                                "gitlab_service": comp.get("gitlab_service", ""),
                                "confidence": comp.get("confidence", 0.0),
                                "match_reason": comp.get("match_reason", ""),
                            }
                        if new_comps:
                            svc["components"] = new_comps
                            _save_registry(reg)
                            st.success(f"Discovered {len(new_comps)} components from K8s")
                            st.rerun()
                        else:
                            st.info("No components found via K8s inventory.")
                    except Exception as e:
                        st.error(f"K8s error: {str(e)[:120]}")
        with col_bq:
            if st.button("🔄 Re-discover from BigQuery", key=f"rediscover_comp_bq_{selected}"):
                with st.spinner("Querying BigQuery for containers (7-day window)..."):
                    try:
                        from src.pipeline.service_registry import discover_components_bq
                        result = discover_components_bq(selected, namespace)
                        new_comps = {}
                        for container in result.get("containers", []):
                            name = container["name"]
                            new_comps[name] = {
                                "type": container["type"],
                                "deployment": name,
                                "containers": [name],
                                "repo_url": "",
                                "gitlab_service": "",
                                "confidence": 0.85,
                                "match_reason": f"bq_discovery:log_count={container['log_count']}",
                                "log_count_7d": container["log_count"],
                            }
                        if new_comps:
                            svc["components"] = new_comps
                            _save_registry(reg)
                            st.success(f"Discovered {len(new_comps)} containers from BQ ({result['total_logs']:,} total logs)")
                            st.rerun()
                        else:
                            st.info(f"No containers found matching `{selected}%` in BQ.")
                    except Exception as e:
                        st.error(f"BQ error: {str(e)[:120]}")

        # Manual add component
        with st.expander("➕ Add component manually", expanded=False):
            with st.form(key=f"add_comp_form_{selected}"):
                new_comp_name = st.text_input("Container/deployment name", placeholder=f"e.g. {selected}-worker")
                new_comp_type = st.selectbox(
                    "Component type",
                    ["api", "worker_compute", "gateway", "query", "scheduler", "batch", "unknown"],
                    key=f"comp_type_{selected}",
                )
                if st.form_submit_button(f"{ICONS['add']} Add Component"):
                    if new_comp_name and new_comp_name not in components:
                        components[new_comp_name] = {
                            "type": new_comp_type,
                            "deployment": new_comp_name,
                            "containers": [new_comp_name],
                            "repo_url": "",
                            "gitlab_service": "",
                            "confidence": 0.5,
                            "match_reason": "manual",
                        }
                        svc["components"] = components
                        _save_registry(reg)
                        st.success(f"Added component: {new_comp_name}")
                        st.rerun()
                    elif new_comp_name in components:
                        st.warning(f"`{new_comp_name}` already exists.")
    else:
        st.info("No components discovered yet. Discover from K8s or BigQuery below.")

        col_k8s, col_bq = st.columns(2)
        with col_k8s:
            if st.button("🔍 Discover from K8s", key=f"discover_comp_k8s_{selected}", type="primary"):
                with st.spinner("Resolving components from K8s inventory..."):
                    try:
                        from src.graph.intelligence.service_component_resolver import resolve_service_components
                        resolution = resolve_service_components(selected, namespace)
                        new_comps = {}
                        for comp in resolution.get("components", []):
                            new_comps[comp["name"]] = {
                                "type": comp.get("type", "unknown"),
                                "deployment": comp["name"],
                                "containers": comp.get("containers", [comp["name"]]),
                                "repo_url": comp.get("repo_url", ""),
                                "gitlab_service": comp.get("gitlab_service", ""),
                                "confidence": comp.get("confidence", 0.0),
                                "match_reason": comp.get("match_reason", ""),
                            }
                        if new_comps:
                            svc["components"] = new_comps
                            _save_registry(reg)
                            st.success(f"Discovered {len(new_comps)} components!")
                            st.rerun()
                        else:
                            st.info("No components found in K8s. Try BigQuery instead.")
                    except Exception as e:
                        st.error(f"K8s error: {str(e)[:120]}. Try BigQuery instead.")
        with col_bq:
            if st.button("🔍 Discover from BigQuery", key=f"discover_comp_bq_{selected}"):
                with st.spinner("Querying BigQuery for containers (7-day window)..."):
                    try:
                        from src.pipeline.service_registry import discover_components_bq
                        result = discover_components_bq(selected, namespace)
                        new_comps = {}
                        for container in result.get("containers", []):
                            name = container["name"]
                            new_comps[name] = {
                                "type": container["type"],
                                "deployment": name,
                                "containers": [name],
                                "repo_url": "",
                                "gitlab_service": "",
                                "confidence": 0.85,
                                "match_reason": f"bq_discovery:log_count={container['log_count']}",
                                "log_count_7d": container["log_count"],
                            }
                        if new_comps:
                            svc["components"] = new_comps
                            _save_registry(reg)
                            st.success(f"Discovered {len(new_comps)} containers from BQ ({result['total_logs']:,} total logs)")
                            st.rerun()
                        else:
                            st.info(f"No containers found matching `{selected}%` in BQ.")
                    except Exception as e:
                        st.error(f"BQ error: {str(e)[:120]}")

        # Manual add even when empty
        with st.expander("➕ Add component manually", expanded=False):
            with st.form(key=f"add_comp_empty_form_{selected}"):
                new_comp_name = st.text_input("Container/deployment name", placeholder=f"e.g. {selected}-api")
                new_comp_type = st.selectbox(
                    "Component type",
                    ["api", "worker_compute", "gateway", "query", "scheduler", "batch", "unknown"],
                    key=f"comp_type_empty_{selected}",
                )
                if st.form_submit_button(f"{ICONS['add']} Add Component"):
                    if new_comp_name:
                        svc["components"] = {
                            new_comp_name: {
                                "type": new_comp_type,
                                "deployment": new_comp_name,
                                "containers": [new_comp_name],
                                "repo_url": "",
                                "gitlab_service": "",
                                "confidence": 0.5,
                                "match_reason": "manual",
                            }
                        }
                        _save_registry(reg)
                        st.success(f"Added component: {new_comp_name}")
                        st.rerun()

    st.divider()

    # Metric profile
    with st.expander("Metric Profile", expanded=False):
        profile = svc.get("observability", {}).get("metric_profile", {})
        user_added_keys = profile.get("_user_added", []) if profile else []

        if profile:
            query_keys = [k for k in profile if k.endswith("_query") and profile[k]]
            for k in query_keys:
                col_q, col_del = st.columns([6, 1])
                with col_q:
                    st.code(f"{k}: {profile[k]}", language="promql")
                with col_del:
                    # Only show delete for user-added metrics
                    if k in user_added_keys:
                        if st.button("🗑️", key=f"del_metric_{selected}_{k}", help=f"Remove {k}"):
                            del svc["observability"]["metric_profile"][k]
                            # Remove from user_added list
                            user_added_keys = [x for x in user_added_keys if x != k]
                            svc["observability"]["metric_profile"]["_user_added"] = user_added_keys
                            _save_registry(reg)
                            st.success(f"Removed: `{k}`")
                            st.rerun()
            st.caption(f"Source: {profile.get('source', 'unknown')}")
        else:
            st.caption("No metric profile yet.")

        # ── Add custom metric (validated against GMP) ─────────────────────
        st.markdown("---")
        st.markdown("**➕ Add Custom Metric**")
        st.caption("Add a metric query that was missed by auto-discovery. It will be validated against GMP before saving.")

        with st.form(key=f"add_metric_{selected}"):
            metric_category = st.selectbox(
                "Category",
                ["cpu_query", "memory_query", "restarts_query", "latency_query",
                 "error_rate_query", "consumer_active_query", "custom_business_query",
                 "queue_depth_query", "request_rate_query"],
                key=f"metric_cat_{selected}",
            )
            metric_query = st.text_area(
                "PromQL Query",
                placeholder='e.g. sum(rate(http_requests_total{namespace="production", service="my-svc"}[5m]))',
                key=f"metric_query_{selected}",
                height=80,
            )

            if st.form_submit_button("🔍 Validate & Add"):
                if not metric_query or not metric_query.strip():
                    st.warning("Please enter a PromQL query.")
                else:
                    query = metric_query.strip()
                    # Validate by running an instant query against GMP
                    with st.spinner("Validating against GMP..."):
                        valid, result_msg = _validate_metric_query(query, svc.get("namespace", ""))
                    if valid:
                        # Save to registry
                        if "observability" not in svc:
                            svc["observability"] = {}
                        if "metric_profile" not in svc["observability"]:
                            svc["observability"]["metric_profile"] = {}
                        svc["observability"]["metric_profile"][metric_category] = query
                        svc["observability"]["metric_profile"]["source"] = "gmp_validated"
                        # Track user-added keys for delete permission
                        ua = svc["observability"]["metric_profile"].get("_user_added", [])
                        if metric_category not in ua:
                            ua.append(metric_category)
                        svc["observability"]["metric_profile"]["_user_added"] = ua
                        _save_registry(reg)
                        st.success(f"✅ Validated & saved: `{metric_category}`\n\n{result_msg}")
                        st.rerun()
                    else:
                        st.error(f"❌ Query returned no data from GMP. Not saved.\n\n{result_msg}")

    st.divider()

    # ──────────────────────────────────────────────────────────────────────
    # THRESHOLDS / BASELINES
    # ──────────────────────────────────────────────────────────────────────
    st.subheader(f"{ICONS.get('chart', '📊')} Thresholds & Baselines")
    st.caption("Used by the T0 detector to identify anomalies. Auto-calculated from 7-day Prometheus data, editable below.")

    thresholds = svc.get("thresholds", {})
    baselines = svc.get("baselines", {})

    if baselines or thresholds:
        col_b, col_t = st.columns(2)

        with col_b:
            st.markdown("**Baselines** (7-day p95/max/min)")
            if baselines:
                baseline_items = {k: v for k, v in baselines.items() if isinstance(v, (int, float))}
                for key, val in sorted(baseline_items.items()):
                    st.text(f"  {key}: {val:,.1f}" if isinstance(val, float) else f"  {key}: {val}")
            else:
                st.caption("No baseline data yet.")

        with col_t:
            st.markdown("**Thresholds** (spike/warning triggers)")
            if thresholds:
                for key, val in sorted(thresholds.items()):
                    st.text(f"  {key}: {val:,.1f}" if isinstance(val, float) else f"  {key}: {val}")
            else:
                st.caption("No thresholds calculated yet.")

        # Edit thresholds
        with st.expander(f"{ICONS.get('edit', '✏️')} Edit Thresholds", expanded=False):
            with st.form(key=f"threshold_form_{selected}"):
                st.caption("Edit threshold values. Leave empty to keep current value.")
                edited_thresholds = {}
                threshold_cols = st.columns(2)
                threshold_keys = sorted(thresholds.keys()) if thresholds else []

                for i, key in enumerate(threshold_keys):
                    with threshold_cols[i % 2]:
                        new_val = st.text_input(
                            key,
                            value=str(thresholds[key]),
                            key=f"thresh_{selected}_{key}",
                        )
                        try:
                            edited_thresholds[key] = float(new_val)
                        except ValueError:
                            edited_thresholds[key] = thresholds[key]

                # Allow adding new threshold
                new_key = st.text_input("New threshold key", placeholder="e.g. latency_spike")
                new_value = st.text_input("New threshold value", placeholder="e.g. 500.0")

                if st.form_submit_button(f"{ICONS['save']} Save Thresholds"):
                    svc["thresholds"] = edited_thresholds
                    if new_key and new_value:
                        try:
                            svc["thresholds"][new_key] = float(new_value)
                        except ValueError:
                            pass
                    _save_registry(reg)
                    st.success("Thresholds saved!")
                    st.rerun()

        # Recalculate button
        if st.button(f"{ICONS.get('refresh', '🔄')} Recalculate from Prometheus", key=f"recalc_{selected}"):
            with st.spinner("Querying 7-day Prometheus baselines..."):
                try:
                    from src.incidents.threshold_calculator import calculate_service_baselines, calculate_thresholds
                    new_baselines = calculate_service_baselines(selected, namespace=namespace)
                    if new_baselines and len(new_baselines) > 4:
                        result = calculate_thresholds(new_baselines)
                        if result.get("thresholds"):
                            svc["baselines"] = {k: v for k, v in new_baselines.items() if k not in ("service", "namespace", "days", "calculated_at")}
                            svc["thresholds"] = result["thresholds"]
                            svc["_threshold_source"] = f"recalculated at {new_baselines.get('calculated_at', 'now')}"
                            _save_registry(reg)
                            st.success(f"Baselines recalculated from {new_baselines.get('days', 7)}-day window!")
                            st.rerun()
                        else:
                            st.warning("Threshold calculation returned empty. Check GMP connectivity.")
                    else:
                        st.warning("Insufficient Prometheus data for this service.")
                except Exception as e:
                    st.error(f"Recalculation failed: {str(e)[:120]}")
    else:
        st.info("No thresholds configured. Click below to compute from Prometheus.")
        if st.button(f"{ICONS.get('refresh', '🔄')} Calculate Baselines from Prometheus", key=f"calc_new_{selected}"):
            with st.spinner("Querying Prometheus..."):
                try:
                    from src.incidents.threshold_calculator import calculate_service_baselines, calculate_thresholds
                    new_baselines = calculate_service_baselines(selected, namespace=namespace)
                    if new_baselines and len(new_baselines) > 4:
                        result = calculate_thresholds(new_baselines)
                        if result.get("thresholds"):
                            svc["baselines"] = {k: v for k, v in new_baselines.items() if k not in ("service", "namespace", "days", "calculated_at")}
                            svc["thresholds"] = result["thresholds"]
                            _save_registry(reg)
                            st.success("Baselines calculated and saved!")
                            st.rerun()
                    else:
                        st.warning("No Prometheus data found for this service.")
                except Exception as e:
                    st.error(f"Error: {str(e)[:120]}")

    st.divider()

    # ──────────────────────────────────────────────────────────────────────
    # DEPENDENCY GRAPH
    # ──────────────────────────────────────────────────────────────────────
    st.subheader(f"{ICONS.get('graph', '🔗')} Dependencies")
    st.caption("Upstream services this service calls (if they fail, this service fails). Used by the dependency pivot for root-cause analysis.")

    dependencies = svc.get("dependencies", {})

    if dependencies:
        up_col, down_col = st.columns(2)

        with up_col:
            st.markdown("**Upstream** (services this calls)")
            upstream = dependencies.get("upstream", [])
            if upstream:
                for dep in upstream:
                    conf_label = f" ({dep.get('confidence', 0):.0%})" if dep.get("confidence") else ""
                    endpoints = dep.get("endpoints", [])
                    ep_str = f" · `{endpoints[0]}`" if endpoints else ""
                    st.markdown(f"  → **{dep['service']}** `{dep.get('call_type', '')}`{conf_label}{ep_str}")
            else:
                st.caption("No upstream dependencies known.")

        with down_col:
            st.markdown("**Downstream** (services that call this)")
            downstream = dependencies.get("downstream", [])
            if downstream:
                for dep in downstream:
                    endpoints = dep.get("endpoints", [])
                    ep_str = f" · `{endpoints[0]}`" if endpoints else ""
                    st.markdown(f"  ← **{dep['service']}** `{dep.get('call_type', '')}`{ep_str}")
            else:
                st.caption("No downstream callers known.")

        # Edit dependencies
        with st.expander(f"{ICONS.get('edit', '✏️')} Edit Dependencies", expanded=False):
            with st.form(key=f"dep_form_{selected}"):
                st.markdown("**Add upstream dependency**")
                new_dep_svc = st.text_input("Target service name", placeholder="e.g. catalog-api.staging")
                new_dep_type = st.selectbox("Call type", ["http", "grpc", "kafka", "rabbitmq", "redis", "postgres", "pubsub", "websocket", "tcp", "unknown"], key=f"dep_type_{selected}")
                new_dep_endpoint = st.text_input("Endpoint (optional)", placeholder="e.g. /api/v1/plans")
                skip_dep_validation = st.checkbox("Skip BQ validation (add without trace check)", value=False, key=f"skip_dep_{selected}")

                if st.form_submit_button(f"{ICONS['add']} Validate & Add"):
                    if new_dep_svc:
                        upstream = dependencies.get("upstream", [])
                        # Check if already exists
                        if any(d["service"] == new_dep_svc for d in upstream):
                            st.warning(f"{new_dep_svc} already in upstream list.")
                        elif skip_dep_validation:
                            upstream.append({
                                "service": new_dep_svc,
                                "call_type": new_dep_type,
                                "endpoints": [new_dep_endpoint] if new_dep_endpoint else [],
                                "confidence": 0.5,
                                "source": "manual",
                            })
                            dependencies["upstream"] = upstream
                            svc["dependencies"] = dependencies
                            _save_registry(reg)
                            st.success(f"Added dependency: {selected} → {new_dep_svc} (unvalidated)")
                            st.rerun()
                        else:
                            with st.spinner("Validating dependency via BigQuery traces (7-day window)..."):
                                valid, msg, metadata = _validate_dependency_bq(selected, new_dep_svc, namespace)
                            if valid:
                                # Use auto-detected values from BQ
                                dep_call_type = metadata.get("call_type", new_dep_type)
                                dep_endpoints = metadata.get("endpoints", [new_dep_endpoint] if new_dep_endpoint else [])
                                dep_confidence = 0.90 if metadata.get("observations", 0) >= 50 else 0.70
                                upstream.append({
                                    "service": new_dep_svc,
                                    "call_type": dep_call_type,
                                    "endpoints": dep_endpoints[:5],
                                    "confidence": dep_confidence,
                                    "observations": metadata.get("observations", 0),
                                    "source": "bigquery_validated",
                                    "sample_trace_id": metadata.get("sample_trace_id", ""),
                                })
                                dependencies["upstream"] = upstream
                                svc["dependencies"] = dependencies
                                _save_registry(reg)
                                st.success(f"Added dependency: {selected} → {new_dep_svc}\n\n{msg}")
                                st.rerun()
                            else:
                                st.error(f"❌ Not saved.\n\n{msg}\n\n💡 Check the **Skip BQ validation** box to add without trace evidence.")

            # Remove dependency buttons
            upstream = dependencies.get("upstream", [])
            if upstream:
                st.markdown("**Remove upstream dependency:**")
                for i, dep in enumerate(upstream):
                    col_name, col_del = st.columns([5, 1])
                    col_name.text(f"  {dep['service']} ({dep.get('call_type', '')})")
                    if col_del.button(ICONS.get("delete", "🗑"), key=f"del_dep_{selected}_{i}"):
                        upstream.pop(i)
                        dependencies["upstream"] = upstream
                        svc["dependencies"] = dependencies
                        _save_registry(reg)
                        st.rerun()

        # Refresh from traces button
        if st.button(f"{ICONS.get('refresh', '🔄')} Discover from GCP traces", key=f"refresh_deps_{selected}"):
            with st.spinner("Querying GCP Cloud Trace for service dependencies (last 7 days)..."):
                try:
                    from src.integrations.knowledge_graph.bootstrap.bootstrap_dependency_graph import bootstrap_dependency_graph
                    result = bootstrap_dependency_graph(
                        days=7,
                        namespace=namespace,
                        limit=2000,
                        workers=5,
                    )
                    # Reload registry to pick up synced edges
                    reg = _load_registry()
                    services = reg.get(namespace, {}).get("services", {})
                    svc = services.get(selected, {})
                    new_deps = svc.get("dependencies", {})
                    if new_deps:
                        st.success(
                            f"Discovered {result.get('edges_learned', 0)} edges from "
                            f"{result.get('traces_used', 0)} traces. "
                            f"{len(new_deps.get('upstream', []))} upstream for {selected}."
                        )
                        st.rerun()
                    else:
                        st.info(
                            f"Bootstrap found {result.get('edges_learned', 0)} edges total, "
                            f"but none for {selected}. Try a wider time window."
                        )
                except Exception as e:
                    st.error(f"Trace discovery failed: {str(e)[:150]}")
    else:
        st.info("No dependency data yet. Click below to discover from GCP traces, or add manually.")
        
        col_discover, col_spacer = st.columns([2, 3])
        with col_discover:
            discover_clicked = st.button(
                "🔄 Discover from GCP traces (7 days)",
                key=f"discover_deps_{selected}",
                type="primary",
            )
        
        if discover_clicked:
            with st.spinner("Querying GCP Cloud Trace for service dependencies..."):
                try:
                    from src.integrations.knowledge_graph.bootstrap.bootstrap_dependency_graph import bootstrap_dependency_graph
                    result = bootstrap_dependency_graph(
                        days=7,
                        namespace=namespace,
                        limit=2000,
                        workers=5,
                    )
                    # Reload
                    reg = _load_registry()
                    services = reg.get(namespace, {}).get("services", {})
                    svc = services.get(selected, {})
                    new_deps = svc.get("dependencies", {})
                    if new_deps:
                        st.success(f"Found {len(new_deps.get('upstream', []))} upstream dependencies!")
                        st.rerun()
                    else:
                        st.info(f"No edges found for {selected}. {result.get('edges_learned', 0)} edges discovered for other services.")
                except Exception as e:
                    st.error(f"Error: {str(e)[:120]}")

        with st.expander(f"{ICONS.get('edit', '✏️')} Add dependency manually", expanded=False):
            with st.form(key=f"dep_new_form_{selected}"):
                new_dep_svc = st.text_input("Target service", placeholder="e.g. catalog-api.staging")
                new_dep_type = st.selectbox("Call type", ["http", "grpc", "kafka", "rabbitmq", "redis", "postgres", "pubsub", "websocket", "tcp", "unknown"], key=f"dep_new_type_{selected}")
                new_dep_endpoint = st.text_input("Endpoint", placeholder="e.g. /api/v1/resource")
                skip_dep_new_validation = st.checkbox("Skip BQ validation (add without trace check)", value=False, key=f"skip_dep_new_{selected}")
                if st.form_submit_button(f"{ICONS['add']} Validate & Add"):
                    if new_dep_svc:
                        if skip_dep_new_validation:
                            dependencies = {
                                "upstream": [{
                                    "service": new_dep_svc,
                                    "call_type": new_dep_type,
                                    "endpoints": [new_dep_endpoint] if new_dep_endpoint else [],
                                    "confidence": 0.5,
                                    "source": "manual",
                                }],
                                "downstream": [],
                            }
                            svc["dependencies"] = dependencies
                            _save_registry(reg)
                            st.success(f"Added: {selected} → {new_dep_svc} (unvalidated)")
                            st.rerun()
                        else:
                            with st.spinner("Validating dependency via BigQuery traces (7-day window)..."):
                                valid, msg, metadata = _validate_dependency_bq(selected, new_dep_svc, namespace)
                            if valid:
                                dep_call_type = metadata.get("call_type", new_dep_type)
                                dep_endpoints = metadata.get("endpoints", [new_dep_endpoint] if new_dep_endpoint else [])
                                dep_confidence = 0.90 if metadata.get("observations", 0) >= 50 else 0.70
                                dependencies = {
                                    "upstream": [{
                                        "service": new_dep_svc,
                                        "call_type": dep_call_type,
                                        "endpoints": dep_endpoints[:5],
                                        "confidence": dep_confidence,
                                        "observations": metadata.get("observations", 0),
                                        "source": "bigquery_validated",
                                        "sample_trace_id": metadata.get("sample_trace_id", ""),
                                    }],
                                    "downstream": [],
                                }
                                svc["dependencies"] = dependencies
                                _save_registry(reg)
                                st.success(f"Added: {selected} → {new_dep_svc}\n\n{msg}")
                                st.rerun()
                            else:
                                st.error(f"❌ Not saved.\n\n{msg}\n\n💡 Check the **Skip BQ validation** box to add without trace evidence.")

    st.divider()

    # Raw JSON
    with st.expander("Raw JSON", expanded=False):
        st.json(svc)
