from src.services.trial_fitting import *  # noqa: F401,F403
from src.services import trial_fitting as _shim


def __getattr__(name):
    return _shim.__getattr__(name)
