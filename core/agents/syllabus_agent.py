import io
import re
import json
from typing import Dict, Any, List, Optional
import pypdf

from core.llm_client import LLMClient
import config

class SyllabusSurveyAgent:
    """Agent 8: 課綱分析與客製化問卷規劃師 (Syllabus-to-Survey Instructional Agent)
    
    職責：
    1. 解析講師上傳的課綱 PDF 檔案，提取文字內容
    2. 研讀課程結構、單元主題、教學目標與實作技能
    3. 自動生成高度契合該門課的問卷題目（單元痛點、吸收度、教學亮點、延伸單元課獎勵）
    4. 支援 Gemini 2.5 Flash 深度教育推論與智慧本機啟發式降級引擎
    """

    def __init__(self, llm_client: Optional[LLMClient] = None):
        self.name = "課綱問卷規劃師 (Syllabus Survey Agent)"
        self.llm = llm_client or LLMClient()

    def extract_text_from_pdf(self, pdf_bytes: bytes) -> str:
        """從 PDF 二進位資料中提取全部文字"""
        try:
            reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
            text_parts = []
            for i, page in enumerate(reader.pages):
                page_text = page.extract_text() or ""
                if page_text.strip():
                    text_parts.append(f"--- [第 {i+1} 頁] ---\n" + page_text.strip())
            full_text = "\n\n".join(text_parts)
            return full_text.strip()
        except Exception as e:
            print(f"[SyllabusAgent Error] PDF 解析失敗: {e}", flush=True)
            return ""

    def generate_survey_config(self, syllabus_text: str, hints: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """依據課綱文字與輔助提示，自動規劃完整問卷設定"""
        hints = hints or {}
        custom_course = hints.get("course_name", "").strip()
        custom_teacher = hints.get("teacher_name", "").strip()
        custom_org = hints.get("organizer", "").strip()
        enable_gift = bool(hints.get("enable_gift", False))

        result = None
        if self.llm.is_live_llm():
            try:
                result = self._generate_with_gemini(syllabus_text, custom_course, custom_teacher, custom_org)
            except Exception as e:
                print(f"[SyllabusAgent Warning] Gemini 生成失敗，切換至本機智慧引擎: {e}", flush=True)

        if not result or not isinstance(result, dict) or not result.get("course_name"):
            result = self._heuristic_generate(syllabus_text, custom_course, custom_teacher, custom_org)

        result["enable_gift"] = enable_gift
        if "reward_course_items" not in result or not result["reward_course_items"]:
            result["reward_course_items"] = [{"name": rc, "enabled": True} for rc in result.get("reward_courses", [])]

        if enable_gift:
            result["badge_text"] = "🎁 結業學習回饋 ✕ 限時專屬好禮"
        else:
            result["badge_text"] = "📝 結業學習成果回饋"

        if "pill_1" not in result or not result["pill_1"]:
            result["pill_1"] = "⏱ 只需 1 分鐘"
        if "pill_2" not in result or not result["pill_2"]:
            result["pill_2"] = "📋 課綱痛點健檢"
        if "pill_3" not in result or not result["pill_3"]:
            result["pill_3"] = "🛡 資料僅供教學"

        return result

    def _generate_with_gemini(self, text: str, c_name: str, t_name: str, org: str) -> Dict[str, Any]:
        """使用 Gemini API 進行深度教學法課綱問卷設計"""
        truncated_text = text[:8000] # 避免過長
        prompt = f"""
你是一位擁有 15 年經驗的資深教學設計總監（Instructional Designer）與課程評鑑專家。
請仔細研讀以下由講師提供的【課程大綱內容（由 PDF/文件提取）】：

==== 課綱內容開始 ====
{truncated_text}
==== 課綱內容結束 ====

已知自訂提示（若有提供請優先採用，若無則由課綱研讀）：
- 課程名稱提示: {c_name or '請從課綱研判'}
- 講師姓名提示: {t_name or '請從課綱研判'}
- 主辦單位提示: {org or '赫綵設計學院'}

【你的任務】
請為本門課程量身規劃一套「高完填率、深度對齊課綱單元、且能精準抓出學員學習痛點」的手機端結業問卷配置，以及 3~4 門推薦加碼單元課。
【重要要求】
問卷副標題請以「學習成效檢核與教學滿意度」為主軸（例如：結業學習成效檢核 ＆ 教學滿意度回饋），請勿強制在標題中提及「贈送單元課」或「免費加碼兌換」，以確保問卷在未開啟贈課功能時仍能自然得體。

請嚴格輸出合法的 JSON 物件，格式如下（請勿包含 Markdown 標記以外的額外解釋）：
```json
{{
  "class_id": "auto_class_id",
  "course_name": "課程完整正式名稱",
  "course_subtitle": "結業學習成果驗收 ＆ 教學滿意度回饋",
  "badge_text": "📝 結業學習成果回饋",
  "teacher_name": "授課講師姓名",
  "organizer": "主辦機構名稱",
  "platform_name": "OKBOM直播平台",
  "gift_banner_title": "完課專屬好禮：任選一門線上單元課！",
  "gift_banner_desc": "感謝您的認真參與，填寫完畢即可於文末免費勾選一門量身打造的進階單元課，將由專員聯繫為您開通！",
  "pill_1": "⏱ 只需 1 分鐘",
  "pill_2": "📋 課綱痛點健檢",
  "pill_3": "🛡 資料僅供教學",
  "syllabus_topics": [
    "單元 1：核心單元名稱與實作重點",
    "單元 2：核心單元名稱與實作重點",
    "單元 3：核心單元名稱與實作重點",
    "單元 4：核心單元名稱與實作重點"
  ],
  "struggle_options": [
    "對應單元1的常見痛點或節奏問題",
    "對應單元2的觀念理解或軟體操作問題",
    "對應單元3的進階實務應用問題",
    "進度與難度剛剛好，整體非常順暢！"
  ],
  "reward_courses": [
    "單元課 A：【核心延伸】高吸引力單元課名稱 (市價 $1,200)",
    "單元課 B：【進階突破】高吸引力單元課名稱 (市價 $1,500)",
    "單元課 C：【風格實戰】高吸引力單元課名稱 (市價 $1,200)",
    "單元課 D：【獨立創作】高吸引力單元課名稱 (市價 $1,600)"
  ]
}}
```
"""
        try:
            raw = self.llm.generate_text(prompt)
            code_match = re.search(r'```(?:json)?\s*(\{.*?\})\s*```', raw, re.DOTALL)
            json_str = code_match.group(1) if code_match else None
            if not json_str:
                json_match = re.search(r'\{.*\}', raw, re.DOTALL)
                if json_match:
                    json_str = json_match.group(0)
            if json_str:
                data = json.loads(json_str)
                if isinstance(data, dict) and data.get("course_name"):
                    return data
        except Exception as e:
            print(f"[SyllabusAgent Warning] Gemini JSON 解析異常: {e}", flush=True)
        return {}

    def _heuristic_generate(self, text: str, c_name: str, t_name: str, org: str) -> Dict[str, Any]:
        """本機規則型教學語義提取引擎（離線或無 API Key 時 100% 穩定可用）"""
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        
        # 1. 識別課程名稱
        detected_course = c_name
        if not detected_course:
            for line in lines[:10]:
                if any(k in line for k in ["課程", "課綱", "畫室", "直播", "班", "實戰", "工作坊", "教學"]):
                    clean = re.sub(r'^(課綱|課程名稱|主題|科目)[:：\s]*', '', line).strip()
                    if 4 <= len(clean) <= 40:
                        detected_course = clean
                        break
        if not detected_course:
            detected_course = lines[0] if lines else "專業精實直播培訓班"

        # 2. 識別講師姓名
        detected_teacher = t_name
        if not detected_teacher:
            for line in lines[:20]:
                m = re.search(r'(?:講師|老師|授課|Instructor)[:：\s]*([^\s,，、]+)', line)
                if m:
                    detected_teacher = m.group(1).replace("老師", "").strip()
                    break
        if not detected_teacher:
            detected_teacher = "授課老師"

        # 3. 識別單元/章節清單
        topics = []
        unit_pattern = re.compile(
            r'^(?:第[一二三四五六七八九十0-9]+[週周單單元講章節課堂]|Week\s*\d+|Unit\s*\d+|Day\s*\d+|Part\s*\d+|CH\s*\d+|[一二三四五六七八九十]+[、\.]|[0-9]{1,2}[\.、\)])\s*(.*)',
            re.IGNORECASE
        )
        for line in lines:
            line_str = line.strip()
            # 排除純標題（如「課程單元規劃：」、「課綱大綱：」）
            if line_str.endswith(("：", ":", "如下", "如下：")):
                continue
            m = unit_pattern.match(line_str)
            if m:
                if 4 <= len(line_str) <= 60 and line_str not in topics:
                    topics.append(line_str)
            elif any(k in line_str for k in ["單元", "模組", "實戰階段", "核心重點", "章節"]) and 4 <= len(line_str) <= 50:
                if line_str not in topics and not any(h in line_str for h in ["規劃", "大綱", "總覽", "內容"]):
                    topics.append(line_str)

        has_extracted_topics = len(topics) >= 3
        if not has_extracted_topics:
            topics = [
                f"單元 1：{detected_course} 核心基礎架構與工具掌握",
                f"單元 2：{detected_course} 實戰技巧拆解與關鍵方法示範",
                f"單元 3：{detected_course} 進階商業應用與整合練習",
                f"單元 4：{detected_course} 獨立作品完稿與成果優化"
            ]
        else:
            topics = topics[:6]

        combined_lower = (detected_course + "\n" + text).lower()
        is_vtuber = any(k in combined_lower for k in ["v皮", "vtuber", "live2d", "拆件", "立繪分層", "皮套"])
        is_motion_ae = any(k in combined_lower for k in ["after effects", "after effect", "特效動畫", "動態設計", "keyframe", "關鍵幀", "motion", "premiere", "剪輯"])
        is_ai_visual = (
            ("ai" in combined_lower or "midjourney" in combined_lower or "comfyui" in combined_lower or "生成" in combined_lower)
            and any(k in combined_lower for k in ["視覺", "平面", "海報", "商用", "排版", "品牌", "廣告", "行銷", "設計"])
        )
        is_3d = any(k in combined_lower for k in ["blender", "3d", "maya", "c4d", "zbrush", "建模", "拓樸", "算圖", "骨架綁定"])
        is_game = any(k in combined_lower for k in ["unity", "unreal", "遊戲設計", "遊戲開發", "photon", "fusion", "遊戲引擎"])
        is_code = any(k in combined_lower for k in ["python", "程式", "pandas", "演算法", "code", "數據", "爬蟲", "javascript", "開發"])
        is_design = any(k in combined_lower for k in ["ui", "ux", "figma", "平面設計", "視覺", "品牌", "排版", "photoshop", "illustrator"])
        is_art = any(k in combined_lower for k in ["procreate", "背景美術", "插畫", "筆刷", "電繪", "畫室", "大維", "水彩", "原畫"])

        # 若成功從課綱提取出具體單元，直接依據本班實際課綱單元生成痛點選項，避免套用到他班模板
        if has_extracted_topics:
            clean_topics = [re.sub(r'^(?:第[一二三四五六七八九十0-9]+[週周單單元講章節課堂]|Week\s*\d+|Unit\s*\d+|Day\s*\d+|[0-9]{1,2}[\.、\)])\s*[:：]?\s*', '', t).strip() for t in topics[:3]]
            struggle_options = [
                f"「{clean_topics[0]}」的基礎觀念與實作操作較吃力",
                f"「{clean_topics[1]}」的流程細節與技巧應用仍需更多練習",
                f"「{clean_topics[2]}」的進階整合與完稿轉換較具挑戰",
                "課堂示範節奏偏快，實作演練時間希望能更充裕",
                f"進度與難度剛剛好，整體「{detected_course}」吸收非常順暢！"
            ]
        elif is_vtuber:
            struggle_options = [
                "V皮角色頭部比例、五官對稱性或個人風格掌握較吃力",
                "Live2D 立繪拆件分層邏輯（頭髮、五官、關節補件）容易漏拆或搞混",
                "角色上色質感、陰影層次或配件細節處理需更多練習",
                "課堂示範節奏偏快，分層與繪製細節來不及同步跟上",
                "進度與難度剛剛好，整體 V皮角色繪製吸收非常順暢！"
            ]
        elif is_motion_ae:
            struggle_options = [
                "動態特效軟體工作介面、時間軸與圖層結構還不夠熟悉",
                "Keyframe 關鍵幀設置、動態速率曲線與快捷鍵運用較容易卡關",
                "循環設置、外掛特效參數或 AI／PSD 素材匯入整合較吃力",
                "課堂示範節奏偏快，操作步驟與專案打包輸出還需多練習",
                "進度與難度剛剛好，整體特效動畫製作吸收非常順暢！"
            ]
        elif is_ai_visual:
            struggle_options = [
                "AI 提示詞（Prompt）撰寫與風格一致性控制較難精準掌握",
                "AI 生成素材的局部瑕疵修復、控圖或去背合成較為吃力",
                "商用平面排版（字體層級、主視覺構圖、資訊對齊）與後製整合需更多練習",
                "AI 工具流程與設計軟體切換節奏偏快，實作時間希望更充裕",
                "進度與難度剛剛好，整體 AI 商用視覺設計吸收非常順暢！"
            ]
        elif is_3d:
            struggle_options = [
                "3D 建模拓樸、UV 展開或物件結構細節處理較為吃力",
                "材質節點、燈光配置與算圖參數調整較難掌握",
                "骨架綁定、權重繪製或動態調整步驟較繁複",
                "軟體操作介面與快捷鍵節奏偏快，需多暫停練習",
                "進度與難度剛剛好，整體 3D 創作吸收非常順暢！"
            ]
        elif is_game:
            struggle_options = [
                "遊戲引擎操作流程與核心腳本邏輯除錯較為吃力",
                "遊戲機制設計、狀態切換或系統整合容易卡關",
                "連線同步、效能優化或專案打包發布流程較複雜",
                "課堂實作節奏偏快，希望有更多除錯與練習時間",
                "進度與難度剛剛好，整體遊戲開發體驗非常順暢！"
            ]
        elif is_code:
            struggle_options = [
                "資料型別與邏輯迴圈觀念較抽象",
                "資料清洗與實務報錯排查較吃力",
                "自訂函式與第三方套件／API 串接除錯困難",
                "課堂程式碼示範速度偏快，需多暫停吸收",
                "進度與難度掌握適中，實戰成果滿滿！"
            ]
        elif is_design:
            struggle_options = [
                "格線系統、版面層級與視覺構圖規則較難掌握",
                "品牌風格定調、字體配色與元件規範建立需更多練習",
                "設計軟體操作細節與商業完稿輸出流程較吃力",
                "課堂實作示範節奏偏快，希望有更多練習時間",
                "進度與難度剛剛好，整體設計實戰收穫極大！"
            ]
        elif is_art:
            struggle_options = [
                "光影分階與明暗對比掌握較生疏",
                "色彩氛圍疊加與材質筆觸表現需更多練習",
                "線稿構圖比例與空間透視容易跑形",
                "課堂示範節奏偏快，來不及邊聽邊畫",
                "進度與難度剛剛好，吸收非常充實順暢！"
            ]
        else:
            struggle_options = [
                f"「{detected_course}」核心觀念與理論框架較為龐大",
                "實作案例操作步驟與細節練習時間稍嫌不足",
                "課堂示範節奏希望能更從容、增加停頓吸收時間",
                "課後獨立應用與問題排查仍需更多指引",
                "進度與難度剛剛好，完全跟得上且收穫豐碩！"
            ]

        if is_vtuber:
            reward_courses = [
                "單元課 A：【Live2D 拆件聖經】高可動性 V皮立繪分層與補件全攻略 (市價 $1,500)",
                "單元課 B：【日系上色】Vtuber 吸睛眼神光與頭髮層次質感精修 (市價 $1,200)",
                "單元課 C：【表情差分】超人氣 V皮生動表情配件與手勢繪製實戰 (市價 $1,200)",
                "單元課 D：【接案變現】Vtuber 立繪商業報價與委託溝通避坑指南 (市價 $1,500)"
            ]
            subtitle = "結業學習成果驗收 ＆ 創作心得回饋"
        elif is_motion_ae:
            reward_courses = [
                "單元課 A：【曲線神技】After Effects 動態速率曲線與流暢彈跳感實戰 (市價 $1,500)",
                "單元課 B：【表達式速成】AE 必學 Loop 循環與萬用 Expression 自動化動畫 (市價 $1,500)",
                "單元課 C：【質感特效】光暈、粒子與商業動態海報視覺合成技巧 (市價 $1,600)",
                "單元課 D：【高效工作流】AI／PSD 分層整理到 AE 專案打包輸出全攻略 (市價 $1,200)"
            ]
            subtitle = "結業學習成果驗收 ＆ 教學滿意度回饋"
        elif is_ai_visual:
            reward_courses = [
                "單元課 A：【AI 精準控圖】商用視覺風格一致性與提示詞進階拆解 (市價 $1,500)",
                "單元課 B：【商業排版】AI 視覺素材 ✕ 高轉換海報字體編排實戰 (市價 $1,200)",
                "單元課 C：【電商修圖】AI 生成圖瑕疵精修與產品光影無痕合成 (市價 $1,500)",
                "單元課 D：【提案變現】AI 商用視覺接案流程與一稿多用效率倍增術 (市價 $1,600)"
            ]
            subtitle = "結業設計成果評估 ＆ 教學滿意度回饋"
        elif is_3d:
            reward_courses = [
                "單元課 A：【材質渲染】燈光氛圍與高精度材質節點實戰 (市價 $1,500)",
                "單元課 B：【建模特訓】角色與場景高效拓樸與細節雕塑技巧 (市價 $1,800)",
                "單元課 C：【動態精進】角色骨架綁定與流暢動作循環指南 (市價 $1,600)"
            ]
            subtitle = "結業學習成果驗收 ＆ 教學滿意度回饋"
        elif is_game:
            reward_courses = [
                "單元課 A：【AI 協作】AI 輔助遊戲腳本除錯與架構重構實戰 (市價 $1,500)",
                "單元課 B：【連線進階】多人連線狀態同步與權限防呆架構拆解 (市價 $1,800)",
                "單元課 C：【獨立發行】遊戲頁面視覺包裝與上架宣傳實戰 (市價 $1,200)"
            ]
            subtitle = "結業學習成果驗收 ＆ 教學滿意度回饋"
        elif is_code:
            reward_courses = [
                "單元課 A：【辦公自動化】Python 與報表排程全自動處理 (市價 $1,200)",
                "單元課 B：【網路爬蟲】動態網頁資料採集與監控實戰 (市價 $1,500)",
                "單元課 C：【AI 賦能】Prompt 工程與大語言模型 API 串接實戰 (市價 $1,500)"
            ]
            subtitle = "結業技術掌握檢核 ＆ 課程滿意度評鑑"
        elif is_design:
            reward_courses = [
                "單元課 A：【高階排版】商業視覺資訊層級與字體搭配實務 (市價 $1,200)",
                "單元課 B：【視覺提案】商業設計提案簡報與作品集包裝 (市價 $1,500)",
                "單元課 C：【系統規範】高效設計系統與元件庫建立指南 (市價 $1,200)"
            ]
            subtitle = "結業設計成果評估 ＆ 課後學習回饋"
        elif is_art:
            reward_courses = [
                "單元課 A：【筆刷神技】大師級手勢快捷鍵與自訂紋理筆刷庫 (市價 $1,200)",
                "單元課 B：【氛圍魔法】商業插畫日夜光影與氛圍感全解析 (市價 $1,500)",
                "單元課 C：【調色秘笈】色彩心理學與高級感配色盤速成 (市價 $1,200)",
                "單元課 D：【動態骨架】角色五官精準比例與動態速繪指南 (市價 $1,600)"
            ]
            subtitle = "結業學習成果驗收 ＆ 創作心得回饋"
        else:
            reward_courses = [
                "單元課 A：【高效思維】核心方法論實戰精華拆解 (市價 $1,200)",
                "單元課 B：【工具加速】必備生產力工具與模板大禮包 (市價 $1,500)",
                "單元課 C：【職涯晉升】實戰專案演練與關鍵能力突破 (市價 $1,200)"
            ]
            subtitle = "結業學習成效檢核 ＆ 教學滿意度評鑑"

        import time
        auto_id = f"class_{int(time.time())}"

        return {
            "class_id": auto_id,
            "course_name": detected_course,
            "course_subtitle": subtitle,
            "badge_text": "📝 結業學習成果回饋",
            "gift_banner_title": "完課專屬好禮：任選一門線上單元課！",
            "gift_banner_desc": "感謝您的認真參與，填寫完畢即可於文末免費勾選一門量身打造的線上單元課，將由客服聯繫為您開通！",
            "teacher_name": detected_teacher,
            "organizer": org or "赫綵設計學院",
            "platform_name": "OKBOM直播平台",
            "pill_1": "⏱ 只需 1 分鐘",
            "pill_2": "📋 課綱痛點健檢",
            "pill_3": "🛡 資料僅供教學",
            "syllabus_topics": topics,
            "struggle_options": struggle_options,
            "reward_courses": reward_courses,
            "reward_course_items": [{"name": rc, "enabled": True} for rc in reward_courses],
            "enable_gift": False
        }
