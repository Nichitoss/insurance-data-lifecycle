import hashlib
import json
from datetime import datetime

from bson import ObjectId
from sqlalchemy import DateTime, inspect
from sqlalchemy.orm import Session

from ..config import settings
from ..db import mongo_available, mongo_db
from ..models import (
    Backup, ClaimRecord, ClientRecord, DataObject, Dataset, LifecycleRequest,
    PaymentRecord, PolicyRecord, RetentionRule, Setting, User,
)
from ..utils import now, parse_dt
from .common import log_action

MODELS = {
    "users": User,
    "datasets": Dataset,
    "data_objects": DataObject,
    "clients": ClientRecord,
    "policies": PolicyRecord,
    "claims": ClaimRecord,
    "payments": PaymentRecord,
    "retention_rules": RetentionRule,
    "lifecycle_requests": LifecycleRequest,
    "settings": Setting,
}
DELETE_ORDER = [
    "payments", "claims", "policies", "clients", "lifecycle_requests",
    "data_objects", "datasets", "retention_rules", "users", "settings",
]
MONGO_COLLECTIONS = ("archive_objects", "metric_snapshots")


def _row_to_dict(obj) -> dict:
    result = {}
    for col in inspect(obj).mapper.column_attrs:
        value = getattr(obj, col.key)
        if isinstance(value, datetime):
            value = value.isoformat()
        result[col.key] = value
    return result


def _dump_mongo(since: datetime | None = None) -> dict:
    result = {coll: [] for coll in MONGO_COLLECTIONS}
    if not mongo_available():
        return result
    try:
        mdb = mongo_db()
        for coll in MONGO_COLLECTIONS:
            docs = []
            for doc in mdb[coll].find():
                doc["_id"] = str(doc["_id"])
                if since is not None:
                    stamp = doc.get("archived_at") or doc.get("ts") or ""
                    if str(stamp) <= since.isoformat():
                        continue
                docs.append(doc)
            result[coll] = docs
    except Exception:
        pass
    return result


def create_backup(db: Session, backup_type: str, user) -> Backup:
    if backup_type not in ("full", "incremental"):
        raise ValueError("Недопустимый тип резервной копии")
    settings.backup_dir.mkdir(parents=True, exist_ok=True)
    ts = now()
    last = db.query(Backup).order_by(Backup.id.desc()).first()
    if backup_type == "incremental" and last is None:
        raise ValueError("Нет базовой копии: сначала создайте полную резервную копию")

    payload = {
        "type": backup_type,
        "created_at": ts.isoformat(),
        "tables": {},
        "mongo": {coll: [] for coll in MONGO_COLLECTIONS},
    }
    if backup_type == "incremental":
        payload["base_id"] = last.id
        payload["base_created_at"] = last.created_at.isoformat()

    for tname, model in MODELS.items():
        if backup_type == "full":
            rows = [_row_to_dict(r) for r in db.query(model).all()]
        else:
            cols = model.__table__.columns
            if "updated_at" in cols:
                rows = [_row_to_dict(r) for r in db.query(model).filter(model.updated_at > last.created_at).all()]
            else:
                rows = [_row_to_dict(r) for r in db.query(model).all()]
        payload["tables"][tname] = rows
    payload["mongo"] = _dump_mongo(None if backup_type == "full" else last.created_at)

    file_name = f"backup_{backup_type}_{ts:%Y%m%d_%H%M%S}.json"
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    (settings.backup_dir / file_name).write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()

    details = {
        "tables": {t: len(rows) for t, rows in payload["tables"].items()},
        "mongo": {c: len(docs) for c, docs in payload["mongo"].items()},
    }
    if backup_type == "incremental":
        details["base_id"] = last.id

    backup = Backup(
        backup_type=backup_type, file_name=file_name, size_bytes=len(raw),
        manifest_sha256=digest, status="created", created_by=getattr(user, "username", "system"),
        created_at=ts, details=json.dumps(details, ensure_ascii=False),
    )
    db.add(backup)
    db.commit()
    log_action(db, user, "backup.create", "backup", backup.id,
               f"тип={backup_type}; файл={file_name}; размер={len(raw)} байт; SHA-256={digest[:16]}…")
    return backup


def verify_backup(db: Session, backup: Backup, user) -> tuple[bool, str]:
    path = settings.backup_dir / backup.file_name
    if not path.exists():
        backup.status = "failed"
        backup.verified_at = now()
        db.commit()
        log_action(db, user, "backup.verify", "backup", backup.id, "файл копии отсутствует")
        return False, f"Файл копии «{backup.file_name}» отсутствует"
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    integrity_ok = digest == backup.manifest_sha256
    structure_ok = True
    try:
        json.loads(raw.decode("utf-8"))
    except Exception:
        structure_ok = False
    ok = integrity_ok and structure_ok
    backup.status = "verified" if ok else "failed"
    backup.verified_at = now()
    db.commit()
    message = (
        "Целостность подтверждена: SHA-256 совпадает, структура JSON корректна"
        if ok else "Проверка не пройдена: повреждение файла или несовпадение SHA-256"
    )
    log_action(db, user, "backup.verify", "backup", backup.id, message)
    return ok, message


def _convert_row(model, row: dict) -> dict:
    result = {}
    for col in model.__table__.columns:
        value = row.get(col.key)
        if value is not None and isinstance(col.type, DateTime) and isinstance(value, str):
            value = parse_dt(value)
        result[col.key] = value
    return result


def restore_backup(db: Session, backup: Backup, user) -> tuple[bool, str]:
    all_backups = db.query(Backup).filter(Backup.id <= backup.id).order_by(Backup.id).all()
    full_index = None
    for i, item in enumerate(all_backups):
        if item.backup_type == "full":
            full_index = i
    if full_index is None:
        return False, "Для восстановления не найдена полная резервная копия"
    chain = all_backups[full_index:]

    payloads = []
    for item in chain:
        path = settings.backup_dir / item.file_name
        if not path.exists():
            return False, f"Файл копии #{item.id} («{item.file_name}») отсутствует"
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != item.manifest_sha256:
            item.status = "failed"
            item.verified_at = now()
            db.commit()
            return False, f"Копия #{item.id} повреждена: SHA-256 не совпадает"
        payloads.append((item, json.loads(raw.decode("utf-8"))))

    applied = []
    try:
        for tname in DELETE_ORDER:
            model = MODELS[tname]
            db.query(model).delete()
        db.flush()
        for item, payload in payloads:
            for tname, model in MODELS.items():
                rows = payload.get("tables", {}).get(tname, [])
                if not rows:
                    continue
                converted = [_convert_row(model, r) for r in rows]
                if item.backup_type == "incremental":
                    pk = model.__table__.primary_key.columns.keys()[0]
                    ids = [r[pk] for r in converted]
                    db.execute(model.__table__.delete().where(model.__table__.c[pk].in_(ids)))
                db.execute(model.__table__.insert(), converted)
            applied.append(item.id)
        db.commit()
    except Exception as exc:
        db.rollback()
        log_action(db, user, "backup.restore.error", "backup", backup.id, str(exc))
        return False, f"Ошибка восстановления: {exc}"

    mongo_note = "MongoDB недоступна — данные Mongo не восстановлены"
    if mongo_available():
        try:
            mdb = mongo_db()
            merged: dict[str, dict[str, dict]] = {coll: {} for coll in MONGO_COLLECTIONS}
            for _, payload in payloads:
                for coll in MONGO_COLLECTIONS:
                    for doc in payload.get("mongo", {}).get(coll, []):
                        key = str(doc.get("_id"))
                        doc["_id"] = ObjectId(key) if ObjectId.is_valid(key) else key
                        merged[coll][key] = doc
            for coll in MONGO_COLLECTIONS:
                mdb[coll].delete_many({})
                if merged[coll]:
                    mdb[coll].insert_many(list(merged[coll].values()))
            mongo_note = "коллекции MongoDB восстановлены"
        except Exception as exc:
            mongo_note = f"ошибка восстановления MongoDB: {exc}"

    backup.status = "restored"
    backup.restored_at = now()
    backup.verified_at = backup.verified_at or now()
    db.commit()
    log_action(db, user, "backup.restore", "backup", backup.id,
               f"цепочка копий: {applied}; {mongo_note}")
    return True, f"Восстановление выполнено по цепочке копий {applied}; {mongo_note}"
