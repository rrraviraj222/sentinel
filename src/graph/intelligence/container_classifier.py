"""
Container Classifier
======================
Classifies pod containers as app / sidecar / proxy / telemetry / unknown.
Uses deterministic signals first, LLM only as fallback.
"""

from src.common.logger import get_logger

logger = get_logger()

# ── Deterministic signal tables ──────────────────────────────────────────────

_PROXY_NAMES = frozenset({"istio-proxy", "linkerd-proxy", "envoy", "nginx-proxy", "ambassador"})
_TELEMETRY_NAMES = frozenset({"otel-collector", "opentelemetry-collector", "datadog-agent", "newrelic-agent", "elastic-agent"})
_SIDECAR_NAMES = frozenset({"vault-agent", "fluent-bit", "fluentd", "filebeat", "logstash", "cloud-sql-proxy", "cloudsql-proxy"})

_PROXY_IMAGES = ("istio/proxyv2", "envoyproxy/envoy", "linkerd/proxy", "nginx")
_TELEMETRY_IMAGES = ("otel/opentelemetry-collector", "datadog/agent", "newrelic/", "elastic/")
_SIDECAR_IMAGES = ("vault:", "fluent/fluent-bit", "fluent/fluentd", "elastic/filebeat", "gcr.io/cloudsql-docker")

_APP_PROBE_PATHS = ("/health", "/healthz", "/ready", "/readyz", "/ping", "/actuator/health", "/livez")
_PROXY_PORTS = frozenset({15090, 15021, 15020, 4317, 4318})  # istio, otel


def classify_containers(containers: list[dict]) -> list[dict]:
    """
    Classify a list of container specs.

    Each input dict should have:
      name, image, ports (list of int), env (dict), resources (dict),
      liveness_probe_path (str), readiness_probe_path (str)

    Returns list of:
      {container_name, container_role, confidence, reason}
    """
    results = []
    for c in containers:
        result = _classify_one(c)
        logger.debug(f"[K8S CONTAINER CLASSIFIED] {result['container_name']} → {result['container_role']} ({result['confidence']:.2f}) reason={result['reason']}")
        results.append(result)
    return results


def _classify_one(c: dict) -> dict:
    name = c.get("name", "").lower()
    image = (c.get("image") or "").lower()
    ports = set(c.get("ports") or [])
    liveness = (c.get("liveness_probe_path") or "").lower()
    readiness = (c.get("readiness_probe_path") or "").lower()
    resources = c.get("resources") or {}

    # ── Proxy ──
    if name in _PROXY_NAMES or any(img in image for img in _PROXY_IMAGES):
        return _result(c["name"], "proxy", 0.95, "name/image match proxy")

    if ports & _PROXY_PORTS:
        return _result(c["name"], "proxy", 0.80, "proxy port detected")

    # ── Telemetry ──
    if name in _TELEMETRY_NAMES or any(img in image for img in _TELEMETRY_IMAGES):
        return _result(c["name"], "telemetry", 0.95, "name/image match telemetry")

    # ── Sidecar ──
    if name in _SIDECAR_NAMES or any(img in image for img in _SIDECAR_IMAGES):
        return _result(c["name"], "sidecar", 0.95, "name/image match sidecar")

    # ── App signals ──
    probe_path = liveness or readiness
    if probe_path and any(probe_path.startswith(p) for p in _APP_PROBE_PATHS):
        return _result(c["name"], "app", 0.90, f"app probe path: {probe_path}")

    # Resource profile: sidecars typically have very low CPU/memory limits
    cpu_limit = _parse_cpu(resources.get("limits", {}).get("cpu", ""))
    if cpu_limit and cpu_limit < 0.1:
        return _result(c["name"], "sidecar", 0.70, f"low cpu limit: {cpu_limit}")

    # ── LLM fallback for ambiguous cases ──
    llm_result = _llm_classify(c)
    if llm_result and llm_result["confidence"] >= 0.70:
        logger.debug(f"[K8S CONTAINER LLM FALLBACK] {c['name']} → {llm_result['container_role']} ({llm_result['confidence']:.2f})")
        return llm_result

    # ── Unknown — include but mark ──
    logger.debug(f"[K8S UNKNOWN CONTAINER INCLUDED] {c['name']} — insufficient signals")
    return _result(c["name"], "unknown", 0.40, "no deterministic signal matched")


def _llm_classify(c: dict) -> dict | None:
    """Use LLM to classify ambiguous container. Returns None on failure."""
    try:
        from src.core.llm import get_chat_llm
        from langchain_core.prompts import ChatPromptTemplate

        prompt = ChatPromptTemplate.from_messages([
            ("system", """Classify this Kubernetes container as one of: app, sidecar, proxy, telemetry, unknown.

Rules:
- app: the main application container (serves business logic, has health probes on app ports)
- proxy: network proxy/service mesh (istio, envoy, linkerd, nginx)
- telemetry: observability agent (otel, datadog, newrelic, elastic)
- sidecar: helper container (vault, log shipper, cloud-sql-proxy)
- unknown: cannot determine

Respond with exactly two lines:
role: <role>
confidence: <0.0-1.0>"""),
            ("human", "name={name}\nimage={image}\nports={ports}"),
        ])

        llm = get_chat_llm()
        response = (prompt | llm).invoke({
            "name": c.get("name", ""),
            "image": c.get("image", ""),
            "ports": str(c.get("ports", [])),
        })
        text = response.content if hasattr(response, "content") else str(response)
        return _parse_llm_response(c["name"], text)
    except Exception:
        return None


def _parse_llm_response(name: str, text: str) -> dict | None:
    role = ""
    confidence = 0.0
    valid_roles = {"app", "sidecar", "proxy", "telemetry", "unknown"}

    for line in text.lower().strip().split("\n"):
        line = line.strip()
        if line.startswith("role:"):
            role = line.replace("role:", "").strip()
        elif line.startswith("confidence:"):
            try:
                confidence = float(line.replace("confidence:", "").strip())
            except ValueError:
                pass

    if role in valid_roles:
        return _result(name, role, confidence, "llm_classification")
    return None


def _result(name: str, role: str, confidence: float, reason: str) -> dict:
    return {
        "container_name": name,
        "container_role": role,
        "confidence": confidence,
        "reason": reason,
    }


def _parse_cpu(cpu_str: str) -> float | None:
    """Parse CPU string to cores. '100m' → 0.1, '1' → 1.0"""
    if not cpu_str:
        return None
    try:
        if cpu_str.endswith("m"):
            return int(cpu_str[:-1]) / 1000
        return float(cpu_str)
    except ValueError:
        return None
