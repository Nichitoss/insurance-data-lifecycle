"""Генератор синтетического источника данных страховой компании.

Создаёт каталог source_data/ с файлами предметной области, версиями,
резервными копиями, производными отчётами, дубликатами, «тёмными» данными
и манифестом дат доступа _access_log.json.
"""
import csv
import json
import os
import random
import shutil
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
OUT_DIR = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else BASE_DIR / "source_data"

REF = datetime(2026, 12, 1, 12, 0, 0)
rng = random.Random(42)
manifest: dict[str, dict] = {}

REGIONS = ["Москва", "Санкт-Петербург", "Московская область", "Новосибирская область",
           "Свердловская область", "Татарстан", "Краснодарский край", "Нижегородская область"]
FIRST_NAMES_M = ["Иван", "Алексей", "Дмитрий", "Сергей", "Андрей", "Михаил", "Николай", "Павел", "Роман", "Егор"]
FIRST_NAMES_F = ["Анна", "Мария", "Елена", "Ольга", "Татьяна", "Ирина", "Наталья", "Светлана", "Юлия", "Дарья"]
LAST_NAMES = ["Иванов", "Петров", "Сидоров", "Смирнов", "Кузнецов", "Попов", "Васильев", "Соколов",
              "Михайлов", "Новиков", "Фёдоров", "Морозов", "Волков", "Алексеев", "Лебедев", "Семёнов"]
PATRONYMS_M = ["Иванович", "Петрович", "Сергеевич", "Андреевич", "Алексеевич", "Дмитриевич"]
PATRONYMS_F = ["Ивановна", "Петровна", "Сергеевна", "Андреевна", "Алексеевна", "Дмитриевна"]
INS_TYPES = [("ОСАГО", "OSG"), ("КАСКО", "KSK"), ("ДМС", "DMS"),
             ("Страхование жизни", "LIF"), ("Страхование имущества", "PRO")]
DEPARTMENTS = ["Центральный офис", "Северо-Западный филиал", "Приволжский филиал",
               "Уральский филиал", "Сибирский филиал"]
CHANNELS = ["онлайн", "агент", "банк", "партнёр"]
METHODS = ["карта", "банковский перевод", "наличные", "СБП"]
CLAIM_REASONS = ["ДТП", "ущерб имуществу", "госпитализация", "стихийное бедствие", "несчастный случай", "иное"]
POLICY_STATUSES = ["действующий", "расторгнут", "истек"]
CLAIM_STATUSES = ["зарегистрирован", "проверка", "выплачен", "отказ"]
TRANSLIT = {"а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ж": "zh", "з": "z", "и": "i",
            "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s",
            "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "c", "ч": "ch", "ш": "sh", "щ": "sch",
            "ы": "y", "э": "e", "ю": "yu", "я": "ya", "ё": "e", "ь": "", "ъ": ""}


def iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def write_file(rel: str, data: bytes, created: datetime, last_access: datetime) -> Path:
    path = OUT_DIR / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    ts = min(created.timestamp(), REF.timestamp())
    os.utime(path, (ts, ts))
    manifest[rel] = {"created": iso(created), "last_accessed": iso(max(created, last_access))}
    return path


def csv_bytes(rows: list[dict], fields: list[str]) -> bytes:
    import io
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fields, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({f: row.get(f, "") for f in fields})
    return buf.getvalue().encode("utf-8")


def recent_access(created: datetime) -> datetime:
    r = rng.random()
    if r < 0.70:
        delta = timedelta(days=rng.uniform(0, 14))
    elif r < 0.90:
        delta = timedelta(days=rng.uniform(15, 45))
    else:
        delta = timedelta(days=rng.uniform(90, 400))
    return max(created + timedelta(hours=1), REF - delta)


def rand_dt(start: datetime, end: datetime) -> datetime:
    delta = (end - start).total_seconds()
    return start + timedelta(seconds=rng.uniform(0, max(delta, 1)))


def person_name(gender: str) -> str:
    if gender == "m":
        return f"{rng.choice(LAST_NAMES)} {rng.choice(FIRST_NAMES_M)} {rng.choice(PATRONYMS_M)}"
    last = rng.choice(LAST_NAMES) + "а"
    return f"{last} {rng.choice(FIRST_NAMES_F)} {rng.choice(PATRONYMS_F)}"


def translit(text: str) -> str:
    return "".join(TRANSLIT.get(ch.lower(), ch) for ch in text)


# ---------------- Клиенты ----------------
def gen_clients() -> list[dict]:
    rows = []
    for i in range(1, 501):
        gender = rng.choice(["m", "f"])
        full_name = person_name(gender)
        birth = date(rng.randint(1960, 2003), rng.randint(1, 12), rng.randint(1, 28))
        row = {
            "client_ref": f"CL-{i:05d}",
            "full_name": full_name,
            "birth_date": birth.isoformat(),
            "passport": f"{rng.randint(40, 65)} {rng.randint(10, 24)} {rng.randint(100000, 999999)}",
            "phone": f"+79{rng.randint(100000000, 999999999)}",
            "email": f"{translit(full_name.split()[0])}.{i}@{rng.choice(['mail.ru', 'yandex.ru', 'inbox.ru'])}",
            "region": rng.choice(REGIONS),
        }
        rows.append(row)
    # Намеренные дефекты качества
    for idx in [3, 40, 120, 300]:
        rows[idx]["phone"] = ""
    for idx in [8, 77, 210]:
        rows[idx]["phone"] = "8-900-000"
    for idx in [12, 95, 401]:
        rows[idx]["email"] = "not-an-email"
    for idx in [21, 130, 333, 480]:
        rows[idx]["region"] = ""
    for idx in [15, 250]:
        rows[idx]["birth_date"] = "2015-05-10"
    for idx in [17, 260]:
        rows[idx]["birth_date"] = "1890-01-01"
    for idx in [19, 271]:
        rows[idx]["full_name"] = ""
    for idx in [50, 51, 52]:
        rows[idx]["birth_date"] = "10.05.1985"
    # Дубли ключа client_ref
    for copy_from, to_idx in [(5, 150), (6, 151), (7, 152)]:
        dup = dict(rows[copy_from])
        rows[to_idx]["client_ref"] = dup["client_ref"]
    return rows


# ---------------- Договоры ----------------
def gen_policies() -> list[dict]:
    rows = []
    files_meta = [
        ("contracts/policies_2024_q1.csv", 300, date(2024, 1, 10), date(2024, 3, 28)),
        ("contracts/policies_2024_q2.csv", 300, date(2024, 4, 5), date(2024, 6, 27)),
        ("contracts/policies_2025_q1.csv", 300, date(2025, 1, 9), date(2025, 3, 26)),
        ("contracts/policies_2026_q1.csv", 300, date(2026, 1, 8), date(2026, 3, 25)),
    ]
    counter = 0
    for rel, count, start_d, end_d in files_meta:
        file_rows = []
        for _ in range(count):
            counter += 1
            itype, prefix = rng.choice(INS_TYPES)
            start = rand_dt(datetime.combine(start_d, datetime.min.time()), datetime.combine(end_d, datetime.min.time())).date()
            dur = timedelta(days=365)
            end = start + dur
            insured = rng.choice([500_000, 800_000, 1_000_000, 1_500_000, 2_000_000, 3_000_000, 5_000_000])
            premium = round(insured * rng.uniform(0.008, 0.045), 2)
            row = {
                "policy_number": f"{prefix}-{counter:06d}",
                "client_ref": f"CL-{rng.randint(1, 500):05d}",
                "insurance_type": itype,
                "start_date": start.isoformat(),
                "end_date": end.isoformat(),
                "insured_sum": str(insured),
                "premium": f"{premium:.2f}",
                "status": rng.choices(POLICY_STATUSES, weights=[6, 1, 3])[0],
                "department": rng.choice(DEPARTMENTS),
                "channel": rng.choice(CHANNELS),
            }
            file_rows.append(row)
        # Намеренные дефекты внутри файла
        idxs = rng.sample(range(len(file_rows)), 18)
        file_rows[idxs[0]]["premium"] = ""
        file_rows[idxs[1]]["premium"] = "-1500"
        file_rows[idxs[2]]["premium"] = "0"
        file_rows[idxs[3]]["department"] = ""
        file_rows[idxs[4]]["start_date"] = ""
        file_rows[idxs[5]]["client_ref"] = ""
        file_rows[idxs[6]]["policy_number"] = "12345"
        file_rows[idxs[7]]["start_date"] = "31.02.2025"
        file_rows[idxs[8]]["end_date"] = "2025/13/40"
        file_rows[idxs[9]]["end_date"] = "2020-01-01"
        file_rows[idxs[10]]["insurance_type"] = "Ипотека"
        file_rows[idxs[11]]["status"] = "неизвестно"
        file_rows[idxs[12]]["premium"] = f"{rng.uniform(50_000_000, 200_000_000):.2f}"
        file_rows[idxs[13]]["client_ref"] = "CL-99999"
        # Полный дубликат строки
        dup = dict(file_rows[idxs[14]])
        file_rows.append(dup)
        for r in file_rows:
            r["_file"] = rel
        rows.extend(file_rows)
    return rows


# ---------------- Убытки ----------------
def gen_claims(valid_policies: list[dict]) -> list[dict]:
    result = []
    files = [
        ("claims/claims_2025_1.json", 175, date(2025, 1, 15), date(2025, 6, 20)),
        ("claims/claims_2026_1.json", 175, date(2026, 1, 15), date(2026, 11, 15)),
    ]
    counter = 0
    for rel, count, start_d, end_d in files:
        file_rows = []
        for _ in range(count):
            counter += 1
            pol = rng.choice(valid_policies)
            event = rand_dt(datetime.combine(start_d, datetime.min.time()), datetime.combine(end_d, datetime.min.time())).date()
            claim_amount = round(float(pol["insured_sum"]) * rng.uniform(0.02, 0.7), 2)
            payout = round(claim_amount * rng.uniform(0.5, 1.0), 2)
            file_rows.append({
                "claim_number": f"CLM-{counter:06d}",
                "policy_number": pol["policy_number"],
                "event_date": event.isoformat(),
                "claim_amount": f"{claim_amount:.2f}",
                "payout_amount": f"{payout:.2f}",
                "status": rng.choice(CLAIM_STATUSES),
                "reason": rng.choice(CLAIM_REASONS),
            })
        idxs = rng.sample(range(len(file_rows)), 16)
        file_rows[idxs[0]]["claim_amount"] = "999999999"
        file_rows[idxs[1]]["payout_amount"] = "99999999"
        file_rows[idxs[2]]["payout_amount"] = "-500"
        file_rows[idxs[3]]["reason"] = ""
        file_rows[idxs[4]]["event_date"] = "15.03.2025"
        file_rows[idxs[5]]["claim_number"] = "C-1"
        file_rows[idxs[6]]["policy_number"] = "OSG-999999"
        file_rows[idxs[7]]["claim_amount"] = ""
        file_rows[idxs[8]]["status"] = "неизвестно"
        file_rows[idxs[9]]["payout_amount"] = "100000000"
        dup = dict(file_rows[idxs[10]])
        file_rows.append(dup)
        result.append((rel, file_rows))
    return result


# ---------------- Платежи ----------------
def gen_payments(valid_policies: list[dict]) -> list[dict]:
    result = []
    files = [
        ("payments/payments_2025.csv", 300, date(2025, 1, 5), date(2025, 12, 25)),
        ("payments/payments_2026.csv", 300, date(2026, 1, 5), date(2026, 11, 20)),
    ]
    counter = 0
    for rel, count, start_d, end_d in files:
        file_rows = []
        for _ in range(count):
            counter += 1
            pol = rng.choice(valid_policies)
            pay_date = rand_dt(datetime.combine(start_d, datetime.min.time()), datetime.combine(end_d, datetime.min.time())).date()
            amount = round(float(pol["premium"]) * rng.uniform(0.3, 1.0), 2)
            file_rows.append({
                "payment_number": f"PAY-{counter:06d}",
                "policy_number": pol["policy_number"],
                "payment_date": pay_date.isoformat(),
                "amount": f"{amount:.2f}",
                "method": rng.choice(METHODS),
            })
        idxs = rng.sample(range(len(file_rows)), 12)
        file_rows[idxs[0]]["amount"] = "-1000"
        file_rows[idxs[1]]["amount"] = "abc"
        file_rows[idxs[2]]["method"] = "криптовалюта"
        file_rows[idxs[3]]["payment_date"] = "2025.01.10"
        file_rows[idxs[4]]["method"] = ""
        file_rows[idxs[5]]["amount"] = "500000000"
        file_rows[idxs[6]]["policy_number"] = ""
        file_rows[idxs[7]]["payment_number"] = "PAY-1"
        dup = dict(file_rows[idxs[8]])
        file_rows.append(dup)
        result.append((rel, file_rows))
    return result


# ---------------- PDF-заглушки и XLSX ----------------
def pdf_stub(seed: int, size_hint: int) -> bytes:
    header = f"%PDF-1.4\n% synthetic scan {seed}\n1 0 obj\n<< /Type /Catalog >>\nendobj\n"
    text = (f"Страховой документ #{seed}. Скан-образ заявления и приложений. "
            f"Клиент: CL-{(seed % 500) + 1:05d}. Полис: {rng.choice(['OSG', 'KSK', 'DMS', 'LIF', 'PRO'])}-{rng.randint(1, 1200):06d}. "
            "Конфиденциально. ")
    body = (text * max(4, size_hint // len(text.encode("utf-8")) + 1))
    footer = "\n%%EOF\n"
    return (header + "stream\n" + body + "\nendstream\n" + footer).encode("utf-8")


def gen_scans() -> None:
    start = datetime(2023, 1, 10)
    end = datetime(2026, 11, 25)
    created_dates = []
    for i in range(1, 601):
        # ~45% файлов старше 2 лет (просрочка хранения сканов = 730 дней)
        if i <= 270:
            created = rand_dt(start, datetime(2024, 11, 1))
        else:
            created = rand_dt(datetime(2024, 11, 2), end)
        created = created.replace(microsecond=0)
        rel = f"documents/scans/scan_{i:04d}.pdf"
        write_file(rel, pdf_stub(i, rng.randint(900, 3200)), created, recent_access(created))
        created_dates.append((rel, created))
    # Дубликаты сканов (без признака backup): копии с тем же содержимым
    for rel, created in rng.sample(created_dates, 15):
        n = rel.split("_")[1].split(".")[0]
        data = (OUT_DIR / rel).read_bytes()
        dup_rel = rel.replace(".pdf", "_copy.pdf")
        write_file(dup_rel, data, created, REF - timedelta(days=rng.uniform(0, 10)))
    # «Тёмные» устаревшие сканы
    for i in range(1, 61):
        created = rand_dt(datetime(2022, 3, 1), datetime(2023, 2, 1)).replace(microsecond=0)
        last = created + timedelta(days=rng.uniform(10, 120))
        write_file(f"dark/scan_legacy_{i:04d}.pdf", pdf_stub(10_000 + i, rng.randint(1000, 2500)), created, last)


def gen_statements() -> None:
    from openpyxl import Workbook
    for year in (2024, 2025):
        for month in range(1, 13):
            wb = Workbook()
            ws = wb.active
            ws.title = "Сводка"
            ws.append(["Вид страхования", "Договоров", "Премия, руб."])
            for itype, _ in INS_TYPES:
                ws.append([itype, rng.randint(40, 120), round(rng.uniform(1_000_000, 9_000_000), 2)])
            ws.append(["Итого", f"=SUM(B2:B6)", f"=SUM(C2:C6)"])
            import io
            buf = io.BytesIO()
            wb.save(buf)
            created = datetime(year, month, 5, 9, 0, 0)
            if month <= 6 and year == 2024:
                last = created + timedelta(days=rng.uniform(5, 20))
            else:
                last = recent_access(created)
            write_file(f"documents/statements/statement_{year}_{month:02d}.xlsx", buf.getvalue(), created, last)


def gen_versions_and_backups() -> None:
    # Версии договоров (отличаются от актуального файла)
    base = (OUT_DIR / "contracts/policies_2024_q1.csv").read_bytes().decode("utf-8")
    lines = base.splitlines()
    for version, offset in (("v1", 5), ("v2", 2)):
        changed = lines[:1] + [ln.replace(",действующий,", ",расторгнут,") if i % 17 == 0 else ln
                               for i, ln in enumerate(lines[1:], 1)]
        changed = changed[: len(changed) - offset]
        created = datetime(2024, 1, 15, 10, 0, 0) + timedelta(days=30 * (int(version[1]) - 1))
        last = created + timedelta(days=rng.uniform(90, 160))
        write_file(f"versions/policies_2024_q1_{version}.csv", ("\n".join(changed) + "\n").encode("utf-8"), created, last)
    # Версия клиентов и убытков
    cl = (OUT_DIR / "clients/clients_2025_part1.csv").read_bytes().decode("utf-8").splitlines()
    write_file("versions/clients_2025_part1_v1.csv", ("\n".join(cl[:-10]) + "\n").encode("utf-8"),
               datetime(2025, 2, 1, 9, 0, 0), datetime(2025, 3, 10, 12, 0, 0))
    cm = (OUT_DIR / "claims/claims_2025_1.json").read_text(encoding="utf-8")
    data = json.loads(cm)
    write_file("versions/claims_2025_1_v1.json", json.dumps(data[:120], ensure_ascii=False, indent=1).encode("utf-8"),
               datetime(2025, 1, 20, 9, 0, 0), datetime(2025, 4, 12, 12, 0, 0))

    # Резервные копии (точные дубликаты, папка backup)
    backup_sources = [
        ("contracts/policies_2024_q1.csv", "backup/policies_2024_q1_backup.csv"),
        ("clients/clients_2025_part1.csv", "backup/clients_2025_part1_backup.csv"),
        ("claims/claims_2025_1.json", "backup/claims_2025_1_backup.json"),
        ("payments/payments_2025.csv", "backup/payments_2025_backup.csv"),
        ("documents/scans/scan_0001.pdf", "backup/scan_0001_backup.pdf"),
        ("contracts/policies_2025_q1.csv", "backup/policies_2025_q1_backup.csv"),
    ]
    for src, dst in backup_sources:
        src_path = OUT_DIR / src
        meta = manifest[src]
        created = datetime.fromisoformat(meta["created"])
        write_file(dst, src_path.read_bytes(), created, REF - timedelta(days=rng.uniform(1, 25)))

    # Производные отчёты
    write_file("reports/report_portfolio_summary.csv",
               csv_bytes([{"metric": "contracts_total", "value": "1200"},
                          {"metric": "premium_total", "value": "18432100.50"},
                          {"metric": "claims_total", "value": "350"}], ["metric", "value"]),
               datetime(2026, 11, 20, 10, 0, 0), REF - timedelta(days=3))
    write_file("reports/report_quality_export.csv",
               csv_bytes([{"table": "policies", "issues": "42"}, {"table": "claims", "issues": "18"},
                          {"table": "payments", "issues": "21"}], ["table", "issues"]),
               datetime(2026, 11, 25, 11, 0, 0), REF - timedelta(days=2))
    write_file("reports/report_scan_index.csv",
               ("scan,status\n" + "\n".join(f"scan_{i:04d}.pdf,ok" for i in range(1, 101))).encode("utf-8"),
               datetime(2026, 11, 26, 12, 0, 0), REF - timedelta(days=1))
    write_file("reports/report_audit_extract.json",
               json.dumps({"generated": iso(REF - timedelta(days=4)), "events": 154}, ensure_ascii=False).encode("utf-8"),
               datetime(2026, 11, 27, 12, 0, 0), REF - timedelta(days=4))
    write_file("reports/report_policy_register.csv",
               csv_bytes([{"policy_number": "OSG-000001", "premium": "12345.00"}], ["policy_number", "premium"]),
               datetime(2026, 11, 28, 12, 0, 0), REF - timedelta(days=1))
    write_file("reports/report_claims_analysis.csv",
               csv_bytes([{"claim_number": "CLM-000001", "claim_amount": "50000.00"}], ["claim_number", "claim_amount"]),
               datetime(2026, 11, 29, 12, 0, 0), REF - timedelta(days=2))

    # Устаревшие «тёмные» выгрузки в папке dark
    old_rows = [{"policy_number": f"OSG-9{i:05d}", "client_ref": f"CL-{i % 200 + 1:05d}", "insurance_type": "ОСАГО",
                 "start_date": "2022-05-01", "end_date": "2023-05-01", "insured_sum": "500000",
                 "premium": f"{rng.uniform(3000, 8000):.2f}", "status": "истек", "department": "Центральный офис",
                 "channel": "агент"} for i in range(150)]
    fields = list(old_rows[0].keys())
    write_file("dark/policies_2022_archive.csv", csv_bytes(old_rows, fields),
               datetime(2022, 5, 15, 10, 0, 0), datetime(2023, 1, 20, 10, 0, 0))
    write_file("dark/payments_2022_archive.csv",
               csv_bytes([{"payment_number": f"PAY-9{i:05d}", "policy_number": f"OSG-9{i:05d}",
                           "payment_date": "2022-05-20", "amount": "4500.00", "method": "карта"} for i in range(100)],
                         ["payment_number", "policy_number", "payment_date", "amount", "method"]),
               datetime(2022, 6, 1, 10, 0, 0), datetime(2023, 2, 10, 10, 0, 0))
    write_file("dark/claims_2023_archive.json",
               json.dumps([{"claim_number": f"CLM-9{i:05d}", "policy_number": f"OSG-9{i:05d}",
                            "event_date": "2022-09-10", "claim_amount": "12000.00", "payout_amount": "10000.00",
                            "status": "выплачен", "reason": "ДТП"} for i in range(60)], ensure_ascii=False).encode("utf-8"),
               datetime(2023, 1, 15, 10, 0, 0), datetime(2023, 9, 1, 10, 0, 0))
    write_file("dark/clients_2023_archive.csv",
               csv_bytes([{"client_ref": f"CL-{i + 300:05d}", "full_name": person_name(rng.choice(["m", "f"])),
                           "birth_date": "1980-01-01", "passport": "45 11 222333", "phone": "+79000000000",
                           "email": "old@mail.ru", "region": "Москва"} for i in range(80)],
                         ["client_ref", "full_name", "birth_date", "passport", "phone", "email", "region"]),
               datetime(2023, 2, 1, 10, 0, 0), datetime(2023, 10, 1, 10, 0, 0))


def main() -> None:
    if OUT_DIR.exists():
        shutil.rmtree(OUT_DIR)
    OUT_DIR.mkdir(parents=True)

    # Клиенты (2 файла)
    clients = gen_clients()
    half = len(clients) // 2
    for rel, part, created, last in [
        ("clients/clients_2025_part1.csv", clients[:half], datetime(2025, 2, 1, 9, 0, 0), REF - timedelta(days=6)),
        ("clients/clients_2025_part2.csv", clients[half:], datetime(2025, 2, 1, 9, 30, 0), REF - timedelta(days=9)),
    ]:
        fields = ["client_ref", "full_name", "birth_date", "passport", "phone", "email", "region"]
        write_file(rel, csv_bytes(part, fields), created, last)

    # Договоры (4 файла)
    policies = gen_policies()
    p_fields = ["policy_number", "client_ref", "insurance_type", "start_date", "end_date",
                "insured_sum", "premium", "status", "department", "channel"]
    file_times = {
        "contracts/policies_2024_q1.csv": (datetime(2024, 4, 1, 10, 0, 0), datetime(2025, 8, 15, 10, 0, 0)),
        "contracts/policies_2024_q2.csv": (datetime(2024, 7, 1, 10, 0, 0), REF - timedelta(days=12)),
        "contracts/policies_2025_q1.csv": (datetime(2025, 4, 1, 10, 0, 0), REF - timedelta(days=5)),
        "contracts/policies_2026_q1.csv": (datetime(2026, 4, 1, 10, 0, 0), REF - timedelta(days=2)),
    }
    valid_policies = []
    for rel, (created, last) in file_times.items():
        file_rows = [r for r in policies if r["_file"] == rel]
        for r in file_rows:
            try:
                premium_ok = 0 < float(r["premium"]) < 1_000_000
            except ValueError:
                premium_ok = False
            if (len(r["policy_number"]) == 10 and r["policy_number"][3] == "-"
                    and r["policy_number"][:3].isalpha() and r["policy_number"][4:].isdigit()
                    and premium_ok and r["insurance_type"] in dict(INS_TYPES)):
                valid_policies.append({"policy_number": r["policy_number"], "insured_sum": r["insured_sum"],
                                       "premium": r["premium"]})
        write_file(rel, csv_bytes(file_rows, p_fields), created, last)

    # Убытки (2 JSON)
    for rel, rows in gen_claims(valid_policies[:900]):
        created = datetime(2025, 7, 1, 10, 0, 0) if "2025" in rel else datetime(2026, 11, 16, 10, 0, 0)
        last = REF - timedelta(days=4 if "2026" in rel else 22)
        write_file(rel, json.dumps(rows, ensure_ascii=False, indent=1).encode("utf-8"), created, last)

    # Платежи (2 CSV)
    pay_fields = ["payment_number", "policy_number", "payment_date", "amount", "method"]
    for rel, rows in gen_payments(valid_policies[:900]):
        created = datetime(2025, 12, 31, 10, 0, 0) if "2025" in rel else datetime(2026, 11, 21, 10, 0, 0)
        last = REF - timedelta(days=7 if "2026" in rel else 18)
        write_file(rel, csv_bytes(rows, pay_fields), created, last)

    gen_scans()
    gen_statements()
    gen_versions_and_backups()

    (OUT_DIR / "_access_log.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8"
    )

    total_files = sum(1 for p in OUT_DIR.rglob("*") if p.is_file())
    total_bytes = sum(p.stat().st_size for p in OUT_DIR.rglob("*") if p.is_file())
    print(f"Сгенерировано файлов: {total_files}, объём: {total_bytes / 1024 / 1024:.2f} МБ")
    print(f"Каталог: {OUT_DIR}")


if __name__ == "__main__":
    main()
