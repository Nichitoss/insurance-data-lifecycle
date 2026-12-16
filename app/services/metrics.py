import zlib
from collections import defaultdict

from sqlalchemy.orm import Session

from ..config import settings
from ..db import mongo_available, mongo_db
from ..models import DataObject
from ..utils import now
from . import quality, redundancy
from .common import get_float, log_action

WEIGHTS = {"volume": 0.20, "redundancy": 0.25, "freshness": 0.25, "quality": 0.30}
WEIGHT_RATIONALE = {
    "volume": "0.20 — рост объёма и приближение к квоте создают нагрузку на хранение, но управляемы архивированием",
    "redundancy": "0.25 — дубликаты, резервные и производные копии напрямую раздувают стоимость хранения",
    "freshness": "0.25 — «тёмные» и просроченные данные не создают ценности, но занимают ресурсы",
    "quality": "0.30 — дефектные записи страховой отчётности несут регуляторные и финансовые риски, поэтому вес максимален",
}


def _clamp(x: float) -> float:
    return max(0.0, min(1.0, x))


def _share(part: float, total: float) -> float:
    return part / total if total else 0.0


def _grade(index: float) -> tuple[str, str]:
    if index >= 80:
        return "высокая", "good"
    if index >= 60:
        return "удовлетворительная", "ok"
    if index >= 40:
        return "напряжённая", "warn"
    return "критическая", "bad"


def get_snapshots(limit: int = 100) -> list[dict]:
    if not mongo_available():
        return []
    try:
        docs = list(mongo_db()["metric_snapshots"].find().sort("ts", 1))
        return [
            {"ts": d.get("ts"), "index": d.get("index"), "components": d.get("components", {})}
            for d in docs
        ][-limit:]
    except Exception:
        return []


def last_snapshot() -> dict | None:
    if not mongo_available():
        return None
    try:
        return mongo_db()["metric_snapshots"].find_one(sort=[("ts", -1)])
    except Exception:
        return None


def _compressibility(objs: list[DataObject]) -> float:
    raw_total = comp_total = 0
    limit = 2 * 1024 * 1024
    for o in objs:
        if raw_total >= limit:
            break
        path = settings.source_dir / o.rel_path
        if not path.exists():
            continue
        try:
            data = path.read_bytes()[:200_000]
        except OSError:
            continue
        if not data:
            continue
        raw_total += len(data)
        comp_total += len(zlib.compress(data, 6))
    if raw_total == 0:
        return 0.0
    return 1.0 - comp_total / raw_total


def compute_metrics(db: Session, save_snapshot: bool = False, user=None) -> dict:
    current = now()
    objs = redundancy.active_objects(db)
    archived_count = db.query(DataObject).filter(DataObject.status == "archived").count()
    deleted_count = db.query(DataObject).filter(DataObject.status == "deleted").count()

    total_bytes = sum(o.size_bytes for o in objs)
    total_count = len(objs)

    by_category: dict[str, dict] = defaultdict(lambda: {"count": 0, "bytes": 0})
    by_type: dict[str, dict] = defaultdict(lambda: {"count": 0, "bytes": 0})
    by_department: dict[str, dict] = defaultdict(lambda: {"count": 0, "bytes": 0})
    for o in objs:
        category = o.dataset.category if o.dataset else "Без категории"
        department = o.dataset.department if (o.dataset and o.dataset.department) else "Не указано"
        file_type = o.file_type or "other"
        for bucket, key in ((by_category, category), (by_type, file_type), (by_department, department)):
            bucket[key]["count"] += 1
            bucket[key]["bytes"] += o.size_bytes

    def sorted_dict(d: dict) -> dict:
        return dict(sorted(d.items(), key=lambda kv: kv[1]["bytes"], reverse=True))

    # --- Избыточность ---
    dup_groups = redundancy.get_duplicates(db)
    dup_copies = [c for g in dup_groups for c in g["copies"]]
    dup_ids = {c.id for c in dup_copies}
    dup_bytes = sum(o.size_bytes for o in objs if o.id in dup_ids)
    bd_objs = [o for o in objs if (o.is_backup or o.is_derived) and o.id not in dup_ids]
    bd_bytes = sum(o.size_bytes for o in bd_objs)
    comp = _compressibility(objs)
    dup_share = _share(dup_bytes, total_bytes)
    bd_share = _share(bd_bytes, total_bytes)
    redundancy_tox = _clamp(0.5 * dup_share + 0.3 * bd_share + 0.2 * (1.0 - comp))

    # --- Актуальность ---
    dark_objs, dark_days = redundancy.get_dark(db)
    dark_bytes = sum(o.size_bytes for o in dark_objs)
    expired_objs = redundancy.get_expired(db)
    expired_ids = {o.id for o in expired_objs}
    expired_bytes = sum(o.size_bytes for o in expired_objs)
    dark_share = _share(dark_bytes, total_bytes)
    expired_share = _share(expired_bytes, total_bytes)
    ages = [max(0, (current - (o.created_at or o.registered_at)).days) for o in objs]
    avg_age = sum(ages) / len(ages) if ages else 0.0
    max_age = max(ages) if ages else 0
    age_norm = get_float(db, "age_norm_days") or 1095.0
    freshness_tox = _clamp(0.45 * dark_share + 0.35 * expired_share + 0.20 * _clamp(avg_age / age_norm))

    # --- Качество ---
    q = quality.evaluate(db, persist=True)
    q_shares = q["shares"]
    quality_tox = _clamp(0.40 * q_shares["empty"] + 0.35 * q_shares["verify"] + 0.25 * q_shares["anomaly"])

    # --- Объём ---
    prev = last_snapshot()
    prev_bytes = int(prev.get("total_bytes", 0) or 0) if prev else 0
    growth_rate = (total_bytes - prev_bytes) / prev_bytes if prev_bytes else 0.0
    growth_norm = get_float(db, "growth_norm") or 0.25
    growth_tox = _clamp(max(growth_rate, 0.0) / growth_norm)
    quota_bytes = get_float(db, "volume_quota_gb") * (1024 ** 3)
    quota_tox = _clamp((total_bytes / quota_bytes - 0.8) / 0.2) if quota_bytes > 0 else 0.0
    volume_tox = _clamp(0.5 * growth_tox + 0.5 * quota_tox)

    # --- Интегральный индекс ---
    tox = {
        "volume": volume_tox,
        "redundancy": redundancy_tox,
        "freshness": freshness_tox,
        "quality": quality_tox,
    }
    total_tox = sum(WEIGHTS[k] * tox[k] for k in WEIGHTS)
    index = round(100.0 * (1.0 - total_tox), 1)
    grade_label, grade_css = _grade(index)
    contributions = {k: round(100.0 * WEIGHTS[k] * tox[k], 1) for k in WEIGHTS}

    # --- Стоимость и энергопотребление ---
    cost_per_gb = get_float(db, "cost_per_gb_month")
    kwh_per_gb = get_float(db, "kwh_per_gb_month")
    gb = total_bytes / (1024 ** 3)
    monthly_cost = gb * cost_per_gb
    monthly_kwh = gb * kwh_per_gb
    wasteful_ids = dup_ids | expired_ids | {o.id for o in dark_objs} | {o.id for o in bd_objs}
    wasteful_bytes = sum(o.size_bytes for o in objs if o.id in wasteful_ids)
    wasteful_share = _share(wasteful_bytes, total_bytes)

    # --- Прогноз эффекта от рекомендаций ---
    version_groups = redundancy.get_versions(db)
    old_versions = [o for g in version_groups for o in g["old"]]
    cleanup_ids = dup_ids | expired_ids | {o.id for o in dark_objs} | {o.id for o in old_versions}
    removed = [o for o in objs if o.id in cleanup_ids]
    freed_bytes = sum(o.size_bytes for o in removed)
    remaining = [o for o in objs if o.id not in cleanup_ids]
    rem_total = sum(o.size_bytes for o in remaining)
    rem_bd_bytes = sum(o.size_bytes for o in remaining if o.is_backup or o.is_derived)
    rem_avg_age = (
        sum(max(0, (current - (o.created_at or o.registered_at)).days) for o in remaining) / len(remaining)
        if remaining else 0.0
    )
    proj_tox = {
        "volume": volume_tox,
        "redundancy": _clamp(0.3 * _share(rem_bd_bytes, rem_total) + 0.2 * (1.0 - comp)),
        "freshness": _clamp(0.20 * _clamp(rem_avg_age / age_norm)),
        "quality": 0.0,
    }
    proj_index = round(100.0 * (1.0 - sum(WEIGHTS[k] * proj_tox[k] for k in WEIGHTS)), 1)
    freed_gb = freed_bytes / (1024 ** 3)
    forecast = {
        "freed_bytes": freed_bytes,
        "freed_gb": round(freed_gb, 6),
        "current_index": index,
        "projected_index": proj_index,
        "delta_index": round(proj_index - index, 1),
        "monthly_cost_saving": round(freed_gb * cost_per_gb, 4),
        "monthly_kwh_saving": round(freed_gb * kwh_per_gb, 4),
        "freed_count": len(removed),
    }

    # --- Рекомендации ---
    recommendations = []
    if dup_bytes:
        recommendations.append({
            "title": "Подтвердить и удалить полные дубликаты",
            "detail": f"Дата-стюард подтверждает {len(dup_copies)} дубликат(ов) по SHA-256, администратор хранилища исполняет удаление.",
            "count": len(dup_copies), "freed_bytes": dup_bytes,
        })
    if bd_bytes:
        recommendations.append({
            "title": "Пересмотреть резервные и производные копии",
            "detail": f"Архивировать или регламентировать {len(bd_objs)} копий и производных объектов, не являющихся дубликатами.",
            "count": len(bd_objs), "freed_bytes": bd_bytes,
        })
    if old_versions:
        recommendations.append({
            "title": "Архивировать устаревшие версии файлов",
            "detail": f"Перевести в архив {len(old_versions)} устаревших версий, сохранив актуальные.",
            "count": len(old_versions), "freed_bytes": sum(o.size_bytes for o in old_versions),
        })
    if dark_objs:
        recommendations.append({
            "title": "Архивировать «тёмные данные»",
            "detail": f"Нет обращений более {int(dark_days)} дн. для {len(dark_objs)} объектов — перевести в архив (MongoDB).",
            "count": len(dark_objs), "freed_bytes": dark_bytes,
        })
    if expired_objs:
        recommendations.append({
            "title": "Исполнить retention-правила",
            "detail": f"{len(expired_objs)} объектов превысили срок хранения — архивировать или удалить после подтверждения.",
            "count": len(expired_objs), "freed_bytes": expired_bytes,
        })
    qt = q["totals"]
    if qt["empty"] or qt["verify"] or qt["anomaly"]:
        recommendations.append({
            "title": "Устранить дефекты качества данных",
            "detail": (f"Записей с пустыми обязательными полями: {qt['empty']}; с нарушениями формата/правил: "
                       f"{qt['verify']}; с противоречиями и аномалиями: {qt['anomaly']}. Требуется исправление в источнике."),
            "count": qt["empty"] + qt["verify"] + qt["anomaly"], "freed_bytes": 0,
        })
    if comp > 0.2:
        recommendations.append({
            "title": "Включить сжатие хранилища",
            "detail": f"Коэффициент сжимаемости данных {comp:.0%} — включение сжатия снизит занимаемый объём.",
            "count": 0, "freed_bytes": int(total_bytes * comp),
        })

    # --- Снимок метрик в MongoDB ---
    snap_saved = False
    mongo_error = None
    if save_snapshot:
        try:
            mongo_db()["metric_snapshots"].insert_one({
                "ts": current.isoformat(timespec="seconds"),
                "index": index,
                "components": contributions,
                "toxicities": {k: round(v, 4) for k, v in tox.items()},
                "total_bytes": total_bytes,
                "total_count": total_count,
            })
            snap_saved = True
        except Exception as exc:
            mongo_error = str(exc)
        log_action(db, user, "metrics.snapshot", "metrics", "",
                   f"индекс={index}; снимок в MongoDB={snap_saved}")

    return {
        "generated_at": current,
        "index": index,
        "grade_label": grade_label,
        "grade_css": grade_css,
        "weights": WEIGHTS,
        "weight_rationale": WEIGHT_RATIONALE,
        "toxicities": {k: round(v, 4) for k, v in tox.items()},
        "contributions": contributions,
        "volume": {
            "total_bytes": total_bytes,
            "total_count": total_count,
            "by_category": sorted_dict(by_category),
            "by_type": sorted_dict(by_type),
            "by_department": sorted_dict(by_department),
            "growth_rate": growth_rate,
            "prev_total_bytes": prev_bytes,
            "quota_bytes": quota_bytes,
            "growth_tox": round(growth_tox, 4),
            "quota_tox": round(quota_tox, 4),
        },
        "redundancy": {
            "duplicate_bytes": dup_bytes,
            "duplicate_count": len(dup_ids),
            "duplicate_share": dup_share,
            "duplicate_groups": len(dup_groups),
            "backup_derived_bytes": bd_bytes,
            "backup_derived_count": len(bd_objs),
            "backup_derived_share": bd_share,
            "compressibility": comp,
        },
        "freshness": {
            "dark_days": dark_days,
            "dark_count": len(dark_objs),
            "dark_bytes": dark_bytes,
            "dark_share": dark_share,
            "avg_age_days": round(avg_age, 1),
            "max_age_days": max_age,
            "expired_count": len(expired_objs),
            "expired_bytes": expired_bytes,
            "expired_share": expired_share,
        },
        "quality": {
            "total_records": q["total_records"],
            "shares": q_shares,
            "totals": q["totals"],
            "by_table": q["by_table"],
        },
        "cost": {
            "total_gb": gb,
            "monthly_cost": monthly_cost,
            "monthly_kwh": monthly_kwh,
            "wasteful_bytes": wasteful_bytes,
            "wasteful_share": wasteful_share,
            "wasteful_cost": monthly_cost * wasteful_share,
            "wasteful_kwh": monthly_kwh * wasteful_share,
            "rates": {"cost_per_gb_month": cost_per_gb, "kwh_per_gb_month": kwh_per_gb},
        },
        "recommendations": recommendations,
        "forecast": forecast,
        "archived_count": archived_count,
        "deleted_count": deleted_count,
        "snapshot_saved": snap_saved,
        "mongo_error": mongo_error,
    }
