#!/bin/sh
# Supervise the Dozimetrix daemons with systemd --user (restart on any exit, at boot with linger).
#   deploy/systemd/user/install.sh            install and enable (does not touch running daemons)
#   deploy/systemd/user/install.sh --start    ... and start the units that are not running
# Needs once: sudo loginctl enable-linger $USER
set -eu
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$HOME/.config/systemd/user"
for n in web receive his qr; do
    ln -sf "$here/dozimetrix-$n.service" "$HOME/.config/systemd/user/dozimetrix-$n.service"
done
systemctl --user daemon-reload
for n in web receive his qr; do systemctl --user enable "dozimetrix-$n.service"; done
if [ "${1:-}" = "--start" ]; then
    for n in web receive his qr; do systemctl --user start "dozimetrix-$n.service"; done
fi
