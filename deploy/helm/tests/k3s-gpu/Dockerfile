# syntax=docker/dockerfile:1.29.0@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
# k3s node image with the NVIDIA container toolkit and device plugin, for install-gpu.sh. From the k3d
# CUDA guide (https://k3d.io/v5.9.0/usage/advanced/cuda/), with four changes: bases pinned by digest
# (literal FROM lines, which Dependabot's docker ecosystem rewrites; test_helm_scripts.py holds them
# equal to tool-versions.env), the k3s
# v1.36 stage of ruling R6, device plugin v0.17.1, and the k3s stage copied by tree, not whole; and
# one addition: isolate-gpu.sh runs before k3s and leaves the node only the card OT_NODE_GPU_UUID
# names (k3d starts nodes privileged, so `--gpus device=` alone leaves every card's device node in
# the node; the script says why and how). The node runs as root: k3s is the kubelet and the
# container runtime, which k3d starts privileged. The image is built per run and never published.
FROM rancher/k3s:v1.36.7-k3s1@sha256:554a006738a9a290295ac4bcd3c14ec850e75da3bec7b112da4131d5f9ab202f AS k3s

FROM nvcr.io/nvidia/cuda:13.5.0-base-ubuntu24.04@sha256:8c30b31b13a97ee353c21e666b227dea44f4331d38a221f257de70fc04b437d0 AS node
# non-root exempt: k3s is the kubelet and the container runtime of the node; k3d runs it privileged
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
# The toolkit's apt repository, signed by its published key (the guide's steps).
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl gnupg \
    && curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey \
    | gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg \
    && curl -fsSL https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
    | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
    > /etc/apt/sources.list.d/nvidia-container-toolkit.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends nvidia-container-toolkit \
    && nvidia-ctk runtime configure --runtime=containerd \
    && apt-get purge -y curl gnupg && apt-get autoremove -y && rm -rf /var/lib/apt/lists/*

# The guide copies the k3s image's whole filesystem; only two of its trees are k3s's own (read from
# the image: the rest is /etc files, empty mount points and zoneinfo that the CUDA base already has).
COPY --from=k3s /bin /bin
COPY --from=k3s /var/lib/rancher /var/lib/rancher
COPY device-plugin.yaml /var/lib/rancher/k3s/server/manifests/nvidia-device-plugin.yaml
# k3d's entrypoint, when it replaces this image's, runs every /bin/k3d-entrypoint-*.sh before k3s;
# otherwise this script is the entrypoint and execs k3s. Either way it runs first.
COPY --chmod=0755 isolate-gpu.sh /bin/k3d-entrypoint-ot-gpu.sh

VOLUME /var/lib/kubelet
VOLUME /var/lib/rancher/k3s
VOLUME /var/lib/cni
VOLUME /var/log
ENV PATH="$PATH:/bin/aux"
ENTRYPOINT ["/bin/k3d-entrypoint-ot-gpu.sh"]
CMD ["agent"]
