# Host test build. No PlatformIO, no Arduino, no system crypto: the same
# rweather Crypto sources the firmware already depends on, compiled natively.
# Paths are anchored to this Makefile, not to a fixed home directory, so moving the
# rtak-tracker folder does not break the build. Override FW to point elsewhere.
HERE := $(patsubst %/,%,$(dir $(abspath $(lastword $(MAKEFILE_LIST)))))
FW ?= $(HERE)/../microReticulum_Firmware
CRYPTO := $(FW)/.pio/libdeps/heltec_wifi_lora_32_V4/Crypto
CRYPTO_SRC := $(CRYPTO)/AES256.cpp $(CRYPTO)/AESCommon.cpp $(CRYPTO)/SHA256.cpp \
              $(CRYPTO)/Crypto.cpp $(CRYPTO)/BlockCipher.cpp $(CRYPTO)/Hash.cpp
SRC := src/aes_ccm.cpp src/kdf.cpp src/mesh_frame.cpp src/digest.cpp \
       src/seen_cache.cpp src/relay_policy.cpp src/relay_queue.cpp \
       src/beacon.cpp src/neighbour_table.cpp src/mesh_relay.cpp \
       src/nmea.cpp src/cot_position.cpp src/tx_policy.cpp src/key_cache.cpp \
       src/gnss_duty.cpp src/gnss_sleep.cpp src/node_identity.cpp \
       src/replay_window.cpp
CXXFLAGS := -std=c++11 -O2 -Wall -Wextra -Wno-unused-parameter -I$(CRYPTO) -Isrc

BUILD := build

all: test

$(BUILD):
	mkdir -p $(BUILD)

$(BUILD)/test_mesh: $(BUILD) tests/test_mesh.cpp tests/vectors.h $(SRC) src/*.h
	$(CXX) $(CXXFLAGS) -o $@ tests/test_mesh.cpp $(SRC) $(CRYPTO_SRC)

$(BUILD)/test_relay: $(BUILD) tests/test_relay.cpp tests/vectors.h $(SRC) src/*.h
	$(CXX) $(CXXFLAGS) -o $@ tests/test_relay.cpp $(SRC) $(CRYPTO_SRC)

$(BUILD)/test_beacon: $(BUILD) tests/test_beacon.cpp tests/vectors.h $(SRC) src/*.h
	$(CXX) $(CXXFLAGS) -o $@ tests/test_beacon.cpp $(SRC) $(CRYPTO_SRC)

$(BUILD)/test_coord: $(BUILD) tests/test_coord.cpp tests/vectors.h $(SRC) src/*.h
	$(CXX) $(CXXFLAGS) -o $@ tests/test_coord.cpp $(SRC) $(CRYPTO_SRC)

$(BUILD)/test_position: $(BUILD) tests/test_position.cpp tests/vectors.h $(SRC) src/*.h
	$(CXX) $(CXXFLAGS) -o $@ tests/test_position.cpp $(SRC) $(CRYPTO_SRC)

$(BUILD)/test_duty: $(BUILD) tests/test_duty.cpp $(SRC) src/*.h
	$(CXX) $(CXXFLAGS) -o $@ tests/test_duty.cpp $(SRC) $(CRYPTO_SRC)

$(BUILD)/test_key_cache: $(BUILD) tests/test_key_cache.cpp $(SRC) src/*.h
	$(CXX) $(CXXFLAGS) -o $@ tests/test_key_cache.cpp $(SRC) $(CRYPTO_SRC)

$(BUILD)/test_identity: $(BUILD) tests/test_identity.cpp $(SRC) src/*.h
	$(CXX) $(CXXFLAGS) -o $@ tests/test_identity.cpp $(SRC) $(CRYPTO_SRC)

$(BUILD)/test_ws_origin: $(BUILD) tests/test_ws_origin.cpp $(FW)/WsOrigin.h
	$(CXX) $(CXXFLAGS) -I$(FW) -o $@ tests/test_ws_origin.cpp

test: $(BUILD)/test_mesh $(BUILD)/test_relay $(BUILD)/test_beacon $(BUILD)/test_coord $(BUILD)/test_position $(BUILD)/test_duty $(BUILD)/test_key_cache $(BUILD)/test_identity $(BUILD)/test_ws_origin
	./$(BUILD)/test_mesh
	./$(BUILD)/test_relay
	./$(BUILD)/test_beacon
	./$(BUILD)/test_coord
	./$(BUILD)/test_position
	./$(BUILD)/test_duty
	./$(BUILD)/test_key_cache
	./$(BUILD)/test_identity
	./$(BUILD)/test_ws_origin
	python3 -I tools/test_esp_flash.py
	python3 -I tools/test_provision.py
	python3 -I tools/flash_web.py --selftest

# The generators need Reticulum's own package. Override PY if it lives in a
# virtualenv rather than the default interpreter:
#     make vectors PY=/path/to/venv/bin/python
PY ?= python3

vectors:
	$(PY) -I tools/gen_vectors.py
	$(PY) -I tools/gen_relay_vectors.py
	$(PY) -I tools/gen_beacon_vectors.py
	$(PY) -I tools/gen_coord_vectors.py
	$(PY) -I tools/gen_position_vectors.py
	$(PY) -I tools/emit_header.py

# Copies the built firmware into the app's assets, so a board can be flashed
# with no signal, and records what was bundled. Validates the image first: an
# app image by the flasher's own rules, with a matching appended digest, and
# not the bootloader or the partition table.
bundle-firmware:
	python3 -I tools/bundle_firmware.py

# Is what is bundled intact and self-consistent? Cheap; run it before a release.
check-bundle:
	python3 -I tools/bundle_firmware.py --check

# Drives the libgpiod 2.x label lookup in the firmware's native/PinMap.cpp with
# a fake libgpiod, so patches/0001 can be checked without root or a Pi. Needs
# the native binary built first (cd ../microReticulum_Firmware && pio run -e native).
gpio-check:
	./tools/gpio_label_check.sh

clean:
	rm -rf $(BUILD)

# The work area is the single source of truth. Never edit the copies.
sync-firmware:
	mkdir -p $(FW)/meshrelay
	cp src/*.h src/*.cpp $(FW)/meshrelay/
	cp firmware/meshrelay_adapter.h firmware/meshrelay_adapter.cpp $(FW)/
	@echo "synced module -> $(FW)/meshrelay/ and adapter -> $(FW)/"

# In the merged layout this work area lives at <repo>/tracker/rtak-mesh-relay,
# so the app's python is two levels up and into app/.
APP_PY ?= $(HERE)/../../app/src/main/python

# The phone runs the SAME flasher and provisioner the laptop does. Chaquopy
# only ships what is under app/src/main/python, so these are copies -- this
# directory is the source of truth, and a phone-only divergence in a ROM
# bootloader protocol (or the KISS provisioning protocol) is exactly the bug
# nobody would find until a board was bricked, or silently left on the wrong
# key, in a field.
sync-app-python:
	cp tools/esp_flash.py tools/esp_stub.py tools/fw_update.py tools/provision.py $(APP_PY)/
	@echo "synced flasher + provisioner -> $(APP_PY)/"
	@echo "NOTE: anything left in that directory ships to the phone."

.PHONY: all test vectors clean gpio-check bundle-firmware check-bundle \
	sync-firmware sync-app-python
