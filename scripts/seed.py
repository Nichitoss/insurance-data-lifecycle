"""Первичное наполнение системы: пользователи, наборы данных, правила хранения,
инвентаризация источника и стартовый снимок метрик."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import SessionLocal, init_db
from app.models import Role, User
from app.security import hash_password
from app.services import common, inventory, metrics

USERS = [
    ("admin", "Администратор Хранилища", "admin@insurance.local", "admin123", Role.ADMIN),
    ("steward", "Степанов С. С.", "steward@insurance.local", "steward123", Role.STEWARD),
    ("owner", "Виклов Н. Р.", "owner@insurance.local", "owner123", Role.OWNER),
    ("auditor", "Аудитова А. А.", "auditor@insurance.local", "auditor123", Role.AUDITOR),
]


def main() -> None:
    init_db()
    db = SessionLocal()
    try:
        common.ensure_settings(db)
        created = []
        for username, fio, email, password, role in USERS:
            if not db.query(User).filter(User.username == username).first():
                db.add(User(username=username, fio=fio, email=email,
                            password_hash=hash_password(password), role=role.value, is_active=True))
                created.append(username)
        db.commit()

        owner = db.query(User).filter(User.username == "owner").first()
        datasets = inventory.ensure_datasets(db, owner)
        for ds in datasets.values():
            if not ds.owner_id:
                ds.owner_id = owner.id
        db.commit()
        inventory.ensure_retention_rules(db)

        result = inventory.scan_source(db, owner)
        print("Инвентаризация:", result)
        m = metrics.compute_metrics(db, save_snapshot=True, user=owner)
        print(f"Индекс экологичности: {m['index']} ({m['grade_label']}); снимок в MongoDB: {m['snapshot_saved']}")
        if m.get("mongo_error"):
            print("MongoDB ошибка:", m["mongo_error"])
        print("Созданы пользователи:", created or "уже существовали")
        print("Учётные записи: admin/admin123, steward/steward123, owner/owner123, auditor/auditor123")
    finally:
        db.close()


if __name__ == "__main__":
    main()
