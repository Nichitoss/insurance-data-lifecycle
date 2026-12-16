from fastapi.templating import Jinja2Templates

from .config import BASE_DIR, settings
from .models import (
    REQUEST_LABELS, REQUEST_STATUS_LABELS, ROLE_LABELS, STATUS_LABELS, Role,
)
from .utils import fmt_dt

templates = Jinja2Templates(directory=str(BASE_DIR / "app" / "templates"))
templates.env.filters["fmt_dt"] = fmt_dt
templates.env.filters["dt"] = lambda v: fmt_dt(v, "%d.%m.%Y")
templates.env.filters["role_label"] = lambda r: ROLE_LABELS.get(r, r)
templates.env.filters["status_label"] = lambda s: STATUS_LABELS.get(s, s)
templates.env.filters["request_label"] = lambda s: REQUEST_LABELS.get(s, s)
templates.env.filters["request_status_label"] = lambda s: REQUEST_STATUS_LABELS.get(s, s)
def _fmt_bytes(value) -> str:
    size = float(value or 0)
    if size < 1024:
        return f"{int(size)} Б"
    for unit in ("КБ", "МБ", "ГБ", "ТБ"):
        size /= 1024
        if size < 1024 or unit == "ТБ":
            return f"{size:.2f} {unit}"
    return f"{size:.2f} ТБ"


def _fmt_money(value) -> str:
    value = float(value or 0)
    return f"{value:.6f} ₽" if abs(value) < 0.01 else f"{value:.2f} ₽"


def _fmt_energy(value) -> str:
    value = float(value or 0)
    return f"{value:.7f} кВт·ч" if abs(value) < 0.001 else f"{value:.4f} кВт·ч"


templates.env.filters["pct"] = lambda x, d=1: f"{(x or 0) * 100:.{d}f}%"
templates.env.filters["bytes"] = _fmt_bytes
templates.env.filters["money"] = _fmt_money
templates.env.filters["energy"] = _fmt_energy
templates.env.globals["Role"] = Role
templates.env.globals["settings"] = settings


def flash(request, message: str, kind: str = "info") -> None:
    request.session["flash"] = message
    request.session["flash_type"] = kind


def render(request, name: str, user=None, **ctx):
    status_code = ctx.pop("status_code", 200)
    ctx.setdefault("user", user)
    ctx.setdefault("flash", request.session.pop("flash", None))
    ctx.setdefault("flash_type", request.session.pop("flash_type", "info"))
    return templates.TemplateResponse(request=request, name=name, context=ctx, status_code=status_code)
