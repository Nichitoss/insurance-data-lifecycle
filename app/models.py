import enum
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base
from .utils import now


class Role(str, enum.Enum):
    OWNER = "owner"
    STEWARD = "steward"
    ADMIN = "storage_admin"
    AUDITOR = "auditor"


ROLE_LABELS = {
    Role.OWNER.value: "Владелец данных",
    Role.STEWARD.value: "Дата-стюард",
    Role.ADMIN.value: "Администратор хранилища",
    Role.AUDITOR.value: "Аудитор",
}


class ObjectStatus(str, enum.Enum):
    ACTIVE = "active"
    ARCHIVED = "archived"
    PENDING_DELETE = "pending_delete"
    DELETED = "deleted"


STATUS_LABELS = {
    "active": "Активен",
    "archived": "В архиве",
    "pending_delete": "Ожидает удаления",
    "deleted": "Удалён",
}

REQUEST_LABELS = {"archive": "Архивирование", "delete": "Удаление", "anonymize": "Обезличивание"}
REQUEST_STATUS_LABELS = {
    "pending": "Ожидает решения",
    "approved": "Одобрен",
    "rejected": "Отклонён",
    "executed": "Исполнен",
}

INSURANCE_TYPES = ["ОСАГО", "КАСКО", "ДМС", "Страхование жизни", "Страхование имущества"]
PAYMENT_METHODS = ["карта", "банковский перевод", "наличные", "СБП"]
POLICY_STATUSES = ["действующий", "расторгнут", "истек"]
CLAIM_STATUSES = ["зарегистрирован", "проверка", "выплачен", "отказ"]


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    fio: Mapped[str] = mapped_column(String(200), default="")
    email: Mapped[str] = mapped_column(String(200), default="")
    password_hash: Mapped[str] = mapped_column(String(300))
    role: Mapped[str] = mapped_column(String(32), default=Role.AUDITOR.value)
    is_active: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class Dataset(Base):
    __tablename__ = "datasets"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    category: Mapped[str] = mapped_column(String(120))
    department: Mapped[str] = mapped_column(String(120), default="")
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    sensitivity: Mapped[str] = mapped_column(String(32), default="internal")
    description: Mapped[str] = mapped_column(Text, default="")
    retention_days: Mapped[int] = mapped_column(Integer, default=1095)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)

    owner = relationship("User")
    objects = relationship("DataObject", back_populates="dataset")


class DataObject(Base):
    __tablename__ = "data_objects"
    id: Mapped[int] = mapped_column(primary_key=True)
    dataset_id: Mapped[int] = mapped_column(ForeignKey("datasets.id"))
    name: Mapped[str] = mapped_column(String(255))
    rel_path: Mapped[str] = mapped_column(String(500), unique=True)
    file_type: Mapped[str] = mapped_column(String(32), default="")
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    md5: Mapped[str] = mapped_column(String(32), default="")
    sha256: Mapped[str] = mapped_column(String(64), default="")
    version: Mapped[int] = mapped_column(Integer, default=1)
    is_backup: Mapped[bool] = mapped_column(Boolean, default=False)
    is_derived: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(32), default=ObjectStatus.ACTIVE.value)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    modified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_accessed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    registered_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    retention_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    is_anonymized: Mapped[bool] = mapped_column(Boolean, default=False)
    duplicate_of_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duplicate_confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    payload_ref: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)

    dataset = relationship("Dataset", back_populates="objects")


class ClientRecord(Base):
    __tablename__ = "clients"
    id: Mapped[int] = mapped_column(primary_key=True)
    client_ref: Mapped[str] = mapped_column(String(64), default="")
    full_name: Mapped[str] = mapped_column(String(500), default="")
    birth_date: Mapped[str] = mapped_column(String(32), default="")
    passport: Mapped[str] = mapped_column(String(500), default="")
    phone: Mapped[str] = mapped_column(String(500), default="")
    email: Mapped[str] = mapped_column(String(500), default="")
    region: Mapped[str] = mapped_column(String(120), default="")
    is_anonymized: Mapped[bool] = mapped_column(Boolean, default=False)
    source_object_id: Mapped[int | None] = mapped_column(ForeignKey("data_objects.id"), nullable=True)
    quality_flags: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class PolicyRecord(Base):
    __tablename__ = "policies"
    id: Mapped[int] = mapped_column(primary_key=True)
    policy_number: Mapped[str] = mapped_column(String(64), default="")
    client_ref: Mapped[str] = mapped_column(String(64), default="")
    insurance_type: Mapped[str] = mapped_column(String(120), default="")
    start_date: Mapped[str] = mapped_column(String(32), default="")
    end_date: Mapped[str] = mapped_column(String(32), default="")
    insured_sum: Mapped[str] = mapped_column(String(64), default="")
    premium: Mapped[str] = mapped_column(String(64), default="")
    status: Mapped[str] = mapped_column(String(64), default="")
    department: Mapped[str] = mapped_column(String(120), default="")
    channel: Mapped[str] = mapped_column(String(64), default="")
    source_object_id: Mapped[int | None] = mapped_column(ForeignKey("data_objects.id"), nullable=True)
    quality_flags: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class ClaimRecord(Base):
    __tablename__ = "claims"
    id: Mapped[int] = mapped_column(primary_key=True)
    claim_number: Mapped[str] = mapped_column(String(64), default="")
    policy_number: Mapped[str] = mapped_column(String(64), default="")
    event_date: Mapped[str] = mapped_column(String(32), default="")
    claim_amount: Mapped[str] = mapped_column(String(64), default="")
    payout_amount: Mapped[str] = mapped_column(String(64), default="")
    status: Mapped[str] = mapped_column(String(64), default="")
    reason: Mapped[str] = mapped_column(String(200), default="")
    source_object_id: Mapped[int | None] = mapped_column(ForeignKey("data_objects.id"), nullable=True)
    quality_flags: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class PaymentRecord(Base):
    __tablename__ = "payments"
    id: Mapped[int] = mapped_column(primary_key=True)
    payment_number: Mapped[str] = mapped_column(String(64), default="")
    policy_number: Mapped[str] = mapped_column(String(64), default="")
    payment_date: Mapped[str] = mapped_column(String(32), default="")
    amount: Mapped[str] = mapped_column(String(64), default="")
    method: Mapped[str] = mapped_column(String(64), default="")
    source_object_id: Mapped[int | None] = mapped_column(ForeignKey("data_objects.id"), nullable=True)
    quality_flags: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class RetentionRule(Base):
    __tablename__ = "retention_rules"
    id: Mapped[int] = mapped_column(primary_key=True)
    category: Mapped[str] = mapped_column(String(120), unique=True)
    retention_days: Mapped[int] = mapped_column(Integer, default=1095)
    action: Mapped[str] = mapped_column(String(16), default="archive")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_by: Mapped[str] = mapped_column(String(64), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class LifecycleRequest(Base):
    __tablename__ = "lifecycle_requests"
    id: Mapped[int] = mapped_column(primary_key=True)
    object_id: Mapped[int] = mapped_column(ForeignKey("data_objects.id"))
    request_type: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str] = mapped_column(Text, default="")
    requested_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    requested_by_name: Mapped[str] = mapped_column(String(64), default="system")
    requested_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    decided_by_name: Mapped[str] = mapped_column(String(64), default="")
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    executed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    executed_by_name: Mapped[str] = mapped_column(String(64), default="")
    executed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    comment: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)

    data_object = relationship("DataObject")


class Backup(Base):
    __tablename__ = "backups"
    id: Mapped[int] = mapped_column(primary_key=True)
    backup_type: Mapped[str] = mapped_column(String(16))
    file_name: Mapped[str] = mapped_column(String(255))
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    manifest_sha256: Mapped[str] = mapped_column(String(64), default="")
    status: Mapped[str] = mapped_column(String(16), default="created")
    created_by: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    restored_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    details: Mapped[str] = mapped_column(Text, default="{}")


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    username: Mapped[str] = mapped_column(String(64), default="system")
    action: Mapped[str] = mapped_column(String(64), index=True)
    entity_type: Mapped[str] = mapped_column(String(64), default="")
    entity_id: Mapped[str] = mapped_column(String(64), default="")
    details: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(255), default="")
    description: Mapped[str] = mapped_column(String(255), default="")


DEFAULT_SETTINGS = {
    "dark_days": ("30", "Порог «тёмных данных»: нет обращений более N дней"),
    "cost_per_gb_month": ("2.50", "Стоимость хранения, руб. за ГБ в месяц"),
    "kwh_per_gb_month": ("0.012", "Энергопотребление хранения, кВт·ч на ГБ в месяц"),
    "growth_norm": ("0.25", "Порог роста объёма за период (доля), при котором объёмная токсичность = 1"),
    "age_norm_days": ("1095", "Возраст данных (дней), при котором метрика возраста = 1"),
    "volume_quota_gb": ("0.05", "Квота оперативного хранилища, ГБ"),
}

# Таблицы, участвующие в резервном копировании и восстановлении
BACKUP_TABLES = [
    "users", "datasets", "data_objects", "clients", "policies",
    "claims", "payments", "retention_rules", "lifecycle_requests", "settings",
]
