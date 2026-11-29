#!/bin/sh
# Run the libgpiod 2.x label lookup in native/PinMap.cpp and check what it does.
#
# patches/0001-pinmap-libgpiod-2.x.patch carried "UNVERIFIED AT RUNTIME" because
# /dev/gpiochip0 here is root-owned at mode 600 with no group, so the function
# returns at the open call and the patched lines never run. This drives them with
# a fake libgpiod (tools/gpiod_fake.c), which needs no root and no hardware.
#
#   ./tools/gpio_label_check.sh [path/to/rnode_firmware_native]
#
# Exits non-zero on the first expectation that is not met. A silent pass is not
# a pass: every case prints what it checked.
set -eu

HERE=$(cd "$(dirname "$0")" && pwd)
WORK=$(dirname "$HERE")
BIN=${1:-$WORK/../microReticulum_Firmware/.pio/build/native/rnode_firmware_native}

if [ ! -x "$BIN" ]; then
	echo "no native binary at $BIN" >&2
	echo "build it first: (cd ../microReticulum_Firmware && pio run -e native)" >&2
	exit 2
fi
if ! ldd "$BIN" 2>/dev/null | grep -q libgpiod; then
	echo "$BIN does not link libgpiod dynamically, so it cannot be interposed" >&2
	exit 2
fi

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
cc -shared -fPIC -O1 -Wall -Wextra -o "$TMP/libfakegpiod.so" "$HERE/gpiod_fake.c"

# Every pin disabled, so the function resolves the label and then binds nothing.
# That isolates the patched lookup from portduino's own line-request code, which
# ends in assert(0) when no chip matches the label -- see the note at the bottom.
cat > "$TMP/rnoded.conf" <<'CONF'
gpio_chip = /dev/gpiochip0
pin_cs = -1
pin_reset = -1
pin_busy = -1
pin_dio = -1
pin_rxen = -1
pin_txen = -1
pin_tcxo_enable = -1
pin_led_rx = -1
pin_led_tx = -1
CONF

fails=0
# The binary always dies on SIGABRT a few steps AFTER the part under test, in
# portduino's getGPIO() (PortduinoGPIO.cpp:57, `assert(n < NUM_GPIOS)`), because
# this config disables every pin and something downstream still asks for one.
# That is an artefact of the deliberately degenerate config, not a finding: the
# label lookup and its log line have already completed by then, and the modem
# and listeners come up first too. `exit 0` inside the subshell keeps the shell
# from printing "Aborted" over the results.
# `exec > out 2>&1` points the SUBSHELL's own stderr at the capture file, not
# just the binary's, so the shell's own "Aborted" notice for the signal death
# lands in the file with everything else instead of over the results.
run() {  # run <name> <env assignments...> -- output lands in $TMP/out
	name=$1; shift
	( cd "$TMP" && exec > out 2>&1
	  env LD_PRELOAD="$TMP/libfakegpiod.so" "$@" timeout 20 "$BIN" || true )
	printf '%s\n' "-- $name"
}
want() {  # want <description> <pattern>
	if grep -qF -- "$2" "$TMP/out"; then
		echo "   ok    $1"
	else
		echo "   FAIL  $1"
		echo "         expected to find: $2"
		fails=$((fails + 1))
	fi
}
reject() {
	if grep -qF -- "$2" "$TMP/out"; then
		echo "   FAIL  $1"
		fails=$((fails + 1))
	else
		echo "   ok    $1"
	fi
}

run "a label is read through the 2.x chip-info pair and carried out" FAKE_LABEL=pinctrl-bcm2711
want "the chip is opened"                "[fake] gpiod_chip_open(\"/dev/gpiochip0\") -> chip"
want "chip info is requested"            "[fake] gpiod_chip_get_info -> info"
want "the label is read off the info"    "[fake] gpiod_chip_info_get_label -> \"pinctrl-bcm2711\""
want "the info object is freed"          "[fake] gpiod_chip_info_free(ours)"
want "the chip is closed"                "[fake] gpiod_chip_close(ours)"
want "and the label survives to be used" "[pinmap] bound Linux GPIOs on /dev/gpiochip0 (label=pinctrl-bcm2711)"
reject "no handle was mixed up"          "FOREIGN POINTER"

run "a different label, so the first was not a constant" FAKE_LABEL=gpio1-rockchip
want "the second label comes through too" "[pinmap] bound Linux GPIOs on /dev/gpiochip0 (label=gpio1-rockchip)"
reject "the first label is not cached"    "pinctrl-bcm2711"

run "the error path the patch added: chip info unavailable" FAKE_INFO_NULL=1
want "it says so"                 "[pinmap] could not read chip info for /dev/gpiochip0"
want "and still closes the chip"  "[fake] gpiod_chip_close(ours)"
reject "it does not bind anything" "[pinmap] bound Linux GPIOs"

run "a label no chip advertises degrades instead of aborting" FAKE_SCAN_MISMATCH=1
want "it says the label resolved nowhere" "[pinmap] no GPIO chip advertises label"
want "and says pins stay simulated"      "pins stay as Portduino sims"
reject "it does NOT bind anything"       "[pinmap] bound Linux GPIOs"
# The point of the whole case: portduino's getLine() ends in assert(0) for this
# condition, which aborts the process and makes the try/catch around the bind
# unreachable. Pre-flighting the label is what keeps a config typo from killing
# a field node.
reject "and does not hit portduino's assert" "LinuxGPIOPin.cpp:249"

# The one thing the fake cannot answer: does the SYSTEM library return a
# sensible label for a REAL chip? Any openable gpiochip settles it, and a
# SIMULATED one is the right kind to open -- the only real chip on a laptop is
# usually its own platform controller, i.e. motherboard pins. Bring one up with
# tools/gpio_sim_setup.sh.
sim_node=""; sim_label=""
for c in /dev/gpiochip[0-9]*; do
	[ -r "$c" ] || continue
	p=$(udevadm info -q path -n "$c" 2>/dev/null || true)
	case "$p" in *gpio-sim*) ;; *) continue ;; esac
	for bank in /sys/kernel/config/gpio-sim/*/bank*; do
		[ -r "$bank/chip_name" ] || continue
		[ "$(cat "$bank/chip_name")" = "$(basename "$c")" ] || continue
		sim_node="$c"; sim_label=$(cat "$bank/label" 2>/dev/null || true)
	done
	[ -n "$sim_node" ] && break
done

printf '%s\n' "-- no interposition: the REAL library, on a real chip"
if [ -n "$sim_node" ] && [ -n "$sim_label" ]; then
	sed "s|^gpio_chip = .*|gpio_chip = $sim_node|" "$TMP/rnoded.conf" > "$TMP/c2" \
		&& mv "$TMP/c2" "$TMP/rnoded.conf"
	( cd "$TMP" && exec > out 2>&1; timeout 20 "$BIN" || true )
	want "the system library read the simulated chip's own label" \
		"[pinmap] bound Linux GPIOs on $sim_node (label=$sim_label)"
	reject "and no fake was involved" "[fake]"
else
	( cd "$TMP" && exec > out 2>&1; timeout 20 "$BIN" || true )
	if grep -qF "[pinmap] bound Linux GPIOs" "$TMP/out"; then
		echo "   ok    this machine CAN open the GPIO device, so the real library ran"
	elif grep -qF "[pinmap] could not open" "$TMP/out"; then
		echo "   ok    refused as expected; the real library is NOT exercised here"
		echo "         bring up a simulated chip to finish this off:"
		echo "           sudo ./tools/gpio_sim_setup.sh up"
	else
		echo "   FAIL  neither outcome; see $TMP/out"
		fails=$((fails + 1))
	fi
fi

echo
if [ "$fails" -eq 0 ]; then
	echo "gpio label check: all expectations met"
else
	echo "gpio label check: $fails FAILED"
fi

# Found while writing this: with a label no chip matches, portduino's
# LinuxGPIOPin::getLine() ends in `assert(0); // FIXME throw`
# (framework-portduino .../linux/gpio/LinuxGPIOPin.cpp:249). It aborts the
# process, so the try/catch in bind_linux_gpios() -- which is there to leave an
# unbindable pin as a Portduino sim -- cannot catch it. That is upstream
# portduino's, not ours, and it is why this script disables every pin.
exit "$fails"
