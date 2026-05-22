"""
DevOps Health Dashboard — Python Flask Backend
Features:
  - /api/check           : proxy health check to a service URL
  - /api/check/bulk      : check many URLs at once
  - /api/k8s/pods        : fetch pod list from a K8s cluster (API key via IBM Secrets Manager)
  - /api/secrets/test    : test IBM Secrets Manager connection
"""

import os
import json
import time
import logging
import threading
from datetime import datetime, timezone

import requests
from flask import Flask, request, jsonify
from flask_cors import CORS

# ── optional kubernetes client ──
try:
    from kubernetes import client as k8s_client, config as k8s_config
    K8S_AVAILABLE = True
except ImportError:
    K8S_AVAILABLE = False
    logging.warning("kubernetes package not installed — K8s features disabled")

# ── optional IBM SDK ──
try:
    import ibm_platform_services  # noqa: F401 (imported for version check)
    IBM_SDK_AVAILABLE = True
except ImportError:
    IBM_SDK_AVAILABLE = False
    logging.warning("ibm-platform-services not installed — IBM SM features limited")

# ─────────────────────────────────────────────
app = Flask(__name__)
CORS(app)  # allow the HTML file (any origin) to call us

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)

# Default request timeout (seconds)
CHECK_TIMEOUT = int(os.environ.get("CHECK_TIMEOUT", "8"))


# ═══════════════════════════════════════════════════
# UTILITY — parse service health JSON
# ═══════════════════════════════════════════════════
def parse_health_response(body: dict) -> dict:
    """
    Tries common keys returned by Spring Boot Actuator, custom /health, or /status.
    Expected JSON format (any subset is fine):
        {"service-name": "my-api", "version": "1.2.3", "status": "UP"}
    or  {"name": "my-api", "version": "v1.2.3", "health": "ok"}
    """
    status_raw = (
        body.get("status") or body.get("health") or body.get("state") or ""
    ).lower()

    healthy_values = {"up", "ok", "healthy", "running", "green", "200"}
    degraded_values = {"degraded", "warn", "warning", "partial"}

    if status_raw in healthy_values:
        status = "healthy"
    elif status_raw in degraded_values:
        status = "degraded"
    elif status_raw:
        status = "unhealthy"
    else:
        # If there's no explicit status key, treat HTTP 200 as healthy
        status = "healthy"

    service_name = (
        body.get("service-name")
        or body.get("service_name")
        or body.get("name")
        or body.get("app")
        or body.get("application")
    )

    version = (
        body.get("version")
        or body.get("app_version")
        or body.get("build_version")
        or body.get("buildVersion")
        or (body.get("build", {}) or {}).get("version")
    )

    return {
        "status": status,
        "service_name": service_name,
        "version": version,
        "raw": body,
    }


# ═══════════════════════════════════════════════════
# ROUTE — single health check
# ═══════════════════════════════════════════════════
@app.route("/api/check", methods=["POST"])
def check_service():
    """
    POST body: {"url": "https://..."}
    Returns: {status, service_name, version, response_ms, raw, error?}
    """
    data = request.get_json(force=True, silent=True) or {}
    url = (data.get("url") or "").strip()

    if not url:
        return jsonify({"error": "url is required"}), 400

    start = time.perf_counter()
    try:
        resp = requests.get(
            url,
            timeout=CHECK_TIMEOUT,
            headers={"Accept": "application/json"},
            verify=False,  # set to True in prod / supply CA bundle
        )
        elapsed_ms = int((time.perf_counter() - start) * 1000)

        if resp.status_code >= 500:
            return jsonify(
                {
                    "status": "unhealthy",
                    "service_name": None,
                    "version": None,
                    "response_ms": elapsed_ms,
                    "http_code": resp.status_code,
                    "raw": {},
                }
            )

        try:
            body = resp.json()
        except Exception:
            body = {}

        result = parse_health_response(body)
        result["response_ms"] = elapsed_ms
        result["http_code"] = resp.status_code

        # treat 4xx as degraded unless body says otherwise
        if resp.status_code >= 400 and result["status"] == "healthy":
            result["status"] = "degraded"

        return jsonify(result)

    except requests.exceptions.ConnectionError:
        return jsonify(
            {
                "status": "unhealthy",
                "service_name": None,
                "version": None,
                "response_ms": int((time.perf_counter() - start) * 1000),
                "error": "Connection refused",
                "raw": {},
            }
        )
    except requests.exceptions.Timeout:
        return jsonify(
            {
                "status": "unhealthy",
                "service_name": None,
                "version": None,
                "response_ms": int((time.perf_counter() - start) * 1000),
                "error": f"Timeout after {CHECK_TIMEOUT}s",
                "raw": {},
            }
        )
    except Exception as exc:
        log.exception("Unexpected error checking %s", url)
        return jsonify(
            {
                "status": "unhealthy",
                "service_name": None,
                "version": None,
                "response_ms": int((time.perf_counter() - start) * 1000),
                "error": str(exc),
                "raw": {},
            }
        )


# ═══════════════════════════════════════════════════
# ROUTE — bulk health check
# ═══════════════════════════════════════════════════
@app.route("/api/check/bulk", methods=["POST"])
def check_bulk():
    """
    POST body: {"services": [{"id":"...", "url":"..."}, ...]}
    Returns:   {"results": [{"id":"...", ...check_result...}]}
    Uses a thread pool so all checks run in parallel.
    """
    data = request.get_json(force=True, silent=True) or {}
    services = data.get("services", [])
    if not services:
        return jsonify({"results": []})

    results = [None] * len(services)

    def _check(idx, svc):
        url = svc.get("url", "")
        start = time.perf_counter()
        try:
            resp = requests.get(url, timeout=CHECK_TIMEOUT, verify=False)
            elapsed_ms = int((time.perf_counter() - start) * 1000)
            try:
                body = resp.json()
            except Exception:
                body = {}
            result = parse_health_response(body)
            result.update({"id": svc["id"], "response_ms": elapsed_ms, "http_code": resp.status_code})
        except Exception as exc:
            result = {
                "id": svc["id"],
                "status": "unhealthy",
                "service_name": None,
                "version": None,
                "response_ms": int((time.perf_counter() - start) * 1000),
                "error": str(exc),
                "raw": {},
            }
        results[idx] = result

    threads = [threading.Thread(target=_check, args=(i, s)) for i, s in enumerate(services)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=CHECK_TIMEOUT + 2)

    return jsonify({"results": [r for r in results if r]})


# ═══════════════════════════════════════════════════
# IBM SECRETS MANAGER — fetch a secret value
# ═══════════════════════════════════════════════════
def get_iam_token(iam_api_key: str) -> str:
    """Exchange IBM Cloud IAM API key for a bearer token."""
    resp = requests.post(
        "https://iam.cloud.ibm.com/identity/token",
        data={
            "grant_type": "urn:ibm:params:oauth:grant-type:apikey",
            "apikey": iam_api_key,
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=15,
    )
    resp.raise_for_status()
    return resp.json()["access_token"]


def fetch_secret_from_sm(sm_url: str, iam_api_key: str, secret_name: str, group: str = "") -> str:
    """
    Fetches a secret value from IBM Secrets Manager by name.
    Uses the v2 API: GET /api/v2/secrets?search=<name>
    """
    token = get_iam_token(iam_api_key)
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }
    sm_url = sm_url.rstrip("/")

    # search by name
    params = {"search": secret_name, "limit": 5}
    if group:
        params["groups"] = group

    resp = requests.get(f"{sm_url}/api/v2/secrets", headers=headers, params=params, timeout=15)
    resp.raise_for_status()
    secrets = resp.json().get("secrets", [])

    if not secrets:
        raise ValueError(f"Secret '{secret_name}' not found in Secrets Manager")

    # match exact name
    matched = next((s for s in secrets if s.get("name") == secret_name), secrets[0])
    secret_id = matched["id"]

    # fetch the actual secret value
    val_resp = requests.get(f"{sm_url}/api/v2/secrets/{secret_id}/versions/current", headers=headers, timeout=15)
    val_resp.raise_for_status()
    secret_data = val_resp.json().get("secret_data", {})

    # Arbitrary secrets store key/value or a plain payload
    return (
        secret_data.get("payload")
        or secret_data.get("api_key")
        or secret_data.get("value")
        or json.dumps(secret_data)
    )


# ═══════════════════════════════════════════════════
# ROUTE — test Secrets Manager connection
# ═══════════════════════════════════════════════════
@app.route("/api/secrets/test", methods=["POST"])
def test_secrets_manager():
    data = request.get_json(force=True, silent=True) or {}
    sm_url = (data.get("url") or "").strip()
    iam_key = (data.get("iamKey") or "").strip()

    if not sm_url or not iam_key:
        return jsonify({"ok": False, "error": "sm_url and iamKey are required"})

    try:
        token = get_iam_token(iam_key)
        sm_url_clean = sm_url.rstrip("/")
        resp = requests.get(
            f"{sm_url_clean}/api/v2/secrets?limit=1",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=15,
        )
        resp.raise_for_status()
        total = resp.json().get("total_count", "?")
        return jsonify({"ok": True, "message": f"Connected — {total} secret(s) in instance"})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)})


# ═══════════════════════════════════════════════════
# ROUTE — Kubernetes pod list
# ═══════════════════════════════════════════════════
@app.route("/api/k8s/pods", methods=["POST"])
def k8s_pods():
    """
    POST body:
    {
      "cluster": {
        "name": "prod-us-south",
        "apiUrl": "https://...:6443",
        "secretName": "k8s-prod-apikey",
        "namespace": "default"
      },
      "sm": {           <— optional; override config
        "url": "https://...",
        "iamKey": "...",
        "group": ""
      }
    }
    The API key is fetched from IBM Secrets Manager using secretName.
    The sm config can also be read from env vars:
        SM_URL, SM_IAM_KEY, SM_GROUP
    """
    if not K8S_AVAILABLE:
        return jsonify({"error": "kubernetes Python package not installed on server. Run: pip install kubernetes"}), 501

    data = request.get_json(force=True, silent=True) or {}
    cluster = data.get("cluster", {})
    sm_override = data.get("sm", {})

    api_url     = (cluster.get("apiUrl") or "").strip()
    secret_name = (cluster.get("secretName") or "").strip()
    namespace   = (cluster.get("namespace") or "").strip() or None  # None = all namespaces

    sm_url  = sm_override.get("url")  or os.environ.get("SM_URL", "")
    iam_key = sm_override.get("iamKey") or os.environ.get("SM_IAM_KEY", "")
    sm_group = sm_override.get("group") or os.environ.get("SM_GROUP", "")

    if not api_url or not secret_name:
        return jsonify({"error": "cluster.apiUrl and cluster.secretName are required"}), 400

    if not sm_url or not iam_key:
        return jsonify({"error": "IBM Secrets Manager URL and IAM key must be configured (Settings page or SM_URL / SM_IAM_KEY env vars)"}), 400

    # 1. Fetch API key from Secrets Manager
    try:
        k8s_api_key = fetch_secret_from_sm(sm_url, iam_key, secret_name, sm_group)
    except Exception as exc:
        return jsonify({"error": f"Failed to fetch secret from Secrets Manager: {exc}"}), 500

    # 2. Configure k8s client
    try:
        configuration = k8s_client.Configuration()
        configuration.host = api_url
        configuration.api_key = {"authorization": k8s_api_key}
        configuration.api_key_prefix = {"authorization": "Bearer"}
        configuration.verify_ssl = False  # set True in prod with CA cert

        with k8s_client.ApiClient(configuration) as api_client:
            v1 = k8s_client.CoreV1Api(api_client)
            if namespace:
                pod_list = v1.list_namespaced_pod(namespace)
            else:
                pod_list = v1.list_pod_for_all_namespaces()

        pods = []
        now = datetime.now(timezone.utc)
        for pod in pod_list.items:
            phase = pod.status.phase or "Unknown"

            # detect ContainerStatusUnknown
            container_statuses = pod.status.container_statuses or []
            cs_unknown = any(
                cs.state and cs.state.waiting and
                (cs.state.waiting.reason or "") in ("ContainerStatusUnknown", "CreateContainerError", "CrashLoopBackOff")
                for cs in container_statuses
            )
            if cs_unknown:
                phase = "ContainerStatusUnknown"

            restarts = sum(cs.restart_count for cs in container_statuses if cs.restart_count)

            # age
            created = pod.metadata.creation_timestamp
            if created:
                delta = now - created
                days = delta.days
                hours = delta.seconds // 3600
                age = f"{days}d" if days > 0 else f"{hours}h"
            else:
                age = "?"

            pods.append(
                {
                    "name": pod.metadata.name,
                    "namespace": pod.metadata.namespace,
                    "status": phase,
                    "restarts": restarts,
                    "node": pod.spec.node_name or "?",
                    "age": age,
                    "labels": dict(pod.metadata.labels or {}),
                }
            )

        return jsonify({"pods": pods, "total": len(pods)})

    except Exception as exc:
        log.exception("K8s error for cluster %s", api_url)
        return jsonify({"error": str(exc)}), 500


# ═══════════════════════════════════════════════════
# ROUTE — health check for the backend itself
# ═══════════════════════════════════════════════════
@app.route("/health", methods=["GET"])
def self_health():
    return jsonify({
        "service-name": "devops-dashboard-backend",
        "version": "1.0.0",
        "status": "UP",
        "k8s_client": K8S_AVAILABLE,
        "ibm_sdk": IBM_SDK_AVAILABLE,
    })


@app.route("/", methods=["GET"])
def index():
    return jsonify({"message": "DevOps Health Dashboard API", "docs": "/health"})


# ═══════════════════════════════════════════════════
if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    debug = os.environ.get("FLASK_DEBUG", "false").lower() == "true"
    log.info("Starting DevOps Dashboard backend on port %d", port)
    app.run(host="0.0.0.0", port=port, debug=debug)
