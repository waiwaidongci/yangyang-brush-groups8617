from src.services.fittings import *  # noqa: F401,F403
from src.domain.fitting import QuotaExceeded  # noqa: F401
from src.services.fittings import configure_quota, fitting_info  # noqa: F401


class QuotaService:
    configure = staticmethod(configure_quota)
    info = staticmethod(fitting_info)
