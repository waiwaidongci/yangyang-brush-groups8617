from fastapi import HTTPException
from sqlalchemy import select

from src.constants.workflow import RunStatus
from src.models.review import Review
from src.models.run import Run
from src.services.fittings import assert_approvable
from src.utils.time import utc_stamp


def review_info(review):
    return {
        'run_id': review.run_id,
        'decision': review.decision,
        'note': review.note,
        'created_at': review.created_at,
        'trial_snapshot': review.trial_snapshot,
        'has_trial_basis': bool(review.trial_snapshot),
    }


def submit(session, run_id, payload, actor):
    run = session.scalar(select(Run).where(Run.id == run_id))
    if not run:
        raise LookupError('找不到运行')
    if run.status != RunStatus.COMPLETED or session.get(Review, run_id):
        raise HTTPException(409, '仅可复核一次，且计算必须成功完成')

    snapshot = None
    if payload.decision == 'approved':
        # 覆盖不齐时直接 409；assert_approvable 不写复核记录，补齐后可重试批准。
        snapshot = assert_approvable(session, run_id)

    review = Review(run_id=run_id, reviewer_id=actor.id, decision=payload.decision,
                    note=payload.note, created_at=utc_stamp(), trial_snapshot=snapshot)
    session.add(review)
    session.commit()
    return review_info(review)
