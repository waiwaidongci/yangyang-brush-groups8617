from sqlalchemy import JSON, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from src.config.database import Base


class FittingState(Base):
    """一次运行的首件试装额度账。

    ``claimed_count`` 是已领取刷束总数：无论试装通过、失败还是仍在试装，
    都持续占用额度。条件更新 ``claimed_count + n <= quota`` 是并发不超额的
    数据库层防线。
    """

    __tablename__ = 'fitting_states'

    run_id: Mapped[int] = mapped_column(ForeignKey('analysis_runs.id'), primary_key=True)
    quota: Mapped[int | None] = mapped_column(Integer, nullable=True)
    claimed_count: Mapped[int] = mapped_column(Integer, default=0, server_default='0')
    created_at: Mapped[str] = mapped_column(String(32))
    updated_at: Mapped[str] = mapped_column(String(32))


class FittingClaim(Base):
    __tablename__ = 'fitting_claims'
    __table_args__ = (
        UniqueConstraint('run_id', 'bundle_id', name='uq_fitting_claims_run_bundle'),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey('analysis_runs.id'), index=True)
    bundle_id: Mapped[str] = mapped_column(String(64), index=True)
    sequence: Mapped[int] = mapped_column(Integer)
    request_key: Mapped[str | None] = mapped_column(String(120), index=True, nullable=True)
    status: Mapped[str] = mapped_column(String(24), default='claimed', index=True)
    covers: Mapped[list] = mapped_column(JSON, default=list)
    selected_for: Mapped[list] = mapped_column(JSON, default=list)
    mold_results: Mapped[dict] = mapped_column(JSON, default=dict)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey('accounts.id'), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    created_at: Mapped[str] = mapped_column(String(32))
    updated_at: Mapped[str] = mapped_column(String(32))
    recorded_at: Mapped[str | None] = mapped_column(String(32), nullable=True)


class FittingRequest(Base):
    """幂等请求留痕；同键重试直接返回首次响应，不再扣额度。"""

    __tablename__ = 'fitting_requests'
    __table_args__ = (
        UniqueConstraint('run_id', 'idempotency_key', name='uq_fitting_requests_run_key'),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey('analysis_runs.id'), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(32), default='claim')
    response: Mapped[dict] = mapped_column(JSON)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey('accounts.id'), nullable=True)
    created_at: Mapped[str] = mapped_column(String(32))
