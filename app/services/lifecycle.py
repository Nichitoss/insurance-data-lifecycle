import os
from datetime import timedelta

from bson import ObjectId
from sqlalchemy.orm import Session

from ..config import settings
from ..db import mongo_available, mongo_db
from ..models import (
    ClaimRecord, ClientRecord, DataObject, Dataset, LifecycleRequest,
    PaymentRecord, PolicyRecord, RetentionRule, User,
)
from ..utils import now
from . import anonymization
from .common import log_action


def recompute_retention(db: Session) -> int:
    rules = {r.category: r for r in db.query(RetentionRule).all()}
    datasets = {d.id: d for d in db.query(Dataset).all()}
    objs = db.query(DataObject).filter(DataObject.status == "active").all()
    count = 0
    for obj in objs:
        ds = datasets.get(obj.dataset_id)
        if not ds:
            continue
        rule = rules.get(ds.category)
        days = rule.retention_days if (rule and rule.enabled) else ds.retention_days
        base = obj.created_at or obj.registered_at or now()
        obj.retention_until = base + timedelta(days=days)
        count += 1
    db.commit()
    return count


def _remove_domain_records(db: Session, object_id: int) -> None:
    for model in (PolicyRecord, ClientRecord, ClaimRecord, PaymentRecord):
        db.query(model).filter(model.source_object_id == object_id).delete()


def _archive_object(db: Session, obj: DataObject, user) -> None:
    path = settings.source_dir / obj.rel_path
    payload = None
    if path.exists():
        import base64
        payload = base64.b64encode(path.read_bytes()).decode("ascii")
    if not mongo_available():
        raise RuntimeError("MongoDB недоступна — архивирование невозможно")
    doc = {
        "object_id": obj.id,
        "rel_path": obj.rel_path,
        "name": obj.name,
        "sha256": obj.sha256,
        "size_bytes": obj.size_bytes,
        "payload_b64": payload,
        "archived_at": now().isoformat(timespec="seconds"),
        "archived_by": getattr(user, "username", None) or "system",
    }
    result = mongo_db()["archive_objects"].insert_one(doc)
    obj.payload_ref = str(result.inserted_id)
    if path.exists():
        path.unlink()
    _remove_domain_records(db, obj.id)
    obj.status = "archived"
    obj.archived_at = now()


def _secure_delete_file(rel_path: str) -> None:
    path = settings.source_dir / rel_path
    if not path.exists():
        return
    size = path.stat().st_size
    if size:
        with path.open("r+b") as fh:
            fh.write(os.urandom(size))
            fh.flush()
            os.fsync(fh.fileno())
    path.unlink()


def _delete_object(db: Session, obj: DataObject, user) -> None:
    _secure_delete_file(obj.rel_path)
    if obj.payload_ref:
        try:
            mongo_db()["archive_objects"].delete_one({"_id": ObjectId(obj.payload_ref)})
        except Exception:
            pass
    _remove_domain_records(db, obj.id)
    obj.status = "deleted"
    obj.deleted_at = now()
    obj.payload_ref = None


def create_request(db: Session, obj: DataObject, request_type: str, user, reason: str = "") -> tuple[LifecycleRequest, bool]:
    existing = (
        db.query(LifecycleRequest)
        .filter(LifecycleRequest.object_id == obj.id, LifecycleRequest.request_type == request_type,
                LifecycleRequest.status.in_(["pending", "approved"]))
        .first()
    )
    if existing:
        return existing, False
    req = LifecycleRequest(
        object_id=obj.id, request_type=request_type, reason=reason[:500],
        requested_by=getattr(user, "id", None), requested_by_name=getattr(user, "username", None) or "system",
        requested_at=now(), status="pending",
    )
    db.add(req)
    if request_type == "delete" and obj.status == "active":
        obj.status = "pending_delete"
    db.commit()
    log_action(db, user, "lifecycle.request", "data_object", obj.id,
               f"тип={request_type}; причина: {reason}")
    return req, True


def auto_apply_retention(db: Session, user: User | None = None) -> dict:
    rules = {r.category: r for r in db.query(RetentionRule).all()}
    datasets = {d.id: d for d in db.query(Dataset).all()}
    current = now()
    expired = (
        db.query(DataObject)
        .filter(DataObject.status == "active", DataObject.retention_until.is_not(None),
                DataObject.retention_until < current)
        .all()
    )
    archived = 0
    delete_requests = 0
    skipped = 0
    errors = []
    for obj in expired:
        ds = datasets.get(obj.dataset_id)
        rule = rules.get(ds.category) if ds else None
        action = rule.action if (rule and rule.enabled) else "archive"
        if action == "archive":
            try:
                _archive_object(db, obj, user)
                archived += 1
            except Exception as exc:
                errors.append(f"{obj.name}: {exc}")
                db.rollback()
        else:
            req, created = create_request(
                db, obj, "delete", user, "Автоматически: истёк срок хранения по retention-правилу"
            )
            if created:
                delete_requests += 1
            else:
                skipped += 1
    log_action(db, user, "lifecycle.auto", "retention", "",
               f"архивировано: {archived}; заявок на удаление: {delete_requests}; пропущено: {skipped}; ошибок: {len(errors)}")
    return {"archived": archived, "delete_requests": delete_requests, "skipped": skipped, "errors": errors}


def decide_request(db: Session, req: LifecycleRequest, decision: str, admin_user: User, comment: str = "") -> tuple[bool, str]:
    if req.status != "pending":
        return False, f"Заявка #{req.id} уже обработана (статус: {req.status})"
    obj = db.get(DataObject, req.object_id)
    if obj is None:
        return False, "Объект данных не найден"
    if decision == "reject":
        req.status = "rejected"
        req.decided_by = admin_user.id
        req.decided_by_name = admin_user.username
        req.decided_at = now()
        req.comment = comment[:500]
        if obj.status == "pending_delete" and req.request_type == "delete":
            obj.status = "active"
        db.commit()
        log_action(db, admin_user, "lifecycle.reject", "lifecycle_request", req.id,
                   f"{req.request_type} объекта {obj.name}: {comment}")
        return True, f"Заявка #{req.id} отклонена"

    req.decided_by = admin_user.id
    req.decided_by_name = admin_user.username
    req.decided_at = now()
    req.status = "approved"
    req.comment = comment[:500]
    db.commit()
    try:
        if req.request_type == "archive":
            if obj.status != "archived":
                _archive_object(db, obj, admin_user)
            what = "архивирование в MongoDB"
        elif req.request_type == "delete":
            _delete_object(db, obj, admin_user)
            what = "безопасное удаление"
        elif req.request_type == "anonymize":
            stats = anonymization.anonymize_clients(db, admin_user, source_object_id=obj.id)
            obj.is_anonymized = True
            what = f"обезличивание ({stats['clients']} записей клиентов)"
        else:
            raise ValueError(f"неизвестный тип заявки: {req.request_type}")
        req.status = "executed"
        req.executed_by = admin_user.id
        req.executed_by_name = admin_user.username
        req.executed_at = now()
        db.commit()
        log_action(db, admin_user, "lifecycle.execute", "lifecycle_request", req.id,
                   f"{req.request_type} объекта {obj.name} (id={obj.id}): {what}")
        return True, f"Заявка #{req.id} исполнена: {what}"
    except Exception as exc:
        db.rollback()
        req = db.get(LifecycleRequest, req.id)
        req.status = "approved"
        req.comment = (comment + f" Ошибка исполнения: {exc}").strip()[:500]
        db.commit()
        log_action(db, admin_user, "lifecycle.error", "lifecycle_request", req.id, str(exc))
        return False, f"Ошибка исполнения заявки #{req.id}: {exc}"
