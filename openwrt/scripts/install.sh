#!/bin/sh
# Edge Wi-Fi router-local installer.
#
# Copies the rpcd plugin, its ACL and the init script into place, creates the
# state directory 0750 root:network and restarts rpcd. Existing clients.json
# and PSK data are preserved.
#
# The installer never accepts a password on the command line and never writes
# a default password. The dedicated rpcd login is created interactively with
# "openssl passwd -6" after installation (see the printed next steps).
#
# Usage: install.sh [--dry-run] [--source DIR]
#   --dry-run     print the actions without changing anything
#   --source DIR  tree containing usr/ and etc/ (default: ../files next to
#                 this script)

set -eu

DRY_RUN=0
SOURCE=

usage() {
	cat <<'EOF'
Usage: install.sh [--dry-run] [--source DIR]

  --dry-run     print the actions without changing anything
  --source DIR  tree containing usr/ and etc/ (default: ../files)
  -h, --help    show this help

This installer never accepts a password. Create the dedicated rpcd user
interactively with "openssl passwd -6" afterwards.
EOF
}

while [ $# -gt 0 ]; do
	case "$1" in
		--dry-run)
			DRY_RUN=1
			;;
		--source)
			shift
			if [ $# -eq 0 ]; then
				printf 'Missing value for --source\n' >&2
				exit 2
			fi
			SOURCE=$1
			;;
		-h|--help)
			usage
			exit 0
			;;
		--password|--password=*|--passwd|--passwd=*|-p)
			printf 'This installer never accepts passwords. Use "openssl passwd -6" interactively.\n' >&2
			exit 2
			;;
		*)
			printf 'error: unknown option\n' >&2
			exit 2
			;;
	esac
	shift
done

if [ -z "$SOURCE" ]; then
	SCRIPT_DIR=$(CDPATH= cd "$(dirname "$0")" && pwd)
	SOURCE=$SCRIPT_DIR/../files
fi

PLUGIN=$SOURCE/usr/share/rpcd/ucode/edge-wifi
ACL=$SOURCE/usr/share/rpcd/acl.d/edge-wifi.json
INIT=$SOURCE/etc/init.d/edge-wifi

for file in "$PLUGIN" "$ACL" "$INIT"; do
	if [ ! -f "$file" ]; then
		printf 'Missing installer input: %s\n' "$file" >&2
		exit 1
	fi
done

if [ "$DRY_RUN" -eq 0 ] && [ "$(id -u)" -ne 0 ]; then
	printf 'Run this installer as root on the router, or use --dry-run.\n' >&2
	exit 1
fi

state_dir=/etc/edge-wifi
group=network
if [ -e /etc/config/edge-wifi ] || [ -L /etc/config/edge-wifi ]; then
	uci -q show edge-wifi >/dev/null || exit 1
	if section=$(uci -q get edge-wifi.main); then
		[ "$section" = settings ] || exit 1
		state_dir=$(uci -q get edge-wifi.main.dir || printf %s /etc/edge-wifi)
		group=$(uci -q get edge-wifi.main.hostapd_group || printf %s network)
	fi
fi
[ -n "$state_dir" ] || exit 1
case "$state_dir/" in
	*//*|*/./*|*/../*|*[![:graph:]]*) exit 1 ;;
	/*) ;;
	*) exit 1 ;;
esac
case "$group" in ""|*[!a-zA-Z0-9_.-]*) exit 1 ;; esac
if [ "$DRY_RUN" -eq 0 ] && ! awk -F: -v g="$group" '$1 == g { found=1 } END { exit !found }' /etc/group; then
	printf 'Configured hostapd group is missing.\n' >&2
	exit 1
fi

run() {
	if [ "$DRY_RUN" -eq 1 ]; then
		printf 'DRY-RUN: %s\n' "$*"
	else
		"$@"
	fi
}

printf 'Installing edge-wifi from %s\n' "$SOURCE"

check_path() {
	path=$1
	while [ "$path" != / ]; do
		if [ -L "$path" ]; then
			printf 'Refusing symbolic link in destination path.\n' >&2
			exit 1
		fi
		path=$(dirname "$path")
	done
}

umask 022
for dest in /usr/share/rpcd/ucode/edge-wifi /usr/share/rpcd/acl.d/edge-wifi.json /etc/init.d/edge-wifi; do
	check_path "$dest"
	[ ! -e "$dest" ] || [ -f "$dest" ] || exit 1
done
check_path "$state_dir"
run mkdir -p /usr/share/rpcd/ucode /usr/share/rpcd/acl.d /etc/init.d
(umask 077; run mkdir -p "$state_dir")
run chown "root:$group" "$state_dir"
run chmod 0750 "$state_dir"

stage_file() (
	src=$1 dest=$2 mode=$3
	if [ "$DRY_RUN" -eq 1 ]; then
		printf 'DRY-RUN: copy to %s with mode %s\n' "$dest" "$mode"
		exit 0
	fi
	tmp=$(mktemp "${dest}.XXXXXX") || exit 1
	trap 'rm -f "$tmp"' 0
	trap 'exit 1' HUP INT TERM
	cp "$src" "$tmp"
	chown root:root "$tmp"
	chmod "$mode" "$tmp"
	mv -f "$tmp" "$dest"
)

stage_file "$PLUGIN" /usr/share/rpcd/ucode/edge-wifi 0644
stage_file "$ACL" /usr/share/rpcd/acl.d/edge-wifi.json 0644
stage_file "$INIT" /etc/init.d/edge-wifi 0755

run /etc/init.d/rpcd restart
if [ "$DRY_RUN" -eq 0 ]; then
	tries=0
	until [ "$(ubus list edge-wifi 2>/dev/null)" = edge-wifi ]; do
		tries=$((tries + 1))
		[ "$tries" -lt 10 ] || { printf 'edge-wifi RPC object unavailable.\n' >&2; exit 1; }
		sleep 1
	done
fi
run /etc/init.d/edge-wifi enable
run /etc/init.d/edge-wifi restart

if [ "$DRY_RUN" -eq 1 ]; then
	printf '\nDry run complete; nothing was changed.\n'
fi

cat <<'EOF'

Next steps (never paste a password into a command line):

1. Create the dedicated rpcd login interactively:

       openssl passwd -6

   Add a login block to /etc/config/rpcd using the printed crypt hash and the
   edge-wifi ACL (see templates/rpcd.uci.example):

       config login 'edge_wifi'
           option username 'edge-wifi'
           option password '<REPLACE_WITH_PASSWORD_HASH>'
           list read 'edge-wifi'
           list write 'edge-wifi'

2. Restart rpcd after editing /etc/config/rpcd:

       /etc/init.d/rpcd restart

3. Verify the router in Home Assistant. The integration pins the uhttpd
   certificate, so copy its SHA-256 fingerprint into the integration:

       openssl x509 -in /etc/uhttpd.crt -noout -fingerprint -sha256

   scripts/preflight.sh prints the same fingerprint and checks readiness.

4. Keep the password hash and the plaintext password out of Git, backups and
   chat. Only the hash belongs in /etc/config/rpcd.
EOF
