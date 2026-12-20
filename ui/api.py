"""The only door to the simulator: boxsim_api.list_cells() and boxsim_api.run(cell, options, out_dir).

Interface used (see docs/API.md of the simulator):
  list_cells() -> [{id, agents, workload, title, family, options, in_default_list}]
  run(cell, options, out_dir) -> {ok, error, rows:[{name, label, total_s, prefill_s, decode_s, task_s}], validation_error_pct,
                                  speedup_total, speedup_tasks, split (optional), files:{summary, timelines, svg}, notes, seconds}
"""
import contextlib
import importlib.util
import os
import sys

from . import model
from .strings import tr


class ApiError(Exception):
    """The simulator module is missing, cannot be loaded, or returned something that does not fit the contract."""

    def __init__(self, key, detail=""):
        Exception.__init__(self, key + ": " + detail)
        self.key = key
        self.detail = detail


class Api(object):
    """Wraps the simulator module. Whatever the module prints is sent to `sink` (stderr by default; the full-screen interface
    gives a null device) so that it can neither break the screen nor the JSON of the non-interactive commands."""

    def __init__(self, module, sink=None, lang="en"):
        self.module = module
        self.sink = sink
        self.lang = lang
        self._cells = None

    def _quiet(self):
        return contextlib.redirect_stdout(self.sink or sys.stderr)

    def cells(self):
        if self._cells is None:
            try:
                with self._quiet():
                    cells = list(self.module.list_cells())
            except Exception as e:  # the simulator failed to list; show its message, do not crash the screen
                raise ApiError("err_api_contract", "list_cells() raised %s: %s" % (type(e).__name__, e))
            for c in cells:
                if not isinstance(c, dict):
                    raise ApiError("err_api_contract", "a scenario is not a dict: %r" % (c,))
                for k in ("agents", "workload"):
                    if k not in c:
                        raise ApiError("err_api_contract", "a scenario lacks '%s': %r" % (k, c))
            cells = [c for c in cells if c.get("in_default_list", True) is not False]
            if not cells:
                raise ApiError("err_no_cells")
            self._cells = cells
        return self._cells

    def run(self, cell, options, out_dir):
        """Run one scenario; always returns a result dict (an exception or a result of the wrong shape becomes {ok: False, error: ...})."""
        try:
            with self._quiet():
                res = self.module.run(model.cell_arg(cell), dict(options), out_dir)
            bad = model.validate_result(res)
        except Exception as e:
            return {"ok": False, "error": tr(self.lang, "err_run_exc", detail="%s: %s" % (type(e).__name__, e))}
        if bad:
            return {"ok": False, "error": tr(self.lang, "err_bad_result", detail=bad)}
        return res


def load(root=None, module_name="boxsim_api", sink=None):
    """Import boxsim_api from `root` (default: the folder of boxsim.py)."""
    root = root or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(root, module_name + ".py")
    if not os.path.isfile(path):
        raise ApiError("err_api_missing", root)
    if root in sys.path:
        sys.path.remove(root)
    sys.path.insert(0, root)                   # the module may import its own sibling modules
    sys.modules.pop(module_name, None)
    spec = importlib.util.spec_from_file_location(module_name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    try:
        with contextlib.redirect_stdout(sink or sys.stderr):
            spec.loader.exec_module(mod)
    except Exception as e:                     # ImportError, SyntaxError, a failure in the module's own set-up ...
        raise ApiError("err_api_load", "%s: %s" % (type(e).__name__, e))
    for fn in ("list_cells", "run"):
        if not hasattr(mod, fn):
            raise ApiError("err_api_contract", "boxsim_api has no %s()" % fn)
    return Api(mod, sink)
