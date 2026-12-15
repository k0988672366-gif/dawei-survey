import os
from pathlib import Path
from core import storage

# 基礎路徑
BASE_DIR = storage.BASE_DIR
DATA_DIR = storage.DATA_DIR
STATIC_DIR = BASE_DIR / "static"
DATA_DIR.mkdir(exist_ok=True)
STATIC_DIR.mkdir(exist_ok=True)

CLASSES_JSON_PATH = storage.CLASSES_JSON_PATH


def load_classes_config():
    return storage.load_classes_config()


def save_classes_config(cfg: dict):
    storage.save_classes_config(cfg)

def get_class_info(class_id: str = None) -> dict:
    cfg = load_classes_config()
    classes = cfg.get("classes", {})
    target_id = class_id or cfg.get("active_class_id", "dawei_studio_01")
    info = None
    if target_id in classes:
        info = dict(classes[target_id])
    elif classes:
        info = dict(list(classes.values())[0])
    else:
        info = {
            "class_id": "default",
            "course_name": "專業直播培訓課程",
            "teacher_name": "授課講師",
            "organizer": "赫綵設計學院",
            "platform_name": "OKBOM直播平台",
            "syllabus_topics": [],
            "reward_courses": [],
            "pill_1": "⏱ 只需 1 分鐘",
            "pill_2": "📋 課綱痛點健檢",
            "pill_3": "🛡 資料僅供教學",
            "enable_gift": True
        }
    if "enable_gift" not in info:
        info["enable_gift"] = True
    if "enable_contact" not in info:
        info["enable_contact"] = True
    if "enable_followup_topics" not in info:
        info["enable_followup_topics"] = info.get("enable_followup", True)
    if "enable_followup_schedules" not in info:
        info["enable_followup_schedules"] = info.get("enable_followup", True)
    if "followup_topics" not in info:
        info["followup_topics"] = [
            "進階 A：商業場景氛圍光影 ✕ 概念美術完稿實戰班",
            "進階 B：日系動畫 Layout 分鏡 ✕ 鏡頭空間透視大師班",
            "進階 C：數位繪畫商業接案與作品集專案指導班"
        ]
    if "followup_schedules" not in info:
        info["followup_schedules"] = [
            "💻【線上直播班】12/01 起 每週三晚間 19:30 - 21:30"
        ]
    if "pill_1" not in info or not info["pill_1"]:
        info["pill_1"] = "⏱ 只需 1 分鐘"
    if "pill_2" not in info or not info["pill_2"]:
        info["pill_2"] = "📋 課綱痛點健檢"
    if "pill_3" not in info or not info["pill_3"]:
        info["pill_3"] = "🛡 資料僅供教學"
    return info

_default_info = get_class_info()
COURSE_NAME = _default_info.get("course_name", "劉大維畫室直播課程")
TEACHER_NAME = _default_info.get("teacher_name", "劉大維")
ORGANIZER = _default_info.get("organizer", "赫綵設計學院")
PLATFORM_NAME = _default_info.get("platform_name", "OKBOM直播平台")

# 資料儲存路徑
RESPONSES_CSV_PATH = DATA_DIR / "survey_responses.csv"

# 伺服器連接埠設定
SURVEY_SERVER_PORT = int(os.getenv("PORT", os.getenv("SURVEY_SERVER_PORT", 8080)))

# 後台安全密碼 (保護學員電話、LINE ID 不外洩)
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "art888")

# Gemini AI 配置
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
_env_path = BASE_DIR / ".env"
if not GEMINI_API_KEY and _env_path.exists():
    try:
        for line in _env_path.read_text(encoding="utf-8").splitlines():
            if line.startswith("GEMINI_API_KEY="):
                GEMINI_API_KEY = line.split("=", 1)[1].strip().strip('"').strip("'")
                break
    except Exception:
        pass

DEFAULT_GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
if _env_path.exists():
    try:
        for line in _env_path.read_text(encoding="utf-8").splitlines():
            if line.startswith("GEMINI_MODEL="):
                DEFAULT_GEMINI_MODEL = line.split("=", 1)[1].strip().strip('"').strip("'")
                break
    except Exception:
        pass
