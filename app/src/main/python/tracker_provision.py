"""Provisioning a tracker from the phone: set its mesh key and names.

The protocol code is NOT reimplemented here. `provision.py` is the same file
the laptop runs, copied in because Chaquopy only ships what is under
app/src/main/python. The laptop tool's copy (rtak-mesh-relay/tools/provision.py)
is the source of truth; this one is refreshed from it. A phone-specific
reimplementation of the KISS provisioning protocol would be a second thing to
keep correct, and the laptop one is the one proven on hardware.

Unlike flashing, provisioning talks to the RUNNING firmware over a normal USB
CDC port -- no download mode, no re-enumeration into the ROM bootloader, no
DTR/RTS games. The node re-enumerates only when a reboot is required for the
new key to take effect, which is why, like the flasher, a FACTORY rather than
a port is used: reconnect() asks Kotlin for the device afresh.

A tracker has two names, and they appear in different places. The NODE NAME
is what phones list it as (in its beacon, with its id after it). The CALLSIGN
is the label on its marker in ATAK. `rename` changes either or both and
leaves the key alone.

There are TWO provision paths, kept deliberately separate because their
consequences are opposite:

  * provision_current -- hand the board THIS phone's key, so it joins the
    existing mesh. The safe, common action.
  * provision (explicit passphrase) -- hand the board a NEW key, starting a
    separate mesh. Every other phone must be re-keyed to match, or the board
    is alone.
"""

import time

import provision as _provision
import fw_update


def _factory_adapter(factory):
    """`factory.open()` (Kotlin USB port) -> provision.Device's port_factory."""
    def port_factory():
        return fw_update.AndroidUsbTransport(factory.open())
    return port_factory


def generate_passphrase():
    """A six-word, dash-joined passphrase from the app's own generator, for
    the "start a new mesh" path. Nothing is set until the operator provisions."""
    import passphrase_gen
    return passphrase_gen.generate(6)


def suggest_name():
    """A fresh name for a new tracker: one everyday word and "trkr", such as
    "maple-trkr". Offered as the starting value of both name fields; the
    operator can type over either."""
    import node_names
    return node_names.tracker_name()


def current_key_fingerprint():
    """This phone's mesh key fingerprint (4 hex chars), or "" if none.

    Shown in the UI so the operator can see what key the tracker is about to
    join -- the same four characters every phone on the network shows. Only
    the one-way fingerprint is exposed; the passphrase never leaves Python.
    """
    try:
        import rns_bridge
        phrase = rns_bridge.get_mesh_passphrase()
    except Exception:
        phrase = ""
    if not phrase:
        return ""
    import mesh
    return mesh.key_fingerprint(mesh.derive_key(phrase))


def rename(factory, node_name=None, callsign=None, log=None):
    """Change a tracker's node name and/or callsign. The key is not touched.

    Staged and committed over the same protocol as a provision, so the node
    reboots to apply the name and the log reads the same as any other run.
    Returns 0 on success, non-zero otherwise.
    """
    emit = (lambda m: log.log(m)) if log is not None else None
    if not (node_name or callsign):
        if emit:
            emit("error: nothing to change; give a node name and/or a callsign")
        return 2
    return _provision_with(factory, "", node_name=node_name,
                           callsign=callsign, emit=emit)


def provision_current(factory, node_name=None, log=None, callsign=None):
    """Provision the board with THIS phone's key -- join the existing mesh.

    Loads the passphrase inside Python rather than round-tripping it through
    the UI, so the secret is never a Kotlin string. Returns 0 on success,
    non-zero otherwise.
    """
    emit = (lambda m: log.log(m)) if log is not None else None
    try:
        import rns_bridge
        phrase = rns_bridge.get_mesh_passphrase()
    except Exception:
        phrase = ""
    if not phrase:
        if emit:
            emit("error: this phone has no mesh passphrase yet; set one in "
                 "Network settings, then provision")
        return 2
    # The group's LoRa wire format goes with its key: a tracker joining a
    # group that sends raw frames must send them too, or the phones' relays
    # still hear it but nothing older does -- and one that does not would be
    # sending the old format into a group that has moved on. See
    # rns_bridge._lora_raw_tx.
    try:
        raw = bool(rns_bridge._lora_raw_tx)
    except Exception:
        raw = None
    return _provision_with(factory, phrase, node_name=node_name,
                           callsign=callsign, emit=emit, lora_raw_tx=raw)


def provision(factory, passphrase, node_name=None, log=None, callsign=None):
    """Provision the board with an EXPLICIT passphrase -- start a NEW mesh.

    The caller has generated (or pasted) a fresh key and shown it to the
    operator. Returns 0 on success, non-zero otherwise.
    """
    emit = (lambda m: log.log(m)) if log is not None else None
    if not passphrase:
        if emit:
            emit("error: no passphrase to provision")
        return 2
    return _provision_with(factory, passphrase, node_name=node_name,
                           callsign=callsign, emit=emit)


def _provision_with(factory, passphrase, node_name, emit, callsign=None,
                    lora_raw_tx=None):
    dev = None
    try:
        dev = _provision.Device(_factory_adapter(factory))
        return _provision.provision_mesh(dev, passphrase, node_name=node_name,
                                         callsign=callsign, emit=emit,
                                         lora_raw_tx=lora_raw_tx)
    except _provision.ProvisionError as e:
        # The same wording the CLI prints, so a phone log and a terminal
        # transcript can be matched line for line.
        if emit:
            emit("error: %s" % e)
        return 2
    except Exception as e:                       # a crash is still an outcome
        if emit:
            emit("error: %s: %s" % (type(e).__name__, e))
        return 1
    finally:
        if dev is not None:
            dev.close()


# -- role: phone's radio, or standalone tracker ---------------------------
#
# One firmware image serves both. What decides the role is the EEPROM mode the
# board boots into: a saved radio config (rnodeconf --tnc) boots standalone,
# which is what runs the mesh relay, beacons and GNSS; no saved config boots
# host-controlled, which is a plain radio for a phone and keeps all of that
# off (firmware: meshrelay_setup gates on op_mode). So changing role is two
# KISS commands and a reset, the same ones rnodeconf --tnc / --normal send.

ROLE_TRACKER = "tracker"
ROLE_RADIO = "radio"

_FEND, _FESC, _TFEND, _TFESC = 0xC0, 0xDB, 0xDC, 0xDD
_CMD_FREQUENCY, _CMD_BANDWIDTH, _CMD_TXPOWER = 0x01, 0x02, 0x03
_CMD_SF, _CMD_CR, _CMD_RADIO_STATE = 0x04, 0x05, 0x06
_CMD_BT_CTRL, _CMD_ROM_READ = 0x46, 0x51
_CMD_CONF_SAVE, _CMD_CONF_DELETE = 0x53, 0x54
_CMD_RESET, _RESET_BYTE = 0x55, 0xF8
_ADDR_CONF_OK, _CONF_OK_BYTE = 0xA7, 0x73


def _kiss(cmd, data=b""):
    out = bytearray([_FEND, cmd])
    for b in bytes(data):
        if b == _FEND:
            out += bytes([_FESC, _TFEND])
        elif b == _FESC:
            out += bytes([_FESC, _TFESC])
        else:
            out.append(b)
    out.append(_FEND)
    return bytes(out)


def _u32(v):
    return int(v).to_bytes(4, "big")


def _unescape(raw):
    out, esc = bytearray(), False
    for b in raw:
        if esc:
            out.append(_FEND if b == _TFEND else _FESC if b == _TFESC else b)
            esc = False
        elif b == _FESC:
            esc = True
        else:
            out.append(b)
    return bytes(out)


def _read_conf_ok(t, timeout_s, clock, sleep):
    """Ask the board for its EEPROM and return the saved-config byte, or None.

    Reading it back is the only proof the save happened: the firmware lights an
    LED and says nothing on the wire when a save is refused (it refuses when
    the radio is not online)."""
    t.write(_kiss(_CMD_ROM_READ, b"\x00"))
    buf = b""
    end = clock() + timeout_s
    while clock() < end:
        chunk = t.read(512)
        if chunk:
            buf += chunk
        else:
            sleep(0.05)
        for seg in buf.split(bytes([_FEND])):
            if seg[:1] == bytes([_CMD_ROM_READ]):
                rom = _unescape(seg[1:])
                if len(rom) > _ADDR_CONF_OK:
                    return rom[_ADDR_CONF_OK]
    return None


def _phone_radio():
    """(frequency_hz, bandwidth_hz, tx_dbm, sf, cr) from this phone's saved
    radio settings, so a tracker starts on the same channel as the team."""
    import radio
    cfg = {"preset": radio.DEFAULT_PRESET,
           "frequency_hz": radio.DEFAULT_FREQUENCY_HZ,
           "txpower_dbm": radio.DEFAULT_TXPOWER_DBM}
    try:
        import rns_bridge
        cfg = rns_bridge._load_radio_config()
    except Exception:
        pass
    sf, bw, cr = radio.PRESETS[cfg["preset"]]
    return int(cfg["frequency_hz"]), bw, int(cfg["txpower_dbm"]), sf, cr


_CMD_SLEEP = 0x71
SLEEP_BUTTON = 1        # wake on the board's button only
SLEEP_BUTTON_OR_PLUG = 2  # ...or when the cable is unplugged and plugged back in


def sleep_board(factory, mode=SLEEP_BUTTON, log=None, sleep=time.sleep,
                clock=time.monotonic):
    """Put the attached board into deep sleep. Returns 0 once it says so.

    The firmware echoes the command before it sleeps; no echo means it did not
    hear it (an older firmware, or a Bluetooth host holding the board), and
    nothing is assumed. The board's USB port disappears when it sleeps, so a
    reply is the only confirmation there is.
    """
    emit = (lambda m: log.log(m)) if log is not None else (lambda m: None)
    if mode not in (SLEEP_BUTTON, SLEEP_BUTTON_OR_PLUG):
        emit("error: unknown sleep mode %r" % (mode,))
        return 2
    t = None
    try:
        t = fw_update.AndroidUsbTransport(factory.open())
        want = bytes([_FEND, _CMD_SLEEP, mode, _FEND])
        t.write(want)
        buf = b""
        end = clock() + 3.0
        while clock() < end:
            chunk = t.read(256)
            if chunk:
                buf += chunk
                if want in buf:
                    emit("done: the board is asleep. " + (
                        "Press its button to wake it." if mode == SLEEP_BUTTON else
                        "Press its button, or unplug and replug the cable."))
                    return 0
            else:
                sleep(0.05)
        emit("error: the board did not confirm. It may have older firmware, or "
             "a Bluetooth connection is holding it. Nothing was assumed.")
        return 1
    except Exception as e:
        emit("error: %s: %s" % (type(e).__name__, e))
        return 1
    finally:
        if t is not None:
            t.close()


def make_tracker(factory, send_radio, log=None, sleep=time.sleep,
                 clock=time.monotonic):
    """set_role(TRACKER) with the radio-settings switch, for callers that cannot
    pass keyword arguments (the Kotlin side)."""
    return set_role(factory, ROLE_TRACKER, log=log, sleep=sleep, clock=clock,
                    send_radio=bool(send_radio))


def set_role(factory, role, log=None, sleep=time.sleep, clock=time.monotonic,
             send_radio=True):
    """Make the attached board a tracker (boots standalone) or a plain radio.

    TRACKER: send this phone's radio settings, start the radio, save them as
    the boot config, turn Bluetooth off (a tracker should not advertise), and
    reset. With send_radio=False the tracker keeps whatever radio settings
    it already has and only saves those. RADIO: delete the boot config, turn Bluetooth back on (the off
    setting is saved on the board and survives a reflash or a role change, so
    a former tracker would otherwise never advertise and could not be paired),
    and reset. Either way the saved config is read back first, and nothing is
    reset if it did not take.
    Returns 0 on success, non-zero otherwise.
    """
    emit = (lambda m: log.log(m)) if log is not None else (lambda m: None)
    if role not in (ROLE_TRACKER, ROLE_RADIO):
        emit("error: unknown role %r" % (role,))
        return 2
    t = None
    try:
        t = fw_update.AndroidUsbTransport(factory.open())
        if role == ROLE_TRACKER:
            if send_radio:
                freq, bw, txp, sf, cr = _phone_radio()
                emit("sending this phone's radio settings: %.3f MHz, SF%d, "
                     "%d kHz, %d dBm" % (freq / 1e6, sf, bw // 1000, txp))
                t.write(_kiss(_CMD_FREQUENCY, _u32(freq)))
                t.write(_kiss(_CMD_BANDWIDTH, _u32(bw)))
                t.write(_kiss(_CMD_TXPOWER, bytes([txp])))
                t.write(_kiss(_CMD_SF, bytes([sf])))
                t.write(_kiss(_CMD_CR, bytes([cr])))
            else:
                emit("keeping the radio settings the board already has")
            t.write(_kiss(_CMD_RADIO_STATE, b"\x01"))
            sleep(1.5)      # the board saves only once its radio is online
            t.write(_kiss(_CMD_CONF_SAVE, b"\x00"))
        else:
            t.write(_kiss(_CMD_CONF_DELETE, b"\x00"))
        sleep(0.5)
        got = _read_conf_ok(t, 4.0, clock, sleep)
        saved = got == _CONF_OK_BYTE
        if got is None:
            emit("error: the board did not answer; nothing was changed that "
                 "I can confirm")
            return 1
        if saved != (role == ROLE_TRACKER):
            # eeprom_conf_save() (firmware) only writes once the radio is
            # actually online -- with send_radio=False the board starts its
            # radio with whatever settings (if any) were already in its
            # memory, and a board that was never configured (freq/bw/etc.
            # still unset) never comes online, so this is exactly where that
            # shows up: a clean readback, just not the saved-OK byte. Naming
            # the likely cause beats a bare "did not save" here (review
            # finding 7; first attempt put this hint on the wrong branch --
            # `got is None` is a board that did not answer AT ALL, which this
            # is not).
            hint = (" This can happen when the board has never had its own "
                    "radio settings -- try again with \"This phone's radio "
                    "settings\" ticked."
                    if role == ROLE_TRACKER and not send_radio else "")
            emit("error: the board did not %s the boot setting.%s"
                 % ("save" if role == ROLE_TRACKER else "clear", hint))
            return 1
        # A tracker should not advertise; a plain radio must be able to pair.
        t.write(_kiss(_CMD_BT_CTRL, b"\x00" if role == ROLE_TRACKER else b"\x01"))
        t.write(_kiss(_CMD_RESET, bytes([_RESET_BYTE])))
        emit("done: the board restarts as a %s"
             % ("tracker" if role == ROLE_TRACKER else "plain radio"))
        return 0
    except Exception as e:
        emit("error: %s: %s" % (type(e).__name__, e))
        return 1
    finally:
        if t is not None:
            t.close()
