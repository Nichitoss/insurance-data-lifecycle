from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from pymongo import MongoClient
from .config import settings

engine = create_engine(settings.db_url, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


_mongo_client = None


def mongo_db():
    global _mongo_client
    if _mongo_client is None:
        _mongo_client = MongoClient(settings.mongo_url, serverSelectionTimeoutMS=2000)
    db = _mongo_client[settings.mongo_db]
    db.client.admin.command("ping")
    return db


def mongo_available() -> bool:
    try:
        mongo_db()
        return True
    except Exception:
        return False


def init_db() -> None:
    from . import models  # noqa: F401
    Base.metadata.create_all(engine)
