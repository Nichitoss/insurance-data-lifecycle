import re
from datetime import timedelta
from pathlib import Path

from sqlalchemy.orm import Session

from ..models import DataObject
from ..utils import now
from .common import get_float

ACTIVE_STATUSES = ("active", "pending_delete")
VERSION_SUFFIX = re.compile(r"^(.*)_v(\d+)$")


def active_objects(db: Session) -> list[DataObject]:
    return (
        db.query(DataObject)
        .filter(DataObject.status.in_(ACTIVE_STATUSES))
        .order_by(DataObject.id)
        .all()
    )


def get_duplicates(db: Session) -> list[dict]:
    objs = (
        db.query(DataObject)
        .filter(DataObject.status.in_(ACTIVE_STATUSES), DataObject.sha256 != "")
        .order_by(DataObject.id)
        .all()
    )
    groups: dict[str, list[DataObject]] = {}
    for o in objs:
        groups.setdefault(o.sha256, []).append(o)
    result = []
    for sha256, items in groups.items():
        if len(items) < 2:
            continue
        items.sort(key=lambda x: (x.is_backup, x.is_derived, x.version > 1, x.created_at or x.registered_at, x.id))
        canonical, copies = items[0], items[1:]
        result.append({
            "sha256": sha256,
            "canonical": canonical,
            "copies": copies,
            "wasted_bytes": sum(c.size_bytes for c in copies),
        })
    result.sort(key=lambda g: g["wasted_bytes"], reverse=True)
    return result


def base_stem(name: str) -> str:
    stem = Path(name).stem
    m = VERSION_SUFFIX.match(stem)
    return m.group(1) if m else stem


def get_versions(db: Session) -> list[dict]:
    objs = active_objects(db)
    groups: dict[str, list[DataObject]] = {}
    for o in objs:
        groups.setdefault(base_stem(o.name), []).append(o)
    result = []
    for base, items in groups.items():
        if len(items) < 2 and not any(o.version > 1 for o in items):
            continue
        items.sort(key=lambda x: (0 if x.rel_path.startswith("versions/") else 1,
                                  x.version, x.created_at or x.registered_at, x.id), reverse=True)
        latest = items[0]
        old = [o for o in items if o.id != latest.id]
        if old:
            result.append({"base": base, "latest": latest, "old": old, "count": len(items)})
    result.sort(key=lambda g: len(g["old"]), reverse=True)
    return result


def get_dark(db: Session, days: float | None = None) -> tuple[list[DataObject], float]:
    if days is None:
        days = get_float(db, "dark_days")
    cutoff = now() - timedelta(days=days)
    result = []
    for o in active_objects(db):
        last = o.last_accessed_at or o.created_at or o.registered_at
        if last and last < cutoff:
            result.append(o)
    return result, days


def get_expired(db: Session) -> list[DataObject]:
    current = now()
    return [o for o in active_objects(db) if o.retention_until and o.retention_until < current]


def get_candidates(db: Session) -> dict:
    dark_objs, dark_days = get_dark(db)
    seen: set[int] = set()
    items: list[dict] = []

    def add(obj: DataObject, reason: str, action: str) -> None:
        if obj.id in seen:
            return
        seen.add(obj.id)
        items.append({"object": obj, "reason": reason, "action": action, "frees_bytes": obj.size_bytes})

    for group in get_duplicates(db):
        canonical = group["canonical"]
        for copy in group["copies"]:
            label = "резервная копия" if copy.is_backup else "полный дубликат"
            status = "подтверждён" if copy.duplicate_confirmed else "не подтверждён"
            add(copy, f"Дубликат ({label}, {status}) файла «{canonical.name}»", "delete")
    for group in get_versions(db):
        for old in group["old"]:
            add(old, f"Устаревшая версия v{old.version} (актуальная — v{group['latest'].version} файла «{group['latest'].name}»)", "archive")
    for o in dark_objs:
        add(o, f"«Тёмные данные»: нет обращений более {int(dark_days)} дн.", "archive")
    for o in get_expired(db):
        add(o, f"Превышен срок хранения (истёк {o.retention_until.strftime('%d.%m.%Y')})", "delete")

    total_bytes = sum(i["frees_bytes"] for i in items)
    return {"items": items, "total_frees_bytes": total_bytes, "count": len(items), "dark_days": dark_days}
