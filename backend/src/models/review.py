from sqlalchemy import JSON, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from src.config.database import Base


class Review(Base):
    __tablename__ = 'reviews'

    run_id: Mapped[int] = mapped_column(ForeignKey('analysis_runs.id'), primary_key=True)
    reviewer_id: Mapped[int] = mapped_column(ForeignKey('accounts.id'))
    decision: Mapped[str] = mapped_column(String(16))
    note: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(String(32))
    # 批准瞬间冻结的试装依据与交接表；后续领取/结论变化不影响已导出的交接单。
    trial_snapshot: Mapped[dict | None] = mapped_column(JSON, nullable=True)
