# syntax=docker/dockerfile:1
# managed by template-core. The app's production image, built from python/ (`make smoke`). The
# devcontainer's image is the core's .devcontainer/Dockerfile.
FROM ghcr.io/astral-sh/uv:0.13.10@sha256:a3ea1357342c1a4bf9a0c53a3deb1b55379aefa037338d8113d5771efa01774f AS uv

# ---- python: the interpreter .python-version names, installed by uv (RULE-0078)
FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0 AS python
ENV UV_PYTHON_INSTALL_DIR=/opt/uv-python \
    UV_PYTHON_BIN_DIR=/usr/local/bin \
    UV_PYTHON_PREFERENCE=only-managed
COPY --from=uv /uv /uvx /usr/local/bin/
WORKDIR /opt/toolchain
COPY .python-version .
# --default opted in explicitly: uv marks it a preview feature
RUN uv python install --default --preview-features python-install-default \
    && chmod -R a+rX /opt/uv-python

# ---- build: runtime dependencies only, project installed non-editable
FROM python AS build
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md .python-version ./
RUN uv sync --locked --no-default-groups --no-install-project
COPY src ./src
RUN uv sync --locked --no-default-groups --no-editable

# ---- prod: interpreter + venv, non-root
FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0 AS prod
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH
# The slim base has no CA certificates, and without them every outbound HTTPS call fails: Python and
# httpx2 verify against the system's store. As in the devcontainer's image, the package has no pin
# of its own (.hadolint.yaml): the base image's digest fixes the release it comes from.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app
COPY --from=python /opt/uv-python /opt/uv-python
COPY --from=build /opt/venv /opt/venv
WORKDIR /app
USER 10001:10001
# No image, so no `make smoke` and nothing published, unless the app's user has CA certificates where
# its Python looks by default. Each is loaded by name: get_ca_certs() alone is empty even with a full
# store, since OpenSSL reads that directory only during a handshake. The empty line after the script
# is for hadolint 2.15, which can't read an instruction straight after a here-document.
RUN --network=none python - <<'EOF'
import os
import pathlib
import ssl

default = ssl.get_default_verify_paths()
store = pathlib.Path(os.environ.get(default.openssl_capath_env) or default.openssl_capath)
context = ssl.create_default_context()
for certificate in store.glob("*.[0-9]"):
    context.load_verify_locations(certificate)
found = len(context.get_ca_certs())
print("CA certificates this image trusts:", found)
if not found:
    raise SystemExit(f"no CA certificates in {store}: every HTTPS call would fail")
EOF

EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 \
    CMD ["python", "-c", "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"]
CMD ["uvicorn", "review_sessions.main:app", "--host", "0.0.0.0", "--port", "8000"]
