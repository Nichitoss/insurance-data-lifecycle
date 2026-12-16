import hashlib

from sqlalchemy.orm import Session

from ..models import ClientRecord, DataObject, Dataset
from ..security import decrypt_value
from .common import log_action


def _token(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:4].upper()


def anonymize_clients(db: Session, user=None, source_object_id: int | None = None) -> dict:
    query = db.query(ClientRecord).filter(ClientRecord.is_anonymized.is_(False))
    if source_object_id is not None:
        query = query.filter(ClientRecord.source_object_id == source_object_id)
    records = query.all()
    count = 0
    for r in records:
        ref = decrypt_value(r.client_ref or "")
        full_name = decrypt_value(r.full_name or "")
        passport = decrypt_value(r.passport or "")
        phone = decrypt_value(r.phone or "")
        email = decrypt_value(r.email or "")
        token = _token(ref or str(r.id))
        if full_name:
            r.full_name = f"Клиент #{token}"
        if passport:
            r.passport = f"**** {_token(passport)}"
        if phone:
            r.phone = f"+7*** ***-**{_token(phone)[:2]}"
        if email:
            r.email = f"anon_{token.lower()}@anon.local"
        birth = (r.birth_date or "").strip()
        if len(birth) == 10 and birth[4] == "-":
            r.birth_date = f"{birth[:4]}-01-01"
        r.is_anonymized = True
        count += 1

    marked_objects = 0
    if source_object_id is not None:
        obj = db.get(DataObject, source_object_id)
        if obj and not obj.is_anonymized:
            obj.is_anonymized = True
            marked_objects = 1
    else:
        pii_dataset_ids = [d.id for d in db.query(Dataset).filter(Dataset.sensitivity == "pii").all()]
        if pii_dataset_ids:
            for obj in db.query(DataObject).filter(DataObject.dataset_id.in_(pii_dataset_ids),
                                                   DataObject.is_anonymized.is_(False)).all():
                obj.is_anonymized = True
                marked_objects += 1

    db.commit()
    log_action(db, user, "anonymize.clients", "clients", str(source_object_id or ""),
               f"обезличено записей клиентов: {count}; помечено объектов: {marked_objects}")
    return {"clients": count, "objects": marked_objects}
