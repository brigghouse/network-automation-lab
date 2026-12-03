#!/usr/bin/env bash
# Check every generated config with the parser of the software that will run
# it, inside the lab images: vtysh --dryrun for FRR, nft --check for
# nftables, dnsmasq --test, chronyd -p and promtool. Runs without a lab.
set -euo pipefail
cd "$(dirname "$0")/.."

FRR_IMAGE=${FRR_IMAGE:-nal-frr:local}
HOST_IMAGE=${HOST_IMAGE:-nal-host:local}
fail=0

check() {  # check <label> <image> <cmd...>
  local label=$1 image=$2; shift 2
  if out=$(docker run --rm --network none --cap-add NET_ADMIN -v "$PWD:/repo:ro" -w /repo "$image" "$@" 2>&1); then
    echo "ok    $label"
  else
    echo "FAIL  $label"; while IFS= read -r l; do echo "      $l"; done <<<"$out"; fail=1
  fi
}

for dir in generated/configs/*/; do
  node=$(basename "$dir")
  [ -f "$dir/frr.conf" ] && check "$node frr.conf (vtysh --dryrun)" "$FRR_IMAGE" \
    sh -c "cp /repo/$dir/vtysh.conf /etc/frr/vtysh.conf && vtysh --dryrun -f /repo/$dir/frr.conf"
  [ -f "$dir/nftables.nft" ] && check "$node nftables.nft (nft --check)" "$FRR_IMAGE" nft -c -f "/repo/$dir/nftables.nft"
  if [ -f "$dir/dnsmasq.conf" ]; then
    img=$FRR_IMAGE; grep -q '^port=53' "$dir/dnsmasq.conf" && img=$HOST_IMAGE
    check "$node dnsmasq.conf (dnsmasq --test)" "$img" dnsmasq --test --conf-file="/repo/$dir/dnsmasq.conf"
  fi
  [ -f "$dir/chrony.conf" ] && check "$node chrony.conf (chronyd -p)" "$HOST_IMAGE" chronyd -p -f "/repo/$dir/chrony.conf"
  if [ -f "$dir/prometheus.yml" ]; then
    check "$node prometheus.yml (promtool check config)" "$HOST_IMAGE" sh -c \
      "mkdir -p /etc/prometheus/rules && cp /repo/monitoring/rules/*.yml /etc/prometheus/rules/ && promtool check config /repo/$dir/prometheus.yml"
  fi
  [ -f "$dir/blackbox.yml" ] && check "$node blackbox.yml (--config.check)" "$HOST_IMAGE" blackbox_exporter --config.check --config.file="/repo/$dir/blackbox.yml"
done
exit $fail
