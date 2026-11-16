import os
import json
import csv
import io
import mimetypes
import base64
import urllib.request
import ssl
from datetime import datetime, timezone, timedelta

# 台灣時區 (Asia/Taipei UTC+8)
TAIPEI_TZ = timezone(timedelta(hours=8))
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote
import pandas as pd

import config
from core.state import SurveyAnalysisState
from core.orchestrator import SurveyOrchestrator
from core.agents.syllabus_agent import SyllabusSurveyAgent
from utils.exporter import export_html

# 全域共用分析狀態實例
current_state = SurveyAnalysisState(
    course_name=config.COURSE_NAME,
    organizer=config.ORGANIZER
)
orchestrator = SurveyOrchestrator()
syllabus_agent = SyllabusSurveyAgent()

if config.RESPONSES_CSV_PATH.exists():
    try:
        current_state.df = pd.read_csv(config.RESPONSES_CSV_PATH)
        current_state = orchestrator.run_pipeline(current_state)
    except Exception as e:
        print(f"[Init Warning] 初次載入資料異常: {e}", flush=True)

class SurveyHandler(BaseHTTPRequestHandler):
    def check_auth(self) -> bool:
        """檢查是否具備管理員權限"""
        auth_header = self.headers.get("Authorization")
        if not auth_header or not auth_header.startswith("Basic "):
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="Admin Access Required"')
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"<h1>401 Unauthorized: \xe8\xab\x8b\xe8\xbc\x98\xe5\x85\xa5\xe7\xae\xa1\xe7\x90\x86\xe5\x93\xa1\xe5\xb8\xb3\xe8\x99\x9f\xe8\x88\x87\xe5\xaf\x86\xe7\xa2\xbc</h1>")
            return False

        try:
            encoded_credentials = auth_header.split(" ", 1)[1]
            decoded_credentials = base64.b64decode(encoded_credentials).decode("utf-8")
            username, password = decoded_credentials.split(":", 1)
            if username == config.ADMIN_USERNAME and password == config.ADMIN_PASSWORD:
                return True
        except Exception:
            pass

        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="Admin Access Required"')
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"<h1>401 Unauthorized: \xe5\xb8\xb3\xe8\x99\x9f\xe6\x88\x96\xe5\xaf\x86\xe7\xa2\xbc\xe9\x8c\xaf\xe8\xaa\xa4</h1>")
        return False

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query_params = parse_qs(parsed.query)

        # 1. 根目錄：學員手機端問卷 (公開，免密碼)
        if path in ("/", "/index.html"):
            index_path = config.STATIC_DIR / "index.html"
            self.serve_file(index_path, "text/html; charset=utf-8")
            return

        # 2. 管理後台：視覺化多代理人儀表板 (需要管理員密碼保護！)
        if path in ("/admin", "/dashboard", "/dashboard.html"):
            if not self.check_auth():
                return
            dashboard_path = config.STATIC_DIR / "dashboard.html"
            self.serve_file(dashboard_path, "text/html; charset=utf-8")
            return

        # 2.1 排課落點示範系統 (公開)
        if path in ("/schedule", "/schedule-demo", "/slot-demo"):
            demo_path = config.STATIC_DIR / "schedule_slot_demonstration.html"
            self.serve_file(demo_path, "text/html; charset=utf-8")
            return

        # 2.2 輕量保活探針 API (/api/health, /api/ping)
        if path in ("/api/health", "/api/ping", "/ping"):
            self.send_json(200, {"status": "ok", "service": "dawei-survey", "keep_alive": True})
            return

        # 3. 班級設定 API (/api/class-info?class_id=...) (公開)
        if path == "/api/class-info":
            if not os.getenv("RENDER"):
                self.pull_cloud_classes()
            cid = query_params.get("class_id", [None])[0]
            if cid == "":
                cid = None
            class_info = config.get_class_info(cid)
            self.send_json(200, class_info)
            return

        # 3.1 班級清單 API (/api/classes-list)
        if path == "/api/classes-list":
            if not os.getenv("RENDER"):
                self.pull_cloud_classes()
            cfg = config.load_classes_config()
            self.send_json(200, {
                "active_class_id": cfg.get("active_class_id", "dawei_studio_01"),
                "classes": cfg.get("classes", {})
            })
            return

        # 4. 靜態檔案 (/static/...) (公開)
        if path.startswith("/static/"):
            rel_path = unquote(path[len("/static/"):])
            file_path = config.STATIC_DIR / rel_path
            mime_type, _ = mimetypes.guess_type(str(file_path))
            if not mime_type:
                if file_path.suffix == ".css":
                    mime_type = "text/css"
                elif file_path.suffix == ".js":
                    mime_type = "application/javascript"
                else:
                    mime_type = "application/octet-stream"
            self.serve_file(file_path, mime_type)
            return

        # 5. 報告預覽與列印 (/report/html?class_id=...) (需要管理員密碼保護！)
        if path == "/report/html":
            if not self.check_auth():
                return
            cid = query_params.get("class_id", [None])[0]
            if not cid:
                cfg = config.load_classes_config()
                cid = cfg.get("active_class_id", "class_1788504131")

            class_info = config.get_class_info(cid)
            class_responses = self.get_all_responses(class_id=cid)

            report_state = SurveyAnalysisState(
                class_id=cid,
                course_name=class_info.get("course_name", config.COURSE_NAME),
                organizer=class_info.get("organizer", config.ORGANIZER),
                teacher_name=class_info.get("teacher_name", "授課講師"),
                syllabus_topics=class_info.get("syllabus_topics", []),
                raw_responses=class_responses
            )
            report_state.df = pd.DataFrame(class_responses) if class_responses else pd.DataFrame()
            report_state = orchestrator.run_pipeline(report_state)

            html_content = export_html(
                report_state.final_report_md, 
                title=f"{report_state.course_name} 結業問卷綜合審查報告"
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html_content.encode("utf-8"))))
            self.end_headers()
            self.wfile.write(html_content.encode("utf-8"))
            return

        # 6. 報告 Markdown 下載 (/report/markdown?class_id=...) (需要管理員密碼保護！)
        if path == "/report/markdown":
            if not self.check_auth():
                return
            cid = query_params.get("class_id", [None])[0]
            if not cid:
                cfg = config.load_classes_config()
                cid = cfg.get("active_class_id", "class_1788504131")

            class_info = config.get_class_info(cid)
            class_responses = self.get_all_responses(class_id=cid)

            report_state = SurveyAnalysisState(
                class_id=cid,
                course_name=class_info.get("course_name", config.COURSE_NAME),
                organizer=class_info.get("organizer", config.ORGANIZER),
                teacher_name=class_info.get("teacher_name", "授課講師"),
                syllabus_topics=class_info.get("syllabus_topics", []),
                raw_responses=class_responses
            )
            report_state.df = pd.DataFrame(class_responses) if class_responses else pd.DataFrame()
            report_state = orchestrator.run_pipeline(report_state)

            md_bytes = report_state.final_report_md.encode("utf-8")
            filename = f"survey_report_{cid}.md"
            self.send_response(200)
            self.send_header("Content-Type", "text/markdown; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Content-Length", str(len(md_bytes)))
            self.end_headers()
            self.wfile.write(md_bytes)
            return

        # 7. API: 統計資訊 (/api/stats?class_id=...) (公開)
        if path == "/api/stats":
            if not os.getenv("RENDER"):
                self.pull_cloud_responses()
            cid = query_params.get("class_id", [None])[0]
            if cid == "":
                cid = None
            stats = self.get_survey_stats(class_id=cid)
            self.send_json(200, stats)
            return

        # 8. API: 所有回應資料與名冊 (/api/responses?class_id=...) (嚴格保護：必須驗證管理員密碼！)
        if path == "/api/responses":
            if not self.check_auth():
                return
            if not os.getenv("RENDER"):
                self.pull_cloud_responses()
            cid = query_params.get("class_id", [None])[0]
            if cid == "":
                cid = None
            responses = self.get_all_responses(class_id=cid)
            self.send_json(200, {"count": len(responses), "data": responses})
            return

        # 8.1 API: 匯出問卷完整填答 CSV (/api/export-responses-csv?class_id=...) (需要管理員密碼保護！)
        if path == "/api/export-responses-csv":
            if not self.check_auth():
                return
            cid = query_params.get("class_id", [None])[0]
            if cid == "":
                cid = None
            responses = self.get_all_responses(class_id=cid)
            output = io.StringIO()
            fieldnames = [
                "timestamp", "class_id", "student_name", "phone", "line_id", "email",
                "prior_experience", "key_progress", "struggle_point", "instructor_rating", 
                "instructor_comment", "course_rating", "ta_rating", "ta_comment", 
                "platform_experience", "nps_score", "selected_reward_course", "wants_reward",
                "followup_interest_topic", "followup_schedules_selected", "feedback_text"
            ]
            writer = csv.DictWriter(output, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(responses)
            csv_bytes = ("\ufeff" + output.getvalue()).encode("utf-8-sig")
            filename = f"responses_{cid or 'all'}.csv"
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Content-Length", str(len(csv_bytes)))
            self.end_headers()
            self.wfile.write(csv_bytes)
            return

        # 8.2 API: 全部統整匯出 Excel 總表 CSV (/api/export-comprehensive-csv?class_id=...) (需要管理員密碼保護！)
        if path == "/api/export-comprehensive-csv":
            if not self.check_auth():
                return
            cid = query_params.get("class_id", [None])[0]
            if cid == "":
                cid = None
            responses = self.get_all_responses(class_id=cid)
            class_info = config.get_class_info(cid) if cid else {}
            course_name = class_info.get("course_name", "直播課程")
            teacher_name = class_info.get("teacher_name", "授課講師")
            total = len(responses)

            struggle_counts = {}
            exp_counts = {}
            promoters = 0
            passives = 0
            detractors = 0
            inst_sum = 0
            course_sum = 0
            ta_sum = 0
            count_inst = 0
            count_course = 0
            count_ta = 0
            reward_counts = {}
            sched_counts = {}

            for r in responses:
                s = (r.get("struggle_point") or "").strip()
                if not s or s.lower() in ["無", "nan", "none", "-", "未填寫"]:
                    s = "無卡關或未填寫"
                struggle_counts[s] = struggle_counts.get(s, 0) + 1

                e = (r.get("prior_experience") or "").strip() or "未填寫背景"
                exp_counts[e] = exp_counts.get(e, 0) + 1

                try:
                    nps = float(r.get("nps_score") or 0)
                    if nps >= 9:
                        promoters += 1
                    elif nps >= 7:
                        passives += 1
                    elif nps > 0:
                        detractors += 1
                except Exception:
                    pass

                try:
                    ir = float(r.get("instructor_rating") or 0)
                    if ir > 0:
                        inst_sum += ir
                        count_inst += 1
                except Exception:
                    pass

                try:
                    cr = float(r.get("course_rating") or 0)
                    if cr > 0:
                        course_sum += cr
                        count_course += 1
                except Exception:
                    pass

                try:
                    tr = float(r.get("ta_rating") or 0)
                    if tr > 0:
                        ta_sum += tr
                        count_ta += 1
                except Exception:
                    pass

                rew = (r.get("selected_reward_course") or "").strip() or "無需兌換 (純回饋)"
                reward_counts[rew] = reward_counts.get(rew, 0) + 1

                sch = (r.get("followup_schedules_selected") or "").strip() or "未勾選時段"
                sched_counts[sch] = sched_counts.get(sch, 0) + 1

            nps_total = promoters + passives + detractors
            nps_score = round(((promoters - detractors) / nps_total) * 100) if nps_total > 0 else 0
            avg_inst = f"{(inst_sum / count_inst):.2f}" if count_inst > 0 else "-"
            avg_course = f"{(course_sum / count_course):.2f}" if count_course > 0 else "-"
            avg_ta = f"{(ta_sum / count_ta):.2f}" if count_ta > 0 else "-"

            sorted_struggles = sorted(struggle_counts.items(), key=lambda x: x[1], reverse=True)
            sorted_exp = sorted(exp_counts.items(), key=lambda x: x[1], reverse=True)
            sorted_rewards = sorted(reward_counts.items(), key=lambda x: x[1], reverse=True)
            sorted_scheds = sorted(sched_counts.items(), key=lambda x: x[1], reverse=True)

            out = io.StringIO()
            w = csv.writer(out)

            w.writerow(["=== 【結業問卷全維度統計分析總表】 ==="])
            w.writerow(["班級代碼", cid or "all", "課程名稱", course_name, "授課講師", teacher_name])
            w.writerow(["有效填答總數", f"{total} 人", "淨推薦值(NPS)", f"+{nps_score}" if nps_score >= 0 else str(nps_score), "講師均分", f"{avg_inst}★"])
            w.writerow([])

            w.writerow(["=== 【維度一】課綱卡關痛點排行統計 ==="])
            w.writerow(["排名", "卡關單元 / 痛點描述", "人數", "佔比(%)"])
            for idx, (s, cnt) in enumerate(sorted_struggles, 1):
                pct = f"{(cnt / total * 100):.1f}%" if total > 0 else "0.0%"
                w.writerow([idx, s, cnt, pct])
            w.writerow([])

            w.writerow(["=== 【維度二】學員起點背景分布統計 ==="])
            w.writerow(["背景梯隊", "起點背景程度", "人數", "佔比(%)"])
            for idx, (e, cnt) in enumerate(sorted_exp, 1):
                pct = f"{(cnt / total * 100):.1f}%" if total > 0 else "0.0%"
                w.writerow([f"梯隊 {idx}", e, cnt, pct])
            w.writerow([])

            w.writerow(["=== 【維度三】綜合指標與 NPS 滿意度統計 ==="])
            w.writerow(["評估指標", "統計數值 / 人數", "佔比 / 說明"])
            w.writerow(["淨推薦值 (NPS)", f"+{nps_score}" if nps_score >= 0 else str(nps_score), "淨推薦分數 (-100 ~ +100)"])
            w.writerow(["推薦者 (Promoters: 9-10分)", f"{promoters} 人", f"{(promoters/nps_total*100):.1f}%" if nps_total > 0 else "0%"])
            w.writerow(["被動者 (Passives: 7-8分)", f"{passives} 人", f"{(passives/nps_total*100):.1f}%" if nps_total > 0 else "0%"])
            w.writerow(["批評者 (Detractors: 0-6分)", f"{detractors} 人", f"{(detractors/nps_total*100):.1f}%" if nps_total > 0 else "0%"])
            w.writerow(["講師授課均分", f"{avg_inst} ★", "滿分 5.00 星"])
            w.writerow(["課程內容均分", f"{avg_course} ★", "滿分 5.00 星"])
            w.writerow(["助教支援均分", f"{avg_ta} ★", "滿分 5.00 星"])
            w.writerow([])

            w.writerow(["=== 【維度四】線上單元課贈禮兌換意向統計 ==="])
            w.writerow(["排名", "贈品單元課名稱", "兌換登記人數", "佔比(%)"])
            for idx, (rew, cnt) in enumerate(sorted_rewards, 1):
                pct = f"{(cnt / total * 100):.1f}%" if total > 0 else "0.0%"
                w.writerow([idx, rew, cnt, pct])
            w.writerow([])

            w.writerow(["=== 【維度五】即將開課時段預約統計 ==="])
            w.writerow(["排名", "預約開課時段", "預約登記人數", "佔比(%)"])
            for idx, (sch, cnt) in enumerate(sorted_scheds, 1):
                pct = f"{(cnt / total * 100):.1f}%" if total > 0 else "0.0%"
                w.writerow([idx, sch, cnt, pct])
            w.writerow([])

            w.writerow(["=== 【維度六】學員完整填答總表 ==="])
            fieldnames = [
                "timestamp", "class_id", "student_name", "phone", "line_id", "email",
                "prior_experience", "key_progress", "struggle_point", "instructor_rating", 
                "instructor_comment", "course_rating", "ta_rating", "ta_comment", 
                "platform_experience", "nps_score", "selected_reward_course", "wants_reward",
                "followup_interest_topic", "followup_schedules_selected", "feedback_text"
            ]
            header_labels = [
                "填答時間", "班級代碼", "學員姓名", "手機號碼", "LINE ID", "Email",
                "起點背景", "核心進步收穫", "主要卡關點", "講師授課評分",
                "講師原聲評語", "整體課程評分", "助教支援評分", "助教反饋評語",
                "直播平台體驗", "淨推薦值(NPS)", "勾選兌換之線上單元課", "是否有意願兌換",
                "延伸進階主題意願", "預約即將開課時段", "學員心聲建議"
            ]
            w.writerow(header_labels)
            for r in responses:
                w.writerow([r.get(fn, "") for fn in fieldnames])

            csv_bytes = ("\ufeff" + out.getvalue()).encode("utf-8-sig")
            filename = f"comprehensive_stats_{cid or 'all'}.csv"
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Content-Length", str(len(csv_bytes)))
            self.end_headers()
            self.wfile.write(csv_bytes)
            return

        # 8.3 API: 全部統整匯出高階樣式 Excel (.xlsx) (/api/export-comprehensive-xlsx?class_id=...) (需要管理員密碼保護！)
        if path == "/api/export-comprehensive-xlsx":
            if not self.check_auth():
                return
            cid = query_params.get("class_id", [None])[0]
            if cid == "":
                cid = None
            responses = self.get_all_responses(class_id=cid)
            class_info = config.get_class_info(cid) if cid else {}
            course_name = class_info.get("course_name", "結業問卷")
            
            from utils.excel_exporter import export_comprehensive_xlsx_bytes
            xlsx_bytes = export_comprehensive_xlsx_bytes(responses, class_info, cid or "all")
            
            clean_name = course_name.replace("/", "_").replace("\\", "_").replace(" ", "_")
            filename = f"{clean_name}_全維度統整統計分析報表_{cid or 'all'}.xlsx"
            import urllib.parse
            encoded_filename = urllib.parse.quote(filename)

            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            self.send_header("Content-Disposition", f'attachment; filename="{encoded_filename}"; filename*=UTF-8\'\'{encoded_filename}')
            self.send_header("Content-Length", str(len(xlsx_bytes)))
            self.end_headers()
            self.wfile.write(xlsx_bytes)
            return

        self.send_error(404, "Not Found")

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS, HEAD")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.end_headers()

    def do_POST(self):
        parsed = urlparse(self.path)
        global current_state

        # 接收瀏覽器本地排課落點設定並自動更新至 preset_slots.json
        if parsed.path == "/api/sync-slots-to-cloud":
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length).decode("utf-8")
            try:
                payload = json.loads(body)
                with open("scratch/synced_user_slots.json", "w", encoding="utf-8") as f_sync:
                    json.dump(payload, f_sync, ensure_ascii=False, indent=2)
                with open("static/preset_slots.json", "r", encoding="utf-8") as f_p:
                    preset = json.load(f_p)
                for cat in ["anime", "design", "interior"]:
                    if cat in payload:
                        preset[cat] = payload[cat]
                with open("static/preset_slots.json", "w", encoding="utf-8") as f_p:
                    json.dump(preset, f_p, ensure_ascii=False, indent=2)
                self.send_json(200, {"status": "success", "message": "Synced slots successfully"})
            except Exception as e:
                self.send_json(500, {"status": "error", "message": str(e)})
            return

        # 接收雲端資料並快取至本機 (/api/sync-responses)
        if parsed.path == "/api/sync-responses":
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length).decode("utf-8")
            try:
                payload = json.loads(body)
                rows = payload.get("data", [])
                fieldnames = [
                    "timestamp", "class_id", "student_name", "phone", "line_id", "email",
                    "prior_experience", "key_progress", "struggle_point", "instructor_rating",
                    "instructor_comment", "course_rating", "ta_rating", "ta_comment",
                    "platform_experience", "nps_score", "selected_reward_course", "wants_reward",
                    "followup_interest_topic", "followup_schedules_selected", "feedback_text"
                ]
                with open(config.RESPONSES_CSV_PATH, "w", newline="", encoding="utf-8-sig") as f:
                    writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
                    writer.writeheader()
                    for r in rows:
                        writer.writerow(r)

                if config.RESPONSES_CSV_PATH.exists():
                    current_state.df = pd.read_csv(config.RESPONSES_CSV_PATH)

                self.send_json(200, {"status": "success", "count": len(rows)})
            except Exception as e:
                self.send_json(500, {"status": "error", "message": str(e)})
            return

        # 學員提交問卷
        if parsed.path == "/api/submit":
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length).decode("utf-8")
            try:
                data = json.loads(body)
            except Exception as e:
                self.send_json(400, {"status": "error", "message": f"無效的 JSON 格式: {str(e)}"})
                return

            # 自動校正 class_id，防止遺漏或誤用舊預設
            if not data.get("class_id") or data.get("class_id") in ["default", "dawei_studio_01"]:
                cfg = config.load_classes_config()
                data["class_id"] = data.get("class_id") or cfg.get("active_class_id", "class_1791862849")

            data["timestamp"] = datetime.now(TAIPEI_TZ).strftime("%Y-%m-%d %H:%M:%S")
            is_pure_feedback = (
                data.get("wants_reward") == "no" or
                not data.get("selected_reward_course") or
                data.get("selected_reward_course") in ["無需兌換好禮", "無需兌換 (純回饋)", "未開放兌換 (純回饋)", "活動未開放"]
            )

            if is_pure_feedback:
                data["wants_reward"] = "no"
                data["student_name"] = data.get("student_name") or "匿名學員"
                data["selected_reward_course"] = "無需兌換 (純回饋)"
                data["phone"] = data.get("phone", "")
                data["line_id"] = data.get("line_id", "")
                data["email"] = data.get("email", "")

            # 處理「我想要說」文字匡 (feedback_text)
            fb_text = (data.get("feedback_text") or "").strip()
            data["feedback_text"] = fb_text
            if fb_text:
                if not data.get("instructor_comment"):
                    data["instructor_comment"] = fb_text
                elif fb_text not in data.get("instructor_comment", ""):
                    data["instructor_comment"] = f"{data['instructor_comment']} ｜ 我想要說：{fb_text}"

            self.append_to_csv(data)

            try:
                current_state.df = pd.read_csv(config.RESPONSES_CSV_PATH)
            except:
                pass

            # 若在本機端測試提交，同步備份至雲端 Render
            if not os.getenv("RENDER"):
                try:
                    cloud_url = os.getenv("CLOUD_URL", "https://dawei-survey.onrender.com").rstrip("/")
                    ctx = ssl._create_unverified_context()
                    sub_req = urllib.request.Request(
                        f"{cloud_url}/api/submit",
                        data=json.dumps(data).encode("utf-8"),
                        headers={"Content-Type": "application/json"}
                    )
                    with urllib.request.urlopen(sub_req, context=ctx, timeout=6) as r:
                        pass
                except Exception as err:
                    print(f"[CloudSync Warning] 本機提交同步至雲端失敗: {err}", flush=True)

            if is_pure_feedback:
                if data.get("phone") or data.get("line_id"):
                    msg = "感謝您的回饋！即將開課時段通知已受理。"
                else:
                    msg = "感謝您的寶貴回饋！問卷已成功送出。"
            else:
                msg = "感謝您的回饋！單元課兌換申請已受理。"

            self.send_json(200, {
                "status": "success",
                "message": msg,
                "selected_reward_course": data.get("selected_reward_course", "")
            })
            return

        # 快速切換好禮贈送開關 API (/api/toggle-gift) (需要管理員密碼保護！)
        if parsed.path == "/api/toggle-gift":
            if not self.check_auth():
                return
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length).decode("utf-8")
            try:
                payload = json.loads(body)
                cid = payload.get("class_id")
                if not cid:
                    self.send_json(400, {"status": "error", "message": "未指定班級 ID"})
                    return
                cfg = config.load_classes_config()
                classes = cfg.get("classes", {})
                if cid not in classes:
                    self.send_json(404, {"status": "error", "message": "找不到指定班級"})
                    return

                # 若指定 enable_gift 則套用，若無則反轉 toggle
                current_val = classes[cid].get("enable_gift", True)
                new_val = payload["enable_gift"] if "enable_gift" in payload else (not current_val)
                classes[cid]["enable_gift"] = bool(new_val)
                cfg["classes"] = classes

                with open(config.CLASSES_JSON_PATH, "w", encoding="utf-8") as f:
                    json.dump(cfg, f, ensure_ascii=False, indent=2)

                self.sync_class_to_cloud("/api/toggle-gift", payload)

                self.send_json(200, {
                    "status": "success",
                    "class_id": cid,
                    "enable_gift": classes[cid]["enable_gift"],
                    "message": "🎁 好禮課程贈送已開啟！學員可勾選兌換單元課。" if classes[cid]["enable_gift"] else "⛔ 好禮課程贈送已關閉！已切換為純回饋模式（免選課直接送出）。"
                })
            except Exception as e:
                self.send_json(500, {"status": "error", "message": f"好禮切換異常: {str(e)}"})
            return

        # 快速切換學員個資收集開關 API (/api/toggle-contact) (需要管理員密碼保護！)
        if parsed.path == "/api/toggle-contact":
            if not self.check_auth():
                return
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length).decode("utf-8")
            try:
                payload = json.loads(body)
                cid = payload.get("class_id")
                if not cid:
                    self.send_json(400, {"status": "error", "message": "未指定班級 ID"})
                    return
                cfg = config.load_classes_config()
                classes = cfg.get("classes", {})
                if cid not in classes:
                    self.send_json(404, {"status": "error", "message": "找不到指定班級"})
                    return

                # 若指定 enable_contact 則套用，若無則反轉 toggle
                current_val = classes[cid].get("enable_contact", True)
                new_val = payload["enable_contact"] if "enable_contact" in payload else (not current_val)
                classes[cid]["enable_contact"] = bool(new_val)
                cfg["classes"] = classes

                with open(config.CLASSES_JSON_PATH, "w", encoding="utf-8") as f:
                    json.dump(cfg, f, ensure_ascii=False, indent=2)

                self.sync_class_to_cloud("/api/toggle-contact", payload)

                self.send_json(200, {
                    "status": "success",
                    "class_id": cid,
                    "enable_contact": classes[cid]["enable_contact"],
                    "message": "📋 學員個資收集已開啟！學員勾選好禮或延伸課時將引導填寫聯絡方式。" if classes[cid]["enable_contact"] else "🔒 學員個資收集已關閉！已切換為 100% 全匿名問卷（免留任何個資直接送出）。"
                })
            except Exception as e:
                self.send_json(500, {"status": "error", "message": f"個資開關切換異常: {str(e)}"})
            return

        # 更新班級與問卷文案設定 (/api/update-class) (需要管理員密碼保護！)
        if parsed.path == "/api/update-class":
            if not self.check_auth():
                return
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length).decode("utf-8")
            try:
                payload = json.loads(body)
                cid = payload.get("class_id", "dawei_studio_01")
                cfg = config.load_classes_config()
                if "classes" not in cfg:
                    cfg["classes"] = {}
                existing = cfg["classes"].get(cid, {})
                existing.update(payload)
                if "enable_gift" in payload:
                    existing["enable_gift"] = bool(payload["enable_gift"])
                elif "enable_gift" not in existing:
                    existing["enable_gift"] = True
                if "enable_contact" in payload:
                    existing["enable_contact"] = bool(payload["enable_contact"])
                elif "enable_contact" not in existing:
                    existing["enable_contact"] = True
                if "enable_followup_topics" in payload:
                    existing["enable_followup_topics"] = bool(payload["enable_followup_topics"])
                elif "enable_followup_topics" not in existing:
                    existing["enable_followup_topics"] = existing.get("enable_followup", True)
                if "enable_followup_schedules" in payload:
                    existing["enable_followup_schedules"] = bool(payload["enable_followup_schedules"])
                elif "enable_followup_schedules" not in existing:
                    existing["enable_followup_schedules"] = existing.get("enable_followup", True)
                # 保持向後相容
                existing["enable_followup"] = existing.get("enable_followup_topics", True) or existing.get("enable_followup_schedules", True)
                if "pill_1" not in existing or not existing["pill_1"]:
                    existing["pill_1"] = "⏱ 只需 1 分鐘"
                if "pill_2" not in existing or not existing["pill_2"]:
                    existing["pill_2"] = "📋 課綱痛點健檢"
                if "pill_3" not in existing or not existing["pill_3"]:
                    existing["pill_3"] = "🛡 資料僅供教學"
                cfg["classes"][cid] = existing
                cfg["active_class_id"] = cid

                with open(config.CLASSES_JSON_PATH, "w", encoding="utf-8") as f:
                    json.dump(cfg, f, ensure_ascii=False, indent=2)

                self.sync_class_to_cloud("/api/update-class", payload)
                self.send_json(200, {"status": "success", "message": "班級與問卷文案已成功儲存更新！"})
            except Exception as e:
                self.send_json(400, {"status": "error", "message": str(e)})
            return

        # 刪除指定班級 API (/api/delete-class) (需要管理員密碼保護！)
        if parsed.path == "/api/delete-class":
            if not self.check_auth():
                return
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length).decode("utf-8")
            try:
                payload = json.loads(body)
                cid = payload.get("class_id")
                if not cid:
                    self.send_json(400, {"status": "error", "message": "未指定欲刪除的班級 ID"})
                    return

                cfg = config.load_classes_config()
                classes = cfg.get("classes", {})

                if cid not in classes:
                    self.send_json(404, {"status": "error", "message": "找不到欲刪除的班級"})
                    return

                if len(classes) <= 1:
                    self.send_json(400, {"status": "error", "message": "系統至少需保留一個班級，無法刪除唯一的班級"})
                    return

                deleted_name = classes[cid].get("course_name", cid)
                del classes[cid]
                cfg["classes"] = classes

                # 若刪除的正好是當前活躍班級，將活躍班級移轉到剩餘的第一個班級
                if cfg.get("active_class_id") == cid:
                    cfg["active_class_id"] = list(classes.keys())[0]

                with open(config.CLASSES_JSON_PATH, "w", encoding="utf-8") as f:
                    json.dump(cfg, f, ensure_ascii=False, indent=2)

                self.sync_class_to_cloud("/api/delete-class", payload)

                # 同步清理 responses CSV 中的此班級填答資料 (維持資料乾淨)
                if config.RESPONSES_CSV_PATH.exists():
                    try:
                        all_rows = []
                        with open(config.RESPONSES_CSV_PATH, mode="r", encoding="utf-8-sig") as f:
                            reader = csv.DictReader(f)
                            fieldnames = reader.fieldnames
                            for row in reader:
                                if row.get("class_id") != cid:
                                    all_rows.append(row)
                        if fieldnames:
                            with open(config.RESPONSES_CSV_PATH, mode="w", encoding="utf-8-sig", newline="") as f:
                                writer = csv.DictWriter(f, fieldnames=fieldnames)
                                writer.writeheader()
                                writer.writerows(all_rows)
                    except Exception as err:
                        print(f"[DeleteClass Warning] 清除舊資料失敗: {err}")

                self.send_json(200, {
                    "status": "success",
                    "message": f"班級【{deleted_name}】已成功刪除！",
                    "new_active_class_id": cfg.get("active_class_id")
                })
            except Exception as e:
                self.send_json(500, {"status": "error", "message": f"刪除處理異常: {str(e)}"})
            return

        # 刪除指定學員填答回覆 API (/api/delete-response) (需要管理員密碼保護！)
        if parsed.path == "/api/delete-response":
            if not self.check_auth():
                return
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length).decode("utf-8")
            try:
                payload = json.loads(body)
                items = payload.get("items")
                if items is None:
                    target_timestamp = payload.get("timestamp")
                    target_class_id = payload.get("class_id")
                    target_student_name = payload.get("student_name")
                    if target_timestamp or target_student_name:
                        items = [{
                            "timestamp": target_timestamp,
                            "class_id": target_class_id,
                            "student_name": target_student_name
                        }]
                    else:
                        items = []

                if not items:
                    self.send_json(400, {"status": "error", "message": "未提供欲刪除的回覆識別資訊"})
                    return

                if not config.RESPONSES_CSV_PATH.exists():
                    self.send_json(404, {"status": "error", "message": "問卷資料庫不存在"})
                    return

                # 建立待刪除項目清單 (支援多筆匹配)
                delete_targets = []
                for itm in items:
                    delete_targets.append({
                        "timestamp": itm.get("timestamp") or "",
                        "class_id": itm.get("class_id") or "",
                        "student_name": itm.get("student_name") or ""
                    })

                all_rows = []
                deleted_count = 0
                fieldnames = None
                with open(config.RESPONSES_CSV_PATH, mode="r", encoding="utf-8-sig") as f:
                    reader = csv.DictReader(f)
                    fieldnames = reader.fieldnames
                    for row in reader:
                        r_ts = row.get("timestamp") or ""
                        r_cid = row.get("class_id") or ""
                        r_name = row.get("student_name") or ""

                        # 檢查此列是否命中任何一個待刪除項目
                        matched_idx = -1
                        for idx, target in enumerate(delete_targets):
                            t_ts = target["timestamp"]
                            t_cid = target["class_id"]
                            t_name = target["student_name"]
                            match = True
                            if t_ts and r_ts != t_ts:
                                match = False
                            if t_cid and r_cid != t_cid:
                                match = False
                            if t_name and r_name != t_name:
                                match = False
                            if match:
                                matched_idx = idx
                                break

                        if matched_idx >= 0:
                            deleted_count += 1
                            # 移除已消耗的目標以防重複匹配
                            delete_targets.pop(matched_idx)
                            continue  # 移除此筆記錄
                        all_rows.append(row)

                if deleted_count > 0 and fieldnames:
                    with open(config.RESPONSES_CSV_PATH, mode="w", encoding="utf-8-sig", newline="") as f:
                        writer = csv.DictWriter(f, fieldnames=fieldnames)
                        writer.writeheader()
                        writer.writerows(all_rows)

                    try:
                        current_state.df = pd.read_csv(config.RESPONSES_CSV_PATH)
                    except:
                        current_state.df = pd.DataFrame(all_rows)

                    # 若在本機端刪除，同步轉發通知雲端 Render 刪除該筆/批資料
                    if not os.getenv("RENDER"):
                        try:
                            cloud_url = os.getenv("CLOUD_URL", "https://dawei-survey.onrender.com").rstrip("/")
                            ctx = ssl._create_unverified_context()
                            auth = base64.b64encode(f"{config.ADMIN_USERNAME}:{config.ADMIN_PASSWORD}".encode("utf-8")).decode("ascii")
                            del_req = urllib.request.Request(
                                f"{cloud_url}/api/delete-response",
                                data=json.dumps(payload).encode("utf-8"),
                                headers={"Authorization": f"Basic {auth}", "Content-Type": "application/json"}
                            )
                            with urllib.request.urlopen(del_req, context=ctx, timeout=8) as r:
                                pass
                        except Exception as err:
                            print(f"[CloudSync Warning] 雲端刪除同步失敗: {err}", flush=True)

                    self.send_json(200, {
                        "status": "success",
                        "message": f"已成功刪除 {deleted_count} 筆學員回覆記錄！",
                        "deleted_count": deleted_count
                    })
                else:
                    self.send_json(404, {
                        "status": "error",
                        "message": "找不到符合條件的回覆記錄，或已被刪除"
                    })
            except Exception as e:
                self.send_json(500, {"status": "error", "message": f"刪除失敗: {str(e)}"})
            return

        # 同步雲端回饋資料到本機 (/api/sync-cloud) (需要管理員密碼保護！)
        if parsed.path == "/api/sync-cloud":
            if not self.check_auth():
                return
            added = self.pull_cloud_responses(force=True)
            self.pull_cloud_classes(force=True)
            cid = None
            content_length = int(self.headers.get("Content-Length", 0))
            if content_length > 0:
                try:
                    p = json.loads(self.rfile.read(content_length).decode("utf-8"))
                    cid = p.get("class_id")
                except:
                    pass
            all_responses = self.get_all_responses(class_id=cid)
            count = len(all_responses)
            self.send_json(200, {
                "status": "success",
                "message": f"🎉 雲端填答同步完成！已自雲端拉取 {added} 筆新資料，當前共 {count} 筆回覆記錄。",
                "added": added,
                "count": count
            })
            return

        # 接收全量班級設定檔同步 API (/api/sync-classes-config) (需要管理員密碼保護！)
        if parsed.path == "/api/sync-classes-config":
            if not self.check_auth():
                return
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length).decode("utf-8")
            try:
                payload = json.loads(body)
                if "classes" in payload:
                    with open(config.CLASSES_JSON_PATH, "w", encoding="utf-8") as f:
                        json.dump(payload, f, ensure_ascii=False, indent=2)
                    self.send_json(200, {"status": "success", "message": "班級設定檔已成功覆蓋同步！"})
                else:
                    self.send_json(400, {"status": "error", "message": "無效的班級設定格式"})
            except Exception as e:
                self.send_json(500, {"status": "error", "message": f"同步異常: {str(e)}"})
            return

        # 觸發多代理協同分析 (/api/analyze?class_id=...) (需要管理員密碼保護！)
        if parsed.path == "/api/analyze":
            if not self.check_auth():
                return
            query_params = parse_qs(parsed.query)
            cid = query_params.get("class_id", [None])[0]
            if not cid:
                cfg = config.load_classes_config()
                cid = cfg.get("active_class_id", "class_1788504131")

            class_info = config.get_class_info(cid)
            class_responses = self.get_all_responses(class_id=cid)

            current_state = SurveyAnalysisState(
                class_id=cid,
                course_name=class_info.get("course_name", config.COURSE_NAME),
                organizer=class_info.get("organizer", config.ORGANIZER),
                teacher_name=class_info.get("teacher_name", "授課講師"),
                syllabus_topics=class_info.get("syllabus_topics", []),
                raw_responses=class_responses
            )
            current_state.df = pd.DataFrame(class_responses) if class_responses else pd.DataFrame()
            current_state = orchestrator.run_pipeline(current_state)

            self.send_json(200, {
                "status": "success",
                "message": f"多代理協同分析完成（班級：{current_state.course_name}）",
                "class_id": cid,
                "course_name": current_state.course_name,
                "teacher_name": current_state.teacher_name,
                "total_responses": len(class_responses),
                "executive_summary": current_state.executive_summary,
                "nps": current_state.quant_metrics.get("nps", 0),
                "avg_instructor": current_state.quant_metrics.get("avg_instructor", 5.0)
            })
            return

        # AI 顧問問答 (/api/ask)
        if parsed.path == "/api/ask":
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length).decode("utf-8")
            try:
                payload = json.loads(body)
                question = payload.get("question", "")
                cid = payload.get("class_id")
            except Exception as e:
                self.send_json(400, {"status": "error", "message": str(e)})
                return

            if not cid:
                cfg = config.load_classes_config()
                cid = cfg.get("active_class_id", "class_1788504131")

            class_info = config.get_class_info(cid)
            class_responses = self.get_all_responses(class_id=cid)
            ask_state = SurveyAnalysisState(
                class_id=cid,
                course_name=class_info.get("course_name", config.COURSE_NAME),
                organizer=class_info.get("organizer", config.ORGANIZER),
                teacher_name=class_info.get("teacher_name", "授課講師"),
                syllabus_topics=class_info.get("syllabus_topics", []),
                raw_responses=class_responses
            )
            ask_state.df = pd.DataFrame(class_responses) if class_responses else pd.DataFrame()
            ask_state = orchestrator.run_pipeline(ask_state)

            answer = orchestrator.ask_advisor(question, ask_state)
            self.send_json(200, {"status": "success", "answer": answer})
            return

        # AI 課綱解析與問卷生成 (/api/generate-from-syllabus) (需要管理員密碼保護！)
        if parsed.path == "/api/generate-from-syllabus":
            if not self.check_auth():
                return
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length).decode("utf-8")
            try:
                payload = json.loads(body)
                pdf_base64 = payload.get("pdf_base64", "")
                syllabus_text = payload.get("syllabus_text", "")
                enable_gift = bool(payload.get("enable_gift", False))
                hints = {
                    "course_name": payload.get("course_name", ""),
                    "teacher_name": payload.get("teacher_name", ""),
                    "organizer": payload.get("organizer", ""),
                    "enable_gift": enable_gift
                }

                if pdf_base64:
                    if "," in pdf_base64:
                        pdf_base64 = pdf_base64.split(",", 1)[1]
                    try:
                        raw_pdf_bytes = base64.b64decode(pdf_base64)
                        extracted = syllabus_agent.extract_text_from_pdf(raw_pdf_bytes)
                        if extracted:
                            syllabus_text = extracted + ("\n\n" + syllabus_text if syllabus_text else "")
                    except Exception as decode_err:
                        print(f"[PDF Decode Warning] {decode_err}", flush=True)

                if not syllabus_text.strip():
                    self.send_json(400, {"status": "error", "message": "未能由上傳檔案或輸入中讀取到課綱文字，請確認 PDF 是否含文字或直接貼上大綱"})
                    return

                generated_config = syllabus_agent.generate_survey_config(syllabus_text, hints)
                self.send_json(200, {
                    "status": "success",
                    "preview": generated_config,
                    "extracted_text_preview": syllabus_text[:300] + ("..." if len(syllabus_text) > 300 else "")
                })
            except Exception as e:
                self.send_json(500, {"status": "error", "message": f"AI 課綱分析處理異常: {str(e)}"})
            return

        # 套用課綱生成問卷 (/api/apply-syllabus-survey) (需要管理員密碼保護！)
        if parsed.path == "/api/apply-syllabus-survey":
            if not self.check_auth():
                return
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length).decode("utf-8")
            try:
                new_class_data = json.loads(body)
                cid = new_class_data.get("class_id") or f"class_{int(datetime.now().timestamp())}"
                new_class_data["class_id"] = cid

                # 確保 enable_gift 屬性
                new_class_data["enable_gift"] = bool(new_class_data.get("enable_gift", False))

                # 確保 reward_course_items 結構完整
                reward_courses = new_class_data.get("reward_courses", [])
                if "reward_course_items" not in new_class_data or not new_class_data["reward_course_items"]:
                    new_class_data["reward_course_items"] = [{"name": rc, "enabled": True} for rc in reward_courses]

                if "pill_1" not in new_class_data or not new_class_data["pill_1"]:
                    new_class_data["pill_1"] = "⏱ 只需 1 分鐘"
                if "pill_2" not in new_class_data or not new_class_data["pill_2"]:
                    new_class_data["pill_2"] = "📋 課綱痛點健檢"
                if "pill_3" not in new_class_data or not new_class_data["pill_3"]:
                    new_class_data["pill_3"] = "🛡 資料僅供教學"

                cfg = config.load_classes_config()
                if "classes" not in cfg:
                    cfg["classes"] = {}
                cfg["classes"][cid] = new_class_data
                cfg["active_class_id"] = cid

                with open(config.CLASSES_JSON_PATH, "w", encoding="utf-8") as f:
                    json.dump(cfg, f, ensure_ascii=False, indent=2)

                self.sync_class_to_cloud("/api/apply-syllabus-survey", new_class_data)

                # 更新全域狀態之課程與機構名稱
                current_state.course_name = new_class_data.get("course_name", current_state.course_name)
                current_state.organizer = new_class_data.get("organizer", current_state.organizer)

                self.send_json(200, {
                    "status": "success",
                    "message": f"🎉 課綱問卷「{new_class_data.get('course_name')}」已成功發布！",
                    "class_id": cid,
                    "survey_url": f"/?class={cid}"
                })
            except Exception as e:
                self.send_json(400, {"status": "error", "message": str(e)})
            return

        self.send_error(404, "Endpoint Not Found")

    def serve_file(self, file_path: Path, content_type: str):
        if not file_path.exists():
            self.send_error(404, f"File {file_path.name} not found")
            return
        try:
            with open(file_path, "rb") as f:
                content = f.read()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
        except Exception as e:
            self.send_error(500, f"Error reading file: {e}")

    def send_json(self, status_code: int, data: dict):
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def append_to_csv(self, row_dict: dict):
        file_path = config.RESPONSES_CSV_PATH
        fieldnames = [
            "timestamp", "class_id", "student_name", "phone", "line_id", "email",
            "prior_experience", "key_progress", "struggle_point", "instructor_rating", 
            "instructor_comment", "course_rating", "ta_rating", "ta_comment", 
            "platform_experience", "nps_score", "selected_reward_course", "wants_reward",
            "followup_interest_topic", "followup_schedules_selected", "feedback_text"
        ]
        file_exists = file_path.exists()
        
        with open(file_path, mode="a", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
            if not file_exists or file_path.stat().st_size == 0:
                writer.writeheader()
            writer.writerow(row_dict)

    _last_cloud_classes_pull = 0

    def pull_cloud_classes(self, force=False) -> bool:
        """從 Render 雲端自動拉取最新班級與問卷設定 (classes.json) 並合併至本機"""
        if os.getenv("RENDER") == "true":
            return False
        now = datetime.now().timestamp()
        if not force and (now - SurveyHandler._last_cloud_classes_pull < 5):
            return False
        SurveyHandler._last_cloud_classes_pull = now
        cloud_url = os.getenv("CLOUD_URL", "https://dawei-survey.onrender.com").rstrip("/")
        try:
            ctx = ssl._create_unverified_context()
            req = urllib.request.Request(f"{cloud_url}/api/classes-list")
            with urllib.request.urlopen(req, context=ctx, timeout=6) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if data and "classes" in data and data["classes"]:
                    with open(config.CLASSES_JSON_PATH, "w", encoding="utf-8") as f:
                        json.dump(data, f, ensure_ascii=False, indent=2)
                    return True
        except Exception as e:
            print(f"[CloudSync Warning] 同步雲端班級設定失敗: {e}", flush=True)
        return False

    def sync_class_to_cloud(self, endpoint: str, payload: dict):
        """若在本機修改班級設定，即時同步至雲端 Render"""
        if not os.getenv("RENDER"):
            try:
                cloud_url = os.getenv("CLOUD_URL", "https://dawei-survey.onrender.com").rstrip("/")
                ctx = ssl._create_unverified_context()
                auth = base64.b64encode(f"{config.ADMIN_USERNAME}:{config.ADMIN_PASSWORD}".encode("utf-8")).decode("ascii")
                cloud_req = urllib.request.Request(
                    f"{cloud_url}{endpoint}",
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json", "Authorization": f"Basic {auth}"}
                )
                with urllib.request.urlopen(cloud_req, context=ctx, timeout=6) as r:
                    pass
            except Exception as err:
                print(f"[CloudSync Warning] 本機設定同步至雲端失敗 ({endpoint}): {err}", flush=True)

    _last_cloud_pull = 0

    def pull_cloud_responses(self, force=False) -> int:
        """從 Render 雲端自動拉取最新填答回覆並合併至本機資料庫 (持久化備份)"""
        if os.getenv("RENDER") == "true":
            return 0

        now = datetime.now().timestamp()
        if not force and (now - SurveyHandler._last_cloud_pull < 4):
            return 0
        SurveyHandler._last_cloud_pull = now

        cloud_url = os.getenv("CLOUD_URL", "https://dawei-survey.onrender.com").rstrip("/")
        try:
            ctx = ssl._create_unverified_context()
            auth = base64.b64encode(f"{config.ADMIN_USERNAME}:{config.ADMIN_PASSWORD}".encode("utf-8")).decode("ascii")
            req = urllib.request.Request(
                f"{cloud_url}/api/responses",
                headers={"Authorization": f"Basic {auth}"}
            )
            with urllib.request.urlopen(req, context=ctx, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                cloud_rows = data.get("data", [])
                if not cloud_rows:
                    return 0

                fieldnames = [
                    "timestamp", "class_id", "student_name", "phone", "line_id", "email",
                    "prior_experience", "key_progress", "struggle_point", "instructor_rating",
                    "instructor_comment", "course_rating", "ta_rating", "ta_comment",
                    "platform_experience", "nps_score", "selected_reward_course", "wants_reward",
                    "followup_interest_topic", "followup_schedules_selected", "feedback_text"
                ]

                local_rows = []
                if config.RESPONSES_CSV_PATH.exists():
                    with open(config.RESPONSES_CSV_PATH, "r", encoding="utf-8-sig") as f:
                        reader = csv.DictReader(f)
                        local_rows = list(reader)

                def make_key(r):
                    return (
                        r.get("timestamp", "").strip(),
                        r.get("class_id", "").strip(),
                        r.get("student_name", "").strip()
                    )

                local_keys = set(make_key(r) for r in local_rows)
                added_count = 0

                for r in cloud_rows:
                    key = make_key(r)
                    if key not in local_keys:
                        local_rows.append(r)
                        local_keys.add(key)
                        added_count += 1

                if added_count > 0 or not config.RESPONSES_CSV_PATH.exists():
                    with open(config.RESPONSES_CSV_PATH, "w", newline="", encoding="utf-8-sig") as f:
                        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
                        writer.writeheader()
                        writer.writerows(local_rows)

                    try:
                        current_state.df = pd.read_csv(config.RESPONSES_CSV_PATH)
                    except:
                        current_state.df = pd.DataFrame(local_rows)

                return added_count
        except Exception as e:
            print(f"[CloudSync Warning] 同步雲端回覆失敗: {e}", flush=True)
            return 0

    def get_all_responses(self, class_id=None):
        file_path = config.RESPONSES_CSV_PATH
        if not file_path.exists():
            return []
        rows = []
        with open(file_path, mode="r", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            for r in reader:
                if class_id and r.get("class_id") and r.get("class_id") != class_id:
                    continue
                rows.append(r)
        return rows

    def get_survey_stats(self, class_id=None):
        responses = self.get_all_responses(class_id=class_id)
        count = len(responses)
        if count == 0:
            return {"total_count": 0, "nps": 0, "avg_instructor": 0, "avg_course": 0, "avg_ta": 0}

        inst_scores = []
        course_scores = []
        ta_scores = []
        nps_scores = []

        for r in responses:
            try:
                inst_scores.append(float(r.get("instructor_rating", 5)))
                course_scores.append(float(r.get("course_rating", 5)))
                ta_scores.append(float(r.get("ta_rating", 5)))
                nps_scores.append(float(r.get("nps_score", 10)))
            except:
                pass

        promoters = sum(1 for s in nps_scores if s >= 9)
        detractors = sum(1 for s in nps_scores if s <= 6)
        nps = round(((promoters - detractors) / len(nps_scores) * 100), 1) if nps_scores else 0

        return {
            "total_count": count,
            "nps": nps,
            "avg_instructor": round(sum(inst_scores) / len(inst_scores), 2) if inst_scores else 0,
            "avg_course": round(sum(course_scores) / len(course_scores), 2) if course_scores else 0,
            "avg_ta": round(sum(ta_scores) / len(ta_scores), 2) if ta_scores else 0,
            "last_submission": responses[-1].get("timestamp", "") if responses else ""
        }

def run_server(port=config.SURVEY_SERVER_PORT):
    server_address = ("", port)
    httpd = HTTPServer(server_address, SurveyHandler)
    print(f"============================================================", flush=True)
    print(f"🎨 結業問卷多代理 AI 分析師 ✕ 單元課兌換系統伺服器已啟動！", flush=True)
    print(f"📱 學員填答端點 (LINE 分享連結): http://localhost:{port}/", flush=True)
    print(f"📊 管理後台與兌換名冊:           http://localhost:{port}/admin", flush=True)
    print(f"📑 結業診斷報告 (可列印 HTML):    http://localhost:{port}/report/html", flush=True)
    print(f"============================================================", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n伺服器已停止。", flush=True)
        httpd.server_close()

if __name__ == "__main__":
    run_server()
