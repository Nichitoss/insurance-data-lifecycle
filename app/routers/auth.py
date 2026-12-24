import re

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Role, User
from ..security import get_optional_user, hash_password, verify_password
from ..services.common import log_action
from ..templating import flash, render

router = APIRouter()

USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")


@router.get("/login")
def login_page(request: Request, user: User | None = Depends(get_optional_user)):
    if user:
        return RedirectResponse("/", status_code=303)
    return render(request, "login.html")


@router.post("/login")
def login_submit(request: Request, username: str = Form(""), password: str = Form(""),
                 db: Session = Depends(get_db)):
    username = username.strip()
    account = db.query(User).filter(User.username == username).first()
    if not account or not verify_password(password, account.password_hash):
        return render(request, "login.html", error="Неверное имя пользователя или пароль", username=username, status_code=400)
    if not account.is_active:
        return render(request, "login.html", error="Учётная запись не активна: ожидает активации администратором или заблокирована", username=username, status_code=403)
    request.session.clear()
    request.session["user_id"] = account.id
    log_action(db, account, "auth.login", "user", account.id, "успешный вход")
    return RedirectResponse("/", status_code=303)


@router.get("/register")
def register_page(request: Request, user: User | None = Depends(get_optional_user)):
    if user:
        return RedirectResponse("/", status_code=303)
    return render(request, "register.html")


@router.post("/register")
def register_submit(request: Request, username: str = Form(""), fio: str = Form(""),
                    email: str = Form(""), password: str = Form(""), password2: str = Form(""),
                    db: Session = Depends(get_db)):
    username = username.strip()
    error = None
    if not USERNAME_RE.match(username):
        error = "Логин: 3–32 символа, латиница, цифры, точка, дефис, подчёркивание"
    elif len(password) < 6:
        error = "Пароль должен содержать не менее 6 символов"
    elif password != password2:
        error = "Пароли не совпадают"
    elif email and not EMAIL_RE.match(email.strip()):
        error = "Некорректный формат email"
    elif db.query(User).filter(User.username == username).first():
        error = "Пользователь с таким логином уже существует"
    if error:
        return render(request, "register.html", error=error, username=username, fio=fio, email=email, status_code=400)
    account = User(username=username, fio=fio.strip(), email=email.strip(),
                   password_hash=hash_password(password), role=Role.AUDITOR.value, is_active=False)
    db.add(account)
    db.commit()
    log_action(db, account, "auth.register", "user", account.id, f"роль={account.role}, ожидает активации")
    flash(request, "Заявка на регистрацию принята. Администратор хранилища активирует учётную запись и назначит роль.", "ok")
    return RedirectResponse("/login", status_code=303)


@router.get("/logout")
def logout(request: Request, db: Session = Depends(get_db), user: User | None = Depends(get_optional_user)):
    if user:
        log_action(db, user, "auth.logout", "user", user.id, "выход из системы")
    request.session.clear()
    return RedirectResponse("/login", status_code=303)
