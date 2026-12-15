#!/bin/bash
# Run on the M1 with sudo. Two things Hollie needs an administrator for:
#   1. start again by itself after a power cut
#   2. let only this Mac and Home Assistant reach the speech services (wake word, speech-to-text, voice, ollama)
#   sudo bash harden_m1.sh              apply (Home Assistant at 192.168.86.180 unless HA_IP is set)
#   sudo bash harden_m1.sh --undo       remove the firewall rule (the power setting stays)
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run with sudo" >&2; exit 1; }
HA_IP=${HA_IP:-192.168.86.180}
ANCHOR=/etc/pf.anchors/com.hollie
CONF=/etc/pf.hollie.conf
DAEMON=/Library/LaunchDaemons/com.hollie.pf.plist

if [ "${1:-}" = --undo ]; then
  launchctl bootout system "$DAEMON" 2>/dev/null || true
  rm -f "$DAEMON" "$CONF" "$ANCHOR"
  pfctl -f /etc/pf.conf
  echo "firewall rule removed"
  exit 0
fi

pmset -a autorestart 1
echo "restart after power loss: on"

cat > "$ANCHOR" <<RULES
# Hollie's speech services: this Mac and Home Assistant only.
hollie_ports = "{ 10200, 10300, 10400, 11434 }"
pass in quick on lo0 proto tcp to any port \$hollie_ports
pass in quick proto tcp from $HA_IP to any port \$hollie_ports
block in quick proto tcp to any port \$hollie_ports
RULES
cat > "$CONF" <<'RULES'
# macOS's own rules (as in /etc/pf.conf), then Hollie's.
scrub-anchor "com.apple/*"
nat-anchor "com.apple/*"
rdr-anchor "com.apple/*"
dummynet-anchor "com.apple/*"
anchor "com.apple/*"
load anchor "com.apple" from "/etc/pf.anchors/com.apple"
anchor "com.hollie"
load anchor "com.hollie" from "/etc/pf.anchors/com.hollie"
RULES
pfctl -nf "$CONF"   # check the rules before anything is switched on
cat > "$DAEMON" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.hollie.pf</string>
  <key>ProgramArguments</key>
  <array><string>/sbin/pfctl</string><string>-E</string><string>-f</string><string>/etc/pf.hollie.conf</string></array>
  <key>RunAtLoad</key><true/>
</dict>
</plist>
PLIST
chmod 644 "$DAEMON" "$CONF" "$ANCHOR"
launchctl bootout system "$DAEMON" 2>/dev/null || true
launchctl bootstrap system "$DAEMON"
sleep 1
pfctl -a com.hollie -s rules
echo "firewall rule on: ports 10200, 10300, 10400, 11434 answer only this Mac and $HA_IP"
