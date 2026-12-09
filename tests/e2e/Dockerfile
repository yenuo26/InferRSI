ARG ASCEND_BASE_IMAGE=quay.io/ascend/vllm-omni:v0.34.0-a3
FROM ${ASCEND_BASE_IMAGE}

USER root
ARG NODE_VERSION=22.23.5
ARG CODEX_VERSION=0.174.0
ENV PATH="/opt/node/bin:${PATH}"
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        bubblewrap ca-certificates curl ffmpeg gh git xz-utils \
    && rm -rf /var/lib/apt/lists/*

RUN set -eu; \
    case "$(uname -m)" in \
        aarch64) node_arch=arm64 ;; \
        x86_64) node_arch=x64 ;; \
        *) echo "Unsupported Node.js architecture" >&2; exit 1 ;; \
    esac; \
    archive="node-v${NODE_VERSION}-linux-${node_arch}.tar.xz"; \
    url="https://nodejs.org/dist/v${NODE_VERSION}"; \
    cd /tmp; \
    curl -fsSLO "${url}/${archive}"; \
    curl -fsSL "${url}/SHASUMS256.txt" | grep " ${archive}$" | sha256sum -c -; \
    mkdir -p /opt/node; \
    tar -xJf "$archive" -C /opt/node --strip-components=1; \
    rm "$archive"; \
    npm install --global --no-audit --no-fund "@openai/codex@${CODEX_VERSION}"; \
    npm cache clean --force

ENV PYTHONPATH=/workspace/inferrsi/src \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTEST_DISABLE_PLUGIN_AUTOLOAD=1

WORKDIR /workspace/inferrsi
ARG PIP_INDEX_URL
RUN python3 -m pip install --no-cache-dir \
        'pytest>=7.4' 'pytest-asyncio==1.4.0' 'PyYAML>=6.0' 'tomli>=2.0; python_version < "3.11"' \
        huggingface_hub requests prometheus-client jiwer zhon \
    && node --version \
    && codex --version \
    && python3 -m pytest --noconftest --version

RUN set -eu; \
    tbe=$(find /usr/local/Ascend -type d -path '*/python/site-packages/tbe' -print -quit); \
    test -n "$tbe"; \
    site=$(python3 -c 'import sysconfig; print(sysconfig.get_path("purelib"))'); \
    dirname "$tbe" > "$site/inferrsi-cann.pth"

ARG VLLM_OMNI_COMMIT
RUN set -eu; \
    if [ -n "$VLLM_OMNI_COMMIT" ]; then \
        checkout=/workspace/vllm-omni; \
        git init -q "$checkout"; \
        git -C "$checkout" remote add origin https://github.com/vllm-project/vllm-omni.git; \
        git -C "$checkout" fetch --no-tags --depth=1 origin "$VLLM_OMNI_COMMIT"; \
        git -C "$checkout" checkout --detach FETCH_HEAD; \
    fi

ENTRYPOINT []
CMD ["python3", "-m", "pytest", "tests/e2e/test_agent_optimization.py", "-v"]
