import json

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Backup, DEFAULT_SETTINGS, Role, Setting, User
from ..security import require_roles, require_user
from ..services import backup as backup_svc
from ..services.common import ensure_settings, log_action
from ..templating import flash, render

router = APIRouter()


@router.get("/admin/users")
def users_page(request: Request, db: Session = Depends(get_db),
               user: User = Depends(require_roles(Role.ADMIN))):
    users = db.query(User).order_by(User.id).all()
    return render(request, "admin_users.html", user=user, users=users, roles=list(Role))


@router.post("/admin/users/{uid}/role")
def user_role(uid: int, request: Request, role: str = Form(""), db: Session = Depends(get_db),
              user: User = Depends(require_roles(Role.ADMIN))):
    target = db.get(User, uid)
    valid = {r.value for r in Role}
    if not target:
        flash(request, "Пользователь не найден", "error")
    elif role not in valid:
        flash(request, "Недопустимая роль", "error")
    elif target.id == user.id and role != Role.ADMIN.value:
        flash(request, "Нельзя снять роль администратора с собственной учётной записи", "error")
    elif target.role == role:
        flash(request, "Роль не изменилась", "info")
    else:
        old_role = target.role
        target.role = role
        db.commit()
        log_action(db, user, "user.role", "user", target.id, f"роль {old_role} → {role}")
        flash(request, f"Роль пользователя {target.username} изменена: {old_role} → {role}", "ok")
    return RedirectResponse("/admin/users", status_code=303)


@router.post("/admin/users/{uid}/toggle")
def user_toggle(uid: int, request: Request, db: Session = Depends(get_db),
                user: User = Depends(require_roles(Role.ADMIN))):
    target = db.get(User, uid)
    if not target:
        flash(request, "Пользователь не найден", "error")
    elif target.id == user.id:
        flash(request, "Нельзя заблокировать собственную учётную запись", "error")
    else:
        target.is_active = not target.is_active
        db.commit()
        log_action(db, user, "user.toggle", "user", target.id,
                   f"учётная запись {'активирована' if target.is_active else 'заблокирована'}")
        flash(request, f"Пользователь {target.username} {'активирован' if target.is_active else 'заблокирован'}", "ok")
    return RedirectResponse("/admin/users", status_code=303)


@router.get("/backups")
def backups_page(request: Request, db: Session = Depends(get_db),
                 user: User = Depends(require_roles(Role.ADMIN))):
    items = db.query(Backup).order_by(Backup.id.desc()).all()
    rows = []
    for item in items:
        try:
            details = json.loads(item.details or "{}")
        except Exception:
            details = {}
        rows.append({"backup": item, "details": details})
    return render(request, "backups.html", user=user, rows=rows)


@router.post("/backups/create")
def backups_create(request: Request, backup_type: str = Form("full"),
                   db: Session = Depends(get_db),
                   user: User = Depends(require_roles(Role.ADMIN))):
    try:
        backup = backup_svc.create_backup(db, backup_type, user)
        flash(request, f"Резервная копия #{backup.id} ({backup.backup_type}) создана: {backup.file_name}, "
                       f"{backup.size_bytes} байт", "ok")
    except ValueError as exc:
        flash(request, str(exc), "error")
    except Exception as exc:
        flash(request, f"Ошибка создания копии: {exc}", "error")
    return RedirectResponse("/backups", status_code=303)


@router.post("/backups/{backup_id}/verify")
def backups_verify(backup_id: int, request: Request, db: Session = Depends(get_db),
                   user: User = Depends(require_roles(Role.ADMIN))):
    backup = db.get(Backup, backup_id)
    if not backup:
        flash(request, "Резервная копия не найдена", "error")
    else:
        ok, message = backup_svc.verify_backup(db, backup, user)
        flash(request, f"Копия #{backup_id}: {message}", "ok" if ok else "error")
    return RedirectResponse("/backups", status_code=303)


@router.post("/backups/{backup_id}/restore")
def backups_restore(backup_id: int, request: Request, db: Session = Depends(get_db),
                    user: User = Depends(require_roles(Role.ADMIN))):
    backup = db.get(Backup, backup_id)
    if not backup:
        flash(request, "Резервная копия не найдена", "error")
    else:
        ok, message = backup_svc.restore_backup(db, backup, user)
        flash(request, f"Копия #{backup_id}: {message}", "ok" if ok else "error")
    return RedirectResponse("/backups", status_code=303)


@router.get("/settings")
def settings_page(request: Request, db: Session = Depends(get_db),
                  user: User = Depends(require_roles(Role.ADMIN))):
    ensure_settings(db)
    items = db.query(Setting).order_by(Setting.key).all()
    return render(request, "settings.html", user=user, items=items)


@router.post("/settings")
def settings_save(request: Request, dark_days: str = Form(""), cost_per_gb_month: str = Form(""),
                  kwh_per_gb_month: str = Form(""), growth_norm: str = Form(""),
                  age_norm_days: str = Form(""), volume_quota_gb: str = Form(""),
                  db: Session = Depends(get_db),
                  user: User = Depends(require_roles(Role.ADMIN))):
    ensure_settings(db)
    raw = {
        "dark_days": dark_days, "cost_per_gb_month": cost_per_gb_month,
        "kwh_per_gb_month": kwh_per_gb_month, "growth_norm": growth_norm,
        "age_norm_days": age_norm_days, "volume_quota_gb": volume_quota_gb,
    }
    errors = []
    parsed = {}
    for key, value in raw.items():
        try:
            num = float(str(value).replace(",", "."))
        except ValueError:
            errors.append(f"«{key}»: не число")
            continue
        if num < 0:
            errors.append(f"«{key}»: отрицательное значение")
        elif key == "dark_days" and not (1 <= num <= 3650):
            errors.append("dark_days: допустимо 1–3650")
        elif key == "age_norm_days" and not (1 <= num <= 36500):
            errors.append("age_norm_days: допустимо 1–36500")
        elif key == "growth_norm" and not (0.01 <= num <= 10):
            errors.append("growth_norm: допустимо 0.01–10")
        elif key == "volume_quota_gb" and num <= 0:
            errors.append("volume_quota_gb: должно быть больше 0")
        parsed[key] = num
    if errors:
        flash(request, "Настройки не сохранены: " + "; ".join(errors), "error")
        return RedirectResponse("/settings", status_code=303)
    changes = []
    for key, num in parsed.items():
        item = db.get(Setting, key)
        new_value = str(int(num)) if key in ("dark_days", "age_norm_days") else str(num)
        if item.value != new_value:
            changes.append(f"{key}: {item.value} → {new_value}")
            item.value = new_value
    db.commit()
    log_action(db, user, "settings.update", "settings", "", "; ".join(changes) or "без изменений")
    flash(request, "Настройки сохранены" + (": " + "; ".join(changes) if changes else ""), "ok")
    return RedirectResponse("/settings", status_code=303)


@router.get("/about")
def about_page(request: Request, user: User = Depends(require_user)):
    return render(request, "about.html", user=user)
