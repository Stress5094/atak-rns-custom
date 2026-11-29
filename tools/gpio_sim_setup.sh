#!/bin/sh
# Create or remove a SIMULATED GPIO chip, so the real libgpiod has a real chip
# to read a label off. Needs root; everything else here does not.
#
#       sudo ./tools/gpio_sim_setup.sh up      [label]   (default pinctrl-rtak-sim)
#       sudo ./tools/gpio_sim_setup.sh down
#       ./tools/gpio_sim_setup.sh status
#
# Why simulated. patches/0001 replaced libgpiod 1.x's gpiod_chip_label() with
# the 2.x chip-info pair, and tools/gpio_label_check.sh proves our side of it
# against a fake. What a fake cannot prove is that the SYSTEM library returns a
# sensible label for a REAL chip. Any openable gpiochip settles that -- and the
# one already on this machine is the wrong one to open: /dev/gpiochip0 is the
# laptop's own AMD platform controller (AMDI0030:00), i.e. motherboard pins.
# A gpio-sim chip is a real chip to libgpiod, carries a label we choose, and is
# wired to nothing at all.
#
# Idempotent: `up` twice is fine, and `down` on nothing is fine.
set -eu

HERE=$(cd "$(dirname "$0")" && pwd)
CFS=/sys/kernel/config/gpio-sim
DEV=rtak-label-test
LABEL=${2:-pinctrl-rtak-sim}

need_root() {
	[ "$(id -u)" = 0 ] || { echo "needs root: sudo $0 $*" >&2; exit 2; }
}

chip_dev() {   # the /dev path of our simulated chip, or nothing
	[ -r "$CFS/$DEV/bank0/chip_name" ] || return 0
	name=$(cat "$CFS/$DEV/bank0/chip_name" 2>/dev/null || true)
	[ -n "$name" ] && echo "/dev/$name"
}

case "${1:-status}" in
up)
	need_root up
	modprobe gpio-sim 2>/dev/null || true
	[ -d "$CFS" ] || { echo "no $CFS -- is CONFIG_GPIO_SIM available?" >&2; exit 2; }

	if [ -d "$CFS/$DEV" ] && [ "$(cat "$CFS/$DEV/live" 2>/dev/null || echo 0)" = 1 ]; then
		echo "already up: $(chip_dev) label=$(cat "$CFS/$DEV/bank0/label")"
	else
		mkdir -p "$CFS/$DEV/bank0"
		# Order matters: a live chip's attributes are read-only, so the label
		# and the line count go in BEFORE live is set.
		printf '%s' "$LABEL" > "$CFS/$DEV/bank0/label"
		printf '8' > "$CFS/$DEV/bank0/num_lines"
		printf '1' > "$CFS/$DEV/live"
		echo "created $(chip_dev) label=$LABEL"
	fi

	# The udev rule only fires on an add event, and the chip may have appeared
	# before the rule was installed, so settle the permissions explicitly too.
	d=$(chip_dev)
	if [ -n "$d" ]; then
		chgrp uucp "$d" 2>/dev/null || true
		chmod 0660 "$d" 2>/dev/null || true
		ls -l "$d"
	fi
	echo
	echo "point the native build at it:  gpio_chip = $d"
	echo "then:  ./tools/gpio_label_check.sh   (its last case will now exercise"
	echo "       the real library instead of reporting that it cannot)"
	;;
down)
	need_root down
	if [ -d "$CFS/$DEV" ]; then
		printf '0' > "$CFS/$DEV/live" 2>/dev/null || true
		rmdir "$CFS/$DEV/bank0" 2>/dev/null || true
		rmdir "$CFS/$DEV" 2>/dev/null || true
		echo "removed $DEV"
	else
		echo "nothing to remove"
	fi
	;;
status)
	if [ ! -d "$CFS" ]; then
		echo "gpio-sim not loaded (modprobe gpio-sim)"
	elif [ -d "$CFS/$DEV" ]; then
		echo "device   : $DEV"
		echo "live     : $(cat "$CFS/$DEV/live" 2>/dev/null || echo '?')"
		echo "label    : $(cat "$CFS/$DEV/bank0/label" 2>/dev/null || echo '?')"
		d=$(chip_dev); echo "dev node : ${d:-none}"
		[ -n "$d" ] && ls -l "$d"
	else
		echo "gpio-sim loaded, no $DEV chip"
	fi
	echo
	echo "real chips on this machine (NOT to be opened up):"
	for c in /dev/gpiochip*; do
		[ -e "$c" ] || continue
		p=$(udevadm info -q path -n "$c" 2>/dev/null || echo '?')
		case "$p" in *gpio-sim*) kind="simulated";; *) kind="REAL HARDWARE";; esac
		printf '  %-18s %-14s %s\n' "$c" "$kind" "$p"
	done
	;;
*)
	echo "usage: $0 up [label] | down | status" >&2
	exit 2
	;;
esac
