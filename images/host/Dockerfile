# Host image used for clients, servers, the Linux bridge switch and the
# monitoring node. One image keeps CI builds short; each node only starts
# the services its role needs (see templates/setup-host.sh.j2).
FROM public.ecr.aws/docker/library/alpine:3.20@sha256:d9e853e87e55526f6b2917df91a2115c36dd7c696a35be12163d44e6e2a4b6bc

RUN apk add --no-cache \
        bind-tools \
        busybox-extras \
        chrony \
        curl \
        dnsmasq \
        dropbear \
        iproute2 \
        iproute2-tc \
        iputils \
        netcat-openbsd \
        nftables \
        prometheus \
        prometheus-blackbox-exporter \
        prometheus-node-exporter \
        socat \
        tcpdump \
    && mkdir -p /etc/dropbear /srv/www /var/lib/node_exporter

# DHCP client hooks: install the DHCP-provided resolver and record lease options.
COPY udhcpc/ /etc/udhcpc/

LABEL org.opencontainers.image.title="nal-host" \
      org.opencontainers.image.description="Alpine host with client and server tools for network-automation-lab" \
      org.opencontainers.image.licenses="MIT"

CMD ["sleep", "infinity"]
