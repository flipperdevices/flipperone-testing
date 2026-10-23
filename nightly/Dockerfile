FROM fo-test:preparation
USER root
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates git iperf3 sshpass openssh-client && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir boto3==1.40.49
COPY tools /opt/nightly-tools
COPY fo-lab-tools.pyz /opt/fo-lab-tools.pyz
RUN python3 /opt/fo-lab-tools.pyz mcu-image --describe
