#!/usr/bin/env bash
# Create the virtual CAN buses the logger mirrors onto (for Zelos, candump, ...).
#
#   sudo bash scripts/setup_vcan.sh            # create vcan0 + vcan1 now
#   sudo bash scripts/setup_vcan.sh --persist  # ...and recreate them on every boot
#
# vcan0 = MAIN (HSCAN), vcan1 = SENSOR (HSCAN2). Safe to run more than once.
set -euo pipefail

IFACES=(vcan0 vcan1)

if [[ $EUID -ne 0 ]]; then
  echo "Run as root: sudo bash $0 $*" >&2
  exit 1
fi

modprobe vcan

for i in "${IFACES[@]}"; do
  if ! ip link show "$i" >/dev/null 2>&1; then
    ip link add dev "$i" type vcan
  fi
  ip link set "$i" up
  echo "$i is up"
done

if [[ "${1:-}" == "--persist" ]]; then
  echo vcan > /etc/modules-load.d/vcan.conf
  for i in "${IFACES[@]}"; do
    printf '[NetDev]\nName=%s\nKind=vcan\n' "$i" > "/etc/systemd/network/60-$i.netdev"
    printf '[Match]\nName=%s\n\n[Network]\nLinkLocalAddressing=no\nConfigureWithoutCarrier=yes\n' "$i" \
      > "/etc/systemd/network/60-$i.network"
  done
  systemctl enable systemd-networkd >/dev/null
  echo "Persisted: /etc/modules-load.d/vcan.conf and /etc/systemd/network/60-vcan*.{netdev,network}"
fi
