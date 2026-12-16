import math
import secrets

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import asc, desc, or_
from sqlalchemy.orm import Session, joinedload

from ..db import get_db
from ..models import (
    ClaimRecord, ClientRecord, DataObject, Dataset, LifecycleRequest, PaymentRecord,
    PolicyRecord, RetentionRule, Role, User,
)
from ..security import ForbiddenError, decrypt_value, require_roles, require_user
from ..services import inventory
from ..services.common import log_action
from ..services.lifecycle import _remove_domain_records
from ..templating import flash, render
from ..utils import now, parse_dt

router = APIRouter()
PER_PAGE = 50

SORT_FIELDS = {
    "name": DataObject.name,
    "size": DataObject.size_bytes,
    "created": DataObject.created_at,
    "accessed": DataObject.last_accessed_at,
    "modified": DataObject.modified_at,
    "status": DataObject.status,
    "version": DataObject.version,
    "category": Dataset.category,
}

RECORD_TABLES = {
    "policies": (PolicyRecord, "Договоры страхования",
                 ["policy_number", "client_ref", "insurance_type", "start_date", "end_date",
                  "insured_sum", "premium", "status", "department", "channel"]),
    "clients": (ClientRecord, "Клиенты (ПДн)",
                ["client_ref", "full_name", "birth_date", "passport", "phone", "email", "region"]),
    "claims": (ClaimRecord, "Страховые случаи",
               ["claim_number", "policy_number", "event_date", "claim_amount", "payout_amount",
                "status", "reason"]),
    "payments": (PaymentRecord, "Платежи",
                 ["payment_number", "policy_number", "payment_date", "amount", "method"]),
}
COLUMN_LABELS = {
    "policy_number": "Полис", "client_ref": "Клиент", "insurance_type": "Вид страхования",
    "start_date": "Начало", "end_date": "Окончание", "insured_sum": "Страховая сумма",
    "premium": "Премия", "status": "Статус", "department": "Подразделение", "channel": "Канал",
    "full_name": "ФИО", "birth_date": "Дата рождения", "passport": "Паспорт", "phone": "Телефон",
    "email": "Email", "region": "Регион", "claim_number": "Заявление", "event_date": "Дата события",
    "claim_amount": "Сумма ущерба", "payout_amount": "Выплата", "reason": "Причина",
    "payment_number": "Платёж", "payment_date": "Дата платежа", "amount": "Сумма", "method": "Способ",
}
PII_COLUMNS = {"full_name", "passport", "phone", "email"}


def _can_edit(user: User, obj: DataObject) -> bool:
    if user.role == Role.STEWARD.value:
        return True
    if user.role == Role.OWNER.value and obj.dataset and obj.dataset.owner_id == user.id:
        return True
    return False


def _allowed_datasets(db: Session, user: User) -> list[Dataset]:
    query = db.query(Dataset).order_by(Dataset.id)
    if user.role == Role.OWNER.value:
        query = query.filter(Dataset.owner_id == user.id)
    return query.all()


def _retention_for(db: Session, ds: Dataset, base_dt):
    from datetime import timedelta
    rule = db.query(RetentionRule).filter(RetentionRule.category == ds.category).first()
    days = rule.retention_days if (rule and rule.enabled) else ds.retention_days
    return base_dt + timedelta(days=days)


@router.get("/catalog")
def catalog_page(request: Request, q: str = "", category: str = "", ftype: str = "",
                 status: str = "", sort: str = "name", order: str = "asc", page: int = 1,
                 db: Session = Depends(get_db), user: User = Depends(require_user)):
    query = (
        db.query(DataObject)
        .join(Dataset, DataObject.dataset_id == Dataset.id)
        .options(joinedload(DataObject.dataset))
    )
    if q.strip():
        pattern = f"%{q.strip()}%"
        query = query.filter(or_(
            DataObject.name.ilike(pattern), DataObject.rel_path.ilike(pattern),
            DataObject.sha256.ilike(pattern), DataObject.md5.ilike(pattern),
        ))
    if category:
        query = query.filter(Dataset.category == category)
    if ftype:
        query = query.filter(DataObject.file_type == ftype)
    if status:
        query = query.filter(DataObject.status == status)
    total = query.count()
    pages = max(1, math.ceil(total / PER_PAGE))
    page = max(1, min(page, pages))
    col = SORT_FIELDS.get(sort, DataObject.name)
    direction = desc if order == "desc" else asc
    items = query.order_by(direction(col), DataObject.id).offset((page - 1) * PER_PAGE).limit(PER_PAGE).all()

    categories = [r[0] for r in db.query(Dataset.category).distinct().order_by(Dataset.category).all()]
    ftypes = [r[0] for r in db.query(DataObject.file_type).distinct().order_by(DataObject.file_type).all() if r[0]]
    return render(
        request, "catalog.html", user=user, items=items, total=total, page=page, pages=pages,
        q=q, category=category, ftype=ftype, status=status, sort=sort, order=order,
        categories=categories, ftypes=ftypes,
        editable_ids={o.id for o in items if _can_edit(user, o)},
        can_create=user.role in (Role.OWNER.value, Role.STEWARD.value),
        can_manage=user.role in (Role.STEWARD.value, Role.ADMIN.value),
    )


@router.post("/catalog/scan")
def catalog_scan(request: Request, db: Session = Depends(get_db),
                 user: User = Depends(require_roles(Role.STEWARD, Role.ADMIN))):
    try:
        result = inventory.scan_source(db, user)
        flash(request, f"Инвентаризация завершена: файлов {result['total']}, новых {result['new']}, "
                       f"обновлено {result['updated']}, загружено записей {result['ingested']}", "ok")
    except Exception as exc:
        flash(request, f"Ошибка инвентаризации: {exc}", "error")
    return RedirectResponse("/catalog", status_code=303)


@router.get("/catalog/new")
def object_new_page(request: Request, db: Session = Depends(get_db),
                    user: User = Depends(require_roles(Role.OWNER, Role.STEWARD))):
    return render(request, "object_form.html", user=user, obj=None,
                  datasets=_allowed_datasets(db, user), error=None)


@router.post("/catalog/new")
def object_new_submit(request: Request, name: str = Form(""), dataset_id: int = Form(0),
                      file_type: str = Form(""), size_bytes: str = Form("0"),
                      last_accessed: str = Form(""),
                      db: Session = Depends(get_db),
                      user: User = Depends(require_roles(Role.OWNER, Role.STEWARD))):
    datasets = _allowed_datasets(db, user)
    ds = next((d for d in datasets if d.id == dataset_id), None)
    error = None
    try:
        size = int(size_bytes or 0)
    except ValueError:
        size = -1
    accessed_dt = parse_dt(last_accessed) if last_accessed.strip() else now()
    if not name.strip():
        error = "Укажите наименование объекта"
    elif ds is None:
        error = "Выберите допустимый набор данных"
    elif size < 0:
        error = "Объём должен быть неотрицательным целым числом"
    elif last_accessed.strip() and accessed_dt is None:
        error = "Некорректная дата последнего обращения (формат ГГГГ-ММ-ДД)"
    if error:
        return render(request, "object_form.html", user=user, obj=None, datasets=datasets, error=error, status_code=400)
    created = now()
    obj = DataObject(
        dataset_id=ds.id, name=name.strip(), rel_path=f"manual/{secrets.token_hex(4)}_{name.strip()}",
        file_type=file_type.strip().lower().lstrip(".") or "other", size_bytes=size,
        md5="", sha256="", version=1, is_backup=False, is_derived=False, status="active",
        created_at=created, modified_at=created, last_accessed_at=accessed_dt,
        retention_until=_retention_for(db, ds, created), registered_at=created,
    )
    db.add(obj)
    db.commit()
    log_action(db, user, "object.create", "data_object", obj.id,
               f"объект «{obj.name}», набор «{ds.name}», размер {obj.size_bytes} байт")
    flash(request, f"Объект «{obj.name}» добавлен в каталог", "ok")
    return RedirectResponse("/catalog", status_code=303)


@router.get("/catalog/{obj_id}/edit")
def object_edit_page(obj_id: int, request: Request, db: Session = Depends(get_db),
                     user: User = Depends(require_roles(Role.OWNER, Role.STEWARD))):
    obj = db.query(DataObject).options(joinedload(DataObject.dataset)).filter(DataObject.id == obj_id).first()
    if not obj:
        raise HTTPException(status_code=404, detail="Объект не найден")
    if not _can_edit(user, obj):
        raise ForbiddenError()
    return render(request, "object_form.html", user=user, obj=obj,
                  datasets=_allowed_datasets(db, user), error=None)


@router.post("/catalog/{obj_id}/edit")
def object_edit_submit(obj_id: int, request: Request, name: str = Form(""), dataset_id: int = Form(0),
                       file_type: str = Form(""), size_bytes: str = Form("0"),
                       last_accessed: str = Form(""),
                       db: Session = Depends(get_db),
                       user: User = Depends(require_roles(Role.OWNER, Role.STEWARD))):
    obj = db.query(DataObject).options(joinedload(DataObject.dataset)).filter(DataObject.id == obj_id).first()
    if not obj:
        raise HTTPException(status_code=404, detail="Объект не найден")
    if not _can_edit(user, obj):
        raise ForbiddenError()
    datasets = _allowed_datasets(db, user)
    ds = next((d for d in datasets if d.id == dataset_id), None)
    try:
        size = int(size_bytes or 0)
    except ValueError:
        size = -1
    accessed_dt = parse_dt(last_accessed) if last_accessed.strip() else obj.last_accessed_at
    error = None
    if not name.strip():
        error = "Укажите наименование объекта"
    elif ds is None:
        error = "Выберите допустимый набор данных"
    elif size < 0:
        error = "Объём должен быть неотрицательным целым числом"
    elif last_accessed.strip() and accessed_dt is None:
        error = "Некорректная дата последнего обращения (формат ГГГГ-ММ-ДД)"
    if error:
        return render(request, "object_form.html", user=user, obj=obj, datasets=datasets, error=error, status_code=400)
    changes = []
    for label, field, new_value in (
        ("наименование", "name", name.strip()),
        ("тип", "file_type", file_type.strip().lower().lstrip(".") or "other"),
        ("объём", "size_bytes", size),
        ("дата обращения", "last_accessed_at", accessed_dt),
        ("набор", "dataset_id", ds.id),
    ):
        old_value = getattr(obj, field)
        if old_value != new_value:
            setattr(obj, field, new_value)
            changes.append(f"{label}: {old_value} → {new_value}")
    db.commit()
    log_action(db, user, "object.update", "data_object", obj.id,
               "; ".join(changes) if changes else "изменений нет")
    flash(request, f"Объект «{obj.name}» обновлён" + ("" if changes else " (без изменений)"), "ok")
    return RedirectResponse("/catalog", status_code=303)


@router.post("/catalog/{obj_id}/delete")
def object_delete(obj_id: int, request: Request, db: Session = Depends(get_db),
                  user: User = Depends(require_roles(Role.OWNER, Role.STEWARD))):
    obj = db.query(DataObject).options(joinedload(DataObject.dataset)).filter(DataObject.id == obj_id).first()
    if not obj:
        flash(request, "Объект не найден", "error")
        return RedirectResponse("/catalog", status_code=303)
    if not _can_edit(user, obj):
        raise ForbiddenError()
    name = obj.name
    _remove_domain_records(db, obj.id)
    db.query(LifecycleRequest).filter(LifecycleRequest.object_id == obj.id).delete()
    db.query(DataObject).filter(DataObject.duplicate_of_id == obj.id).update({"duplicate_of_id": None, "duplicate_confirmed": False})
    db.delete(obj)
    db.commit()
    log_action(db, user, "object.delete", "data_object", obj_id, f"удаление объекта «{name}» из каталога БД")
    flash(request, f"Объект «{name}» удалён из базы данных", "ok")
    return RedirectResponse("/catalog", status_code=303)


@router.get("/records")
def records_page(request: Request, table: str = "policies", q: str = "", page: int = 1,
                 db: Session = Depends(get_db), user: User = Depends(require_user)):
    if table not in RECORD_TABLES:
        table = "policies"
    model, title, columns = RECORD_TABLES[table]
    query = db.query(model)
    search_columns = ["client_ref", "region"] if table == "clients" else columns
    if q.strip():
        pattern = f"%{q.strip()}%"
        query = query.filter(or_(*[getattr(model, c).ilike(pattern) for c in search_columns]))
    total = query.count()
    pages = max(1, math.ceil(total / PER_PAGE))
    page = max(1, min(page, pages))
    records = query.order_by(model.id).offset((page - 1) * PER_PAGE).limit(PER_PAGE).all()
    rows = []
    for rec in records:
        row = {}
        for col in columns:
            value = getattr(rec, col) or ""
            if table == "clients" and col in PII_COLUMNS:
                value = decrypt_value(value)
            row[col] = value
        rows.append({"id": rec.id, "cells": row,
                     "flags": [f for f in (rec.quality_flags or "").split(",") if f]})
    return render(request, "records.html", user=user, table=table, title=title, columns=columns,
                  rows=rows, total=total, page=page, pages=pages, q=q, tables=RECORD_TABLES,
                  labels=COLUMN_LABELS)
