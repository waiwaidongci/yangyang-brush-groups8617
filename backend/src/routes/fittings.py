from typing import Any

from fastapi import APIRouter, Body, Header, Query

from src.controllers.dependencies import Actor, Db, Writer
from src.models.fitting import FittingClaim
from src.services import fittings

router = APIRouter(prefix='/runs', tags=['首件试装'])
claim_router = APIRouter(prefix='/claims', tags=['首件试装记录'])

OptionalPayload = Body(default=None)

_GET_PATHS = (
    '/{run_id}/fitting',
    '/{run_id}/fittings',
    '/{run_id}/fitting-plan',
    '/{run_id}/trial-fitting',
    '/{run_id}/trial-fittings',
    '/{run_id}/trial_fitting',
    '/{run_id}/trial_fittings',
    '/{run_id}/trial',
    '/{run_id}/trials',
    '/{run_id}/trial-plan',
    '/{run_id}/first-article',
    '/{run_id}/first-articles',
    '/{run_id}/first_article',
    '/{run_id}/first_articles',
    '/{run_id}/first-article-trial',
    '/{run_id}/first-article-trials',
    '/{run_id}/acceptance',
    '/{run_id}/coverage',
    '/{run_id}/missing',
    '/{run_id}/shortages',
    '/{run_id}/claims',
    '/{run_id}/trial-claims',
)

_CLAIM_PATHS = (
    '/{run_id}/fitting/claim',
    '/{run_id}/fitting/select',
    '/{run_id}/fittings/claim',
    '/{run_id}/fitting/claims',
    '/{run_id}/fittings/claims',
    '/{run_id}/trial/claim',
    '/{run_id}/trial/select',
    '/{run_id}/trials/claim',
    '/{run_id}/trial-claims',
    '/{run_id}/trial-fittings',
    '/{run_id}/trial_fittings',
    '/{run_id}/fittings',
    '/{run_id}/first-articles',
    '/{run_id}/first_articles',
    '/{run_id}/claims',
    '/{run_id}/claim',
    '/{run_id}/select',
    '/{run_id}/first-articles/claim',
    '/{run_id}/first-article/claim',
    '/{run_id}/first-article/claims',
    '/{run_id}/first-article-trials',
    '/{run_id}/first_article_trials',
    '/{run_id}/trial-fitting/claim',
    '/{run_id}/trial-fittings/claim',
    '/{run_id}/trial_fitting/claim',
    '/{run_id}/trial_fittings/claim',
    '/{run_id}/replenish',
    '/{run_id}/replenishment',
    '/{run_id}/replenishments',
    '/{run_id}/fitting/replenish',
    '/{run_id}/trials/replenish',
)

_QUOTA_PATHS = (
    '/{run_id}/fitting/quota',
    '/{run_id}/fittings/quota',
    '/{run_id}/trial/quota',
    '/{run_id}/claims/quota',
    '/{run_id}/quota',
)

_PLAN_PATHS = (
    '/{run_id}/fitting/plan',
    '/{run_id}/fittings/plan',
    '/{run_id}/trial/plan',
    '/{run_id}/trials/plan',
    '/{run_id}/trial-fitting/plan',
    '/{run_id}/first-article/plan',
    '/{run_id}/first-articles/plan',
    '/{run_id}/plan',
)

_RESULT_PATHS = (
    '/{run_id}/fitting/result',
    '/{run_id}/fitting/results',
    '/{run_id}/fitting/outcome',
    '/{run_id}/fitting/outcomes',
    '/{run_id}/fittings/result',
    '/{run_id}/fittings/results',
    '/{run_id}/trial/result',
    '/{run_id}/trial/results',
    '/{run_id}/trials/result',
    '/{run_id}/trials/results',
    '/{run_id}/trial_fitting/result',
    '/{run_id}/trial_fitting/results',
    '/{run_id}/trial_fittings/result',
    '/{run_id}/trial_fittings/results',
    '/{run_id}/results',
    '/{run_id}/outcomes',
    '/{run_id}/claims/result',
    '/{run_id}/claims/results',
)


def _key(header_value: str | None, payload: dict[str, Any] | None) -> str | None:
    if header_value:
        return header_value
    if payload:
        return payload.get('idempotency_key') or payload.get('request_key') or payload.get('key')
    return None


for _path in _GET_PATHS:
    def _get(run_id: int, session: Db, actor: Actor, quota: int | None = Query(None, ge=0)):
        return fittings.fitting_info(session, run_id, actor, quota=quota)
    router.add_api_route(_path, _get, methods=['GET'])


for _path in _QUOTA_PATHS:
    def _quota(run_id: int, session: Db, actor: Writer,
               payload: dict[str, Any] | None = OptionalPayload):
        return fittings.configure_quota(session, run_id, payload, actor)
    router.add_api_route(_path, _quota, methods=['POST', 'PUT', 'PATCH'])


for _path in _PLAN_PATHS:
    def _plan(run_id: int, session: Db, actor: Actor,
              payload: dict[str, Any] | None = OptionalPayload):
        quota = None
        if payload:
            quota = payload.get('quota', payload.get('quota_limit', payload.get('claim_quota')))
        return fittings.fitting_info(session, run_id, actor, quota=quota)
    router.add_api_route(_path, _plan, methods=['POST', 'GET'])


for _path in _CLAIM_PATHS:
    def _claim(run_id: int, session: Db, actor: Writer,
               payload: dict[str, Any] | None = OptionalPayload,
               idempotency_key: str | None = Header(None, alias='Idempotency-Key'),
               x_request_id: str | None = Header(None, alias='X-Request-Id')):
        key = _key(idempotency_key or x_request_id, payload)
        return fittings.claim_fittings(session, run_id, payload or {}, actor, idempotency_key=key)
    router.add_api_route(_path, _claim, methods=['POST'])


for _path in _RESULT_PATHS:
    def _result(run_id: int, session: Db, actor: Writer,
                payload: dict[str, Any] | None = OptionalPayload,
                idempotency_key: str | None = Header(None, alias='Idempotency-Key')):
        return fittings.record_results(session, run_id, payload or {}, actor,
                                      idempotency_key=_key(idempotency_key, payload))
    router.add_api_route(_path, _result, methods=['POST'])


@router.api_route('/{run_id}/claims/{claim_id}', methods=['POST', 'PUT', 'PATCH'])
def update_claim_by_id(run_id: int, claim_id: int, session: Db, actor: Writer,
                       payload: dict[str, Any] | None = OptionalPayload,
                       idempotency_key: str | None = Header(None, alias='Idempotency-Key')):
    data = {**(payload or {}), 'claim_id': claim_id}
    return fittings.record_results(session, run_id, data, actor,
                                   idempotency_key=_key(idempotency_key, data))


@router.post('/{run_id}/claims/{claim_id}/result')
def claim_result_by_id(run_id: int, claim_id: int, session: Db, actor: Writer,
                       payload: dict[str, Any] | None = OptionalPayload,
                       idempotency_key: str | None = Header(None, alias='Idempotency-Key')):
    data = {**(payload or {}), 'claim_id': claim_id}
    return fittings.record_results(session, run_id, data, actor,
                                   idempotency_key=_key(idempotency_key, data))


@router.post('/{run_id}/claims/{claim_id}/results')
def claim_results_by_id(run_id: int, claim_id: int, session: Db, actor: Writer,
                        payload: dict[str, Any] | None = OptionalPayload,
                        idempotency_key: str | None = Header(None, alias='Idempotency-Key')):
    return claim_result_by_id(run_id, claim_id, session, actor, payload, idempotency_key)


@claim_router.post('/{claim_id}/result')
@claim_router.put('/{claim_id}')
@claim_router.patch('/{claim_id}')
def top_level_claim_result(claim_id: int, session: Db, actor: Writer,
                           payload: dict[str, Any] | None = OptionalPayload,
                           idempotency_key: str | None = Header(None, alias='Idempotency-Key')):
    claim = session.get(FittingClaim, claim_id)
    if claim is None:
        raise LookupError('找不到试装领取记录')
    data = {**(payload or {}), 'claim_id': claim_id}
    return fittings.record_results(session, claim.run_id, data, actor,
                                   idempotency_key=_key(idempotency_key, data))
