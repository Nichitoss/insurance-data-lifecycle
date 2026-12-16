from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session, joinedload

from ..db import get_db, mongo_available
from ..models import DataObject, LifecycleRequest, RetentionRule, Role, User
from ..security import require_roles, require_user
from ..services import anonymization, lifecycle as lifecycle_svc
from ..services.common import log_action
from ..templating import flash, render

router = APIRouter()


def _safe_next(value: str) -> str:
    if value and value.startswith("/") and not value.startswith("//"):
        return value
    return "/lifecycle"


@router.get("/lifecycle")
def lifecycle_page(request: Request, db: Session = Depends(get_db), user: User = Depends(require_user)):
    rules = db.query(RetentionRule).order_by(RetentionRule.id).all()
    requests = (
        db.query(LifecycleRequest)
        .options(joinedload(LifecycleRequest.data_object))
        .order_by(LifecycleRequest.id.desc())
        .all()
    )
    counts = {
        "pending": sum(1 for r in requests if r.status == "pending"),
        "approved": sum(1 for r in requests if r.status == "approved"),
        "executed": sum(1 for r in requests if r.status == "executed"),
        "rejected": sum(1 for r in requests if r.status == "rejected"),
    }
    archived = db.query(DataObject).filter(DataObject.status == "archived").count()
    deleted = db.query(DataObject).filter(DataObject.status == "deleted").count()
    pending_delete = db.query(DataObject).filter(DataObject.status == "pending_delete").count()
    anonymized_clients = db.query(DataObject).filter(DataObject.is_anonymized.is_(True)).count()
    return render(
        request, "lifecycle.html", user=user, rules=rules, requests=requests, counts=counts,
        archived=archived, deleted=deleted, pending_delete=pending_delete,
        anonymized_objects=anonymized_clients, mongo_ok=mongo_available(),
    )


@router.post("/lifecycle/rules/{rule_id}")
def rule_update(rule_id: int, request: Request, retention_days: str = Form(""),
                action: str = Form("archive"), enabled: str = Form(""),
                db: Session = Depends(get_db),
                user: User = Depends(require_roles(Role.STEWARD))):
    rule = db.get(RetentionRule, rule_id)
    if not rule:
        flash(request, "Правило хранения не найдено", "error")
        return RedirectResponse("/lifecycle", status_code=303)
    try:
        days = int(retention_days)
    except ValueError:
        days = -1
    if days < 1 or days > 36500:
        flash(request, "Срок хранения должен быть целым числом от 1 до 36500 дней", "error")
        return RedirectResponse("/lifecycle", status_code=303)
    if action not in ("archive", "delete"):
        flash(request, "Недопустимое действие правила", "error")
        return RedirectResponse("/lifecycle", status_code=303)
    rule.retention_days = days
    rule.action = action
    rule.enabled = enabled == "on"
    rule.updated_by = user.username
    db.commit()
    recalculated = lifecycle_svc.recompute_retention(db)
    log_action(db, user, "rules.update", "retention_rule", rule.id,
               f"категория «{rule.category}»: срок={days} дн., действие={action}, включено={rule.enabled}; пересчитано объектов={recalculated}")
    flash(request, f"Правило «{rule.category}» обновлено, сроки хранения пересчитаны для {recalculated} объектов", "ok")
    return RedirectResponse("/lifecycle", status_code=303)


@router.post("/lifecycle/auto")
def lifecycle_auto(request: Request, db: Session = Depends(get_db),
                   user: User = Depends(require_roles(Role.STEWARD, Role.ADMIN))):
    result = lifecycle_svc.auto_apply_retention(db, user)
    message = (f"Автоправила выполнены: архивировано {result['archived']}, "
               f"создано заявок на удаление {result['delete_requests']}, пропущено {result['skipped']}")
    if result["errors"]:
        message += f"; ошибок: {len(result['errors'])} ({result['errors'][0]})"
        flash(request, message, "error")
    else:
        flash(request, message, "ok")
    return RedirectResponse("/lifecycle", status_code=303)


@router.post("/lifecycle/requests")
def request_create(request: Request, object_id: str = Form(""), request_type: str = Form("archive"),
                   reason: str = Form(""), next: str = Form("/lifecycle"),
                   db: Session = Depends(get_db),
                   user: User = Depends(require_roles(Role.OWNER, Role.STEWARD))):
    back = _safe_next(next)
    try:
        oid = int(object_id)
    except ValueError:
        flash(request, "Укажите корректный идентификатор объекта", "error")
        return RedirectResponse(back, status_code=303)
    obj = db.query(DataObject).options(joinedload(DataObject.dataset)).filter(DataObject.id == oid).first()
    if not obj:
        flash(request, f"Объект #{oid} не найден", "error")
        return RedirectResponse(back, status_code=303)
    if user.role == Role.OWNER.value and (not obj.dataset or obj.dataset.owner_id != user.id):
        flash(request, "Владелец данных может запрашивать операции только по собственным наборам данных", "error")
        return RedirectResponse(back, status_code=303)
    if request_type not in ("archive", "delete", "anonymize"):
        flash(request, "Недопустимый тип заявки", "error")
        return RedirectResponse(back, status_code=303)
    if obj.status == "deleted":
        flash(request, "Объект уже удалён", "error")
        return RedirectResponse(back, status_code=303)
    if request_type == "archive" and obj.status == "archived":
        flash(request, f"Объект «{obj.name}» уже находится в архиве", "error")
        return RedirectResponse(back, status_code=303)
    if request_type == "anonymize" and obj.dataset and obj.dataset.sensitivity != "pii":
        flash(request, "Обезличивание применимо только к наборам данных, содержащим ПДн", "error")
        return RedirectResponse(back, status_code=303)
    req, created = lifecycle_svc.create_request(db, obj, request_type, user, reason.strip())
    if created:
        flash(request, f"Заявка #{req.id} на {req.request_type} объекта «{obj.name}» создана и ожидает решения администратора хранилища", "ok")
    else:
        flash(request, f"Активная заявка #{req.id} по этому объекту уже существует", "info")
    return RedirectResponse(back, status_code=303)


@router.post("/lifecycle/requests/{req_id}/decide")
def request_decide(req_id: int, request: Request, decision: str = Form("reject"),
                   comment: str = Form(""), db: Session = Depends(get_db),
                   user: User = Depends(require_roles(Role.ADMIN))):
    req = db.get(LifecycleRequest, req_id)
    if not req:
        flash(request, "Заявка не найдена", "error")
        return RedirectResponse("/lifecycle", status_code=303)
    if decision not in ("approve", "reject"):
        flash(request, "Недопустимое решение", "error")
        return RedirectResponse("/lifecycle", status_code=303)
    ok, message = lifecycle_svc.decide_request(db, req, decision, user, comment.strip())
    flash(request, message, "ok" if ok else "error")
    return RedirectResponse("/lifecycle", status_code=303)


@router.post("/lifecycle/anonymize")
def anonymize_pii(request: Request, db: Session = Depends(get_db),
                  user: User = Depends(require_roles(Role.ADMIN))):
    stats = anonymization.anonymize_clients(db, user)
    flash(request, f"Обезличивание выполнено: обработано записей клиентов — {stats['clients']}, "
                   f"помечено объектов — {stats['objects']}", "ok")
    return RedirectResponse("/lifecycle", status_code=303)
