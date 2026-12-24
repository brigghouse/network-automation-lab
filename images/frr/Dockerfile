# Router image: upstream FRRouting plus the Linux tools the lab needs on a
# router (nftables, WireGuard userspace, dnsmasq for DHCP, node_exporter).
# The base is pinned by digest; Dependabot proposes updates.
FROM quay.io/frrouting/frr:10.7.1@sha256:e995beaa50fdc9edb35eadcfefa29b7f062cc06f2b812613789b68fa541554d2

RUN apk add --no-cache \
        bind-tools \
        curl \
        dnsmasq \
        iproute2 \
        iputils \
        nftables \
        prometheus-node-exporter \
        tcpdump \
        wireguard-tools-wg \
    && mkdir -p /var/lib/node_exporter /etc/wireguard \
    && chmod 700 /etc/wireguard

LABEL org.opencontainers.image.title="nal-frr" \
      org.opencontainers.image.description="FRRouting 10.2.1 with nftables, WireGuard tools and node_exporter for network-automation-lab" \
      org.opencontainers.image.licenses="MIT"
