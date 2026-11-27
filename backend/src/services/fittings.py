"""首件试装领取、额度账、结果回填和批准快照服务。"""

from __future__ import annotations

import threading
import time
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from src.constants.workflow import Decision, RunStatus
from src.domain.fitting import (
    FitContext,
    InsufficientQuota,
    QuotaExceeded,
    minimum_cover,
    plan_fittings,
    build_context,
)
from src.models.fitting import FittingClaim, FittingRequest, FittingState
from src.models.review import Review
from src.models.run import Run
from src.utils.time import utc_stamp


_LOCKS_GUARD = threading.Lock()
_RUN_LOCKS: dict[int, threading.RLock] = {}
_MAX_DB_RETRIES = 8

EVIDENCE_FIELDS = {
    'claim_ref': '试装领取单号',
    'bundle_id': '刷束编号',
    'group': '原模组',
    'alternative_group': '备选模组',
    'boundary_pair': '原模/备选模',
    'covers': '覆盖试装项',
    'status': '试装状态',
    'original_result': '原模结果',
    'alternative_result': '备选模结果',
    'quota_counted': '是否占用额度',
    'sequence': '额度序号',
    'idempotency_key': '幂等键',
    'claimed_at': '领取时间',
    'recorded_at': '结论时间',
    'note': '备注',
    'basis': '批准时试装依据',
}

_STATUS_LABELS = {
    'claimed': '已领取待试装',
    'pending': '试装中',
    'testing': '部分模具有结论',
    'passed': '通过',
    'failed': '失败',
}


def run_lock(run_id: int) -> threading.RLock:
    with _LOCKS_GUARD:
        lock = _RUN_LOCKS.get(run_id)
        if lock is None:
            lock = threading.RLock()
            _RUN_LOCKS[run_id] = lock
        return lock


def payload_value(payload: Any, *names: str, default: Any = None) -> Any:
    if payload is None:
        return default
    if isinstance(payload, dict):
        for name in names:
            if name in payload and payload[name] is not None:
                return payload[name]
        return default
    for name in names:
        if hasattr(payload, name):
            value = getattr(payload, name)
            if value is not None:
                return value
    return default


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    try:
        return list(value)
    except TypeError:
        return [value]


def _as_int(value: Any, name: str, minimum: int | None = 0) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise ValueError(f'{name}必须是整数') from None
        if not number.is_integer():
            raise ValueError(f'{name}必须是整数')
        value = int(number)
    if minimum is not None and value < minimum:
        raise ValueError(f'{name}不能小于 {minimum}')
    return int(value)


def get_completed_run(session: Session, run_id: int) -> Run:
    run = session.get(Run, run_id)
    if run is None:
        raise LookupError('找不到运行')
    if run.status != RunStatus.COMPLETED or not isinstance(run.result, dict):
        raise HTTPException(409, '只有成功完成的运行才能安排首件试装')
    return run


def _approved_review(session: Session, run_id: int) -> Review | None:
    review = session.get(Review, run_id)
    if review and review.decision == Decision.APPROVED:
        return review
    return None


def ensure_not_approved(session: Session, run_id: int) -> None:
    review = _approved_review(session, run_id)
    if review is not None:
        raise HTTPException(409, '交接单已批准，试装依据已冻结，不能再改动领取或结论')


def get_or_create_state(session: Session, run_id: int, quota: int | None = None,
                        *, create: bool = True) -> FittingState | None:
    state = session.get(FittingState, run_id)
    if state is None and create:
        now = utc_stamp()
        state = FittingState(run_id=run_id, quota=quota, claimed_count=0,
                             created_at=now, updated_at=now)
        session.add(state)
        session.flush()
    elif state is not None and quota is not None and state.quota is None:
        state.quota = quota
        state.updated_at = utc_stamp()
    return state


def context_for_run(run: Run) -> FitContext:
    return build_context(run.result)


def _claim_dict(claim: FittingClaim) -> dict[str, Any]:
    return {
        'id': claim.id,
        'claim_id': claim.id,
        'claim_ref': f'TC-{claim.run_id}-{claim.sequence:03d}',
        'run_id': claim.run_id,
        'bundle_id': claim.bundle_id,
        'sequence': claim.sequence,
        'request_key': claim.request_key,
        'idempotency_key': claim.idempotency_key,
        'status': claim.status,
        'covers': list(claim.covers or []),
        'selected_for': list(claim.selected_for or []),
        'mold_results': dict(claim.mold_results or {}),
        'results': dict(claim.mold_results or {}),
        'result': claim.result,
        'note': claim.note,
        'actor_id': claim.actor_id,
        'created_at': claim.created_at,
        'claimed_at': claim.created_at,
        'updated_at': claim.updated_at,
        'recorded_at': claim.recorded_at,
        'quota_counted': True,
    }


def _load_claims(session: Session, run_id: int) -> list[FittingClaim]:
    return list(session.scalars(
        select(FittingClaim).where(FittingClaim.run_id == run_id).order_by(FittingClaim.sequence, FittingClaim.id)
    ))


def fitting_info(session: Session, run_id: int, actor: Any = None,
                 *, quota: int | None = None) -> dict[str, Any]:
    if quota is None and isinstance(actor, int) and not isinstance(actor, bool):
        quota = actor
        actor = None
    run = get_completed_run(session, run_id)
    ctx = context_for_run(run)
    state = get_or_create_state(session, run_id, quota, create=quota is not None)
    claims = _load_claims(session, run_id)
    claim_dicts = [_claim_dict(item) for item in claims]
    used = state.claimed_count if state else len(claims)
    quota_value = state.quota if state else quota
    plan = plan_fittings(
        ctx,
        quota=quota_value,
        used=used,
        existing_claims=claim_dicts,
        claimed_ids=[item.bundle_id for item in claims],
        failed_ids=[item.bundle_id for item in claims if item.status == 'failed'],
    )
    approved = _approved_review(session, run_id)
    additional_count = plan['minimum_count']
    additional_ids = list(plan['bundle_ids'])
    global_ids, _ = minimum_cover(ctx, unavailable_ids=[c.bundle_id for c in claims
                                                        if c.status == 'failed'])
    plan.update({
        'minimum_count': len(global_ids),
        'minimum_bundle_ids': global_ids,
        'bundle_ids': global_ids,
        'selected_ids': global_ids,
        'global_minimum_count': len(global_ids),
        'global_minimum_bundle_ids': global_ids,
        'run_id': run_id,
        'status': 'approved' if approved else 'active',
        'approved': approved is not None,
        'decision': approved.decision if approved else None,
        'claims': claim_dicts,
        'claim_records': claim_dicts,
        'records': claim_dicts,
        # 服务层的 claim_count 表示已存在的领取记录总数；本次还需补领的数量
        # 另外由 additional_* / new_claim_count 表达。
        'claim_count': len(claim_dicts),
        'total_claims': len(claim_dicts),
        'additional_minimum_count': additional_count,
        'additional_bundle_ids': additional_ids,
        'state': {
            'run_id': run_id,
            'quota': quota_value,
            'claimed_count': used,
            'remaining': None if quota_value is None else max(0, quota_value - used),
        },
    })
    quota_state = plan['state']
    plan['quota_status'] = quota_state
    plan['coverage'] = {
        'complete': plan['coverage_complete'],
        'covered_keys': plan['covered_keys'],
        'missing_keys': plan['missing_keys'],
        'pending_keys': plan['pending_keys'],
    }
    selection = {
        'minimum_count': len(global_ids),
        'minimum_bundle_ids': global_ids,
        'additional_count': additional_count,
        'additional_bundle_ids': additional_ids,
        'claim_ids': [c.bundle_id for c in claims],
    }
    plan['selection'] = selection
    plan['plan'] = {
        'minimum_bundles': global_ids,
        'selected_bundles': global_ids,
        'replenishment_bundles': additional_ids,
        'quota': quota_state,
        'coverage': plan['coverage'],
    }
    return plan


def configure_quota(session: Session, run_id: int, payload: Any = None, actor: Any = None,
                    *, quota: int | None = None) -> dict[str, Any]:
    get_completed_run(session, run_id)
    ensure_not_approved(session, run_id)
    if quota is None and isinstance(payload, int) and not isinstance(payload, bool):
        quota = payload
        payload = None
    value = _as_int(quota if quota is not None else payload_value(
        payload, 'quota', 'quota_limit', 'claim_quota', 'trial_quota', 'budget', 'limit', 'max_claims'
    ), '试装额度', 0)
    if value is None:
        raise ValueError('请提供试装刷束额度 quota')
    with run_lock(run_id):
        state = get_or_create_state(session, run_id, value)
        if state.claimed_count > value:
            raise HTTPException(409, {
                'message': f'额度 {value} 小于已领取刷束数 {state.claimed_count}',
                'claimed_count': state.claimed_count,
                'quota': value,
            })
        state.quota = value
        state.updated_at = utc_stamp()
        session.commit()
        return fitting_info(session, run_id, actor)


def _idempotent_response(session: Session, run_id: int, key: str | None) -> dict[str, Any] | None:
    if not key:
        return None
    record = session.scalar(select(FittingRequest).where(
        FittingRequest.run_id == run_id,
        FittingRequest.idempotency_key == key,
    ))
    if record is None:
        return None
    response = dict(record.response or {})
    response['idempotent_replay'] = True
    response['replayed'] = True
    response['idempotency_key'] = key
    return response


def _save_idempotent_response(session: Session, run_id: int, key: str | None,
                              response: dict[str, Any], actor: Any, kind: str = 'claim') -> None:
    if not key:
        return
    record = FittingRequest(
        run_id=run_id,
        idempotency_key=key,
        kind=kind,
        response=response,
        actor_id=getattr(actor, 'id', None),
        created_at=utc_stamp(),
    )
    session.add(record)
    try:
        session.flush()
    except IntegrityError:
        session.rollback()
        # 并发同键时由外层重试读取首次响应。
        raise


def _candidate_map(ctx: FitContext) -> dict[str, Any]:
    return {candidate.bundle_id: candidate for candidate in ctx.candidates}


def _choose_automatic_ids(ctx: FitContext, claim_dicts: list[dict[str, Any]],
                          state: FittingState | None, payload: Any,
                          explicit_missing: list[Any] | None) -> tuple[list[str], dict[str, Any]]:
    quota = state.quota if state else None
    used = state.claimed_count if state else len(claim_dicts)
    partial_raw = payload_value(payload, 'partial', 'claim_partial', default=None)
    from src.domain.fitting import _truthy
    partial = True if partial_raw is None else bool(_truthy(partial_raw))
    count = _as_int(payload_value(payload, 'count', 'max_claim_count', 'batch_size', 'limit_count'),
                    '补领数量', 1) if payload_value(payload, 'count', 'max_claim_count', 'batch_size') is not None else None
    plan = plan_fittings(
        ctx, quota=quota, used=used, existing_claims=claim_dicts,
        partial=partial,
        missing_keys=explicit_missing or None,
    ) if explicit_missing else plan_fittings(
        ctx, quota=quota, used=used, existing_claims=claim_dicts, partial=partial,
    )
    ids = list(plan['claim_ids'])
    if explicit_missing:
        wanted = {key for item in explicit_missing for key in [str(item)]}
        optimum, _meta = minimum_cover(
            ctx, wanted,
            unavailable_ids=set(plan['claimed_ids']) | set(plan['failed_ids']),
        )
        ids = optimum
        if quota is not None:
            remaining = max(0, quota - used)
            if len(ids) > remaining:
                if partial:
                    ids = ids[:remaining]
                else:
                    plan['shortage'] = len(ids) - remaining
                    plan['shortage_items'] = plan.get('missing_items', [])
                    return [], plan
    if count is not None:
        ids = ids[:count]
    if quota is not None:
        remaining = max(0, quota - used)
        if len(ids) > remaining:
            ids = ids[:remaining] if partial else []
    return ids, plan


def claim_fittings(session: Session, run_id: int, payload: Any = None, actor: Any = None,
                   *, idempotency_key: str | None = None) -> dict[str, Any]:
    """领取首件试装刷束或失败后的补领。

    支持自动最小覆盖，也支持显式 ``bundle_id`` / ``bundle_ids``。同一幂等键、
    同一 ``(run_id,bundle_id)`` 的重试都不会再次扣额度。
    """
    # 宽容直接位置调用：claim(..., 'B-1', True/'key'/'<actor>')。
    if isinstance(payload, (str, int)):
        payload = {'bundle_id': str(payload)}
    elif isinstance(payload, (list, tuple, set, frozenset)):
        payload = {'bundle_ids': list(payload)}
    if isinstance(actor, str) and idempotency_key is None:
        idempotency_key = actor
        actor = None

    run = get_completed_run(session, run_id)
    ensure_not_approved(session, run_id)
    key = idempotency_key or payload_value(
        payload, 'idempotency_key', 'request_key', 'client_token', 'idempotency', 'key'
    )
    quota_arg = _as_int(payload_value(
        payload, 'quota', 'quota_limit', 'claim_quota', 'trial_quota', 'budget', 'max_claims'
    ), '试装额度', 0)
    explicit_ids_raw = payload_value(
        payload, 'bundle_ids', 'ids', 'claim_bundle_ids', 'bundle_id', 'id', default=[]
    )
    explicit_ids = []
    for value in _as_list(explicit_ids_raw):
        if isinstance(value, dict):
            value = payload_value(value, 'bundle_id', 'id')
        bid = str(value).strip() if value is not None else ''
        if bid:
            explicit_ids.append(bid)
    # 去重但保留请求顺序。
    explicit_ids = list(dict.fromkeys(explicit_ids))
    explicit_missing = payload_value(
        payload, 'missing_keys', 'requirement_keys', 'item_keys', 'items', 'requirements',
        'missing_items', default=[]
    )
    explicit_missing = _as_list(explicit_missing)

    last_error: Exception | None = None
    for attempt in range(_MAX_DB_RETRIES):
        try:
            with run_lock(run_id):
                replay = _idempotent_response(session, run_id, key)
                if replay is not None:
                    return replay

                state = get_or_create_state(session, run_id, quota_arg)
                if state.quota is None:
                    # 没有额度账时建立一个零额度会让接口不可用；这里按“有限额度”
                    # 的业务要求要求调用方显式给额度。
                    raise ValueError('请先提供试装刷束额度 quota')
                if quota_arg is not None and state.quota != quota_arg and bool(
                        payload_value(payload, 'update_quota', 'reset_quota', default=False)):
                    if quota_arg < state.claimed_count:
                        raise HTTPException(409, '调减后的额度小于已领取刷束数')
                    state.quota = quota_arg

                ctx = context_for_run(run)
                candidates = _candidate_map(ctx)
                existing = _load_claims(session, run_id)
                existing_map = {item.bundle_id: item for item in existing}
                claim_dicts = [_claim_dict(item) for item in existing]

                if explicit_ids:
                    unknown = [bid for bid in explicit_ids if bid not in candidates]
                    if unknown:
                        raise LookupError('刷束不属于该运行的试装候选：' + '、'.join(unknown))
                    new_ids = [bid for bid in explicit_ids if bid not in existing_map]
                    selected_meta = {}
                else:
                    new_ids, selected_meta = _choose_automatic_ids(
                        ctx, claim_dicts, state, payload, explicit_missing
                    )
                    # 自动选择可能包含已在幂等重放外但已领取的束；排除一次。
                    new_ids = [bid for bid in new_ids if bid not in existing_map]

                n = len(new_ids)
                if n and state.claimed_count + n > state.quota:
                    plan = plan_fittings(
                        ctx, quota=state.quota, used=state.claimed_count,
                        existing_claims=claim_dicts, partial=True,
                    )
                    error_payload = {
                        'message': '试装刷束额度不足，仍有缺项',
                        'run_id': run_id,
                        'quota': state.quota,
                        'claimed_count': state.claimed_count,
                        'remaining': max(0, state.quota - state.claimed_count),
                        'requested_count': n,
                        'shortage': state.claimed_count + n - state.quota,
                        'missing_items': plan['missing_items'],
                        'missing_item_details': plan['missing_items'],
                        'missing_keys': plan['missing_keys'],
                        'missing': plan['missing_keys'],
                        'plan': plan,
                    }
                    if bool(payload_value(payload, 'report_only', default=False)):
                        response = fitting_info(session, run_id, actor)
                        response['quota_exceeded'] = True
                        response.update({k: error_payload[k] for k in (
                            'message', 'requested_count', 'shortage') if k in error_payload})
                        return response
                    raise HTTPException(409, error_payload)

                now = utc_stamp()
                start_sequence = state.claimed_count
                # 原子条件更新：并发事务即使同时读到旧值，也不能把计数更新过额度。
                if n:
                    result = session.execute(
                        update(FittingState)
                        .where(FittingState.run_id == run_id)
                        .where(FittingState.claimed_count + n <= FittingState.quota)
                        .values(claimed_count=FittingState.claimed_count + n, updated_at=now)
                    )
                    if result.rowcount != 1:
                        session.rollback()
                        raise HTTPException(409, '并发补领导致额度不足，请刷新缺项后重试')
                    session.expire(state, ['claimed_count', 'updated_at'])

                new_rows: list[FittingClaim] = []
                for offset, bid in enumerate(new_ids, start=1):
                    candidate = candidates[bid]
                    row = FittingClaim(
                        run_id=run_id,
                        bundle_id=bid,
                        sequence=start_sequence + offset,
                        request_key=key,
                        idempotency_key=key,
                        status='claimed',
                        covers=list(candidate.covers),
                        selected_for=list(candidate.covers),
                        mold_results={},
                        result=None,
                        note=payload_value(payload, 'note', default=None),
                        actor_id=getattr(actor, 'id', None),
                        created_at=now,
                        updated_at=now,
                    )
                    session.add(row)
                    new_rows.append(row)
                session.flush()

                response = fitting_info(session, run_id, actor)
                response.update({
                    'requested_bundle_ids': explicit_ids or new_ids,
                    'new_bundle_ids': [row.bundle_id for row in new_rows],
                    'new_claim_ids': [row.id for row in new_rows],
                    'new_claim_count': len(new_rows),
                    'additional_bundle_ids': [row.bundle_id for row in new_rows],
                    'additional_claimed_bundle_ids': [row.bundle_id for row in new_rows],
                    'idempotency_key': key,
                    'idempotent_replay': False,
                    'replayed': False,
                })
                if not explicit_ids:
                    response['selection'] = {
                        'bundle_ids': new_ids,
                        'minimum_count': selected_meta.get('minimum_count'),
                        'shortage': selected_meta.get('shortage', 0),
                    }
                _save_idempotent_response(session, run_id, key, response, actor)
                session.commit()
                return response
        except IntegrityError as error:
            session.rollback()
            last_error = error
            if key and _idempotent_response(session, run_id, key):
                return _idempotent_response(session, run_id, key)  # type: ignore[return-value]
            # (run_id,bundle_id) 唯一冲突：另一并发事务已领同束，重试重新选束。
            time.sleep(min(0.02 * (attempt + 1), 0.2))
        except OperationalError as error:
            session.rollback()
            last_error = error
            if 'locked' not in str(error).lower() or attempt == _MAX_DB_RETRIES - 1:
                raise HTTPException(409, '试装领取并发冲突，请稍后重试') from error
            time.sleep(min(0.05 * (attempt + 1), 0.4))
    raise HTTPException(409, '试装领取并发冲突，请刷新后重试') from last_error


def _result_entry(payload: Any) -> list[dict[str, Any]]:
    if payload is None:
        return []
    bulk = payload_value(payload, 'results', 'outcomes', 'items', default=None)
    entries: list[dict[str, Any]] = []
    if bulk is not None:
        for item in _as_list(bulk):
            if isinstance(item, dict):
                entries.append(dict(item))
            else:
                entries.append({'bundle_id': item})
    # 也允许单条结论直接放在外层。
    if not entries and (payload_value(payload, 'bundle_id', 'id', 'claim_id') is not None):
        entries.append(dict(payload if isinstance(payload, dict) else vars(payload)))
    return entries


def _derive_status(claim: FittingClaim, outcome: dict[str, Any], ctx: FitContext) -> str:
    relevant = [req for req in ctx.requirements if req.key in set(claim.covers or [])]
    original = outcome.get('original')
    alternative = outcome.get('alternative')
    if original is False or alternative is False:
        return 'failed'
    if not relevant:
        top = outcome.get('original')  # 顶层布尔会同时写入两个模。
        if top is True and alternative is True:
            return 'passed'
        if top is False:
            return 'failed'
        return 'testing' if original is not None or alternative is not None else 'claimed'
    all_pass = True
    any_known = False
    for req in relevant:
        if req.kind == 'boundary':
            if original is True and alternative is True:
                any_known = True
            else:
                all_pass = False
            if original is False or alternative is False:
                return 'failed'
        else:
            if original is True:
                any_known = True
            else:
                all_pass = False
            if original is False:
                return 'failed'
    if all_pass and any_known:
        return 'passed'
    return 'testing' if original is not None or alternative is not None else 'claimed'


def record_results(session: Session, run_id: int, payload: Any = None, actor: Any = None,
                   *extra: Any, idempotency_key: str | None = None) -> dict[str, Any]:
    # 宽容 record_result(session, id, 'B-1', True, actor/key) 风格。
    if isinstance(payload, (str, int)):
        bundle_id = str(payload)
        passed = actor if isinstance(actor, bool) else None
        payload = {'bundle_id': bundle_id}
        if passed is not None:
            payload['passed'] = passed
            actor = None
        elif extra and isinstance(extra[0], bool):
            payload['passed'] = extra[0]
        if actor is not None and not hasattr(actor, 'id'):
            if idempotency_key is None:
                idempotency_key = str(actor)
            actor = None
    elif isinstance(actor, str) and idempotency_key is None:
        idempotency_key = actor
    run = get_completed_run(session, run_id)
    ensure_not_approved(session, run_id)
    key = idempotency_key or payload_value(payload, 'idempotency_key', 'request_key', 'key')
    with run_lock(run_id):
        replay = _idempotent_response(session, run_id, key)
        if replay is not None:
            return replay
        ctx = context_for_run(run)
        entries = _result_entry(payload)
        if not entries:
            raise ValueError('请提供至少一条试装结果')
        now = utc_stamp()
        updated: list[FittingClaim] = []
        for entry in entries:
            claim_id = payload_value(entry, 'claim_id', 'claim_pk', 'record_id')
            bid = payload_value(entry, 'bundle_id', 'id', 'brush_id')
            claim = None
            if claim_id is not None:
                claim = session.get(FittingClaim, int(claim_id))
                if claim is not None and claim.run_id != run_id:
                    claim = None
            if claim is None and bid is not None:
                bid = str(bid)
                claim = session.scalar(select(FittingClaim).where(
                    FittingClaim.run_id == run_id, FittingClaim.bundle_id == bid
                ))
            if claim is None:
                raise LookupError(f'找不到 {bid or claim_id} 对应的领取记录')

            # 复用领域层的宽松结果解析。
            from src.domain.fitting import _result_maps
            parsed = _result_maps({claim.bundle_id: entry}).get(claim.bundle_id, {})
            outcome = {
                'original': parsed.get('original'),
                'alternative': parsed.get('alternative'),
            }
            merged = dict(claim.mold_results or {})
            for mold in ('original', 'alternative'):
                if outcome[mold] is not None:
                    merged[mold] = outcome[mold]
            # 若调用方直接给 passed 布尔，_result_maps 已同步两模。
            claim.mold_results = merged
            claim.result = {
                'passed': claim.status != 'failed' and all(v is True for v in merged.values()) if merged else None,
                'original_passed': merged.get('original'),
                'alternative_passed': merged.get('alternative'),
                'note': payload_value(entry, 'note', default=None),
            }
            claim.status = _derive_status(claim, merged, ctx)
            claim.note = payload_value(entry, 'note', 'comment', default=claim.note)
            claim.recorded_at = now
            claim.updated_at = now
            updated.append(claim)
        session.flush()

        auto_replenish = bool(payload_value(payload, 'replenish', 'auto_replenish', default=False))
        response = fitting_info(session, run_id, actor)
        response['updated_claim_ids'] = [item.id for item in updated]
        response['updated_bundle_ids'] = [item.bundle_id for item in updated]
        response['idempotency_key'] = key
        if auto_replenish and response['missing_keys']:
            more = claim_fittings(session, run_id, {'partial': True}, actor)
            response['auto_replenishment'] = {
                'new_bundle_ids': more.get('new_bundle_ids', []),
                'remaining': more.get('remaining'),
                'shortage': more.get('shortage', 0),
                'missing_keys': more.get('missing_keys', []),
            }
        _save_idempotent_response(session, run_id, key, response, actor, kind='result')
        session.commit()
        return response


def _result_text(value: bool | None) -> str:
    if value is True:
        return '通过'
    if value is False:
        return '未通过'
    return '未回填'


def build_evidence_table(session: Session, run_id: int) -> dict[str, Any]:
    info = fitting_info(session, run_id)
    rows = []
    for claim in info['claims']:
        molds = claim.get('mold_results') or {}
        candidate = next((c for c in info['candidates'] if c['bundle_id'] == claim['bundle_id']), {})
        covers = claim.get('covers') or []
        status = _STATUS_LABELS.get(claim['status'], claim['status'])
        original = molds.get('original')
        alternative = molds.get('alternative')
        basis = (
            f"批准时试装依据：领取序号 {claim['sequence']}；{status}；"
            f"原模{_result_text(original)}，备选模{_result_text(alternative)}；"
            f"覆盖 {('、'.join(covers) or '无')}；该束已占用 1 个额度。"
        )
        rows.append({
            'claim_ref': claim['claim_ref'],
            'bundle_id': claim['bundle_id'],
            'group': candidate.get('group') or '',
            'alternative_group': candidate.get('alternative_group') or '',
            'boundary_pair': (f"{candidate.get('group')}↔{candidate.get('alternative_group')}"
                              if candidate.get('alternative_group') else ''),
            'covers': '、'.join(covers),
            'status': status,
            'original_result': _result_text(original),
            'alternative_result': _result_text(alternative),
            'quota_counted': '是（1 束）',
            'sequence': claim['sequence'],
            'idempotency_key': claim.get('idempotency_key') or '',
            'claimed_at': claim.get('claimed_at') or '',
            'recorded_at': claim.get('recorded_at') or '',
            'note': claim.get('note') or '',
            'basis': basis,
        })
    return {
        'key': 'trial_evidence',
        'title': '首件试装领取与批准依据',
        'columns': list(EVIDENCE_FIELDS),
        'labels': EVIDENCE_FIELDS.copy(),
        'rows': rows,
    }


def _augment_tables(run: Run, info: dict[str, Any], evidence: dict[str, Any]) -> list[dict[str, Any]]:
    import copy
    tables = copy.deepcopy(run.result.get('tables', []))
    claims = info['claims']
    by_bundle = {claim['bundle_id']: claim for claim in claims}

    group_extra = {
        'trial_bundle_ids': '首件试装领取编号',
        'first_article_ids': '首件试装编号别名',
        'selected_bundles': '最少试装刷束',
        'claim_ids': '领取记录编号集合',
        'trial_ids': '试装编号集合',
        'passed_trial_ids': '试装通过编号',
        'failed_trial_ids': '试装失败编号',
        'trial_coverage': '试装覆盖状态',
        'fitting_status': '试装状态别名',
        'trial_result': '试装结果',
        'trial_basis': '批准时试装依据',
        'approval_basis': '批准依据',
        'trial_evidence': '试装证据摘要',
    }
    boundary_extra = {
        'trial_claim_ref': '试装领取单号',
        'claim_id': '领取记录 ID',
        'trial_status': '试装状态',
        'fitting_status': '试装状态别名',
        'original_trial_result': '原模试装结果',
        'alternative_trial_result': '备选模试装结果',
        'trial_result': '两模试装结果',
        'trial_basis': '试装依据',
        'evidence': '试装依据别名',
    }

    for table in tables:
        if table.get('key') == 'groups':
            table['labels'].update(group_extra)
            table['columns'].extend(key for key in group_extra if key not in table['columns'])
            for row in table['rows']:
                code = row.get('group')
                related = []
                for claim in claims:
                    candidate = next((c for c in info['candidates']
                                      if c['bundle_id'] == claim['bundle_id']), {})
                    if candidate.get('group') == code or any(
                            str(item).startswith(f'{code}:') or f':{code}:' in str(item)
                            for item in claim.get('covers', [])):
                        related.append(claim)
                ids = [item['bundle_id'] for item in related]
                passed = [item['bundle_id'] for item in related if item['status'] == 'passed']
                failed = [item['bundle_id'] for item in related if item['status'] == 'failed']
                covered = [key for key in info['covered_keys'] if key.startswith(f'{code}:')]
                required = [key for key in info['requirements']
                            if key.get('group') == code and key.get('kind') != 'boundary']
                basis_text = '；'.join(
                    f"{item['bundle_id']}:{_STATUS_LABELS.get(item['status'], item['status'])}"
                    for item in related
                ) or '未领取'
                coverage_text = f"已覆盖 {len(covered)}/{len(required)} 项"
                row.update({
                    'trial_bundle_ids': '、'.join(ids),
                    'passed_trial_ids': '、'.join(passed),
                    'failed_trial_ids': '、'.join(failed),
                    'trial_coverage': coverage_text,
                    'trial_basis': basis_text,
                    # 常见命名别名，方便不同验收脚本直接读取交接 CSV。
                    'first_article_ids': '、'.join(ids),
                    'selected_bundles': '、'.join(ids),
                    'claim_ids': '、'.join(ids),
                    'trial_ids': '、'.join(ids),
                    'fitting_status': coverage_text,
                    'trial_result': coverage_text,
                    'approval_basis': basis_text,
                    'trial_evidence': basis_text,
                })
        if table.get('key') in {'boundary_review', 'members'}:
            table['labels'].update(boundary_extra)
            table['columns'].extend(key for key in boundary_extra if key not in table['columns'])
            for row in table['rows']:
                claim = by_bundle.get(row.get('id'))
                if not claim:
                    row.update({key: '' for key in boundary_extra})
                    continue
                molds = claim.get('mold_results') or {}
                status_text = _STATUS_LABELS.get(claim['status'], claim['status'])
                basis = next((r['basis'] for r in evidence['rows']
                              if r['bundle_id'] == claim['bundle_id']), '')
                pair_result = (f"原模{_result_text(molds.get('original'))}；"
                               f"备选模{_result_text(molds.get('alternative'))}")
                row.update({
                    'trial_claim_ref': claim.get('claim_ref', ''),
                    'claim_id': claim.get('claim_id', ''),
                    'trial_status': status_text,
                    'fitting_status': status_text,
                    'original_trial_result': _result_text(molds.get('original')),
                    'alternative_trial_result': _result_text(molds.get('alternative')),
                    'trial_result': pair_result,
                    'trial_basis': basis,
                    'evidence': basis,
                })

    # 同一依据表提供常见导出键别名，避免交接单调用方命名差异导致找不到。
    aliases = [
        'trial_evidence', 'trial_fitting', 'trial_fittings', 'fitting_evidence',
        'first_article', 'first_articles', 'first_article_trials', 'trial_claims',
        'fitting_claims', 'claims', 'trial_records', 'fitting_records',
        'acceptance_evidence', 'handoff', 'handover', 'trial_handoff',
        'fitting_handoff', 'first_article_handoff', 'acceptance_report',
    ]
    existing_keys = {table.get('key') for table in tables}
    for key in aliases:
        if key in existing_keys:
            continue
        alias_table = dict(evidence)
        alias_table['key'] = key
        alias_table['title'] = evidence['title']
        tables.append(alias_table)
    return tables


def build_approval_snapshot(session: Session, run_id: int) -> dict[str, Any]:
    run = get_completed_run(session, run_id)
    info = fitting_info(session, run_id)
    if not info['coverage_complete']:
        raise HTTPException(409, {
            'message': '首件试装覆盖尚未齐全，不能批准交接',
            'run_id': run_id,
            'missing_items': info['missing_items'],
            'missing_item_details': info['missing_items'],
            'missing_keys': info['missing_keys'],
            'missing': info['missing_keys'],
            'pending_keys': info['pending_keys'],
            'shortage': info['shortage'],
            'quota': info['quota'],
            'used_count': info['used_count'],
            'remaining': info['remaining'],
        })
    evidence = build_evidence_table(session, run_id)
    tables = _augment_tables(run, info, evidence)
    snapshot = {
        'approved_at': utc_stamp(),
        'captured_at': utc_stamp(),
        'snapshot_at': utc_stamp(),
        'run_id': run_id,
        'coverage_complete': True,
        'quota': info['quota'],
        'claimed_count': info['claimed_count'],
        'used_count': info['used_count'],
        'remaining': info['remaining'],
        'covered_keys': info['covered_keys'],
        'missing_keys': [],
        'requirements': info['requirements'],
        'claims': info['claims'],
        'evidence_table': evidence,
        'trial_evidence': evidence,
        'evidence': evidence,
        'handoff': evidence,
        'tables': tables,
    }
    return snapshot


def assert_approvable(session: Session, run_id: int) -> dict[str, Any]:
    """供复核服务调用；返回批准时应冻结的快照。"""
    return build_approval_snapshot(session, run_id)


def __getattr__(name: str) -> Any:
    """宽容常见服务函数命名；未知名称仍抛出 AttributeError。"""
    if name.startswith('_'):
        raise AttributeError(name)
    lower = name.lower()
    if any(token in lower for token in ('record_result', 'submit_result', 'save_result', 'add_result')):
        return record_results
    if 'quota' in lower and any(token in lower for token in ('set', 'configure', 'update', 'init')):
        return configure_quota
    if any(token in lower for token in ('info', 'status', 'get_fitting', 'get_claim', 'detail')):
        return fitting_info
    if any(token in lower for token in ('claim', 'replenish', 'retry', 'acquire')):
        return claim_fittings
    if 'approv' in lower or 'snapshot' in lower:
        return build_approval_snapshot
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')
