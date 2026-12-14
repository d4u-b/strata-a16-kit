# The build image: everything that compiles the Strata engine for the A16 server, and nothing of Strata itself.
# CUDA 12.1 is the newest toolkit that driver 530.30.02 runs.  Built on the laptop (the server cannot build images),
# saved to a file and loaded on the server:  ./kit image build build && ./kit image save build
ARG BASE=docker.io/nvidia/cuda:12.1.1-devel-ubuntu22.04
FROM ${BASE}
ENV DEBIAN_FRONTEND=noninteractive PYTHONUNBUFFERED=1 LANG=C.UTF-8
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential ca-certificates git patch python3 python3-pip python3-venv libgomp1 libatomic1 unzip \
    && rm -rf /var/lib/apt/lists/*
# cmake and ninja at the versions Strata pins (terminal/requirements-build.txt), on the PATH
COPY requirements-build.txt /tmp/requirements-build.txt
RUN python3 -m venv /venv && /venv/bin/pip install --no-cache-dir -r /tmp/requirements-build.txt
ENV PATH=/venv/bin:$PATH
