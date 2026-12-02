import csv
import re
import sqlite3
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

DB_PATH = Path(__file__).with_name("utilities.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    account_number TEXT NOT NULL UNIQUE,
    full_name      TEXT NOT NULL,
    city           TEXT NOT NULL,
    street         TEXT NOT NULL,
    house          TEXT NOT NULL,
    apartment      TEXT
);
CREATE TABLE IF NOT EXISTS invoices (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    period     TEXT NOT NULL,
    amount     NUMERIC NOT NULL,
    UNIQUE (account_id, period)
);
CREATE TABLE IF NOT EXISTS meter_readings (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id    INTEGER NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
    meter_name    TEXT NOT NULL,
    reading_value NUMERIC NOT NULL
);
"""

PERIOD_RE = re.compile(r"^(0[1-9]|1[0-2])\.\d{4}$")


def to_number(text):
    """Строку в Decimal (допускается запятая); при ошибке ValueError."""
    try:
        return Decimal(text.strip().replace(",", ".").replace(" ", ""))
    except InvalidOperation:
        raise ValueError(f"'{text}' не является числом")


def parse_line(fields):
    """Возвращает словарь с данными или бросает ValueError с причиной."""
    if len(fields) < 7:
        raise ValueError("Слишком мало полей (нужно минимум 7)")
    fields = [f.strip() for f in fields]

    account, name, address, period, amount_s = fields[:5]
    pairs = fields[5:]

    if not account or " " in account or len(account) > 30:
        raise ValueError("Некорректный номер лицевого счёта")
    if not name:
        raise ValueError("Пустое ФИО")

    parts = [p.strip() for p in address.split(",")]
    if len(parts) < 3 or not all(parts[:3]):
        raise ValueError("Адрес: нужны населённый пункт, улица и дом")
    apartment = ", ".join(p for p in parts[3:] if p) or None

    if not PERIOD_RE.match(period):
        raise ValueError("Период должен быть в формате ММ.ГГГГ")

    amount = to_number(amount_s)
    if amount < 0:
        raise ValueError("Сумма отрицательная")

    if len(pairs) % 2 != 0:
        raise ValueError("Неполная пара: прибор учёта без показаний")
    meters = []
    for i in range(0, len(pairs), 2):
        m_name = pairs[i]
        if not m_name:
            raise ValueError("Пустое название прибора учёта")
        meters.append((m_name, str(to_number(pairs[i + 1]))))

    return {
        "account": account, "name": name,
        "city": parts[0], "street": parts[1], "house": parts[2],
        "apartment": apartment, "period": period,
        "amount": str(amount), "meters": meters,
    }


def read_text(path):
    raw = path.read_bytes()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1251")


def process_file(input_path):
    src = Path(input_path.strip().strip('"').strip("'"))
    if not src.is_file():
        sys.exit(f"Файл не найден: {src}")

    rejected_path = src.with_name(src.stem + "_rejected.csv")
    lines = read_text(src).splitlines()

    conn = sqlite3.connect(DB_PATH, isolation_level=None)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    conn.execute("BEGIN")

    ok = bad = 0
    with open(rejected_path, "w", encoding="utf-8-sig", newline="") as rf:
        rej = csv.writer(rf, delimiter=";")
        rej.writerow(["Номер строки", "Исходная строка", "Причина"])

        for n, line in enumerate(lines, start=1):
            if not line.strip():
                continue
            try:
                d = parse_line(line.split(";"))
            except ValueError as e:
                rej.writerow([n, line, str(e)])
                bad += 1
                continue

            conn.execute("SAVEPOINT row")
            try:
                conn.execute(
                    """INSERT INTO accounts
                       (account_number, full_name, city, street, house, apartment)
                       VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT(account_number) DO UPDATE SET
                         full_name=excluded.full_name, city=excluded.city,
                         street=excluded.street, house=excluded.house,
                         apartment=excluded.apartment""",
                    (d["account"], d["name"], d["city"], d["street"],
                     d["house"], d["apartment"]))
                acc_id = conn.execute(
                    "SELECT id FROM accounts WHERE account_number = ?",
                    (d["account"],)).fetchone()[0]
                inv_id = conn.execute(
                    "INSERT INTO invoices (account_id, period, amount) VALUES (?, ?, ?)",
                    (acc_id, d["period"], d["amount"])).lastrowid
                conn.executemany(
                    "INSERT INTO meter_readings (invoice_id, meter_name, reading_value) "
                    "VALUES (?, ?, ?)",
                    [(inv_id, m, v) for m, v in d["meters"]])
                conn.execute("RELEASE row")
                ok += 1
            except sqlite3.IntegrityError:
                conn.execute("ROLLBACK TO row")
                conn.execute("RELEASE row")
                rej.writerow([n, line, "Дубликат: начисление за этот период уже есть"])
                bad += 1
            except sqlite3.Error as e:
                conn.execute("ROLLBACK TO row")
                conn.execute("RELEASE row")
                rej.writerow([n, line, f"Ошибка БД: {e}"])
                bad += 1

    conn.execute("COMMIT")
    conn.close()

    print(f"Загружено в БД: {ok}")
    print(f"Отклонено: {bad} -> {rejected_path}")
    print(f"База данных: {DB_PATH}")


if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv) > 1 else input("Путь к файлу с данными: ")
    process_file(path)