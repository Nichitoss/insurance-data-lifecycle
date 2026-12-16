import csv
import hashlib
import json
import re
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy.orm import Session

from ..config import settings
from ..models import (
    ClaimRecord, ClientRecord, DataObject, Dataset, PaymentRecord, PolicyRecord,
    RetentionRule, User,
)
from ..security import encrypt_value
from ..utils import now, parse_dt
from .common import log_action

DATASET_DEFS = [
    {"code": "contracts", "name": "Договоры страхования", "category": "Договоры страхования",
     "department": "Департамент андеррайтинга", "sensitivity": "internal", "retention_days": 1825,
     "description": "Реестры договоров по видам страхования (CSV)"},
    {"code": "clients", "name": "Персональные данные клиентов", "category": "ПДн клиентов",
     "department": "Департамент клиентского сервиса", "sensitivity": "pii", "retention_days": 1095,
     "description": "Реестр клиентов с персональными данными (CSV)"},
    {"code": "claims", "name": "Страховые случаи и убытки", "category": "Убытки",
     "department": "Департамент урегулирования убытков", "sensitivity": "internal", "retention_days": 1825,
     "description": "Заявления о страховых случаях (JSON)"},
    {"code": "payments", "name": "Платежи и премии", "category": "Платежи",
     "department": "Финансовый департамент", "sensitivity": "internal", "retention_days": 1095,
     "description": "Реестр страховых премий и выплат (CSV)"},
    {"code": "scans", "name": "Сканы документов", "category": "Сканы документов",
     "department": "Департамент документационного обеспечения", "sensitivity": "pii", "retention_days": 730,
     "description": "Скан-образы заявлений и приложений (PDF)"},
    {"code": "statements", "name": "Отчётность и выгрузки", "category": "Отчётность",
     "department": "Аналитический департамент", "sensitivity": "internal", "retention_days": 365,
     "description": "Ежемесячная отчётность и аналитические выгрузки (XLSX)"},
]

PREFIX_DATASET = [
    ("policies", "contracts"), ("clients", "clients"), ("claims", "claims"),
    ("payments", "payments"), ("scan", "scans"), ("statement", "statements"), ("report", "statements"),
]

DOMAIN_TABLES = {
    "contracts": (PolicyRecord, ["policy_number", "client_ref", "insurance_type", "start_date", "end_date",
                                 "insured_sum", "premium", "status", "department", "channel"]),
    "clients": (ClientRecord, ["client_ref", "full_name", "birth_date", "passport", "phone", "email", "region"]),
    "claims": (ClaimRecord, ["claim_number", "policy_number", "event_date", "claim_amount", "payout_amount",
                             "status", "reason"]),
    "payments": (PaymentRecord, ["payment_number", "policy_number", "payment_date", "amount", "method"]),
}
PII_FIELDS = {"full_name", "passport", "phone", "email"}
VERSION_RE = re.compile(r"_v(\d+)$")


def ensure_datasets(db: Session, owner: User | None = None) -> dict[str, Dataset]:
    owner_id = owner.id if owner else None
    result = {}
    for spec in DATASET_DEFS:
        ds = db.query(Dataset).filter(Dataset.code == spec["code"]).first()
        if not ds:
            ds = Dataset(
                code=spec["code"], name=spec["name"], category=spec["category"],
                department=spec["department"], sensitivity=spec["sensitivity"],
                retention_days=spec["retention_days"], description=spec["description"], owner_id=owner_id,
            )
            db.add(ds)
            db.flush()
        elif owner_id and not ds.owner_id:
            ds.owner_id = owner_id
        result[ds.code] = ds
    db.commit()
    return result


def ensure_retention_rules(db: Session) -> None:
    for spec in DATASET_DEFS:
        rule = db.query(RetentionRule).filter(RetentionRule.category == spec["category"]).first()
        if not rule:
            action = "delete" if spec["code"] in ("scans", "clients") else "archive"
            db.add(RetentionRule(category=spec["category"], retention_days=spec["retention_days"],
                                 action=action, enabled=True, updated_by="system"))
    db.commit()


def _resolve_dataset_code(parts: list[str], stem: str) -> str:
    top = parts[0].lower() if parts else ""
    if top == "contracts":
        return "contracts"
    if top == "clients":
        return "clients"
    if top == "claims":
        return "claims"
    if top == "payments":
        return "payments"
    if top == "documents" and len(parts) > 1:
        return "scans" if parts[1].lower() == "scans" else "statements"
    low = stem.lower()
    for prefix, code in PREFIX_DATASET:
        if low.startswith(prefix) or prefix in low:
            return code
    return "statements"


def _read_rows(path: Path) -> list[dict]:
    if path.suffix.lower() == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as fh:
            return [dict(r) for r in csv.DictReader(fh)]
    if path.suffix.lower() == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    return []


def scan_source(db: Session, user: User | None = None) -> dict:
    ensure_datasets(db)
    ensure_retention_rules(db)
    datasets = {d.code: d for d in db.query(Dataset).all()}
    rules = {r.category: r for r in db.query(RetentionRule).all()}

    manifest = {}
    manifest_path = settings.source_dir / "_access_log.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    existing = {o.rel_path: o for o in db.query(DataObject).all()}
    files = sorted(p for p in settings.source_dir.rglob("*") if p.is_file() and not p.name.startswith("_"))
    new_count = updated = 0

    for path in files:
        rel = path.relative_to(settings.source_dir).as_posix()
        parts = rel.split("/")
        stem = path.stem
        code = _resolve_dataset_code(parts, stem)
        ds = datasets.get(code) or datasets["statements"]
        meta = manifest.get(rel, {})
        stat = path.stat()
        created = parse_dt(meta.get("created")) or datetime.fromtimestamp(stat.st_mtime)
        last_accessed = parse_dt(meta.get("last_accessed")) or datetime.fromtimestamp(stat.st_atime)
        modified = datetime.fromtimestamp(stat.st_mtime)
        raw = path.read_bytes()
        lower_parts = [p.lower() for p in parts]
        is_backup = "backup" in lower_parts
        is_derived = "reports" in lower_parts or stem.lower().startswith("report")
        m = VERSION_RE.search(stem)
        version = int(m.group(1)) if m else 1

        rule = rules.get(ds.category)
        days = rule.retention_days if (rule and rule.enabled) else ds.retention_days
        retention_until = created + timedelta(days=days)

        obj = existing.get(rel)
        if obj:
            if obj.status == "deleted":
                continue
            obj.dataset_id = ds.id
            obj.name = path.name
            obj.file_type = path.suffix.lower().lstrip(".")
            obj.size_bytes = len(raw)
            obj.md5 = hashlib.md5(raw).hexdigest()
            obj.sha256 = hashlib.sha256(raw).hexdigest()
            obj.version = version
            obj.is_backup = is_backup
            obj.is_derived = is_derived
            obj.created_at = created
            obj.modified_at = modified
            obj.last_accessed_at = last_accessed
            if obj.status == "active":
                obj.retention_until = retention_until
            updated += 1
        else:
            obj = DataObject(
                dataset_id=ds.id, name=path.name, rel_path=rel, file_type=path.suffix.lower().lstrip("."),
                size_bytes=len(raw), md5=hashlib.md5(raw).hexdigest(), sha256=hashlib.sha256(raw).hexdigest(),
                version=version, is_backup=is_backup, is_derived=is_derived, status="active",
                created_at=created, modified_at=modified, last_accessed_at=last_accessed,
                retention_until=retention_until, registered_at=now(),
            )
            db.add(obj)
            existing[rel] = obj
            new_count += 1

    db.commit()
    refresh_duplicates(db)
    ingested = ingest_domain(db)
    log_action(db, user, "inventory.scan", "source", str(settings.source_dir),
               f"найдено файлов: {len(files)}; новых: {new_count}; обновлено: {updated}; загружено записей: {ingested}")
    return {"total": len(files), "new": new_count, "updated": updated, "ingested": ingested}


def refresh_duplicates(db: Session) -> None:
    objs = (
        db.query(DataObject)
        .filter(DataObject.status.in_(["active", "pending_delete"]), DataObject.sha256 != "")
        .order_by(DataObject.id)
        .all()
    )
    groups: dict[str, list[DataObject]] = {}
    for o in objs:
        groups.setdefault(o.sha256, []).append(o)
    for items in groups.values():
        items.sort(key=lambda x: (x.is_backup, x.is_derived, x.version > 1, x.created_at or x.registered_at, x.id))
        canonical = items[0]
        for o in items:
            target = None if o.id == canonical.id else canonical.id
            if o.duplicate_of_id != target:
                o.duplicate_of_id = target
                if target is not None:
                    o.duplicate_confirmed = False
    db.commit()


def ingest_domain(db: Session) -> dict:
    ds_map = {d.id: d.code for d in db.query(Dataset).all()}
    objects = (
        db.query(DataObject)
        .filter(DataObject.status == "active", DataObject.is_backup.is_(False),
                DataObject.is_derived.is_(False), DataObject.duplicate_of_id.is_(None))
        .all()
    )
    stats: dict[str, int] = {}
    for obj in objects:
        code = ds_map.get(obj.dataset_id)
        if code not in DOMAIN_TABLES:
            continue
        parts = obj.rel_path.split("/")
        if len(parts) != 2 or parts[0] not in ("contracts", "clients", "claims", "payments"):
            continue
        path = settings.source_dir / obj.rel_path
        if not path.exists():
            continue
        model, fields = DOMAIN_TABLES[code]
        rows = _read_rows(path)
        db.query(model).filter(model.source_object_id == obj.id).delete()
        for row in rows:
            data = {}
            for field in fields:
                value = row.get(field, "")
                value = "" if value is None else str(value).strip()
                if code == "clients" and field in PII_FIELDS and value:
                    value = encrypt_value(value)
                data[field] = value
            db.add(model(source_object_id=obj.id, **data))
        stats[code] = stats.get(code, 0) + len(rows)
    db.commit()
    return stats
