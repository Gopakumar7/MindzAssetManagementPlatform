# MindZen ALCM — Docker Hardening & Enhanced Observability Stack (Stage 3A)

## 1. Overview

MindZen ALCM uses a single codebase and a Base + Overlay Docker Compose model:

- **Base Profile (Free OSS):**
  ```bash
  docker compose up -d
  ```
  Runs PostgreSQL 16, FastAPI backend, and Nginx/Angular frontend with zero paid dependencies and zero observability overhead. `/metrics` is disabled (`404`).

- **Enhanced Profile (Free OSS Observability):**
  ```bash
  docker compose -f docker-compose.yml -f docker-compose.enhanced.yml up -d
  ```
  Adds self-hosted **Grafana Alloy** (Apache-2.0), **Grafana Loki** (AGPL-3.0), **Prometheus** (Apache-2.0), and **Grafana OSS** (AGPL-3.0) with zero paid cloud services.

---

## 2. Architecture & Data Flow

```text
MindZen Backend/Frontend stdout/stderr (redacted JSON)
        │
        ▼ (Docker label filter: mindzen.observability.collect=true)
  Grafana Alloy (internal only)
        │
        ▼ http://loki:3100/loki/api/v1/push
  Grafana Loki (internal only, 30d TSDB retention)
        │
        ▼
  Grafana OSS (127.0.0.1:3000, auth required, read-only dashboards)
        ▲
        │
  Prometheus (internal only, scrapes http://backend:8000/metrics every 15s)
```

---

## 3. Port Exposure & Network Boundaries

| Service | Host Port | Exposure | Notes |
|---|---|---|---|
| `frontend` (Nginx unprivileged) | `${FRONTEND_PORT:-4200} -> 8080` | Public / Reverse Proxy | Explicitly blocks `location = /metrics { return 404; }`. |
| `backend` (FastAPI) | None | Internal Compose network only | `/metrics` is reachable only inside the Compose network (`backend:8000/metrics`) when Enhanced/Enterprise is active. |
| `postgres` | None | Internal Compose network only | Existing `postgres_data` volume preserved. |
| `loki` | None | Internal Compose network only | Not publicly reachable. |
| `alloy` | None | Internal Compose network only | Admin UI bound to `127.0.0.1:12345` inside container only. |
| `prometheus` | None | Internal Compose network only | Not publicly reachable. |
| `grafana` | `127.0.0.1:${GRAFANA_PORT:-3000} -> 3000` | Loopback only by default | Anonymous access and sign-up disabled; put behind HTTPS reverse proxy with MFA/VPN if remote access is needed. |

---

## 4. Docker Hardening & Documented Exceptions

- **`backend`:** Runs as non-root `mindzen` (`10001:10001`), `no-new-privileges:true`, `cap_drop: [ALL]`, `read_only: true`, explicit `tmpfs: /tmp`.
- **`frontend`:** Uses `nginxinc/nginx-unprivileged:1.27-alpine` (UID `101`, port `8080`), `no-new-privileges:true`, `cap_drop: [ALL]`, `read_only: true`, explicit `tmpfs` for `/tmp`, `/var/cache/nginx`, `/var/run` (required by Nginx for temp files and PID).
- **`postgres` (documented exception):** Uses `no-new-privileges:true` and CPU/memory limits; `read_only: true` and `cap_drop: [ALL]` are intentionally omitted because the official `postgres:16-alpine` entrypoint requires writable data/socket paths and `su-exec` privilege drop to the `postgres` user.
- **`alloy` (documented exception):** Uses `no-new-privileges:true` and `cap_drop: [ALL]`, but mounts `/var/run/docker.sock:ro` to discover and tail container logs. On Linux hosts, Docker socket access is a host-level trust boundary; for stricter host isolation, use Docker's `loki` logging driver or a socket proxy in production.

---

## 5. Grafana First-Time Initialization

Grafana admin credentials are **never** hardcoded. Before starting the Enhanced stack, set strong credentials in `.env` (never commit `.env`):

```env
GRAFANA_ADMIN_USER=mindzen-admin
GRAFANA_ADMIN_PASSWORD=<strong-unique-password>
GRAFANA_PORT=3000
```

Pre-provisioned read-only dashboards are automatically loaded under the **MindZen ALCM** folder:
1. **MindZen ALCM — Security Observability**
2. **MindZen ALCM — Application Health**

---

## 6. Log Retention & Security Limitations

- Loki is configured with a `720h` (30-day) operational retention period via the Loki compactor; Prometheus uses `15d` TSDB retention.
- **Important:** Local Loki filesystem storage and local PostgreSQL append-only `audit_events` are **NOT** equivalent to independently verified tamper-proof WORM storage. Do not claim regulatory WORM compliance from Enhanced OSS mode alone.
- Application-level secret redaction (`SecretRedactingFilter` and `redact_sensitive()`) scrubs passwords, tokens, CSRF tokens, cookies, and authorization headers prior to log emission.
- If Loki, Alloy, Prometheus, or Grafana are unavailable, MindZen continues operating normally and atomic DB `audit_events` persistence remains enforced.

---

## 7. Realistic Resource Sizing (Unbenchmarked Estimates)

> **Note:** The figures below are engineering estimates based on default image configurations and Compose limits. No production load benchmark of the observability stack has been executed yet.

| Service | Compose Limit (Min Dev) | Recommended Small Production |
|---|---|---|
| `postgres` | 512 MB RAM / 1.0 CPU | 1–2 GB RAM / 1–2 CPU |
| `backend` | 512 MB RAM / 1.0 CPU | 1–2 GB RAM / 1–2 CPU |
| `frontend` | 128 MB RAM / 0.5 CPU | 256 MB RAM / 0.5 CPU |
| `loki` | 512 MB RAM / 0.5 CPU | 1–2 GB RAM / 1.0 CPU (+ disk for 30d logs) |
| `alloy` | 256 MB RAM / 0.5 CPU | 256–512 MB RAM / 0.5 CPU |
| `prometheus` | 512 MB RAM / 0.5 CPU | 1–2 GB RAM / 1.0 CPU (+ disk for 15d TSDB) |
| `grafana` | 512 MB RAM / 0.5 CPU | 512 MB–1 GB RAM / 0.5–1.0 CPU |
| **Total Enhanced Host** | **~3.0 GB RAM / 4–5 vCPU** | **6–8+ GB RAM / 4–6 vCPU + 20+ GB SSD** |

---

## 8. Troubleshooting

- **Missing Grafana credentials error:** Compose refuses to start `grafana` if `GRAFANA_ADMIN_USER` or `GRAFANA_ADMIN_PASSWORD` is unset. Add both to `.env`.
- **No logs in Loki:** Confirm `docker inspect mindzen-backend` shows label `mindzen.observability.collect=true` and check `docker logs mindzen-alloy`.
- **Prometheus target `DOWN`:** Confirm `MINDZEN_SECURITY_PROFILE=enhanced` (or `METRICS_ENABLED=true`) on `mindzen-backend` and verify `docker exec mindzen-prometheus wget -qO- http://backend:8000/metrics | head`.
