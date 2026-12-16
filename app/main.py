import traceback

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from .config import BASE_DIR, settings
from .db import init_db
from .routers import admin, analytics, auth, catalog, lifecycle
from .security import AuthRequired, ForbiddenError
from .templating import render

app = FastAPI(title="Система управления жизненным циклом данных страховой компании")
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.secret_key,
    session_cookie="dlm_session",
    max_age=86400,
    same_site="lax",
)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "app" / "static")), name="static")

init_db()

app.include_router(auth.router)
app.include_router(analytics.router)
app.include_router(catalog.router)
app.include_router(lifecycle.router)
app.include_router(admin.router)


@app.exception_handler(AuthRequired)
async def auth_required_handler(request: Request, exc: AuthRequired):
    return RedirectResponse("/login", status_code=303)


@app.exception_handler(ForbiddenError)
async def forbidden_handler(request: Request, exc: ForbiddenError):
    return render(request, "error.html", code=403, title="Доступ запрещён",
                  message="У вашей роли недостаточно прав для выполнения этого действия.",
                  status_code=403)


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    if exc.status_code == 404:
        return render(request, "error.html", code=404, title="Страница не найдена",
                      message="Запрошенный ресурс отсутствует или был перемещён.",
                      status_code=404)
    return render(request, "error.html", code=exc.status_code, title="Ошибка запроса",
                  message=str(exc.detail), status_code=exc.status_code)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    traceback.print_exc()
    return render(request, "error.html", code=500, title="Внутренняя ошибка",
                  message="Произошла непредвиденная ошибка. Операция не выполнена, данные не изменены.",
                  status_code=500)
