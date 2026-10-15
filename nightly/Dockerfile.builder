# Build once on fone-test-runner. CI uses the installed toolchain as the
# unprivileged slot UID; compilation needs no Docker or apt and never talks to the DUT.
# Pass the inspected sha256 ID of BASE_IMAGE as BASE_IMAGE_ID for provenance.
ARG BASE_IMAGE=fo-test:nightly
FROM ${BASE_IMAGE}
USER root
ARG BASE_IMAGE_ID
ARG DEBIAN_SNAPSHOT=20261001T000000Z
COPY nightly/build_tools.py /opt/nightly-builder/build_tools.py
RUN python3 /opt/nightly-builder/build_tools.py --install-toolchain \
      --runtime-bundle /opt/nightly-tools \
      --debian-snapshot "${DEBIAN_SNAPSHOT}" \
      --base-image-id "${BASE_IMAGE_ID}" \
      --toolchain-metadata /opt/nightly-builder/toolchain.json \
    && rm -rf /var/lib/apt/lists/*
USER 1000:1000
