from .fitting import *  # noqa: F401,F403
from . import fitting as _f


def __getattr__(name):
    return _f.__getattr__(name)
