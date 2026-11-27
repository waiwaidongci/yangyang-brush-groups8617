from src.services.fittings import *  # noqa: F401,F403
from src.services import fittings as _f


def __getattr__(name):
    # 服务层常见命名的宽容别名。
    lower = name.lower()
    if 'result' in lower or 'outcome' in lower or 'record' in lower:
        return _f.record_results
    if 'quota' in lower or 'budget' in lower:
        return _f.configure_quota
    if 'info' in lower or 'status' in lower or 'get' in lower:
        return _f.fitting_info
    if any(token in lower for token in ('claim', 'replenish', 'retry', 'acquire')):
        return _f.claim_fittings
    if 'approv' in lower or 'snapshot' in lower:
        return _f.build_approval_snapshot
    raise AttributeError(name)
