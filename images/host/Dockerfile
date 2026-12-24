# Host image used for clients, servers, the Linux bridge switch and the
# monitoring node. One image keeps CI builds short; each node only starts
# the services its role needs (see templates/setup-host.sh.j2).
FROM public.ecr.aws/docker/library/alpine:3.25@sha256:deacde40308b959536d03736c06b3d40e090189155a25fe244ec5c606cf9dc2e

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
