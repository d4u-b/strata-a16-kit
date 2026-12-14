# The run image: Ubuntu 22.04 with the Python packages of Strata's server.  No engine, no Strata, no CUDA: a release
# comes in as a bind mount, the engine folder carries its own CUDA libraries, and libcuda comes from the host's driver.
# Its tag ends with the hash of Strata's requirements files, so a release that changes them asks for a new image.
ARG BASE=docker.io/library/ubuntu:22.04
FROM ${BASE}
ENV DEBIAN_FRONTEND=noninteractive PYTHONUNBUFFERED=1 LANG=C.UTF-8
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates curl gnupg software-properties-common tini libgomp1 libatomic1 libnuma1 zlib1g \
    && add-apt-repository -y ppa:deadsnakes/ppa \
    && apt-get update && apt-get install -y --no-install-recommends python3.12 python3.12-venv \
    && apt-get purge -y software-properties-common gnupg && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/*
COPY requirements*.txt /tmp/req/
RUN python3.12 -m venv /venv \
    && for f in /tmp/req/requirements.txt /tmp/req/requirements-monitor.txt; do [ -f "$f" ] && set -- "$@" -r "$f"; done \
    && /venv/bin/pip install --no-cache-dir "$@"
ENV PATH=/venv/bin:$PATH STRATA_IN_DOCKER=1
ENTRYPOINT ["/usr/bin/tini", "--"]
