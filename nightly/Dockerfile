FROM fo-test:preparation
USER root
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates git iperf3 sshpass openssh-client && rm -rf /var/lib/apt/lists/*
COPY tools /opt/nightly-tools
