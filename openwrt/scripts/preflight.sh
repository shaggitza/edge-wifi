#!/bin/sh
# Edge Wi-Fi preflight: read-only readiness checks for an OpenWrt router.
#
# Run this on the router before (or after) installing the companion files.
# It never modifies router state, creates no files and starts no service.
#
# Exit status:
#   0  every required check passed
#   1  at least one required check failed
#   2  required checks passed, but warnings should be reviewed

set -u

failed=0
warnings=0

ok() {
	printf '  ok    %s\n' "$*"
}

warn() {
	printf '  warn  %s\n' "$*"
	warnings=$((warnings + 1))
}

fail() {
	printf '  FAIL  %s\n' "$*"
	failed=$((failed + 1))
}

have() {
	command -v "$1" >/dev/null 2>&1
}

printf 'Edge Wi-Fi preflight\n'
printf '====================\n'

# Required tools ------------------------------------------------------------

if have ucode; then
	ok "ucode: $(ucode -e 'print("available")' 2>/dev/null || echo present)"
	if ucode -e 'import { stat } from "fs"; import { connect } from "ubus"; import { cursor } from "uci"; import * as nl80211 from "nl80211"; nl80211.const;' >/dev/null 2>&1; then
		ok 'ucode modules (fs, ubus, uci, nl80211): available'
	else
		fail 'one or more ucode modules (fs, ubus, uci, nl80211) are unavailable; install the matching ucode-mod-* packages or the plugin will not load'
	fi
else
	fail 'ucode is missing (install the ucode and ucode-mod-* packages)'
fi

if have uci; then
	ok 'uci: available'
else
	fail 'uci is missing'
fi

if have ubus; then
	if ubus list >/dev/null 2>&1; then
		ok 'ubus: reachable'
	else
		fail 'ubus is installed but ubusd is not reachable'
	fi
else
	fail 'ubus is missing'
fi

if have rpcd; then
	ok 'rpcd: installed'
	if pidof rpcd >/dev/null 2>&1; then
		ok 'rpcd: running'
	else
		warn 'rpcd is not running; start it after installation'
	fi
else
	fail 'rpcd is missing'
fi

if [ -x /etc/init.d/rpcd ]; then
	ok 'rpcd init script: present'
else
	fail '/etc/init.d/rpcd is missing'
fi

if have hostapd_cli; then
	ok 'hostapd_cli: installed'
else
	fail 'hostapd_cli is missing (install the hostapd-utils package)'
fi

if have uhttpd; then
	ok 'uhttpd: installed'
	if pidof uhttpd >/dev/null 2>&1; then
		ok 'uhttpd: running'
	else
		warn 'uhttpd is not running; the HTTPS RPC endpoint will be unavailable'
	fi
else
	fail 'uhttpd is missing'
fi

# Managed access point ------------------------------------------------------

if [ -r /etc/config/wireless ] && have uci; then
	dir=$(uci -q get edge-wifi.main.dir || printf %s /etc/edge-wifi)
	psk=$(uci -q get edge-wifi.main.psk_file || printf '%s/psk' "$dir")
	selected=$(uci -q get edge-wifi.main.wireless_section || :)
	sections=$(uci -q -X show wireless | sed -n 's/^wireless\.\([A-Za-z0-9_]*\)=wifi-iface$/\1/p')
	count=0
	managed=
	for section in $sections; do
		path=$(uci -q get "wireless.$section.wpa_psk_file") || continue
		[ -n "$path" ] && [ "$path" = "$psk" ] || continue
		count=$((count + 1))
		managed=$section
	done
	if [ "$count" != 1 ] || { [ -n "$selected" ] && [ "$selected" != "$managed" ]; }; then
		fail 'expected exactly one matching wifi-iface using the managed wpa_psk_file'
	else
		prefix=wireless.$managed
		[ "$(uci -q get "$prefix.mode")" = ap ] || fail 'managed wifi-iface must use AP mode'
		[ "$(uci -q get "$prefix.disabled")" != 1 ] || fail 'managed wifi-iface is disabled'
		case "$(uci -q get "$prefix.encryption")" in
			psk*) ok 'managed AP uses PSK encryption' ;;
			*) fail 'managed AP requires PSK encryption (wpa2+ccmp uses EAP)' ;;
		esac
		for option in key sae_password; do
			if uci -q get "$prefix.$option" >/dev/null; then
				fail "remove shared $option option from managed AP"
			fi
		done
	fi
else
	fail '/etc/config/wireless is missing or unreadable'
fi

if [ -d /var/run/hostapd ]; then
	if find /var/run/hostapd -type s 2>/dev/null | grep -q .; then
		ok 'hostapd control socket: present'
	else
		fail 'no hostapd control socket under /var/run/hostapd'
	fi
elif find /var/run -maxdepth 2 -type s -name 'phy*' 2>/dev/null | grep -q .; then
	ok 'hostapd control socket: present'
else
	fail 'hostapd control socket not found (is hostapd running?)'
fi

# Optional state and installed files ---------------------------------------

if [ -r /etc/config/edge-wifi ]; then
	ok '/etc/config/edge-wifi: present'
else
	warn '/etc/config/edge-wifi is absent; built-in defaults will be used'
fi

for path in \
	/usr/share/rpcd/ucode/edge-wifi \
	/usr/share/rpcd/acl.d/edge-wifi.json \
	/etc/init.d/edge-wifi
do
	if [ -e "$path" ]; then
		ok "$path: installed"
	else
		warn "$path: not installed yet"
	fi
done

if [ -f /usr/share/rpcd/ucode/edge-wifi ]; then
	[ "$(ubus list edge-wifi 2>/dev/null)" = edge-wifi ] || fail 'edge-wifi RPC object unavailable'
	reply=$(ubus call edge-wifi status_iface 2>/dev/null) || reply=
	iface=$(printf '%s' "$reply" | jsonfilter -e '@.ifname' 2>/dev/null)
	case "$iface" in
		""|*[!A-Za-z0-9_.-]*) fail 'status_iface returned no valid interface' ;;
		*)
			if [ "${#iface}" -le 15 ] && pong=$(hostapd_cli -i "$iface" ping 2>/dev/null) && [ "$pong" = PONG ]; then
				ok 'managed hostapd interface answered PONG'
			else
				fail 'managed hostapd interface failed ping'
			fi ;;
	esac
fi

# Router TLS certificate fingerprint ---------------------------------------
# Home Assistant pins this SHA-256 fingerprint, so print it here for copying
# into the integration settings. Nothing is written to disk.

if [ -r /etc/uhttpd.crt ]; then
	if have openssl; then
		fingerprint=$(openssl x509 -in /etc/uhttpd.crt -noout -fingerprint -sha256 2>/dev/null)
		if [ -n "$fingerprint" ]; then
			ok "$fingerprint"
		else
			warn 'openssl could not read /etc/uhttpd.crt'
		fi
	else
		warn 'openssl is not installed; install openssl-util to print the /etc/uhttpd.crt SHA-256 fingerprint (uclient-fetch cannot extract it)'
	fi
else
	warn '/etc/uhttpd.crt is absent; enable HTTPS in uhttpd or copy its certificate here'
fi

# Verdict -------------------------------------------------------------------

printf '\nSummary: %d required failure(s), %d warning(s)\n' "$failed" "$warnings"

if [ "$failed" -gt 0 ]; then
	printf 'Not ready. Fix the failed checks first.\n'
	exit 1
fi
if [ "$warnings" -gt 0 ]; then
	printf 'Ready with warnings. Review them before use.\n'
	exit 2
fi
printf 'Ready.\n'
exit 0
