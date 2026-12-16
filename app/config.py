import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


_load_dotenv(BASE_DIR / ".env")


def _env_path(name: str, default: Path) -> Path:
    value = os.getenv(name)
    return Path(value).resolve() if value else default


class Settings:
    def __init__(self):
        self.secret_key = os.getenv("SECRET_KEY", "dev-secret-key-change-me")
        self.mongo_url = os.getenv("MONGO_URL", "mongodb://localhost:27017")
        self.mongo_db = os.getenv("MONGO_DB", "insurance_dlm")
        self.db_path = _env_path("DATABASE_PATH", BASE_DIR / "app.db")
        self.db_url = os.getenv("DATABASE_URL", f"sqlite:///{self.db_path.as_posix()}")
        self.source_dir = _env_path("SOURCE_DIR", BASE_DIR / "source_data")
        self.backup_dir = _env_path("BACKUP_DIR", BASE_DIR / "backups")
        self.author_fio = os.getenv("AUTHOR_FIO", "Виклов Н. Р.")
        self.author_group = os.getenv("AUTHOR_GROUP", "ИД23-3")
        self.author_university = os.getenv(
            "AUTHOR_UNIVERSITY", "Финансовый университет при Правительстве Российской Федерации"
        )
        self.author_contacts = os.getenv(
            "AUTHOR_CONTACTS", "email: nichitoss@example.com; GitHub: github.com/Nichitoss"
        )
        self.author_experience = os.getenv(
            "AUTHOR_EXPERIENCE",
            "Python, SQL, FastAPI, SQLAlchemy, PostgreSQL/SQLite, MongoDB, Docker, Git",
        )
        self.author_start = os.getenv("AUTHOR_START", "16.12.2026")
        self.author_end = os.getenv("AUTHOR_END", "20.01.2027")


settings = Settings()
