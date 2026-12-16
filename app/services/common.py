from sqlalchemy.orm import Session

from ..models import AuditLog, DEFAULT_SETTINGS, Setting
from ..utils import now


def log_action(db: Session, user, action: str, entity_type: str = "", entity_id="", details: str = "") -> AuditLog:
    entry = AuditLog(
        user_id=getattr(user, "id", None),
        username=getattr(user, "username", None) or "system",
        action=action,
        entity_type=entity_type,
        entity_id=str(entity_id or ""),
        details=str(details)[:4000],
        created_at=now(),
    )
    db.add(entry)
    db.commit()
    return entry


def ensure_settings(db: Session) -> None:
    changed = False
    for key, (value, description) in DEFAULT_SETTINGS.items():
        if not db.get(Setting, key):
            db.add(Setting(key=key, value=value, description=description))
            changed = True
    if changed:
        db.commit()


def get_setting(db: Session, key: str, default: str | None = None) -> str | None:
    ensure_settings(db)
    item = db.get(Setting, key)
    if item:
        return item.value
    return default if default is not None else DEFAULT_SETTINGS.get(key, (None, ""))[0]


def get_float(db: Session, key: str) -> float:
    try:
        return float(get_setting(db, key))
    except (TypeError, ValueError):
        return float(DEFAULT_SETTINGS[key][0])
