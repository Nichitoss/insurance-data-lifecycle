import csv
import io
import json

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session, joinedload

from ..db import get_db, mongo_available
from ..models import AuditLog, DataObject, Role, User
from ..security import require_roles, require_user
from ..services import metrics, quality, redundancy
from ..services.common import log_action
from ..templating import flash, render
from ..utils import fmt_dt

router = APIRouter()


@router.get("/")
def dashboard(request: Request, db: Session = Depends(get_db), user: User = Depends(require_user)):
    m = metrics.compute_metrics(db, save_snapshot=False)
    history = metrics.get_snapshots(limit=60)
    mongo_ok = mongo_available()
    users_count = db.query(User).count()
    return render(request, "dashboard.html", user=user, m=m, history=history,
                  mongo_ok=mongo_ok, users_count=users_count)


@router.post("/metrics/snapshot")
def save_snapshot(request: Request, db: Session = Depends(get_db),
                  user: User = Depends(require_roles(Role.STEWARD, Role.ADMIN))):
    m = metrics.compute_metrics(db, save_snapshot=True, user=user)
    if m["snapshot_saved"]:
        flash(request, f"Снимок метрик сохранён в MongoDB. Интегральный индекс: {m['index']}", "ok")
    else:
        flash(request, f"Снимок не сохранён: MongoDB недоступна ({m['mongo_error']})", "error")
    return RedirectResponse("/", status_code=303)


@router.get("/redundancy")
def redundancy_page(request: Request, db: Session = Depends(get_db), user: User = Depends(require_user)):
    dup_groups = redundancy.get_duplicates(db)
    versions = redundancy.get_versions(db)
    dark_objs, dark_days = redundancy.get_dark(db)
    expired = redundancy.get_expired(db)
    candidates = redundancy.get_candidates(db)
    datasets = {d.id: d for d in db.query(DataObject).options(joinedload(DataObject.dataset)).all()}
    owner_map = {o.id: (o.dataset.owner_id if o.dataset else None) for o in datasets.values()}
    requestable = set()
    if user.role == Role.OWNER.value:
        requestable = {oid for oid, owner_id in owner_map.items() if owner_id == user.id}
    elif user.role == Role.STEWARD.value:
        requestable = set(owner_map.keys())
    return render(
        request, "redundancy.html", user=user, dup_groups=dup_groups, versions=versions,
        dark_objs=dark_objs, dark_days=dark_days, expired=expired, candidates=candidates,
        requestable=requestable, is_steward=user.role == Role.STEWARD.value,
    )


@router.post("/redundancy/confirm/{obj_id}")
def confirm_duplicate(obj_id: int, request: Request, db: Session = Depends(get_db),
                      user: User = Depends(require_roles(Role.STEWARD))):
    obj = db.get(DataObject, obj_id)
    if not obj or not obj.duplicate_of_id:
        flash(request, "Объект не является дубликатом", "error")
        return RedirectResponse("/redundancy", status_code=303)
    obj.duplicate_confirmed = not obj.duplicate_confirmed
    db.commit()
    log_action(db, user, "redundancy.confirm", "data_object", obj.id,
               f"дубликат «{obj.name}»: подтверждение={'да' if obj.duplicate_confirmed else 'снято'}")
    flash(request, f"Дубликат «{obj.name}» {'подтверждён' if obj.duplicate_confirmed else 'снят с подтверждения'}", "ok")
    return RedirectResponse("/redundancy", status_code=303)


@router.post("/redundancy/confirm-all")
def confirm_all_duplicates(request: Request, db: Session = Depends(get_db),
                           user: User = Depends(require_roles(Role.STEWARD))):
    copies = db.query(DataObject).filter(DataObject.duplicate_of_id.is_not(None)).all()
    count = 0
    for obj in copies:
        if not obj.duplicate_confirmed:
            obj.duplicate_confirmed = True
            count += 1
    db.commit()
    log_action(db, user, "redundancy.confirm_all", "data_object", "", f"подтверждено дубликатов: {count}")
    flash(request, f"Подтверждено дубликатов: {count}", "ok")
    return RedirectResponse("/redundancy", status_code=303)


@router.get("/quality")
def quality_page(request: Request, table: str = "", db: Session = Depends(get_db),
                 user: User = Depends(require_user)):
    report = quality.evaluate(db, persist=True)
    problems = report["problems"]
    if table:
        problems = [p for p in problems if p["table"] == table]
    return render(request, "quality.html", user=user, report=report, problems=problems[:300],
                  shown=min(len(problems), 300), filtered_total=len(problems), table=table)


@router.post("/quality/run")
def quality_run(request: Request, db: Session = Depends(get_db),
                user: User = Depends(require_roles(Role.STEWARD, Role.ADMIN))):
    report = quality.evaluate(db, persist=True)
    t = report["totals"]
    log_action(db, user, "quality.run", "records", "",
               f"записей={t['total']}; с пустыми полями={t['empty']}; нарушений={t['verify']}; аномалий={t['anomaly']}")
    flash(request, f"Проверка выполнена: записей {t['total']}, с дефектами — "
                   f"пустые поля {t['empty']}, нарушения правил {t['verify']}, противоречия/аномалии {t['anomaly']}", "ok")
    return RedirectResponse("/quality", status_code=303)


def _audit_query(db: Session, action: str, username: str):
    query = db.query(AuditLog)
    if action:
        query = query.filter(AuditLog.action == action)
    if username:
        query = query.filter(AuditLog.username == username)
    return query


@router.get("/reports")
def reports_page(request: Request, action: str = "", username: str = "",
                 db: Session = Depends(get_db),
                 user: User = Depends(require_roles(Role.AUDITOR, Role.ADMIN))):
    query = _audit_query(db, action, username)
    logs = query.order_by(AuditLog.id.desc()).limit(300).all()
    actions = [r[0] for r in db.query(AuditLog.action).distinct().order_by(AuditLog.action).all()]
    usernames = [r[0] for r in db.query(AuditLog.username).distinct().order_by(AuditLog.username).all()]
    return render(request, "reports.html", user=user, logs=logs, actions=actions,
                  usernames=usernames, action=action, username=username)


@router.get("/reports/audit.csv")
def audit_csv(request: Request, action: str = "", username: str = "",
              db: Session = Depends(get_db),
              user: User = Depends(require_roles(Role.AUDITOR, Role.ADMIN))):
    logs = _audit_query(db, action, username).order_by(AuditLog.id.desc()).all()
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";")
    writer.writerow(["id", "created_at", "username", "action", "entity_type", "entity_id", "details"])
    for item in logs:
        writer.writerow([item.id, fmt_dt(item.created_at), item.username, item.action,
                         item.entity_type, item.entity_id, item.details])
    log_action(db, user, "report.export", "report", "audit.csv", f"строк: {len(logs)}")
    return Response(content="\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="audit_log.csv"'})


@router.get("/reports/audit.json")
def audit_json(request: Request, action: str = "", username: str = "",
               db: Session = Depends(get_db),
               user: User = Depends(require_roles(Role.AUDITOR, Role.ADMIN))):
    logs = _audit_query(db, action, username).order_by(AuditLog.id.desc()).all()
    data = [{"id": item.id, "created_at": fmt_dt(item.created_at), "username": item.username,
             "action": item.action, "entity_type": item.entity_type, "entity_id": item.entity_id,
             "details": item.details} for item in logs]
    log_action(db, user, "report.export", "report", "audit.json", f"строк: {len(data)}")
    return Response(content=json.dumps(data, ensure_ascii=False, indent=2),
                    media_type="application/json; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="audit_log.json"'})


@router.get("/reports/eco.json")
def eco_report(request: Request, db: Session = Depends(get_db),
               user: User = Depends(require_roles(Role.AUDITOR, Role.ADMIN))):
    m = metrics.compute_metrics(db, save_snapshot=False)
    payload = {
        "generated_at": fmt_dt(m["generated_at"]),
        "integral_index": m["index"],
        "grade": m["grade_label"],
        "weights": m["weights"],
        "toxicities": m["toxicities"],
        "contributions": m["contributions"],
        "volume": {"total_bytes": m["volume"]["total_bytes"], "total_count": m["volume"]["total_count"],
                   "by_category": m["volume"]["by_category"], "growth_rate": m["volume"]["growth_rate"]},
        "redundancy": m["redundancy"],
        "freshness": m["freshness"],
        "quality": {"total_records": m["quality"]["total_records"], "shares": m["quality"]["shares"],
                    "totals": m["quality"]["totals"], "by_table": m["quality"]["by_table"]},
        "cost": m["cost"],
        "recommendations": m["recommendations"],
        "forecast": m["forecast"],
    }
    log_action(db, user, "report.export", "report", "eco_report.json", f"индекс={m['index']}")
    return Response(content=json.dumps(payload, ensure_ascii=False, indent=2, default=str),
                    media_type="application/json; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="eco_report.json"'})
