"""demo-sat's Basilisk extensions; import fails on a Basilisk release they were not built for."""

import sys

from ._bsk_compatibility import check_basilisk_compatibility as _check

_check()
del _check

from Basilisk.architecture import cSysModel as _cSysModel  # noqa: E402

sys.modules.setdefault("cSysModel", _cSysModel)

from . import residualTorque  # noqa: E402, F401
