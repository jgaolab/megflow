"""Keep a fixed OPM sensor transform when the analysis channel set changes."""
from types import SimpleNamespace

from .model import marker


def info_marker(info):
    return marker(SimpleNamespace(info=info))


def detach_applied_opm(inst):
    """Do not let MNE re-fit active OPM SSPs on a post-QC sensor subset.

    Only call on an analysis instance, never on the published preprocessing FIF.
    proj=False alone still lets MNE reapply active SSPs when making Epochs.
    """
    if not marker(inst):
        return
    projs = inst.info["projs"]
    # Old v1 markers contain only the ID and exclusions. Infer the family
    # from the active vectors, and do not touch SSPs on unrelated sensors.
    applied = [p for p in projs if p["desc"].startswith(("HFC:", "AMM:"))]
    if not applied:
        return
    basis = {ch for p in applied for ch in p["data"]["col_names"]}
    retained = [p for p in projs if not p["desc"].startswith(("HFC:", "AMM:"))]
    if (len({p["desc"].split(":")[0] for p in applied}) != 1
            or any(not p["active"] for p in applied)
            or any(basis.intersection(p["data"]["col_names"]) for p in retained)):
        raise ValueError("OPM analysis requires one applied spatial model without overlapping SSP.")
    with inst.info._unlock():
        inst.info["projs"] = retained
    inst._projector = None
