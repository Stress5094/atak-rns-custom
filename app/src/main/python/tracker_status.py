"""Reading a tracker node's live status over provisioning, no re-keying.

The firmware exposes two read-only namespaces -- "Mesh Relay" (identity and
the relay settings) and "Mesh Relay Metrics" (what the node sees on the mesh:
neighbours, last RX SNR, relays/duplicates/unauthenticated, positions, GNSS).
Both come back through GET_STATE, the same call `provision.py get` makes, so
this is a read of what the firmware already publishes, not a new wire path.

Secret fields (the network passphrase) are withheld by the firmware itself,
so they cannot show up here however this is driven.
"""

import provision as _provision

# Namespace ids, stable per the firmware's contract (never change, only add).
NS_MESH_RELAY = 110
NS_MESH_RELAY_METRICS = 111


def _names(dev):
    """{nsid: (ns_name, {fid: field_name})} built from GET_SCHEMA."""
    out = {}
    for nsid, nsname, _parent, fields in dev.schema():
        out[nsid] = (nsname, {f[0]: f[1] for f in fields})
    return out


def read_metrics(port_factory, namespaces=(NS_MESH_RELAY, NS_MESH_RELAY_METRICS)):
    """{ns_name: {field_name: value}} for the named namespaces.

    `port_factory()` returns a fresh read/write/close object each call, the
    same contract provision.Device always uses. Raises
    provision.ProvisionError when the node does not answer (still booting, or
    not a provisioning-enabled firmware).
    """
    dev = _provision.Device(port_factory)
    try:
        names = _names(dev)
        values, _ = dev.get_state(list(namespaces))
        out = {}
        for nsid in sorted(values, key=int):
            nsname, fnames = names.get(nsid, ("ns %s" % nsid, {}))
            ns = {}
            for fid in sorted(values[nsid], key=int):
                ns[fnames.get(fid, "field %s" % fid)] = values[nsid][fid]
            out[nsname] = ns
        return out
    finally:
        dev.close()
