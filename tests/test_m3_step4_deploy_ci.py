"""M3 Step 4 verification: 2C4G Docker/Nginx security hardening & GitHub Actions CI checks."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_docker_compose_2c4g_security_invariants() -> None:
    compose_raw = (REPO_ROOT / "deploy" / "docker-compose.yml").read_text(encoding="utf-8")
    compose = yaml.safe_load(compose_raw)
    services = compose["services"]
    assert {"nginx", "backend", "migrate", "sandbox-worker", "postgres", "redis"} <= set(services)
    assert services["migrate"]["command"] == ["alembic", "upgrade", "head"]
    assert services["backend"]["depends_on"]["migrate"]["condition"] == "service_completed_successfully"
    assert services["backend"]["environment"]["REVERIE_AUTO_INIT_SCHEMA"] == "false"
    assert services["backend"]["healthcheck"]["test"][-1].endswith("/api/health/ready")

    # Hard invariant: no service may mount host Docker socket.
    for svc_name, svc_cfg in services.items():
        for vol in svc_cfg.get("volumes") or []:
            assert "docker.sock" not in str(vol), f"Forbidden docker.sock mount in {svc_name}"

    sbx = services["sandbox-worker"]
    assert sbx["network_mode"] == "none"
    assert sbx["read_only"] is True
    assert "ALL" in sbx["cap_drop"]
    assert sbx["mem_limit"] == "512m"
    assert int(sbx["pids_limit"]) == 64

    pg = services["postgres"]
    assert "pgvector" in pg["image"]
    assert "shared_buffers=256MB" in " ".join(pg["command"])

    redis = services["redis"]
    redis_cmd = " ".join(redis["command"])
    assert "128mb" in redis_cmd and "allkeys-lru" in redis_cmd


def test_dockerfile_nginx_and_ci_contracts() -> None:
    dockerfile = (REPO_ROOT / "deploy" / "Dockerfile").read_text(encoding="utf-8")
    assert "USER reverie" in dockerfile
    assert "ripgrep" in dockerfile

    nginx_conf = (REPO_ROOT / "deploy" / "nginx.conf").read_text(encoding="utf-8")
    assert "proxy_buffering off;" in nginx_conf
    assert "ssl_certificate" in nginx_conf

    ci_raw = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    ci = yaml.safe_load(ci_raw)
    assert "backend" in ci["jobs"] and "frontend" in ci["jobs"]
    assert "python tools/runtime_check.py" in ci_raw
    assert "python tools/security_check.py" in ci_raw
    assert "pytest -v" in ci_raw
    assert "npm run typecheck" in ci_raw
    assert "npm run test" in ci_raw
    assert "npm run build" in ci_raw

def test_example_environment_contract() -> None:
    env_example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "REVERIE_SANDBOX_MODE=worker" in env_example
    assert "deepseek-v4.1-flash" in env_example


def test_nginx_raw_pdf_frames_are_same_origin_only() -> None:
    config = (REPO_ROOT / "deploy" / "nginx.conf").read_text(encoding="utf-8")
    raw = re.search(r"location ~ ([^\n]+) \{([^}]+)\}", config)
    assert raw and re.fullmatch(raw[1], "/api/projects/123e4567-e89b-12d3-a456-426614174000/files/raw")
    assert not re.fullmatch(raw[1], "/api/projects/123e4567-e89b-12d3-a456-426614174000/files/preview")
    assert 'X-Frame-Options "SAMEORIGIN" always;' in raw[2]
    assert """Content-Security-Policy "frame-ancestors 'self'" always;""" in raw[2]
    for setting in ("Strict-Transport-Security", "X-Content-Type-Options", "Referrer-Policy",
                    "proxy_pass http://reverie_backend", "proxy_buffering off"):
        assert setting in raw[2]
    api = re.search(r"location /api/ \{([^}]+)\}", config)
    assert api and "add_header" not in api[1]  # The API inherits the server's security headers.
    assert 'X-Frame-Options "DENY" always;' in config[:raw.start()]
    assert "proxy_request_buffering off;" in api[1]
    assert "client_max_body_size 52m;" in config
