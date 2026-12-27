"""
四川大学教务系统 (URP) & 校园微服务 - MCP Stdio 服务端 (纯标准库实现)
可直接接入 Antigravity / Claude Desktop / Cursor 等支持 Model Context Protocol 的客户端。
"""
import base64
import json
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List

if hasattr(sys.stdin, "reconfigure"):
    sys.stdin.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

SERVER_DIR = Path(__file__).resolve().parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from engine import ReputationEntry, get_engine  # noqa: E402
from path_utils import get_data_dir  # noqa: E402
from scu_cli import (  # noqa: E402
    BackendClient,
    _format_classrooms,
    _format_exams,
    _format_grades,
    _format_schedule,
    _format_status,
    _format_study_plan,
)

_client = BackendClient(auto_start=True)
_engine = get_engine()


def _ok_text(text: str) -> Dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": False}


def _err_text(text: str) -> Dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": True}


def _tool_status(_args: Dict[str, Any]) -> str:
    st = _client.request("GET", "/api/status")
    saved = _client.request("GET", "/api/auth/saved-credentials")
    return _format_status(st, saved)


def _tool_login_saved(_args: Dict[str, Any]) -> str:
    res = _client.request("POST", "/api/auth/login", json_body={"use_saved": True}, timeout=45.0)
    return json.dumps(res, ensure_ascii=False, indent=2)


def _tool_qrcode_start(args: Dict[str, Any]) -> str:
    res = _client.request("GET", "/api/auth/qrcode/new", timeout=20.0)
    out_path = Path(args.get("outputPath") or (Path(get_data_dir()) / "wechat_qr.jpg")).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    data_uri = res.get("qrcode", "")
    if "," in data_uri:
        out_path.write_bytes(base64.b64decode(data_uri.split(",", 1)[1]))
    return json.dumps(
        {
            "code": res.get("code"),
            "imagePath": str(out_path),
            "expiresIn": res.get("expiresIn"),
            "message": "请让用户使用手机微信扫描 imagePath 对应的二维码图片，然后使用 scu_qrcode_check 轮询确认状态。",
        },
        ensure_ascii=False,
        indent=2,
    )


def _tool_qrcode_check(args: Dict[str, Any]) -> str:
    code = str(args.get("code") or "").strip()
    if not code:
        raise ValueError("缺少参数 code")
    res = _client.request("GET", "/api/auth/qrcode/status", params={"code": code}, timeout=20.0)
    return json.dumps(res, ensure_ascii=False, indent=2)


def _tool_schedule(args: Dict[str, Any]) -> str:
    params = {"refresh": "true"} if args.get("refresh") else None
    d = _client.request("GET", "/api/schedule", params=params, timeout=40.0)
    weekday = args.get("weekday")
    if args.get("filterToday") and weekday is None:
        weekday = time.localtime().tm_wday + 1
    week = args.get("week")
    return _format_schedule(d, weekday=weekday, week=week)


def _tool_grades(args: Dict[str, Any]) -> str:
    params = {"refresh": "true"} if args.get("refresh") else None
    d = _client.request("GET", "/api/grades", params=params, timeout=40.0)
    return _format_grades(d, term=args.get("term") or None, only_required=bool(args.get("onlyRequired")))


def _tool_study_plan(args: Dict[str, Any]) -> str:
    params = {"refresh": "true"} if args.get("refresh") else None
    d = _client.request("GET", "/api/program/scheme", params=params, timeout=45.0)
    return _format_study_plan(d)


def _tool_exams(args: Dict[str, Any]) -> str:
    params = {"refresh": "true"} if args.get("refresh") else None
    d = _client.request("GET", "/api/exams", params=params, timeout=30.0)
    return _format_exams(d)


def _tool_free_classrooms(args: Dict[str, Any]) -> str:
    params: Dict[str, Any] = {
        "campus": args.get("campus") or "江安",
        "building": args.get("building") or "一教A座",
        "minCapacity": int(args.get("minCapacity") or 0),
    }
    if args.get("date"):
        params["date"] = args["date"]
    if args.get("session") is not None:
        params["session"] = int(args["session"])
    if args.get("timeSlot"):
        params["timeSlot"] = args["timeSlot"]
    if args.get("onlyFreeNow"):
        params["onlyFreeNow"] = "true"
    d = _client.request("GET", "/api/classrooms/free", params=params, timeout=30.0)
    return _format_classrooms(d)


def _tool_export_calendar(args: Dict[str, Any]) -> str:
    params: Dict[str, Any] = {
        "alarmMinutes": int(args.get("alarmMinutes") if args.get("alarmMinutes") is not None else 15),
        "download": "true",
    }
    if args.get("startDate"):
        params["startDate"] = args["startDate"]
    content = _client.request("GET", "/api/schedule/export-ics", params=params, expect_bytes=True)
    out_path = Path(args.get("outputPath") or (Path(get_data_dir()) / "scu_schedule.ics")).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(content)
    return f"已导出课表日历文件到: {out_path} ({len(content)} 字节)"


def _tool_get_todos(args: Dict[str, Any]) -> str:
    todos = _client.request("GET", "/api/todos").get("todos") or []
    if args.get("courseName"):
        kw = str(args["courseName"]).strip().lower()
        todos = [t for t in todos if kw in str(t.get("courseName", "")).lower()]
    if args.get("onlyPending"):
        todos = [t for t in todos if not t.get("completed")]
    return json.dumps({"total": len(todos), "todos": todos}, ensure_ascii=False, indent=2)


def _tool_add_todo(args: Dict[str, Any]) -> str:
    course = str(args.get("courseName") or "").strip()
    title = str(args.get("title") or "").strip()
    if not course or not title:
        raise ValueError("courseName 和 title 均不能为空")
    cur = _client.request("GET", "/api/todos").get("todos") or []
    item = {
        "id": hex(int(time.time() * 1000))[2:],
        "courseName": course,
        "title": title,
        "completed": False,
        "createdAt": time.strftime("%m/%d"),
    }
    _client.request("POST", "/api/todos", json_body={"todos": [item] + cur})
    return json.dumps({"success": True, "todo": item}, ensure_ascii=False, indent=2)


def _tool_update_todo(args: Dict[str, Any]) -> str:
    tid = str(args.get("id") or "").strip()
    if not tid:
        raise ValueError("缺少 id")
    cur = _client.request("GET", "/api/todos").get("todos") or []
    next_list = []
    found = False
    for t in cur:
        if str(t.get("id")) == tid:
            found = True
            if args.get("delete"):
                continue
            t = dict(t)
            if "completed" in args:
                t["completed"] = bool(args["completed"])
            if "title" in args and args["title"] is not None:
                t["title"] = str(args["title"]).strip()
        next_list.append(t)
    if not found:
        raise ValueError(f"未找到 id={tid} 的待办")
    _client.request("POST", "/api/todos", json_body={"todos": next_list})
    return json.dumps({"success": True, "total": len(next_list)}, ensure_ascii=False)


def _tool_electricity(args: Dict[str, Any]) -> str:
    params = {"refresh": "true"} if args.get("refresh") else None
    d = _client.request("GET", "/api/electricity/status", params=params, timeout=30.0)
    return json.dumps(d, ensure_ascii=False, indent=2)


def _tool_electricity_history(args: Dict[str, Any]) -> str:
    d = _client.request("GET", "/api/electricity/history", params={"days": int(args.get("days") or 14)})
    return json.dumps(d, ensure_ascii=False, indent=2)


def _tool_electricity_recharge(args: Dict[str, Any]) -> str:
    d = _client.request(
        "POST",
        "/api/electricity/recharge",
        json_body={"type": int(args["type"]), "amount": float(args["amount"])},
    )
    return json.dumps(d, ensure_ascii=False, indent=2)


def _tool_card_info(args: Dict[str, Any]) -> str:
    params = {"refresh": "true"} if args.get("refresh") else None
    d = _client.request("GET", "/api/wfw/card/status", params=params, timeout=30.0)
    limit = int(args.get("limit") or 10)
    if isinstance(d.get("records"), list):
        d = dict(d)
        d["records"] = d["records"][:limit]
    return json.dumps(d, ensure_ascii=False, indent=2)


def _tool_card_bookkeeping(args: Dict[str, Any]) -> str:
    params = {"refresh": "true"} if args.get("refresh") else None
    d = _client.request("GET", "/api/wfw/card/bookkeeping", params=params, timeout=30.0)
    return json.dumps(d, ensure_ascii=False, indent=2)


def _tool_network_status(args: Dict[str, Any]) -> str:
    params = {"refresh": "true"} if args.get("refresh") else None
    d = _client.request("GET", "/api/wfw/network/status", params=params, timeout=30.0)
    return json.dumps(d, ensure_ascii=False, indent=2)


def _tool_network_offline(args: Dict[str, Any]) -> str:
    mac = str(args.get("deviceId") or "").replace(":", "").replace("-", "").upper().strip()
    if not mac:
        raise ValueError("缺少 deviceId (MAC 地址)")
    d = _client.request("POST", "/api/wfw/network/offline", json_body={"deviceId": mac, "ip": args.get("ip") or ""})
    return json.dumps(d, ensure_ascii=False, indent=2)


def _tool_shuttle_bus(args: Dict[str, Any]) -> str:
    params = {"route": args["route"]} if args.get("route") else None
    d = _client.request("GET", "/api/wfw/bus/schedule", params=params)
    return json.dumps(d, ensure_ascii=False, indent=2)


def _tool_lost_cards(args: Dict[str, Any]) -> str:
    params = {"student_id": args["student_id"]} if args.get("student_id") else None
    d = _client.request("GET", "/api/wfw/card/lost_found", params=params)
    return json.dumps(d, ensure_ascii=False, indent=2)


def _tool_library_info(args: Dict[str, Any]) -> str:
    params = {"refresh": "true"} if args.get("refresh") else None
    d = _client.request("GET", "/api/wfw/library/status", params=params, timeout=30.0)
    return json.dumps(d, ensure_ascii=False, indent=2)


def _tool_app_square(args: Dict[str, Any]) -> str:
    kw = str(args.get("keyword") or "").strip()
    if kw:
        d = _client.request("GET", "/api/wfw/apps/search", params={"keyword": kw})
    else:
        d = _client.request("GET", "/api/wfw/apps/all")
    return json.dumps(d, ensure_ascii=False, indent=2)


def _tool_grab_search(args: Dict[str, Any]) -> str:
    params = {"keyword": args["keyword"], "phase": args.get("phase") or "free"}
    if args.get("majorId"):
        params["majorId"] = args["majorId"]
    d = _client.request("GET", "/api/grab/search", params=params, timeout=30.0)
    return json.dumps(d, ensure_ascii=False, indent=2)


# ==================== SCU-Blade v3.0 屠龙刀智能调度 MCP 工具 ====================

def _tool_engine_overview(_args: Dict[str, Any]) -> str:
    return json.dumps(_engine.get_overview(), ensure_ascii=False, indent=2)


def _tool_catalog_sync(args: Dict[str, Any]) -> str:
    if args.get("selectedOnly"):
        d = _client.request("POST", "/api/engine/selected/sync", timeout=45.0)
    else:
        body: Dict[str, Any] = {
            "phase": args.get("phase") or "free",
            "delaySec": float(args.get("delaySec") or 0.35),
        }
        if args.get("keywords"):
            body["keywords"] = list(args["keywords"])
        d = _client.request("POST", "/api/engine/catalog/sync", json_body=body, timeout=180.0)
    return json.dumps(d, ensure_ascii=False, indent=2)


def _tool_catalog_query(args: Dict[str, Any]) -> str:
    prof = _engine.profile_store.load()
    rows = _engine.catalog_store.query(
        profile=prof,
        reputation_store=_engine.reputation_store,
        keyword=str(args.get("keyword") or ""),
        course_id=str(args.get("courseId") or ""),
        teacher=str(args.get("teacher") or ""),
        campus=args.get("campus"),
        bucket=args.get("bucket") or "all",
        no_exam=bool(args.get("noExam")),
        eligible_only=bool(args.get("eligibleOnly")),
        zero_conflict=bool(args.get("zeroConflict")),
        verified_only=bool(args.get("verifiedOnly")),
        min_seats=args.get("minSeats"),
        limit=int(args.get("limit") or 50),
    )
    return json.dumps({"count": len(rows), "results": rows}, ensure_ascii=False, indent=2)


def _tool_reputation_list(args: Dict[str, Any]) -> str:
    entries = _engine.reputation_store.list_entries(
        trust_level=args.get("trustLevel") or None,
        category_hint=args.get("category") or None,
        source_type=args.get("sourceType") or None,
        keyword=args.get("keyword") or None,
    )
    return json.dumps({"count": len(entries), "entries": [e.to_dict() for e in entries]}, ensure_ascii=False, indent=2)


def _tool_reputation_upsert(args: Dict[str, Any]) -> str:
    if args.get("delete"):
        ok = _engine.reputation_store.delete(str(args["entryId"]))
        return json.dumps({"success": ok, "deleted": args["entryId"]}, ensure_ascii=False)
    if args.get("blacklist"):
        saved = _engine.reputation_store.blacklist(
            course_name=str(args["courseName"]),
            course_id=str(args.get("courseId") or ""),
            teachers=list(args.get("teachers") or []),
            notes=str(args.get("notes") or "用户明确拉黑"),
            category_hint=str(args.get("categoryHint") or "general"),
        )
        return json.dumps({"success": True, "entry": saved.to_dict()}, ensure_ascii=False, indent=2)
    saved = _engine.reputation_store.upsert(ReputationEntry(
        entry_id=str(args["entryId"]).strip(),
        course_name=str(args["courseName"]).strip(),
        course_id=str(args.get("courseId") or "").strip().upper(),
        seq_no=str(args.get("seqNo") or "").strip(),
        teachers=[str(t).strip() for t in (args.get("teachers") or []) if str(t).strip()],
        category_hint=str(args.get("categoryHint") or "general").strip(),
        trust_level=str(args.get("trustLevel") or "verified_teacher").strip(),
        source_type=str(args.get("sourceType") or "user_confirmed").strip(),
        priority=int(args.get("priority", 50)),
        notes=str(args.get("notes") or "").strip(),
        tags=[str(t).strip() for t in (args.get("tags") or []) if str(t).strip()],
    ))
    return json.dumps({"success": True, "entry": saved.to_dict()}, ensure_ascii=False, indent=2)


def _tool_course_audit(_args: Dict[str, Any]) -> str:
    return json.dumps(_engine.planner.audit_reputation(), ensure_ascii=False, indent=2)


def _tool_swap_analyze(_args: Dict[str, Any]) -> str:
    return json.dumps(_engine.planner.analyze_swaps(), ensure_ascii=False, indent=2)


def _tool_schedule_plan(args: Dict[str, Any]) -> str:
    plan = _engine.planner.build_plan(
        phase=str(args.get("phase") or "main"),
        include_course_only_tier_b=bool(args.get("includeCourseOnlyTierB", True)),
        include_weekend_arts=bool(args.get("includeWeekendArts", True)),
        include_maogai_emergency_floor=bool(args.get("includeMaogaiEmergencyFloor", True)),
    )
    return json.dumps(plan, ensure_ascii=False, indent=2)


def _tool_compile_f12_scripts(args: Dict[str, Any]) -> str:
    phases = list(args.get("phases") or ["main_sprint", "main", "main_with_conflicts"])
    res = _engine.compile_scripts(
        phases=phases,
        include_course_only_tier_b=bool(args.get("includeCourseOnlyTierB", True)),
        include_weekend_arts=bool(args.get("includeWeekendArts", True)),
        include_maogai_emergency_floor=bool(args.get("includeMaogaiEmergencyFloor", True)),
        output_dir=args.get("outputDir"),
        mirror_dir=args.get("mirrorDir"),
    )
    return json.dumps(res, ensure_ascii=False, indent=2)


def _tool_sentinel_control(args: Dict[str, Any]) -> str:
    action = str(args.get("action") or "status").lower()
    if action == "status":
        d = _client.request("GET", "/api/engine/sentinel/status")
    elif action == "events":
        d = _client.request("GET", "/api/engine/sentinel/events", params={"sinceId": int(args.get("sinceId") or 0)})
    elif action == "start":
        d = _client.request("POST", "/api/engine/sentinel/start", json_body={
            "watchKeys": args.get("watchKeys"),
            "intervalSec": float(args.get("intervalSec") or 45.0),
            "autoReplan": bool(args.get("autoReplan", True)),
            "enableBeep": bool(args.get("enableBeep", True)),
        })
    elif action == "stop":
        d = _client.request("POST", "/api/engine/sentinel/stop")
    elif action == "tick":
        d = _client.request("POST", "/api/engine/sentinel/tick", timeout=60.0)
    else:
        raise ValueError(f"不支持的哨兵动作: {action}")
    return json.dumps(d, ensure_ascii=False, indent=2)


def _tool_class_curriculum(args: Dict[str, Any]) -> str:
    action = str(args.get("action") or "schedule").lower()
    if action == "subjects":
        d = _client.request("GET", "/api/academic/class-curriculum/subjects", params={"departmentNum": args.get("departmentNum") or "202"})
    elif action == "classes":
        d = _client.request("GET", "/api/academic/class-curriculum/classes", params={
            "departmentNum": args.get("departmentNum") or "202",
            "subjectNum": args.get("subjectNum") or "0807041",
            "yearNum": args.get("yearNum") or "2025",
        })
    elif action == "schedule":
        d = _client.request("GET", "/api/academic/class-curriculum/schedule", params={
            "planCode": args.get("planCode") or "2026-2027-2-1",
            "classCode": str(args.get("classCode") or ""),
        })
    else:
        raise ValueError(f"不支持的班级课表动作: {action}")
    return json.dumps(d, ensure_ascii=False, indent=2)


TOOLS: List[Dict[str, Any]] = [
    {
        "name": "scu_status",
        "description": "检查川大教务/微服务后端状态、当前登录状态与本地已保存凭据状态。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "handler": _tool_status,
    },
    {
        "name": "scu_login_saved",
        "description": "使用本地已加密保存的凭据自动登录川大统一认证（教务处与电费/微服务）。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "handler": _tool_login_saved,
    },
    {
        "name": "scu_qrcode_start",
        "description": "生成四川大学统一身份认证微信扫码登录二维码图片，返回二维码标识 code 与本地图片路径。",
        "inputSchema": {
            "type": "object",
            "properties": {"outputPath": {"type": "string", "description": "可选：二维码保存路径"}},
            "additionalProperties": False,
        },
        "handler": _tool_qrcode_start,
    },
    {
        "name": "scu_qrcode_check",
        "description": "查询微信扫码登录状态 (WAITING/SCANNED/SUCCESS/EXPIRED/CANCELLED/ERROR)。",
        "inputSchema": {
            "type": "object",
            "properties": {"code": {"type": "string", "description": "scu_qrcode_start 返回的 code"}},
            "required": ["code"],
            "additionalProperties": False,
        },
        "handler": _tool_qrcode_check,
    },
    {
        "name": "scu_get_schedule",
        "description": "查询四川大学当前学期课表，支持仅查今天 (filterToday)、按周次 (week) 或星期 (weekday) 筛选。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "filterToday": {"type": "boolean"},
                "weekday": {"type": "integer", "minimum": 1, "maximum": 7},
                "week": {"type": "integer", "minimum": 1, "maximum": 24},
                "refresh": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
        "handler": _tool_schedule,
    },
    {
        "name": "scu_get_grades",
        "description": "查询四川大学成绩单、各学期明细、全科 GPA 与保研必修课加权 GPA。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "term": {"type": "string"},
                "onlyRequired": {"type": "boolean"},
                "refresh": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
        "handler": _tool_grades,
    },
    {
        "name": "scu_get_study_plan",
        "description": "查询培养方案、毕业学分完成进度、在读课程与待修课程清单。",
        "inputSchema": {
            "type": "object",
            "properties": {"refresh": {"type": "boolean"}},
            "additionalProperties": False,
        },
        "handler": _tool_study_plan,
    },
    {
        "name": "scu_get_exams",
        "description": "查询已排定的考试日程、时间、考场与座位号。",
        "inputSchema": {
            "type": "object",
            "properties": {"refresh": {"type": "boolean"}},
            "additionalProperties": False,
        },
        "handler": _tool_exams,
    },
    {
        "name": "scu_get_free_classrooms",
        "description": "查询四川大学空闲教室与自习室（支持江安/望江/华西校区、教学楼、日期、节次与时段）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "campus": {"type": "string", "description": "江安 / 望江 / 华西"},
                "building": {"type": "string", "description": "如 一教A座 / 综B / 二基楼"},
                "date": {"type": "string", "description": "YYYY-MM-DD"},
                "session": {"type": "integer", "minimum": 1, "maximum": 12},
                "timeSlot": {"type": "string", "enum": ["morning", "afternoon", "evening", "all"]},
                "onlyFreeNow": {"type": "boolean"},
                "minCapacity": {"type": "integer"},
            },
            "additionalProperties": False,
        },
        "handler": _tool_free_classrooms,
    },
    {
        "name": "scu_export_calendar",
        "description": "将当前学期课表导出为标准 .ics 日历文件保存到本地。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "startDate": {"type": "string", "description": "第一周周一日期 YYYY-MM-DD"},
                "alarmMinutes": {"type": "integer"},
                "outputPath": {"type": "string"},
            },
            "additionalProperties": False,
        },
        "handler": _tool_export_calendar,
    },
    {
        "name": "scu_get_todos",
        "description": "查询课程随堂备忘与作业待办列表。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "courseName": {"type": "string"},
                "onlyPending": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
        "handler": _tool_get_todos,
    },
    {
        "name": "scu_add_todo",
        "description": "新增课程随堂备忘或作业待办事项。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "courseName": {"type": "string"},
                "title": {"type": "string"},
            },
            "required": ["courseName", "title"],
            "additionalProperties": False,
        },
        "handler": _tool_add_todo,
    },
    {
        "name": "scu_update_todo",
        "description": "更新或删除指定的课程待办事项。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "completed": {"type": "boolean"},
                "title": {"type": "string"},
                "delete": {"type": "boolean"},
            },
            "required": ["id"],
            "additionalProperties": False,
        },
        "handler": _tool_update_todo,
    },
    {
        "name": "scu_get_electricity",
        "description": "查询当前绑定宿舍的空调电费与照明电费实时剩余电量。",
        "inputSchema": {
            "type": "object",
            "properties": {"refresh": {"type": "boolean"}},
            "additionalProperties": False,
        },
        "handler": _tool_electricity,
    },
    {
        "name": "scu_get_electricity_history",
        "description": "查询宿舍电费历史抄表记录与用电走势分析。",
        "inputSchema": {
            "type": "object",
            "properties": {"days": {"type": "integer"}},
            "additionalProperties": False,
        },
        "handler": _tool_electricity_history,
    },
    {
        "name": "scu_create_electricity_recharge",
        "description": "创建宿舍电费充值订单 (type: 1=照明, 2=空调; amount: 1~500)。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "type": {"type": "integer", "enum": [1, 2]},
                "amount": {"type": "number"},
            },
            "required": ["type", "amount"],
            "additionalProperties": False,
        },
        "handler": _tool_electricity_recharge,
    },
    {
        "name": "scu_get_card_info",
        "description": "查询校园一卡通实时余额、今日支出与近期消费流水。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer"},
                "refresh": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
        "handler": _tool_card_info,
    },
    {
        "name": "scu_get_card_bookkeeping",
        "description": "查询校园一卡通今日/本周/本月支出统计与每日账单。",
        "inputSchema": {
            "type": "object",
            "properties": {"refresh": {"type": "boolean"}},
            "additionalProperties": False,
        },
        "handler": _tool_card_bookkeeping,
    },
    {
        "name": "scu_get_network_status",
        "description": "查询校园网当前在线终端列表、IP/MAC 与并发配额。",
        "inputSchema": {
            "type": "object",
            "properties": {"refresh": {"type": "boolean"}},
            "additionalProperties": False,
        },
        "handler": _tool_network_status,
    },
    {
        "name": "scu_offline_network_device",
        "description": "远程下线指定 MAC 地址的校园网在线设备。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "deviceId": {"type": "string"},
                "ip": {"type": "string"},
            },
            "required": ["deviceId"],
            "additionalProperties": False,
        },
        "handler": _tool_network_offline,
    },
    {
        "name": "scu_get_shuttle_bus",
        "description": "查询望江、江安、华西校区间校车时刻表与下一班车倒计时。",
        "inputSchema": {
            "type": "object",
            "properties": {"route": {"type": "string", "enum": ["wj_ja", "ja_wj", "wj_hx", "ja_hx"]}},
            "additionalProperties": False,
        },
        "handler": _tool_shuttle_bus,
    },
    {
        "name": "scu_get_lost_cards",
        "description": "查询全校一卡通失物招领并排查本人校园卡是否遗失被拾获。",
        "inputSchema": {
            "type": "object",
            "properties": {"student_id": {"type": "string"}},
            "additionalProperties": False,
        },
        "handler": _tool_lost_cards,
    },
    {
        "name": "scu_get_library_info",
        "description": "查询图书馆读者证状态、在借图书册数与欠费情况。",
        "inputSchema": {
            "type": "object",
            "properties": {"refresh": {"type": "boolean"}},
            "additionalProperties": False,
        },
        "handler": _tool_library_info,
    },
    {
        "name": "scu_get_app_square",
        "description": "搜索或浏览川大微服务平台微应用广场。",
        "inputSchema": {
            "type": "object",
            "properties": {"keyword": {"type": "string"}},
            "additionalProperties": False,
        },
        "handler": _tool_app_square,
    },
    {
        "name": "scu_grab_search",
        "description": "在选课系统中按关键词只读搜索课程及余量信息。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "keyword": {"type": "string"},
                "phase": {"type": "string", "enum": ["free", "plan", "depart", "school"]},
                "majorId": {"type": "string"},
            },
            "required": ["keyword"],
            "additionalProperties": False,
        },
        "handler": _tool_grab_search,
    },
    {
        "name": "scu_engine_overview",
        "description": "[v3] 获取 SCU-Blade 智能排课引擎总览：学生选课画像、课程库快照规模、当前已选学分、口碑库条数与哨兵状态。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "handler": _tool_engine_overview,
    },
    {
        "name": "scu_catalog_sync",
        "description": "[v3] 批量节流只读同步教务处课程库与已选课程快照（不指定 keywords 时自动从口碑库+课表推导最小关键词集合）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "selectedOnly": {"type": "boolean"},
                "keywords": {"type": "array", "items": {"type": "string"}},
                "phase": {"type": "string", "enum": ["free", "plan", "depart", "school"]},
                "delaySec": {"type": "number"},
            },
            "additionalProperties": False,
        },
        "handler": _tool_catalog_sync,
    },
    {
        "name": "scu_catalog_query",
        "description": "[v3] 离线极速多维查课（支持校区、通识/跨专/体育/毛概分类、无考试、资格限制、24周零冲突、仅已核实口碑过滤）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "keyword": {"type": "string"},
                "courseId": {"type": "string"},
                "teacher": {"type": "string"},
                "campus": {"type": "string"},
                "bucket": {"type": "string", "enum": ["all", "ge", "cross_major", "pe", "maogai", "major"]},
                "noExam": {"type": "boolean"},
                "eligibleOnly": {"type": "boolean"},
                "zeroConflict": {"type": "boolean"},
                "verifiedOnly": {"type": "boolean"},
                "minSeats": {"type": "integer"},
                "limit": {"type": "integer"},
            },
            "additionalProperties": False,
        },
        "handler": _tool_catalog_query,
    },
    {
        "name": "scu_reputation_list",
        "description": "[v3] 查询严格溯源口碑台账（按可信级别/类别/来源/关键词筛选）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "trustLevel": {"type": "string"},
                "category": {"type": "string"},
                "sourceType": {"type": "string"},
                "keyword": {"type": "string"},
            },
            "additionalProperties": False,
        },
        "handler": _tool_reputation_list,
    },
    {
        "name": "scu_reputation_upsert",
        "description": "[v3] 新增、更新、拉黑或删除严格溯源口碑库条目。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "entryId": {"type": "string"},
                "courseName": {"type": "string"},
                "courseId": {"type": "string"},
                "seqNo": {"type": "string"},
                "teachers": {"type": "array", "items": {"type": "string"}},
                "categoryHint": {"type": "string"},
                "trustLevel": {"type": "string"},
                "sourceType": {"type": "string"},
                "priority": {"type": "integer"},
                "notes": {"type": "string"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "blacklist": {"type": "boolean"},
                "delete": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
        "handler": _tool_reputation_upsert,
    },
    {
        "name": "scu_course_audit",
        "description": "[v3] 对严格溯源口碑库中全部课程/教师逐条执行 24 周冲突、资格限制、考试属性与换老师核查。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "handler": _tool_course_audit,
    },
    {
        "name": "scu_swap_analyze",
        "description": "[v3] 扫描全部必修/预置课的平行班换老师与零冲突方案（自动标注口碑与划船冲突）。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "handler": _tool_swap_analyze,
    },
    {
        "name": "scu_schedule_plan",
        "description": "[v3] 自动生成 preselect/main_sprint/main/catchup 最优课程调度方案、四场景抽签应对剧本、3+1/2+2学分组合与双向互斥 DAG。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "phase": {"type": "string", "enum": ["preselect", "main_sprint", "main", "main_with_conflicts", "catchup"]},
                "includeCourseOnlyTierB": {"type": "boolean"},
                "includeWeekendArts": {"type": "boolean"},
                "includeMaogaiEmergencyFloor": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
        "handler": _tool_schedule_plan,
    },
    {
        "name": "scu_compile_f12_scripts",
        "description": "[v3] 将最新调度方案确定性编译为 01_开抢特化(划船/毛概/体育) 与 02_后续泛化(正选/补退选全好课) F12 浏览器脚本并自动执行 node --check 语法校验。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "phases": {"type": "array", "items": {"type": "string", "enum": ["main_sprint", "main", "main_with_conflicts", "catchup"]}},
                "includeCourseOnlyTierB": {"type": "boolean"},
                "includeWeekendArts": {"type": "boolean"},
                "includeMaogaiEmergencyFloor": {"type": "boolean"},
                "outputDir": {"type": "string"},
                "mirrorDir": {"type": "string"},
            },
            "additionalProperties": False,
        },
        "handler": _tool_compile_f12_scripts,
    },
    {
        "name": "scu_sentinel_control",
        "description": "[v3] 控制后台只读哨兵 (start/stop/status/tick/events)：低频只读监控掉课/新中课/余量开放并自动重排重编脚本（零提交、零验证码）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["start", "stop", "status", "tick", "events"]},
                "watchKeys": {"type": "array", "items": {"type": "string"}},
                "intervalSec": {"type": "number"},
                "autoReplan": {"type": "boolean"},
                "enableBeep": {"type": "boolean"},
                "sinceId": {"type": "integer"},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
        "handler": _tool_sentinel_control,
    },
    {
        "name": "scu_class_curriculum",
        "description": "[v3] 只读查询川大任意学院专业字典、年级行政班列表与完整班级课表。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["subjects", "classes", "schedule"]},
                "departmentNum": {"type": "string"},
                "subjectNum": {"type": "string"},
                "yearNum": {"type": "string"},
                "planCode": {"type": "string"},
                "classCode": {"type": "string"},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
        "handler": _tool_class_curriculum,
    },
]

_TOOL_MAP: Dict[str, Callable[[Dict[str, Any]], str]] = {t["name"]: t["handler"] for t in TOOLS}


def _send(obj: Dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _handle_message(msg: Dict[str, Any]) -> None:
    req_id = msg.get("id")
    method = msg.get("method", "")
    params = msg.get("params") or {}

    if method == "notifications/initialized" or req_id is None:
        return

    if method == "initialize":
        proto = params.get("protocolVersion") or "2024-11-05"
        _send({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": proto,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "scu-urp", "version": "3.0.0"},
            },
        })
        return

    if method == "ping":
        _send({"jsonrpc": "2.0", "id": req_id, "result": {}})
        return

    if method == "tools/list":
        tool_defs = [
            {
                "name": t["name"],
                "description": t["description"],
                "inputSchema": t["inputSchema"],
            }
            for t in TOOLS
        ]
        _send({"jsonrpc": "2.0", "id": req_id, "result": {"tools": tool_defs}})
        return

    if method == "tools/call":
        name = params.get("name", "")
        args = params.get("arguments") or {}
        handler = _TOOL_MAP.get(name)
        if not handler:
            _send({"jsonrpc": "2.0", "id": req_id, "result": _err_text(f"未知工具: {name}")})
            return
        try:
            text = handler(args)
            _send({"jsonrpc": "2.0", "id": req_id, "result": _ok_text(text)})
        except Exception as exc:
            _send({"jsonrpc": "2.0", "id": req_id, "result": _err_text(f"执行失败: {exc}")})
        return

    _send({
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    })


def main() -> int:
    while True:
        raw_line = sys.stdin.readline()
        if not raw_line:
            break
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception as exc:
            print(f"[scu-urp-mcp] JSON parse error: {exc}", file=sys.stderr, flush=True)
            continue
        if isinstance(msg, dict):
            _handle_message(msg)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
