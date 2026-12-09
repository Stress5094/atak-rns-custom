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
    return _provision_with(factory, phrase, node_name=node_name,
                           callsign=callsign, emit=emit)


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


def _provision_with(factory, passphrase, node_name, emit, callsign=None):
    dev = None
    try:
        dev = _provision.Device(_factory_adapter(factory))
        return _provision.provision_mesh(dev, passphrase, node_name=node_name,
                                         callsign=callsign, emit=emit)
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
