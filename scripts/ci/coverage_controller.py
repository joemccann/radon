"""Keep xdist-controller coverage from tracing collection.

pytest-cov starts DistMaster coverage in ``pytest_load_initial_conftests``,
before collection. The controller then imports every test module on one
core while branch coverage traces the imports. Workers start their own
coverage and write the data files the ratchet combines. Pausing the
controller before collection drops that serial trace. A worker and a
serial run are the measurement, so they keep tracing.
"""
from __future__ import annotations


def pause_controller_coverage(config) -> bool:
    """Pause DistMaster coverage on the xdist controller. Return whether it did."""
    if getattr(config, "workerinput", None) is not None:
        return False
    option = getattr(config, "option", None)
    numprocesses = getattr(option, "numprocesses", None)
    dist = getattr(option, "dist", "no")
    if numprocesses in (None, 0, "0") and dist in (None, "no", False):
        return False
    pluginmanager = getattr(config, "pluginmanager", None)
    if pluginmanager is None:
        return False
    plugin = pluginmanager.get_plugin("_cov")
    if plugin is None:
        return False
    controller = getattr(plugin, "cov_controller", None)
    if controller is None:
        return False
    # DistMaster.start() traces via cov.start() and does not set
    # controller.started. That flag is only set by CovController.start(),
    # which DistWorker calls and DistMaster does not.
    cov = getattr(controller, "cov", None)
    tracing = bool(getattr(controller, "started", False) or getattr(cov, "_started", False))
    if not tracing:
        return False
    pause = getattr(controller, "pause", None)
    if not callable(pause):
        return False
    pause()
    return True
