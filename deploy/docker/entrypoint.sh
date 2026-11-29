#!/bin/sh
# Container entrypoint: check the configuration and the data volume, migrate and seed (both
# idempotent) before the web service starts, then run the command with the mounted config.
#   entrypoint serve | receive | his run | qr --loop | <any dozimetrix command>
set -e
CONF=${DOZIMETRIX_CONF:-/etc/dozimetrix/dozimetrix.toml}
DATA=${DOZIMETRIX_DATA:-/var/lib/dozimetrix}

die() { echo "dozimetrix-entrypoint: $*" >&2; exit 1; }

[ -e "$CONF" ] || die "no $CONF: mount deploy/docker/dozimetrix.local.toml there (see docs/deploy.md, Docker)"
[ -r "$CONF" ] || die "$CONF is not readable by uid $(id -u): on the host, chmod 0644 the toml (or chown it to $(id -u))"
if grep -qE '^url *=.*CHANGE-ME' "$CONF"; then
    die "the [database] url in the toml still has the placeholder CHANGE-ME: put the MARIADB_PASSWORD of .env there"
fi
[ -w "$DATA" ] || die "$DATA is not writable by uid $(id -u) (the secret and the spool live there): use the named volume, or chown a bind-mounted folder to $(id -u)"

if [ "$1" = "serve" ]; then
    dozimetrix --config "$CONF" migrate
    dozimetrix --config "$CONF" seed
fi
exec dozimetrix --config "$CONF" "$@"
