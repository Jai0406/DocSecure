import uuid
import json
import sqlite3
import threading
from fastapi import HTTPException
from config import DB_FILE, ADMIN_SAT_TOKEN

db_lock = threading.Lock()
conn    = sqlite3.connect(DB_FILE, check_same_thread=False)

conn.execute("PRAGMA journal_mode=WAL;")
conn.execute("PRAGMA synchronous=NORMAL;")


def init_database():
    with db_lock:
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id           TEXT PRIMARY KEY,
                emp_id            TEXT UNIQUE,
                first_name        TEXT,
                last_name         TEXT,
                department        TEXT,
                job_title         TEXT,
                email             TEXT,
                reporting_manager TEXT,
                role              TEXT DEFAULT 'employee',
                sat_token         TEXT UNIQUE
            )
        """)

        cur.execute("""
            CREATE TABLE IF NOT EXISTS documents_registry (
                doc_id              TEXT PRIMARY KEY,
                filename            TEXT,
                file_format         TEXT,
                source_type         TEXT DEFAULT 'document',
                total_pages         INTEGER,
                upload_time         DATETIME DEFAULT CURRENT_TIMESTAMP,
                last_activity       DATETIME DEFAULT CURRENT_TIMESTAMP,
                file_hash           TEXT,
                text_hash           TEXT,
                word_set            TEXT,
                sensitivity         TEXT DEFAULT 'general',
                allowed_employees   TEXT DEFAULT '',
                allowed_departments TEXT DEFAULT '',
                pii_summary         TEXT DEFAULT ''
            )
        """)

        # Safe migration for users table
        u_cols = [r[1] for r in cur.execute("PRAGMA table_info(users)").fetchall()]
        if "career_level" not in u_cols:
            cur.execute("ALTER TABLE users ADD COLUMN career_level TEXT DEFAULT 'CL-8'")
        if "date_of_joining" not in u_cols:
            cur.execute("ALTER TABLE users ADD COLUMN date_of_joining TEXT DEFAULT ''")

        # Safe migration for existing databases
        cols = [r[1] for r in cur.execute("PRAGMA table_info(documents_registry)").fetchall()]
        if "last_activity" not in cols:
            cur.execute("ALTER TABLE documents_registry ADD COLUMN last_activity DATETIME")
            cur.execute("UPDATE documents_registry SET last_activity = upload_time WHERE last_activity IS NULL")
        if "file_size" not in cols:
            cur.execute("ALTER TABLE documents_registry ADD COLUMN file_size INTEGER DEFAULT 0")
        if "uploaded_by" not in cols:
            cur.execute("ALTER TABLE documents_registry ADD COLUMN uploaded_by TEXT DEFAULT 'Admin'")

        cur.execute("""
            CREATE TABLE IF NOT EXISTS query_audit (
                audit_id            TEXT PRIMARY KEY,
                user_id             TEXT,
                emp_id              TEXT,
                full_name           TEXT,
                role                TEXT,
                department          TEXT,
                question            TEXT,
                answer_summary      TEXT,
                sources_used        TEXT,
                engine_used         TEXT DEFAULT 'unknown',
                timestamp           DATETIME DEFAULT CURRENT_TIMESTAMP,
                access_denied       INTEGER DEFAULT 0,
                cache_saved_tokens  INTEGER DEFAULT 0,
                pruned_saved_tokens INTEGER DEFAULT 0,
                llm_tokens          INTEGER DEFAULT 0
            )
        """)

        # Safe migration for query_audit token columns
        qa_cols = [r[1] for r in cur.execute("PRAGMA table_info(query_audit)").fetchall()]
        if "cache_saved_tokens" not in qa_cols:
            cur.execute("ALTER TABLE query_audit ADD COLUMN cache_saved_tokens INTEGER DEFAULT 0")
        if "pruned_saved_tokens" not in qa_cols:
            cur.execute("ALTER TABLE query_audit ADD COLUMN pruned_saved_tokens INTEGER DEFAULT 0")
        if "llm_tokens" not in qa_cols:
            cur.execute("ALTER TABLE query_audit ADD COLUMN llm_tokens INTEGER DEFAULT 0")

        cur.execute("""
            CREATE TABLE IF NOT EXISTS parent_pages (
                id           TEXT PRIMARY KEY,
                text_content TEXT
            )
        """)

        cur.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_file_hash
            ON documents_registry(file_hash) WHERE file_hash IS NOT NULL
        """)
        cur.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_text_hash
            ON documents_registry(text_hash) WHERE text_hash IS NOT NULL
        """)
        conn.commit()

        admin_count = cur.execute("SELECT COUNT(*) FROM users WHERE role='admin'").fetchone()[0]
        admin_sat   = ADMIN_SAT_TOKEN
        if admin_count == 0:
            if not admin_sat:
                admin_sat = f"sat-admin-{uuid.uuid4().hex[:20]}"
            cur.execute(
                "INSERT INTO users (user_id, emp_id, first_name, last_name, department, job_title, email, reporting_manager, career_level, date_of_joining, role, sat_token) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    str(uuid.uuid4()), "EMP-ADMIN-001", "Admin", "", "Security & IT",
                    "System Administrator", "admin@docsecure.com", "Chief Information Security Officer",
                    "CL-1", "2024-01-01", "admin", admin_sat,
                ),
            )
            conn.commit()
            print(f"\n{'='*58}")
            print(f"  DOCSECURE ADMIN ACCOUNT INITIALIZED")
            print(f"  SAT Token : {admin_sat}")
            print(f"{'='*58}\n")
        else:
            cur.execute(
                "UPDATE users SET email='admin@docsecure.com', reporting_manager='Chief Information Security Officer', "
                "career_level='CL-1', date_of_joining=COALESCE(NULLIF(date_of_joining, ''), '2024-01-01') "
                "WHERE role='admin'"
            )
            if admin_sat:
                cur.execute("UPDATE users SET sat_token=? WHERE role='admin'", (admin_sat,))
            conn.commit()

        cur.close()


def close_database():
    with db_lock:
        conn.commit()
        conn.close()


def db_fetchone(sql: str, params=()):
    with db_lock:
        c = conn.cursor()
        c.execute(sql, params)
        return c.fetchone()


def db_fetchall(sql: str, params=()):
    with db_lock:
        c = conn.cursor()
        c.execute(sql, params)
        return c.fetchall()


def db_execute(sql: str, params=()):
    with db_lock:
        c = conn.cursor()
        c.execute(sql, params)
        conn.commit()


def db_executemany(sql: str, records):
    with db_lock:
        c = conn.cursor()
        c.executemany(sql, records)
        conn.commit()


def make_user_dict(row) -> dict:
    return {
        "user_id":           row[0],
        "emp_id":            row[1],
        "first_name":        row[2],
        "last_name":         row[3],
        "full_name":         f"{row[2]} {row[3]}".strip(),
        "department":        row[4],
        "reporting_manager": row[5],
        "role":              row[6],
        "job_title":         row[7] if len(row) > 7 else "",
        "email":             row[8] if len(row) > 8 else "",
        "career_level":      (row[9] if len(row) > 9 and row[9] else "CL-8"),
        "date_of_joining":   (row[10] if len(row) > 10 and row[10] else ""),
        "sat_token":         row[11] if len(row) > 11 else "",
    }


def get_user_from_sat(sat: str):
    if not sat or not sat.strip():
        return None
    row = db_fetchone(
        "SELECT user_id, emp_id, first_name, last_name, department, reporting_manager, role, job_title, email, career_level, date_of_joining, sat_token "
        "FROM users WHERE sat_token=?",
        (sat.strip(),),
    )
    return make_user_dict(row) if row else None


def require_auth(sat: str) -> dict:
    user = get_user_from_sat(sat)
    if not user:
        raise HTTPException(401, "Valid X-Sat-Token header required.")
    return user


def require_admin(sat: str) -> dict:
    user = require_auth(sat)
    if user["role"] != "admin":
        raise HTTPException(403, "Restricted to Admin.")
    return user


def employee_has_doc_access(user: dict, allowed_employees_csv: str, allowed_depts_csv: str = "") -> bool:
    if user["role"] == "admin":
        return True

    if allowed_depts_csv and allowed_depts_csv.strip():
        depts = [d.strip().lower() for d in allowed_depts_csv.split(",") if d.strip()]
        if user.get("department", "").strip().lower() in depts:
            return True

    if not allowed_employees_csv or not allowed_employees_csv.strip():
        return False
    allowed = [t.strip() for t in allowed_employees_csv.split(",") if t.strip()]
    return bool(user.get("sat_token") and user["sat_token"] in allowed)


def strip_sat_from_documents(sat_token: str):
    rows = db_fetchall(
        "SELECT doc_id, allowed_employees FROM documents_registry WHERE allowed_employees LIKE ?",
        (f"%{sat_token}%",),
    )
    for doc_id, allowed_csv in rows:
        updated = ",".join(t.strip() for t in allowed_csv.split(",") if t.strip() and t.strip() != sat_token)
        db_execute("UPDATE documents_registry SET allowed_employees=? WHERE doc_id=?", (updated, doc_id))


def replace_sat_in_documents(old_sat: str, new_sat: str):
    rows = db_fetchall(
        "SELECT doc_id, allowed_employees FROM documents_registry WHERE allowed_employees LIKE ?",
        (f"%{old_sat}%",),
    )
    for doc_id, allowed_csv in rows:
        updated = ",".join(
            new_sat if t.strip() == old_sat else t.strip()
            for t in allowed_csv.split(",")
            if t.strip()
        )
        db_execute("UPDATE documents_registry SET allowed_employees=? WHERE doc_id=?", (updated, doc_id))


def log_audit(
    user: dict,
    question: str,
    answer_summary: str,
    sources: list,
    engine_used: str = "none",
    access_denied: bool = False,
    cache_saved_tokens: int = 0,
    pruned_saved_tokens: int = 0,
    llm_tokens: int = 0,
):
    try:
        db_execute(
            "INSERT INTO query_audit "
            "(audit_id, user_id, emp_id, full_name, role, department, question, answer_summary, sources_used, engine_used, access_denied, "
            "cache_saved_tokens, pruned_saved_tokens, llm_tokens) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                str(uuid.uuid4()),
                user.get("user_id", "unknown"),
                user.get("emp_id", "unknown"),
                user.get("full_name", "unknown"),
                user.get("role", "unknown"),
                user.get("department", "unknown"),
                question,
                answer_summary[:200] if answer_summary else "",
                json.dumps(sources),
                engine_used,
                1 if access_denied else 0,
                int(cache_saved_tokens or 0),
                int(pruned_saved_tokens or 0),
                int(llm_tokens or 0),
            ),
        )
    except Exception as e:
        print(f"Audit log write failed: {e}")