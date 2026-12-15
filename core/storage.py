import csv
import hashlib
import json
import os
import ssl
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, unquote, urlparse

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)

CLASSES_JSON_PATH = DATA_DIR / "classes.json"
RESPONSES_CSV_PATH = DATA_DIR / "survey_responses.csv"

RESPONSE_FIELDS = [
    "timestamp", "class_id", "student_name", "phone", "line_id", "email",
    "prior_experience", "key_progress", "struggle_point", "instructor_rating",
    "instructor_comment", "course_rating", "ta_rating", "ta_comment",
    "platform_experience", "nps_score", "selected_reward_course", "wants_reward",
    "followup_interest_topic", "followup_schedules_selected", "feedback_text"
]

DEFAULT_CLASSES_CONFIG: Dict[str, Any] = {
    "active_class_id": "dawei_studio_01",
    "classes": {
        "dawei_studio_01": {
            "class_id": "dawei_studio_01",
            "course_name": "劉大維畫室直播課程",
            "teacher_name": "劉大維",
            "organizer": "赫綵設計學院",
            "platform_name": "OKBOM直播平台",
            "syllabus_topics": [
                "單元 1：Procreate 核心介面與筆刷調配邏輯",
                "單元 2：線稿構圖技巧與空間比例拆解",
                "單元 3：光影明暗分階與正片疊底色彩邏輯",
                "單元 4：質感紋理融合與風格化完稿實戰"
            ],
            "reward_courses": [
                "單元課 A：【筆刷神技】Procreate 10大必學手勢與效率自訂筆刷 (市價 $1,200)",
                "單元課 B：【光影魔法】商業插畫光影氛圍感進階實戰 (市價 $1,500)",
                "單元課 C：【調色秘笈】色彩心理學與私房調色盤全解析 (市價 $1,200)",
                "單元課 D：【動態人體】角色五官比例與肢體骨架速繪 (市價 $1,600)"
            ],
            "pill_1": "⏱ 只需 1 分鐘",
            "pill_2": "📋 課綱痛點健檢",
            "pill_3": "🛡 資料僅供教學",
            "enable_gift": True
        }
    }
}

_schema_lock = threading.Lock()
_schema_initialized = False
_last_db_error: Optional[str] = None
_pg_lock = threading.RLock()
_pg_conn = None
_cache_lock = threading.Lock()
_classes_cache: Optional[Dict[str, Any]] = None
_classes_cache_ts: float = 0.0
_responses_cache: Optional[List[Dict[str, str]]] = None
_responses_cache_ts: float = 0.0
CACHE_TTL_SECONDS = 15.0


def _load_env_var(name: str) -> str:
    val = os.getenv(name, "").strip()
    if val:
        return val
    env_path = BASE_DIR / ".env"
    if env_path.exists():
        try:
            for line in env_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if k.strip() == name:
                    return v.strip().strip('"').strip("'")
        except Exception:
            pass
    return ""


def get_database_url() -> str:
    url = _load_env_var("DATABASE_URL")
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    return url


def _detect_pg_driver():
    for name in ("pg8000", "psycopg", "psycopg2"):
        try:
            mod = __import__(name)
            return name, mod
        except ImportError:
            continue
    return None, None


def is_postgres_enabled() -> bool:
    url = get_database_url()
    if not url:
        return False
    driver_name, _ = _detect_pg_driver()
    return driver_name is not None


def get_storage_status() -> Dict[str, Any]:
    url = get_database_url()
    driver_name, _ = _detect_pg_driver()
    is_render = bool(os.getenv("RENDER"))
    if url and driver_name and not _last_db_error:
        return {
            "mode": "postgres",
            "driver": driver_name,
            "persistent": True,
            "is_render": is_render,
            "error": None
        }
    if url and not driver_name:
        return {
            "mode": "file",
            "driver": None,
            "persistent": not is_render,
            "is_render": is_render,
            "error": "已設定 DATABASE_URL 但缺少 PostgreSQL 驅動套件 (pg8000)"
        }
    return {
        "mode": "file",
        "driver": None,
        "persistent": not is_render,
        "is_render": is_render,
        "error": _last_db_error
    }


def _open_pg_connection():
    url = get_database_url()
    driver_name, mod = _detect_pg_driver()
    if not url or not driver_name:
        raise RuntimeError("PostgreSQL 未配置或缺少驅動程式")

    if driver_name == "pg8000":
        import pg8000.dbapi as dbapi
        parsed = urlparse(url)
        qs = parse_qs(parsed.query)
        sslmode = (qs.get("sslmode", [""])[0] or "").lower()
        host = parsed.hostname or "localhost"
        ssl_ctx = None
        if sslmode != "disable" and (
            sslmode in ("require", "verify-ca", "verify-full")
            or ("." in host and host not in ("localhost", "127.0.0.1"))
        ):
            try:
                import certifi
                ssl_ctx = ssl.create_default_context(cafile=certifi.where())
            except ImportError:
                ssl_ctx = ssl.create_default_context()
        return dbapi.connect(
            user=unquote(parsed.username or ""),
            password=unquote(parsed.password or ""),
            host=host,
            port=parsed.port or 5432,
            database=(parsed.path or "/postgres").lstrip("/") or "postgres",
            ssl_context=ssl_ctx,
            timeout=10
        )

    return mod.connect(url, connect_timeout=10)


def _invalidate_classes_cache() -> None:
    global _classes_cache, _classes_cache_ts
    with _cache_lock:
        _classes_cache = None
        _classes_cache_ts = 0.0


def _invalidate_responses_cache() -> None:
    global _responses_cache, _responses_cache_ts
    with _cache_lock:
        _responses_cache = None
        _responses_cache_ts = 0.0


def _execute_pg(fn):
    global _pg_conn, _last_db_error
    with _pg_lock:
        for attempt in range(2):
            if _pg_conn is None:
                _pg_conn = _open_pg_connection()
            conn = _pg_conn
            try:
                cur = conn.cursor()
                res = fn(cur)
                conn.commit()
                _last_db_error = None
                return res
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                try:
                    conn.close()
                except Exception:
                    pass
                _pg_conn = None
                if attempt == 1:
                    raise


@contextmanager
def _pg_cursor():
    global _pg_conn, _last_db_error
    with _pg_lock:
        if _pg_conn is None:
            _pg_conn = _open_pg_connection()
        conn = _pg_conn
        try:
            cur = conn.cursor()
            yield conn, cur
            conn.commit()
            _last_db_error = None
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            try:
                conn.close()
            except Exception:
                pass
            _pg_conn = None
            raise


def _make_seed_dedup_key(row: Dict[str, Any], index: int) -> str:
    raw = "|".join([
        str(index),
        str(row.get("timestamp", "")).strip(),
        str(row.get("class_id", "")).strip(),
        str(row.get("student_name", "")).strip(),
        str(row.get("phone", "")).strip(),
        str(row.get("instructor_comment", "")).strip(),
        str(row.get("feedback_text", "")).strip(),
    ])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _load_local_classes_file() -> Dict[str, Any]:
    if CLASSES_JSON_PATH.exists():
        try:
            with open(CLASSES_JSON_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict) and "classes" in data:
                    return data
        except Exception:
            pass
    return json.loads(json.dumps(DEFAULT_CLASSES_CONFIG, ensure_ascii=False))


def _save_local_classes_file(cfg: Dict[str, Any]) -> None:
    with open(CLASSES_JSON_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def _load_local_responses_file(class_id: Optional[str] = None) -> List[Dict[str, str]]:
    if not RESPONSES_CSV_PATH.exists():
        return []
    rows: List[Dict[str, str]] = []
    with open(RESPONSES_CSV_PATH, mode="r", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for r in reader:
            if class_id and r.get("class_id") and r.get("class_id") != class_id:
                continue
            rows.append(dict(r))
    return rows


def _save_local_responses_file(rows: List[Dict[str, Any]]) -> None:
    with open(RESPONSES_CSV_PATH, mode="w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=RESPONSE_FIELDS, extrasaction="ignore")
        writer.writeheader()
        for r in rows:
            writer.writerow(r)


def _ensure_schema_and_seed() -> None:
    global _schema_initialized, _last_db_error
    if _schema_initialized:
        return
    with _schema_lock:
        if _schema_initialized:
            return
        _run_schema_and_seed_locked()


def _run_schema_and_seed_locked() -> None:
    global _schema_initialized, _last_db_error
    with _pg_cursor() as (_, cur):
        cur.execute("""
            CREATE TABLE IF NOT EXISTS survey_classes (
                class_id TEXT PRIMARY KEY,
                config_json TEXT NOT NULL,
                is_active BOOLEAN NOT NULL DEFAULT FALSE,
                sort_order INTEGER NOT NULL DEFAULT 0,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS survey_responses (
                id SERIAL PRIMARY KEY,
                dedup_key TEXT UNIQUE NOT NULL,
                timestamp TEXT NOT NULL DEFAULT '',
                class_id TEXT NOT NULL DEFAULT '',
                student_name TEXT NOT NULL DEFAULT '',
                phone TEXT NOT NULL DEFAULT '',
                line_id TEXT NOT NULL DEFAULT '',
                email TEXT NOT NULL DEFAULT '',
                prior_experience TEXT NOT NULL DEFAULT '',
                key_progress TEXT NOT NULL DEFAULT '',
                struggle_point TEXT NOT NULL DEFAULT '',
                instructor_rating TEXT NOT NULL DEFAULT '',
                instructor_comment TEXT NOT NULL DEFAULT '',
                course_rating TEXT NOT NULL DEFAULT '',
                ta_rating TEXT NOT NULL DEFAULT '',
                ta_comment TEXT NOT NULL DEFAULT '',
                platform_experience TEXT NOT NULL DEFAULT '',
                nps_score TEXT NOT NULL DEFAULT '',
                selected_reward_course TEXT NOT NULL DEFAULT '',
                wants_reward TEXT NOT NULL DEFAULT '',
                followup_interest_topic TEXT NOT NULL DEFAULT '',
                followup_schedules_selected TEXT NOT NULL DEFAULT '',
                feedback_text TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # 首次連線時自動匯入既有的 classes.json 與 survey_responses.csv
        cur.execute("SELECT COUNT(*) FROM survey_classes")
        if cur.fetchone()[0] == 0:
            seed_cfg = _load_local_classes_file()
            active_id = seed_cfg.get("active_class_id")
            for idx, (cid, cdata) in enumerate(seed_cfg.get("classes", {}).items()):
                cur.execute(
                    """
                    INSERT INTO survey_classes (class_id, config_json, is_active, sort_order)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (class_id) DO NOTHING
                    """,
                    (cid, json.dumps(cdata, ensure_ascii=False), cid == active_id, idx)
                )

        cur.execute("SELECT COUNT(*) FROM survey_responses")
        if cur.fetchone()[0] == 0 and RESPONSES_CSV_PATH.exists():
            seed_rows = _load_local_responses_file()
            for idx, r in enumerate(seed_rows):
                dedup_key = _make_seed_dedup_key(r, idx)
                values = [str(r.get(field) or "") for field in RESPONSE_FIELDS]
                placeholders = ", ".join(["%s"] * (len(RESPONSE_FIELDS) + 1))
                cols = ", ".join(["dedup_key"] + RESPONSE_FIELDS)
                cur.execute(
                    f"INSERT INTO survey_responses ({cols}) VALUES ({placeholders}) ON CONFLICT (dedup_key) DO NOTHING",
                    [dedup_key] + values
                )

    _schema_initialized = True
    _last_db_error = None


def load_classes_config() -> Dict[str, Any]:
    global _last_db_error, _classes_cache, _classes_cache_ts
    now = time.monotonic()
    with _cache_lock:
        if _classes_cache is not None and (now - _classes_cache_ts) < CACHE_TTL_SECONDS:
            return json.loads(json.dumps(_classes_cache, ensure_ascii=False))

    if is_postgres_enabled():
        try:
            _ensure_schema_and_seed()
            rows = _execute_pg(lambda cur: (
                cur.execute("SELECT class_id, config_json, is_active FROM survey_classes ORDER BY sort_order ASC, class_id ASC"),
                cur.fetchall()
            )[1])
            if rows:
                classes: Dict[str, Any] = {}
                active_id = None
                for cid, cfg_json, is_active in rows:
                    classes[cid] = json.loads(cfg_json)
                    if is_active and not active_id:
                        active_id = cid
                if not active_id and classes:
                    active_id = next(iter(classes.keys()))
                result = {"active_class_id": active_id, "classes": classes}
                with _cache_lock:
                    _classes_cache = json.loads(json.dumps(result, ensure_ascii=False))
                    _classes_cache_ts = time.monotonic()
                return result
        except Exception as e:
            _last_db_error = str(e)
            print(f"[Storage Warning] PostgreSQL 讀取班級設定失敗，暫時退回本機檔案: {e}", flush=True)
    return _load_local_classes_file()


def save_classes_config(cfg: Dict[str, Any]) -> None:
    global _last_db_error
    _invalidate_classes_cache()
    if is_postgres_enabled():
        try:
            _ensure_schema_and_seed()
            classes = cfg.get("classes", {})
            active_id = cfg.get("active_class_id")

            def _do_save(cur):
                cur.execute("SELECT class_id FROM survey_classes")
                existing_ids = {r[0] for r in cur.fetchall()}
                new_ids = set(classes.keys())
                for removed_id in existing_ids - new_ids:
                    cur.execute("DELETE FROM survey_classes WHERE class_id = %s", (removed_id,))

                for idx, (cid, cdata) in enumerate(classes.items()):
                    cur.execute(
                        """
                        INSERT INTO survey_classes (class_id, config_json, is_active, sort_order, updated_at)
                        VALUES (%s, %s, %s, %s, CURRENT_TIMESTAMP)
                        ON CONFLICT (class_id) DO UPDATE SET
                            config_json = EXCLUDED.config_json,
                            is_active = EXCLUDED.is_active,
                            sort_order = EXCLUDED.sort_order,
                            updated_at = CURRENT_TIMESTAMP
                        """,
                        (cid, json.dumps(cdata, ensure_ascii=False), cid == active_id, idx)
                    )

            _execute_pg(_do_save)
            if not os.getenv("RENDER"):
                _save_local_classes_file(cfg)
            return
        except Exception as e:
            _last_db_error = str(e)
            print(f"[Storage Error] PostgreSQL 寫入班級設定失敗: {e}", flush=True)
            raise
    _save_local_classes_file(cfg)


def load_responses(class_id: Optional[str] = None) -> List[Dict[str, str]]:
    global _last_db_error, _responses_cache, _responses_cache_ts
    now = time.monotonic()
    with _cache_lock:
        if _responses_cache is not None and (now - _responses_cache_ts) < CACHE_TTL_SECONDS:
            return [
                dict(r) for r in _responses_cache
                if not class_id or not r.get("class_id") or r.get("class_id") == class_id
            ]

    if is_postgres_enabled():
        try:
            _ensure_schema_and_seed()
            cols = ", ".join(RESPONSE_FIELDS)
            db_rows = _execute_pg(lambda cur: (
                cur.execute(f"SELECT {cols} FROM survey_responses ORDER BY id ASC"),
                cur.fetchall()
            )[1])
            all_rows = [
                {field: (val if val is not None else "") for field, val in zip(RESPONSE_FIELDS, row)}
                for row in db_rows
            ]
            with _cache_lock:
                _responses_cache = [dict(r) for r in all_rows]
                _responses_cache_ts = time.monotonic()
            return [
                dict(r) for r in all_rows
                if not class_id or not r.get("class_id") or r.get("class_id") == class_id
            ]
        except Exception as e:
            _last_db_error = str(e)
            print(f"[Storage Warning] PostgreSQL 讀取學員回覆失敗，暫時退回本機檔案: {e}", flush=True)
    return _load_local_responses_file(class_id=class_id)


def append_response(row_dict: Dict[str, Any]) -> None:
    global _last_db_error
    _invalidate_responses_cache()
    if is_postgres_enabled():
        try:
            _ensure_schema_and_seed()
            dedup_key = uuid.uuid4().hex
            values = [str(row_dict.get(field) or "") for field in RESPONSE_FIELDS]
            cols = ", ".join(["dedup_key"] + RESPONSE_FIELDS)
            placeholders = ", ".join(["%s"] * (len(RESPONSE_FIELDS) + 1))
            _execute_pg(lambda cur: cur.execute(
                f"INSERT INTO survey_responses ({cols}) VALUES ({placeholders})",
                [dedup_key] + values
            ))
            if not os.getenv("RENDER"):
                _append_local_response_file(row_dict)
            return
        except Exception as e:
            _last_db_error = str(e)
            print(f"[Storage Error] PostgreSQL 新增回覆失敗: {e}", flush=True)
            raise
    _append_local_response_file(row_dict)


def _append_local_response_file(row_dict: Dict[str, Any]) -> None:
    file_exists = RESPONSES_CSV_PATH.exists()
    with open(RESPONSES_CSV_PATH, mode="a", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=RESPONSE_FIELDS, extrasaction="ignore")
        if not file_exists or RESPONSES_CSV_PATH.stat().st_size == 0:
            writer.writeheader()
        writer.writerow(row_dict)


def replace_responses(rows: List[Dict[str, Any]]) -> None:
    global _last_db_error
    _invalidate_responses_cache()
    if is_postgres_enabled():
        try:
            _ensure_schema_and_seed()
            cols = ", ".join(["dedup_key"] + RESPONSE_FIELDS)
            placeholders = ", ".join(["%s"] * (len(RESPONSE_FIELDS) + 1))

            def _do_replace(cur):
                cur.execute("DELETE FROM survey_responses")
                for idx, r in enumerate(rows):
                    dedup_key = _make_seed_dedup_key(r, idx)
                    values = [str(r.get(field) or "") for field in RESPONSE_FIELDS]
                    cur.execute(
                        f"INSERT INTO survey_responses ({cols}) VALUES ({placeholders})",
                        [dedup_key] + values
                    )

            _execute_pg(_do_replace)
            if not os.getenv("RENDER"):
                _save_local_responses_file(rows)
            return
        except Exception as e:
            _last_db_error = str(e)
            print(f"[Storage Error] PostgreSQL 覆蓋回覆失敗: {e}", flush=True)
            raise
    _save_local_responses_file(rows)


def delete_responses(items: List[Dict[str, Any]]) -> int:
    global _last_db_error
    _invalidate_responses_cache()
    delete_targets = [
        {
            "timestamp": (itm.get("timestamp") or "").strip(),
            "class_id": (itm.get("class_id") or "").strip(),
            "student_name": (itm.get("student_name") or "").strip(),
        }
        for itm in items
    ]
    if not delete_targets:
        return 0

    if is_postgres_enabled():
        try:
            _ensure_schema_and_seed()

            def _do_delete(cur):
                cur.execute("SELECT id, timestamp, class_id, student_name FROM survey_responses ORDER BY id ASC")
                rows = cur.fetchall()
                ids_to_delete = []
                for rid, r_ts, r_cid, r_name in rows:
                    r_ts_s = (r_ts or "").strip()
                    r_cid_s = (r_cid or "").strip()
                    r_name_s = (r_name or "").strip()
                    matched_idx = -1
                    for idx, target in enumerate(delete_targets):
                        if target["timestamp"] and r_ts_s != target["timestamp"]:
                            continue
                        if target["class_id"] and r_cid_s != target["class_id"]:
                            continue
                        if target["student_name"] and r_name_s != target["student_name"]:
                            continue
                        matched_idx = idx
                        break
                    if matched_idx >= 0:
                        ids_to_delete.append(rid)
                        delete_targets.pop(matched_idx)
                if ids_to_delete:
                    placeholders = ", ".join(["%s"] * len(ids_to_delete))
                    cur.execute(f"DELETE FROM survey_responses WHERE id IN ({placeholders})", ids_to_delete)
                    return len(ids_to_delete)
                return 0

            deleted_count = _execute_pg(_do_delete)
            if deleted_count > 0 and not os.getenv("RENDER"):
                _delete_local_responses_file(items)
            return deleted_count
        except Exception as e:
            _last_db_error = str(e)
            print(f"[Storage Error] PostgreSQL 刪除回覆失敗: {e}", flush=True)
            raise

    return _delete_local_responses_file(items)


def _delete_local_responses_file(items: List[Dict[str, Any]]) -> int:
    if not RESPONSES_CSV_PATH.exists():
        return 0
    delete_targets = [
        {
            "timestamp": (itm.get("timestamp") or "").strip(),
            "class_id": (itm.get("class_id") or "").strip(),
            "student_name": (itm.get("student_name") or "").strip(),
        }
        for itm in items
    ]
    all_rows = []
    deleted_count = 0
    fieldnames = None
    with open(RESPONSES_CSV_PATH, mode="r", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames
        for row in reader:
            r_ts = (row.get("timestamp") or "").strip()
            r_cid = (row.get("class_id") or "").strip()
            r_name = (row.get("student_name") or "").strip()
            matched_idx = -1
            for idx, target in enumerate(delete_targets):
                if target["timestamp"] and r_ts != target["timestamp"]:
                    continue
                if target["class_id"] and r_cid != target["class_id"]:
                    continue
                if target["student_name"] and r_name != target["student_name"]:
                    continue
                matched_idx = idx
                break
            if matched_idx >= 0:
                deleted_count += 1
                delete_targets.pop(matched_idx)
                continue
            all_rows.append(row)

    if deleted_count > 0:
        with open(RESPONSES_CSV_PATH, mode="w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames or RESPONSE_FIELDS, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(all_rows)
    return deleted_count


def delete_responses_for_class(class_id: str) -> int:
    global _last_db_error
    _invalidate_responses_cache()
    if not class_id:
        return 0
    if is_postgres_enabled():
        try:
            _ensure_schema_and_seed()
            deleted = _execute_pg(lambda cur: (
                cur.execute("DELETE FROM survey_responses WHERE class_id = %s", (class_id,)),
                cur.rowcount or 0
            )[1])
            if not os.getenv("RENDER"):
                _delete_local_responses_for_class_file(class_id)
            return deleted
        except Exception as e:
            _last_db_error = str(e)
            print(f"[Storage Warning] PostgreSQL 清除班級回覆失敗: {e}", flush=True)
    return _delete_local_responses_for_class_file(class_id)


def _delete_local_responses_for_class_file(class_id: str) -> int:
    if not RESPONSES_CSV_PATH.exists():
        return 0
    all_rows = []
    deleted = 0
    fieldnames = None
    with open(RESPONSES_CSV_PATH, mode="r", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames
        for row in reader:
            if row.get("class_id") == class_id:
                deleted += 1
            else:
                all_rows.append(row)
    if deleted > 0 and fieldnames:
        with open(RESPONSES_CSV_PATH, mode="w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(all_rows)
    return deleted
