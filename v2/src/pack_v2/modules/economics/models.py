from sqlalchemy import CheckConstraint, Integer
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from pack_v2.infrastructure.database import Base


class EconomicsReport(Base):
    __tablename__ = "economics_reports"
    __table_args__ = (
        CheckConstraint("year BETWEEN 2000 AND 2100 AND month BETWEEN 1 AND 12", name="period"),
        CheckConstraint("revision >= 0", name="revision"),
    )

    year: Mapped[int] = mapped_column(Integer, primary_key=True)
    month: Mapped[int] = mapped_column(Integer, primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    rows: Mapped[list[dict]] = mapped_column(JSONB, default=list, server_default="[]")
    blocks: Mapped[list[dict]] = mapped_column(JSONB, default=list, server_default="[]")
