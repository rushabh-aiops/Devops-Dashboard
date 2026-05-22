# DevOps Health Dashboard

A production-grade health monitoring dashboard for 50+ microservices across 20+ regions, with Kubernetes pod monitoring via IBM Cloud Secrets Manager.

---

## Stack

| Layer     | Technology                        |
|-----------|-----------------------------------|
| Frontend  | Plain HTML + Vanilla JS (no build)|
| Backend   | Python 3.10+ · Flask              |
| Secrets   | IBM Cloud Secrets Manager (v2 API)|
| K8s       | `kubernetes` Python client        |

---

## Quick Start

### 1. Install Python dependencies

```bash
pip install -r requirements.txt
```

### 2. Start the backend

```bash
python app.py
# or with gunicorn for production:
pip install gunicorn
gunicorn -w 4 -b 0.0.0.0:5000 app:app
```

### 3. Open the dashboard

Open `index.html` directly in your browser (double-click or `file://`) — or serve it from any static host.

The frontend talks to `http://localhost:5000` by default. Change this in **Settings → Backend API URL**.

---

## Configuration

### IBM Cloud Secrets Manager

1. Go to **Settings & Secrets** in the dashboard.
2. Enter your Secrets Manager instance URL:
   `https://<instance-id>.<region>.secrets-manager.appdomain.cloud`
3. Enter your IBM Cloud IAM API key (used only to authenticate — never stored in code).
4. Click **Test Connection** to verify.

Alternatively, set environment variables before starting the backend:

```bash
export SM_URL="https://<instance-id>.<region>.secrets-manager.appdomain.cloud"
export SM_IAM_KEY="your-ibm-cloud-iam-api-key"
export SM_GROUP="kubernetes-credentials"   # optional secret group name
python app.py
```

### Adding a Kubernetes Cluster

1. Go to **Settings & Secrets → Kubernetes Clusters → Add Cluster**.
2. Enter:
   - **Cluster API URL**: e.g. `https://c1.us-south.containers.cloud.ibm.com:30000`
   - **Secret Name**: the name of the secret in IBM Secrets Manager that holds the cluster API key (bearer token)
   - **Namespace**: leave blank to monitor all namespaces
3. Go to **Cluster Health** and click **Refresh Pods**.

The backend fetches the API key from Secrets Manager at runtime — it is never stored in the dashboard or in code.

---

## Adding Services

### Single service (UI)
Click **+ Add Service** from any page.

### Bulk import (UI)
Go to **Manage Services → Bulk Import** and paste a JSON array:

```json
[
  {"name": "auth-service",    "region": "us-south", "url": "https://auth.us.example.com/health"},
  {"name": "auth-service",    "region": "eu-de",    "url": "https://auth.eu.example.com/health"},
  {"name": "order-service",   "region": "us-south", "url": "https://orders.us.example.com/health"}
]
```

---

## Expected Health Endpoint Response

The dashboard understands any of these common JSON shapes:

```json
{ "service-name": "auth-service", "version": "v2.3.1", "status": "UP" }
```
```json
{ "name": "auth-service", "version": "2.3.1", "health": "ok" }
```
```json
{ "status": "healthy", "app": "order-service", "build": { "version": "1.0.5" } }
```

**Status values recognised as healthy**: `UP`, `OK`, `healthy`, `running`, `green`  
**Status values recognised as degraded**: `degraded`, `warn`, `warning`, `partial`  
**Everything else** is treated as unhealthy.

---

## Backend API Reference

| Method | Path | Description |
|--------|------|-------------|
| `GET`  | `/health` | Backend self-check |
| `POST` | `/api/check` | Check a single URL |
| `POST` | `/api/check/bulk` | Check many URLs in parallel |
| `POST` | `/api/k8s/pods` | Fetch pod list from a K8s cluster |
| `POST` | `/api/secrets/test` | Test IBM Secrets Manager connection |

---

## Production Deployment Notes

- Set `verify=True` in `app.py` and supply a CA bundle for TLS.
- Run behind nginx or a load balancer.
- Use `gunicorn` with `--workers` matching your CPU count.
- Store `SM_IAM_KEY` as an environment secret in your CI/CD, not in config files.

---

## Roadmap (future features)
- [ ] Alerting (email / Slack / PagerDuty)
- [ ] Historical uptime graphs
- [ ] SLA tracking
- [ ] Deployment event annotations
- [ ] Multi-cluster pod comparison
