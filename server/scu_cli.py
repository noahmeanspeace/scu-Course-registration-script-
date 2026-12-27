"""
四川大学教务系统 (URP) & 校园微服务 - 独立命令行客户端 (Standalone CLI)
供用户在终端或 AI Agent (如 Antigravity) 中直接调用，内置本地守护进程自启与主令牌鉴权。
"""
import argparse
import base64
import getpass
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

import requests

# 确保 Windows 终端输出 UTF-8 中文不报错
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

SERVER_DIR = Path(__file__).resolve().parent
REPO_DIR = SERVER_DIR.parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from path_utils import get_auth_secret_path, get_data_dir  # noqa: E402

DEFAULT_BASE_URL = os.environ.get("SCU_SERVICE_URL", "http://127.0.0.1:48080").rstrip("/")


def _resolve_python_exe() -> str:
    venv_py = SERVER_DIR / ".venv" / "Scripts" / "python.exe"
    if venv_py.exists():
        return str(venv_py)
    unix_py = SERVER_DIR / ".venv" / "bin" / "python"
    if unix_py.exists():
        return str(unix_py)
    return sys.executable


def _read_master_token() -> str:
    env_tok = os.environ.get("SCU_AUTH_TOKEN", "").strip()
    if env_tok:
        return env_tok
    secret_path = get_auth_secret_path()
    if secret_path.exists():
        try:
            return secret_path.read_text(encoding="utf-8").strip()
        except Exception:
            pass
    return ""


def is_daemon_alive(base_url: str = DEFAULT_BASE_URL, timeout: float = 1.0) -> bool:
    try:
        r = requests.get(f"{base_url}/api/health", timeout=timeout)
        return r.status_code == 200
    except Exception:
        return False


def ensure_daemon_running(base_url: str = DEFAULT_BASE_URL, wait_seconds: float = 15.0) -> bool:
    if is_daemon_alive(base_url, timeout=0.8):
        return True

    data_dir = Path(get_data_dir())
    data_dir.mkdir(parents=True, exist_ok=True)
    log_path = data_dir / "daemon.log"
    if log_path.exists() and log_path.stat().st_size > 512 * 1024:
        try:
            log_path.write_text("", encoding="utf-8")
        except Exception:
            pass

    py_exe = _resolve_python_exe()
    app_script = str(SERVER_DIR / "app.py")
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUNBUFFERED", "1")

    creationflags = 0
    if os.name == "nt":
        creationflags = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        )

    with open(log_path, "a", encoding="utf-8") as log_f:
        subprocess.Popen(
            [py_exe, app_script],
            cwd=str(SERVER_DIR),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log_f,
            stderr=log_f,
            creationflags=creationflags,
            close_fds=(os.name != "nt"),
        )

    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if is_daemon_alive(base_url, timeout=0.8):
            return True
        time.sleep(0.35)
    return False


class BackendClient:
    def __init__(self, base_url: str = DEFAULT_BASE_URL, auto_start: bool = True):
        self.base_url = base_url.rstrip("/")
        self.auto_start = auto_start
        self.session = requests.Session()
        self.session.trust_env = False

    def request(
        self,
        method: str,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
        timeout: float = 30.0,
        expect_bytes: bool = False,
    ) -> Any:
        if self.auto_start and not is_daemon_alive(self.base_url, timeout=0.6):
            if not ensure_daemon_running(self.base_url):
                raise RuntimeError("无法启动本地 SCU URP 后台服务 (127.0.0.1:48080)，请查看 server/data/daemon.log")

        url = f"{self.base_url}{path}"
        headers: Dict[str, str] = {}
        token = _read_master_token()
        if token:
            headers["X-Auth-Token"] = token
            headers["Authorization"] = f"Bearer {token}"

        resp = self.session.request(
            method=method.upper(),
            url=url,
            params=params,
            json=json_body,
            headers=headers,
            timeout=timeout,
        )
        if expect_bytes:
            if not resp.ok:
                try:
                    detail = resp.json().get("detail", resp.text)
                except Exception:
                    detail = resp.text
                raise RuntimeError(f"HTTP {resp.status_code}: {detail}")
            return resp.content

        try:
            data = resp.json()
        except Exception:
            if not resp.ok:
                raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:400]}")
            return {"raw": resp.text}

        if not resp.ok:
            detail = data.get("detail") or data.get("message") or f"HTTP {resp.status_code}"
            raise RuntimeError(str(detail))
        return data


def _print_json(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def _format_status(d: Dict[str, Any], saved: Optional[Dict[str, Any]] = None) -> str:
    lines = [
        f"服务状态: {d.get('status', 'unknown')} (v{d.get('version', '?')})",
        f"本地 API 鉴权: {'已通过' if d.get('authenticated') else '未通过'} ({d.get('authMode', '-')})",
        f"教务系统 (URP): {'已登录' if d.get('isLoggedIn') else '未登录'}"
        + (f" — {d.get('studentName') or ''} ({d.get('username') or ''})" if d.get("username") or d.get("studentName") else ""),
    ]
    ele = d.get("electricity") or {}
    lines.append(
        f"电费/微服务系统: {'已登录' if ele.get('isLoggedIn') else '未登录'}"
        + (f" — {ele.get('cusName') or ''} ({ele.get('cusNo') or ''})" if ele.get("cusNo") or ele.get("cusName") else "")
    )
    if saved is not None:
        lines.append(
            f"本地加密凭据: {'已保存' if saved.get('hasSaved') else '无'}"
            + (f" ({saved.get('username')} · {saved.get('authType')})" if saved.get("hasSaved") else "")
        )
    return "\n".join(lines)


def _format_schedule(d: Dict[str, Any], weekday: Optional[int] = None, week: Optional[int] = None) -> str:
    courses = d.get("courses") or []
    filtered: List[Dict[str, Any]] = []
    for c in courses:
        scheds = c.get("schedules") or []
        matched_scheds = []
        for s in scheds:
            if weekday is not None and s.get("day") != weekday:
                continue
            if week is not None:
                weeks = s.get("weeks") or []
                if weeks and week not in weeks:
                    continue
            matched_scheds.append(s)
        if weekday is not None or week is not None:
            if matched_scheds:
                c_copy = dict(c)
                c_copy["schedules"] = matched_scheds
                filtered.append(c_copy)
        else:
            filtered.append(c)

    header = f"课表查询结果 (共 {len(filtered)} 门课程"
    if d.get("semesterName"):
        header += f" · {d['semesterName']}"
    if d.get("currentWeek"):
        header += f" · 当前第 {d['currentWeek']} 周"
    if week is not None:
        header += f" · 筛选第 {week} 周"
    if weekday is not None:
        day_names = {1: "周一", 2: "周二", 3: "周三", 4: "周四", 5: "周五", 6: "周六", 7: "周日"}
        header += f" · 筛选{day_names.get(weekday, f'周{weekday}')}"
    header += "):"

    if not filtered:
        return f"{header}\n暂无匹配的课程安排。"

    day_map = {1: "周一", 2: "周二", 3: "周三", 4: "周四", 5: "周五", 6: "周六", 7: "周日"}
    lines = [header]
    for idx, c in enumerate(filtered, 1):
        lines.append(
            f"{idx}. {c.get('name', '未命名')} ({c.get('property') or '课程'} · {c.get('credit', 0)}学分) · 教师: {c.get('teacher') or '未知'}"
        )
        for s in c.get("schedules") or []:
            d_str = day_map.get(s.get("day"), f"周{s.get('day')}")
            start = s.get("startSession", 1)
            dur = s.get("continuingSessions", 1)
            end = start + dur - 1
            loc = f"{s.get('campus', '')} {s.get('building', '')} {s.get('classroom', '')}".strip()
            w_desc = s.get("weeksDescription") or ""
            lines.append(f"   - {d_str} 第{start}-{end}节 | {loc or '未排教室'} | {w_desc}")
    return "\n".join(lines)


def _format_grades(d: Dict[str, Any], term: Optional[str] = None, only_required: bool = False) -> str:
    grades = list(d.get("grades") or [])
    if only_required:
        grades = [g for g in grades if g.get("isRequired")]
    if term:
        grades = [g for g in grades if term in str(g.get("term", ""))]

    lines = [
        f"成绩统计 (必修GPA: {d.get('requiredGpa', '--')} / {d.get('requiredAvgScore', '--')}分 · {d.get('requiredCourses', 0)}门 {d.get('requiredCredit', 0)}学分 | "
        f"全科GPA: {d.get('overallGpa', '--')} / {d.get('overallAvgScore', '--')}分 · {d.get('totalCourses', 0)}门 {d.get('totalCredit', 0)}学分)",
        f"明细列表 (显示 {len(grades)} 门):",
    ]
    for g in grades:
        req_tag = "[必修]" if g.get("isRequired") else "[选修]"
        lines.append(
            f"- {g.get('term', '')} | {req_tag} {g.get('name', '')} ({g.get('credit', 0)}学分): "
            f"成绩 {g.get('score', '--')} ({g.get('gradeLevel', '--')}) · GPA {g.get('gpa', '--')}"
        )
    return "\n".join(lines)


def _format_study_plan(d: Dict[str, Any]) -> str:
    bs = d.get("baseStats") or {}
    completed = d.get("completedCourses") or []
    in_prog = d.get("inProgressCourses") or []
    pending = d.get("pendingCourses") or []
    req_total = d.get("requiredTotalCredits") or 0
    comp_cred = d.get("completedCredits") or 0
    prog_cred = d.get("inProgressCredits") or 0
    pct = round(((comp_cred + prog_cred) / req_total) * 100, 1) if req_total else 0

    lines = [
        f"培养方案: {d.get('programName', '')} ({d.get('college', '')} · {d.get('major', '')} · {d.get('grade', '')})",
        f"学分进度: 已修 {comp_cred} + 在读 {prog_cred} / 要求总学分 {req_total} ({pct}%)",
        f"基准均分/GPA: 总均分 {bs.get('overallAvgScore', '--')} (GPA {bs.get('overallGpa', '--')}) | 必修均分 {bs.get('requiredAvgScore', '--')} (GPA {bs.get('requiredGpa', '--')})",
        f"课程统计: 已完成 {len(completed)} 门 | 在读 {len(in_prog)} 门 | 待修 {len(pending)} 门",
    ]
    if in_prog:
        lines.append("\n当前在读课程:")
        for c in in_prog[:20]:
            lines.append(f"- {c.get('name', '')} ({c.get('credit', 0)}学分 · {'必修' if c.get('isRequired') else c.get('property', '选修')})")
    if pending:
        lines.append(f"\n方案待修课程 (前 {min(25, len(pending))} 门):")
        for c in pending[:25]:
            lines.append(f"- {c.get('name', '')} ({c.get('credit', 0)}学分 · {c.get('property', '')} · 建议学期 {c.get('suggestedTerm', '--')})")
    return "\n".join(lines)


def _format_exams(d: Dict[str, Any]) -> str:
    exams = d.get("exams") or []
    if not exams:
        return "近期暂无已排定的考试安排。"
    lines = [f"已排定考试安排 ({len(exams)} 门):"]
    for i, e in enumerate(exams, 1):
        lines.append(
            f"{i}. {e.get('courseName', '')} | 时间: {e.get('examTime', '待定')} | "
            f"考场: {e.get('location', '待定')} | 座位号: {e.get('seatNumber', '见现场')}"
        )
    return "\n".join(lines)


def _format_classrooms(d: Dict[str, Any]) -> str:
    rooms = [r for r in (d.get("classrooms") or []) if r.get("isTargetFree")]
    lines = [
        f"空闲教室 ({d.get('campus', '')} · {d.get('building', '')}) | 日期: {d.get('queryDate', '')} "
        f"(第{d.get('teachingWeek', '?')}周 周{d.get('dayOfWeek', '?')}) | 目标时段: {d.get('targetLabel', '')}",
        f"目标时段空闲: {d.get('targetFreeCount', len(rooms))} 间 / 今日全天空闲: {d.get('freeAllDayCount', 0)} 间 (共 {d.get('totalClassrooms', 0)} 间)",
    ]
    for r in rooms[:20]:
        ac = " · 空调/研讨" if r.get("hasAirConditioner") else ""
        lines.append(f"- {r.get('name', '')} ({r.get('capacity', '?')}座{ac}): 连续空闲 {r.get('consecutiveFreeSessions', 0)} 节")
    if not rooms:
        lines.append("所选时段暂无空闲教室。")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="四川大学教务与微服务 CLI")
    p.add_argument("--json", action="store_true", help="输出原始 JSON")
    p.add_argument("--url", default=DEFAULT_BASE_URL, help=f"后端地址 (默认 {DEFAULT_BASE_URL})")
    sub = p.add_subparsers(dest="cmd", required=True)

    # daemon
    sp = sub.add_parser("daemon", help="管理本地后端服务 (start/stop/status/logs)")
    sp.add_argument("action", choices=["start", "stop", "status", "logs"])

    # ==================== SCU-Blade v3.0 本地极速决策与自动调度命令 ====================
    sub.add_parser("overview", help="[v3] 查看引擎总览、快照规模、档案与哨兵状态（本地零延迟直出）")

    sp = sub.add_parser("profile", help="[v3] 查看或更新学生选课画像与硬规则")
    sp.add_argument("--credit-cap", type=float, default=None)
    sp.add_argument("--strict-verified", choices=["true", "false"], default=None)
    sp.add_argument("--no-exam", choices=["true", "false"], default=None)
    sp.add_argument("--mirror-dir", default=None)

    sp = sub.add_parser("reputation", help="[v3] 管理严格溯源口碑库 (list/add/blacklist/delete)")
    sp.add_argument("action", choices=["list", "add", "blacklist", "delete"])
    sp.add_argument("--id", default="", help="条目 entryId")
    sp.add_argument("--course", default="", help="课程名称")
    sp.add_argument("--kch", default="", help="课程号")
    sp.add_argument("--kxh", default="", help="课序号(可选)")
    sp.add_argument("--teachers", default="", help="教师名单，逗号分隔")
    sp.add_argument("--category", default="general", help="ge/cross_major/pe/maogai/required/general")
    sp.add_argument("--trust", default="", help="verified_teacher/verified_course_only/caution/blacklisted")
    sp.add_argument("--source", default="user_confirmed", help="xiaohongshu/campus_market/user_zip/user_confirmed")
    sp.add_argument("--priority", type=int, default=50)
    sp.add_argument("--notes", default="")
    sp.add_argument("--keyword", default="")

    sp = sub.add_parser("query", aliases=["catalog-query"], help="[v3] 离线极速多维查课（含24周冲突/限制/溯源标注）")
    sp.add_argument("--keyword", default="")
    sp.add_argument("--kch", default="")
    sp.add_argument("--teacher", default="")
    sp.add_argument("--campus", default=None)
    sp.add_argument("--bucket", choices=["all", "ge", "cross_major", "pe", "maogai", "major"], default="all")
    sp.add_argument("--no-exam", action="store_true")
    sp.add_argument("--eligible", action="store_true")
    sp.add_argument("--zero-conflict", action="store_true")
    sp.add_argument("--verified", action="store_true")
    sp.add_argument("--min-seats", type=int, default=None)
    sp.add_argument("--limit", type=int, default=50)

    sub.add_parser("audit", help="[v3] 对上下文口碑库进行 100% 全量溯源资格与24周冲突核查")
    sub.add_parser("swaps", help="[v3] 扫描全部必修/预置课的平行班换老师与零冲突空间")

    sp = sub.add_parser("schedule-plan", help="[v3] 自动调度生成 preselect/main_sprint/main/main_with_conflicts/catchup 最优方案与四场景剧本")
    sp.add_argument("--phase", choices=["preselect", "main_sprint", "main", "main_with_conflicts", "catchup"], default="main")
    sp.add_argument("--no-tier-b", action="store_true", help="排除仅具名课名未写明老师的 Tier B 候选")
    sp.add_argument("--no-weekend-arts", action="store_true", help="排除周末艺术通识(如舞台编剧基础)")
    sp.add_argument("--no-maogai-floor", action="store_true", help="关闭毛概36低权重保底")

    sp = sub.add_parser("compile-scripts", help="[v3] 编译并语法校验 01_开抢特化 / 02A_泛化不冲突 / 02B_泛化含冲突替补 F12 浏览器脚本")
    sp.add_argument("--phase", choices=["all", "main_sprint", "main", "main_with_conflicts", "catchup"], default="all")
    sp.add_argument("--no-tier-b", action="store_true")
    sp.add_argument("--no-weekend-arts", action="store_true")
    sp.add_argument("--no-maogai-floor", action="store_true")
    sp.add_argument("--out-dir", default=None)
    sp.add_argument("--mirror-dir", default=None)

    sp = sub.add_parser("sync-catalog", help="[v3] 批量节流只读同步 URP 课程库与已选课快照")
    sp.add_argument("--keywords", default="", help="逗号分隔关键词，留空则自动从口碑库+课表推导")
    sp.add_argument("--phase", default="free", choices=["free", "plan", "depart", "school"])
    sp.add_argument("--delay", type=float, default=0.35)

    sub.add_parser("sync-selected", help="[v3] 只读刷新 URP 已选课并输出新增/掉课 Diff")

    sp = sub.add_parser("sentinel", help="[v3] 后台只读哨兵控制 (start/stop/status/tick/events)")
    sp.add_argument("action", choices=["start", "stop", "status", "tick", "events"])
    sp.add_argument("--watch", default="", help="逗号分隔 kch_kxh 监控列表")
    sp.add_argument("--interval", type=float, default=45.0)
    sp.add_argument("--no-replan", action="store_true")
    sp.add_argument("--no-beep", action="store_true")
    sp.add_argument("--since", type=int, default=0)

    sp = sub.add_parser("class-curriculum", help="[v3] 只读查询任意学院/专业/年级/行政班课表")
    sp.add_argument("action", choices=["subjects", "classes", "schedule"])
    sp.add_argument("--dept", default="202")
    sp.add_argument("--subject", default="0807041")
    sp.add_argument("--year", default="2025")
    sp.add_argument("--term", default="2026-2027-2-1")
    sp.add_argument("--class-code", default="")

    # auth
    sub.add_parser("status", help="查看服务与登录状态")
    sub.add_parser("saved", help="查看本地保存凭据状态")

    sp = sub.add_parser("login", help="账号密码登录 (或使用本地保存凭据)")
    sp.add_argument("--username", "-u", default="")
    sp.add_argument("--password", "-p", default="")
    sp.add_argument("--password-stdin", action="store_true")
    sp.add_argument("--use-saved", action="store_true")
    sp.add_argument("--auth-type", choices=["unified_sso", "legacy_urp"], default="unified_sso")
    sp.add_argument("--no-remember", action="store_true")

    sp = sub.add_parser("qr-new", help="生成微信扫码登录二维码并保存图片")
    sp.add_argument("--out", default=str(Path(get_data_dir()) / "wechat_qr.jpg"))

    sp = sub.add_parser("qr-status", help="查询微信扫码状态")
    sp.add_argument("--code", required=True)

    sp = sub.add_parser("login-qr", help="微信扫码登录并轮询等待完成")
    sp.add_argument("--out", default=str(Path(get_data_dir()) / "wechat_qr.jpg"))
    sp.add_argument("--timeout", type=int, default=240)

    sub.add_parser("logout", help="退出登录并清除本地凭据")

    # academic
    sp = sub.add_parser("schedule", help="查询学期课表")
    sp.add_argument("--today", action="store_true")
    sp.add_argument("--weekday", type=int, choices=range(1, 8))
    sp.add_argument("--week", type=int)
    sp.add_argument("--refresh", action="store_true")

    sp = sub.add_parser("export-ics", help="导出课表 .ics 日历文件")
    sp.add_argument("--start-date", default="")
    sp.add_argument("--alarm", type=int, default=15)
    sp.add_argument("--out", default=str(Path(get_data_dir()) / "scu_schedule.ics"))

    sp = sub.add_parser("grades", help="查询成绩与 GPA")
    sp.add_argument("--term", default="")
    sp.add_argument("--required", action="store_true")
    sp.add_argument("--refresh", action="store_true")

    sp = sub.add_parser("export-csv", help="导出成绩单 CSV")
    sp.add_argument("--required", action="store_true")
    sp.add_argument("--out", default=str(Path(get_data_dir()) / "scu_grades.csv"))

    sp = sub.add_parser("study-plan", aliases=["plan"], help="查询培养方案与学分进度")
    sp.add_argument("--refresh", action="store_true")

    sp = sub.add_parser("exams", help="查询考试安排")
    sp.add_argument("--refresh", action="store_true")

    sub.add_parser("buildings", help="查看校区与教学楼字典")

    sp = sub.add_parser("classrooms", help="查询空闲教室/自习室")
    sp.add_argument("--campus", default="江安")
    sp.add_argument("--building", default="一教A座")
    sp.add_argument("--date", default="")
    sp.add_argument("--session", type=int)
    sp.add_argument("--slot", choices=["morning", "afternoon", "evening", "all"])
    sp.add_argument("--only-free", action="store_true")
    sp.add_argument("--min-cap", type=int, default=0)

    # todos
    sp = sub.add_parser("todos", help="查询课程待办")
    sp.add_argument("--course", default="")
    sp.add_argument("--pending", action="store_true")

    sp = sub.add_parser("todo-add", help="新增课程待办")
    sp.add_argument("--course", required=True)
    sp.add_argument("--title", required=True)

    sp = sub.add_parser("todo-update", help="更新或删除课程待办")
    sp.add_argument("--id", required=True)
    sp.add_argument("--completed", choices=["true", "false"])
    sp.add_argument("--title")
    sp.add_argument("--delete", action="store_true")

    # electricity
    sp = sub.add_parser("electricity", help="查询宿舍实时电费")
    sp.add_argument("--refresh", action="store_true")

    sp = sub.add_parser("electricity-history", help="查询宿舍电费历史趋势")
    sp.add_argument("--days", type=int, default=14)

    sub.add_parser("electricity-campuses", help="查询电费校区列表")

    sp = sub.add_parser("electricity-buildings", help="查询电费楼栋列表")
    sp.add_argument("--campus", required=True)

    sp = sub.add_parser("electricity-units", help="查询电费单元列表")
    sp.add_argument("--campus", required=True)
    sp.add_argument("--building", required=True)

    sp = sub.add_parser("electricity-bind", help="绑定或切换宿舍房间")
    sp.add_argument("--campus", required=True)
    sp.add_argument("--building", required=True)
    sp.add_argument("--unit", default="")
    sp.add_argument("--room", required=True)

    sp = sub.add_parser("electricity-recharge", help="创建电费充值订单")
    sp.add_argument("--type", type=int, choices=[1, 2], required=True, help="1=照明电, 2=空调电")
    sp.add_argument("--amount", type=float, required=True)

    # wfw microservices
    sp = sub.add_parser("card", help="查询校园一卡通余额与流水")
    sp.add_argument("--limit", type=int, default=10)
    sp.add_argument("--refresh", action="store_true")

    sp = sub.add_parser("card-bookkeeping", help="查询一卡通每日消费记账")
    sp.add_argument("--refresh", action="store_true")

    sp = sub.add_parser("card-note", help="为一卡通交易添加备注")
    sp.add_argument("--id", required=True)
    sp.add_argument("--note", required=True)
    sp.add_argument("--tag", default="")

    sp = sub.add_parser("network", help="查询校园网在线终端")
    sp.add_argument("--refresh", action="store_true")

    sp = sub.add_parser("network-offline", help="下线指定校园网终端")
    sp.add_argument("--mac", required=True)
    sp.add_argument("--ip", default="")

    sp = sub.add_parser("bus", help="查询校车时刻表")
    sp.add_argument("--route", choices=["wj_ja", "ja_wj", "wj_hx", "ja_hx"])

    sp = sub.add_parser("lost-cards", help="查询一卡通失物招领")
    sp.add_argument("--student-id", default="")

    sp = sub.add_parser("library", help="查询图书馆读者证状态")
    sp.add_argument("--refresh", action="store_true")

    sp = sub.add_parser("apps", help="搜索或浏览微应用广场")
    sp.add_argument("--keyword", default="")
    sp.add_argument("--refresh", action="store_true")

    # course catalog (read-only)
    sub.add_parser("grab-phases", help="查看选课查询阶段列表")
    sp = sub.add_parser("grab-major", help="探测当前学生方案计划号")
    sp.add_argument("--refresh", action="store_true")

    sp = sub.add_parser("grab-search", help="按关键词只读搜索可选课程")
    sp.add_argument("--keyword", required=True)
    sp.add_argument("--phase", default="free", choices=["free", "plan", "depart", "school"])
    sp.add_argument("--major-id", default="")

    sub.add_parser("grab-selected", help="查看当前教务系统已选课程")

    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    base_url = args.url.rstrip("/")

    if args.cmd == "daemon":
        if args.action == "start":
            ok = ensure_daemon_running(base_url)
            res = {"success": ok, "url": base_url}
            if args.json:
                _print_json(res)
            else:
                print(f"后端服务已就绪: {base_url}" if ok else "后端服务启动失败，请查看 server/data/daemon.log")
            return 0 if ok else 1
        if args.action == "stop":
            if not is_daemon_alive(base_url):
                print("后端服务未运行。")
                return 0
            client = BackendClient(base_url, auto_start=False)
            res = client.request("POST", "/api/system/shutdown", timeout=3.0)
            _print_json(res) if args.json else print(res.get("message", "已关闭"))
            return 0
        if args.action == "status":
            alive = is_daemon_alive(base_url)
            info = {"alive": alive, "url": base_url}
            if alive:
                info["health"] = requests.get(f"{base_url}/api/health", timeout=2.0).json()
            _print_json(info) if args.json else print(f"alive={alive}, url={base_url}")
            return 0
        if args.action == "logs":
            log_file = Path(get_data_dir()) / "daemon.log"
            if log_file.exists():
                lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()[-80:]
                print("\n".join(lines))
            else:
                print("暂无日志文件。")
            return 0

    # ==================== SCU-Blade v3.0 零延迟本地进程内直出命令 ====================
    local_engine_cmds = {
        "overview", "profile", "reputation", "query", "catalog-query",
        "audit", "swaps", "schedule-plan", "compile-scripts",
    }
    if args.cmd in local_engine_cmds:
        from engine import ReputationEntry, get_engine

        eng = get_engine()
        try:
            if args.cmd == "overview":
                ov = eng.get_overview()
                if args.json:
                    _print_json(ov)
                else:
                    p = ov["profile"]
                    print(
                        f"SCU-Blade v{ov['engineVersion']} | 学生: {p['name']} ({p['studentId']} · {p['college']} · {p['major']} · {p['grade']})\n"
                        f"目标学期: {p['targetTerm']} | 校区: {p['campus']} | 学分上限: {p['creditCap']} | 严格溯源: {p['strictVerifiedOnly']} | 选修无考试: {p['noExamForElectives']}\n"
                        f"本地课程库: {ov['catalog']['count']} 班次 (更新: {ov['catalog']['updatedAt'] or '未同步'})\n"
                        f"当前已选课: {ov['selected']['count']} 门 / {ov['selected']['totalCredits']} 学分 (更新: {ov['selected']['updatedAt'] or '未同步'})\n"
                        f"溯源口碑库: {ov['reputationCount']} 条 | 导出目录: {ov['exportsDir']}"
                    )
                return 0

            if args.cmd == "profile":
                updates: Dict[str, Any] = {}
                if args.credit_cap is not None:
                    updates["credit_cap"] = args.credit_cap
                if args.strict_verified is not None:
                    updates["strict_verified_only"] = args.strict_verified == "true"
                if args.no_exam is not None:
                    updates["no_exam_for_electives"] = args.no_exam == "true"
                if args.mirror_dir is not None:
                    updates["exports_mirror_dir"] = args.mirror_dir
                prof = eng.profile_store.patch(updates) if updates else eng.profile_store.load()
                _print_json(prof.to_dict())
                return 0

            if args.cmd == "reputation":
                if args.action == "list":
                    entries = eng.reputation_store.list_entries(
                        trust_level=args.trust or None,
                        category_hint=args.category if args.category != "general" else None,
                        keyword=args.keyword or None,
                    )
                    if args.json:
                        _print_json({"count": len(entries), "entries": [e.to_dict() for e in entries]})
                    else:
                        print(f"严格溯源口碑库 (共 {len(entries)} 条):")
                        for e in entries:
                            ts = "/".join(e.teachers) if e.teachers else "未指定教师"
                            print(f"- [{e.trust_level}] ({e.source_type}) {e.entry_id} | {e.course_id or '-'} {e.course_name} | 师:{ts} | {e.notes}")
                    return 0
                if args.action == "add":
                    if not args.id or not args.course:
                        raise RuntimeError("add 需要 --id 和 --course")
                    teachers = [t.strip() for t in args.teachers.split(",") if t.strip()]
                    saved = eng.reputation_store.upsert(ReputationEntry(
                        entry_id=args.id.strip(),
                        course_name=args.course.strip(),
                        course_id=args.kch.strip().upper(),
                        seq_no=args.kxh.strip(),
                        teachers=teachers,
                        category_hint=args.category,
                        trust_level=args.trust or ("verified_teacher" if teachers else "verified_course_only"),
                        source_type=args.source,
                        priority=args.priority,
                        notes=args.notes,
                    ))
                    _print_json({"success": True, "entry": saved.to_dict()})
                    return 0
                if args.action == "blacklist":
                    if not args.course:
                        raise RuntimeError("blacklist 需要 --course")
                    teachers = [t.strip() for t in args.teachers.split(",") if t.strip()]
                    saved = eng.reputation_store.blacklist(
                        course_name=args.course,
                        course_id=args.kch,
                        teachers=teachers,
                        notes=args.notes or "用户明确拉黑",
                        category_hint=args.category,
                    )
                    _print_json({"success": True, "entry": saved.to_dict()})
                    return 0
                if args.action == "delete":
                    if not args.id:
                        raise RuntimeError("delete 需要 --id")
                    ok = eng.reputation_store.delete(args.id)
                    _print_json({"success": ok, "deleted": args.id})
                    return 0 if ok else 1

            if args.cmd in ("query", "catalog-query"):
                prof = eng.profile_store.load()
                rows = eng.catalog_store.query(
                    profile=prof,
                    reputation_store=eng.reputation_store,
                    keyword=args.keyword,
                    course_id=args.kch,
                    teacher=args.teacher,
                    campus=args.campus,
                    bucket=args.bucket,
                    no_exam=args.no_exam,
                    eligible_only=args.eligible,
                    zero_conflict=args.zero_conflict,
                    verified_only=args.verified,
                    min_seats=args.min_seats,
                    limit=args.limit,
                )
                if args.json:
                    _print_json({"count": len(rows), "results": rows})
                else:
                    print(f"离线查课命中 {len(rows)} 班次:")
                    for r in rows:
                        s = r["section"]
                        rep = r["reputation"]
                        elig = "可选" if r["eligibility"]["eligible"] else "受限:" + ",".join(r["eligibility"]["reasons"])
                        print(
                            f"- [{rep['effective_trust']}] {s['key']} {s['name']} | {s['teacher']} | {s['credit']}分 | "
                            f"{s['category'] or '跨专'} | 考:{s['exam_type'] or '空'} | 余:{s['seats_free']}/{s['capacity']} | {s['schedule_summary']} | {elig}"
                        )
                return 0

            if args.cmd == "audit":
                res = eng.planner.audit_reputation()
                if args.json:
                    _print_json(res)
                else:
                    print(f"SCU-Blade v3 全量严格溯源核查 ({res['term']}):")
                    for bname, cnt in res["summary"].items():
                        print(f"  - {bname}: {cnt}")
                    for title, bk in [
                        ("Tier A (同课同师·零冲突·无考试)", "tier_a_verified_teacher_ready"),
                        ("Tier B (小红书课名·零冲突·无考试)", "tier_b_course_only_ready"),
                        ("Tier C (换老师预警·默认不混入)", "tier_c_teacher_changed_warning"),
                        ("体育-4 已核实好老师零冲突班次", "pe_verified_ready"),
                        ("毛概 物理学院零冲突方案", "maogai_options"),
                    ]:
                        items = res["buckets"][bk]
                        print(f"\n[{title}] ({len(items)}):")
                        for it in items:
                            sel_tag = " [已预选]" if it.get("alreadyInSelected") else ""
                            print(
                                f"  * {it['key']} {it['name']} | {it['teacher']} | {it['credit']}分 | {it['category']} | "
                                f"容{it['capacity']} 余{it['seatsFree']} | {it['schedule']}{sel_tag}"
                            )
                return 0

            if args.cmd == "swaps":
                res = eng.planner.analyze_swaps()
                if args.json:
                    _print_json(res)
                else:
                    print(f"必修课平行班换老师深度扫描 (共 {res['coursesAnalyzed']} 门):")
                    for sw in res["swaps"]:
                        print(f"\n- {sw['courseId']} {sw['name']} | 当前: {sw['currentKey']} {sw['currentTeacher']} ({sw['currentReputation']}) | {sw['currentSchedule']}")
                        print(f"  总班数={sw['totalSections']}, 受限={sw['restrictedSections']}, 可选零冲突={len(sw['eligibleZeroConflict'])}:")
                        for alt in sw["eligibleZeroConflict"][:12]:
                            cur_m = " [当前]" if alt["isCurrent"] else ""
                            rw_m = " [撞划船02]" if alt["conflictsWithRowing02"] else ""
                            print(f"    · {alt['key']} {alt['teacher']} ({alt['reputation']}) | {alt['schedule']} | 余{alt['seatsFree']}/{alt['capacity']}{cur_m}{rw_m}")
                return 0

            if args.cmd == "schedule-plan":
                plan = eng.planner.build_plan(
                    phase=args.phase,
                    include_course_only_tier_b=not args.no_tier_b,
                    include_weekend_arts=not args.no_weekend_arts,
                    include_maogai_emergency_floor=not args.no_maogai_floor,
                )
                if args.json:
                    _print_json(plan)
                else:
                    print(f"SCU-Blade v3 自动调度方案 [phase={plan['phase']}] | {plan['term']}")
                    if plan["phase"] == "preselect":
                        ls = plan["liveState"]
                        print(f"当前已预选: {ls['selectedCount']} 门 / {ls['totalCredits']} 学分 (上限 {ls['creditCap']}，余量 {ls['headroomCredits']} 学分)")
                        print("\n可安全追加的零冲突预选志愿:")
                        for a in plan["preselectAction"]["safeOptionalAdditions"]:
                            print(f"  + {a['key']} {a['name']} ({a['teacher']}, {a['credit']}分, {a['schedule']}) -> 总学分 {a['projectedCredits']}")
                            print(f"    理由: {a['recommendation']}")
                        print("\n暂留正选/补退选的候选:")
                        for h in plan["preselectAction"]["holdForMainOrCatchup"]:
                            print(f"  - {h['key']} {h['name']} ({h['teacher']}): {h['reason']}")
                    else:
                        mv = plan["mutexVerification"]
                        print(f"组数={len(plan['groups'])} | 查询任务={len(plan['jobs'])} | 唯一候选={mv['uniqueCandidates']} | 跨组冲突边={mv['pairwiseConflicts']} | 未覆盖双向互斥={mv['uncoveredTwoWay']}")
                        for j in plan["jobs"]:
                            g = plan["groups"][j["groupId"]]
                            print(f"\n  [T{g['tier']}][{j['groupId']}] 查询 {j['search']['kch']} ({j['search']['kcm']}):")
                            for c in j["candidates"]:
                                sk = []
                                if c.get("autoSkipGroups"):
                                    sk.append("skipGroups=" + ",".join(c["autoSkipGroups"]))
                                if c.get("autoSkipCandidates"):
                                    sk.append("skipCands=" + ",".join(c["autoSkipCandidates"]))
                                sk_txt = f" | 互斥({'; '.join(sk)})" if sk else ""
                                print(f"    -> {c['kch']}-{c['kxh']} {c['courseName']} ({c['note']}){sk_txt}")
                return 0

            if args.cmd == "compile-scripts":
                phases = ["main_sprint", "main", "main_with_conflicts"] if args.phase == "all" else [args.phase]
                res = eng.compile_scripts(
                    phases=phases,
                    include_course_only_tier_b=not args.no_tier_b,
                    include_weekend_arts=not args.no_weekend_arts,
                    include_maogai_emergency_floor=not args.no_maogai_floor,
                    output_dir=args.out_dir,
                    mirror_dir=args.mirror_dir,
                )
                if args.json:
                    _print_json(res)
                else:
                    print("F12 选课脚本编译完成:")
                    for s in res["scripts"]:
                        chk = "PASS" if s["syntaxCheck"]["ok"] else "FAIL"
                        print(f"- [{s['phase']}] {s['path']} ({s['bytes']} bytes, groups={s['groups']}, node --check={chk})")
                        if s["mirrorPath"]:
                            print(f"  镜像同步 -> {s['mirrorPath']}")
                return 0
        except Exception as exc:
            if args.json:
                _print_json({"success": False, "error": str(exc)})
            else:
                print(f"[错误] {exc}", file=sys.stderr)
            return 1

    client = BackendClient(base_url, auto_start=True)

    try:
        if args.cmd == "status":
            st = client.request("GET", "/api/status")
            saved = client.request("GET", "/api/auth/saved-credentials")
            if args.json:
                _print_json({"status": st, "savedCredentials": saved})
            else:
                print(_format_status(st, saved))
            return 0

        if args.cmd == "saved":
            saved = client.request("GET", "/api/auth/saved-credentials")
            _print_json(saved) if args.json else print(json.dumps(saved, ensure_ascii=False, indent=2))
            return 0

        if args.cmd == "login":
            password = args.password
            if not args.use_saved and args.password_stdin:
                password = sys.stdin.read().rstrip("\r\n")
            elif not args.use_saved and not password:
                password = os.environ.get("SCU_PASSWORD", "")
            if not args.use_saved and not args.username:
                args.username = input("学号: ").strip()
            if not args.use_saved and not password:
                password = getpass.getpass("密码: ")

            payload = {
                "username": args.username,
                "password": password,
                "authType": args.auth_type,
                "remember": not args.no_remember,
                "use_saved": bool(args.use_saved),
            }
            res = client.request("POST", "/api/auth/login", json_body=payload, timeout=45.0)
            if args.json:
                _print_json(res)
            else:
                print(
                    f"登录成功: {res.get('studentName') or res.get('username')} ({res.get('authType')})\n"
                    f"教务系统: {'就绪' if res.get('urpReady') else '未就绪'} | 电费/微服务: {'就绪' if res.get('electricityReady') else '未就绪'}"
                )
            return 0

        if args.cmd == "qr-new":
            res = client.request("GET", "/api/auth/qrcode/new", timeout=20.0)
            data_uri = res.get("qrcode", "")
            out_path = Path(args.out).resolve()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            if "," in data_uri:
                b64_part = data_uri.split(",", 1)[1]
                out_path.write_bytes(base64.b64decode(b64_part))
            out_obj = {
                "code": res.get("code"),
                "imagePath": str(out_path),
                "expiresIn": res.get("expiresIn"),
                "provider": res.get("provider"),
            }
            if args.json:
                _print_json(out_obj)
            else:
                print(f"微信扫码登录二维码已生成:\n  code: {out_obj['code']}\n  图片路径: {out_obj['imagePath']}\n  有效期: {out_obj['expiresIn']} 秒")
            return 0

        if args.cmd == "qr-status":
            res = client.request("GET", "/api/auth/qrcode/status", params={"code": args.code}, timeout=20.0)
            if args.json:
                _print_json(res)
            else:
                print(f"扫码状态: {res.get('status')} — {res.get('message')}")
                if res.get("status") == "SUCCESS":
                    print(f"用户: {res.get('studentName') or ''} ({res.get('username') or ''})")
            return 0

        if args.cmd == "login-qr":
            res = client.request("GET", "/api/auth/qrcode/new", timeout=20.0)
            code = res["code"]
            data_uri = res.get("qrcode", "")
            out_path = Path(args.out).resolve()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            if "," in data_uri:
                out_path.write_bytes(base64.b64decode(data_uri.split(",", 1)[1]))
            print(f"请使用手机微信扫描二维码图片: {out_path} (code={code})", flush=True)
            deadline = time.monotonic() + args.timeout
            last_status = None
            while time.monotonic() < deadline:
                st = client.request("GET", "/api/auth/qrcode/status", params={"code": code}, timeout=20.0)
                cur = st.get("status")
                if cur != last_status:
                    print(f"[{cur}] {st.get('message', '')}", flush=True)
                    last_status = cur
                if cur == "SUCCESS":
                    if args.json:
                        _print_json(st)
                    return 0
                if cur in ("EXPIRED", "CANCELLED", "ERROR"):
                    if args.json:
                        _print_json(st)
                    return 1
                time.sleep(1.5)
            print("等待扫码超时。")
            return 1

        if args.cmd == "logout":
            res = client.request("POST", "/api/logout")
            _print_json(res) if args.json else print(res.get("message", "已退出登录"))
            return 0

        if args.cmd == "schedule":
            params = {"refresh": "true"} if args.refresh else None
            d = client.request("GET", "/api/schedule", params=params, timeout=40.0)
            weekday = args.weekday
            if args.today and weekday is None:
                weekday = time.localtime().tm_wday + 1
            if args.json:
                if weekday is not None or args.week is not None:
                    filtered_courses = []
                    for c in d.get("courses") or []:
                        ms = [
                            s for s in (c.get("schedules") or [])
                            if (weekday is None or s.get("day") == weekday)
                            and (args.week is None or not s.get("weeks") or args.week in s.get("weeks"))
                        ]
                        if ms:
                            cc = dict(c)
                            cc["schedules"] = ms
                            filtered_courses.append(cc)
                    d = dict(d)
                    d["courses"] = filtered_courses
                    d["totalCourses"] = len(filtered_courses)
                _print_json(d)
            else:
                print(_format_schedule(d, weekday=weekday, week=args.week))
            return 0

        if args.cmd == "export-ics":
            params: Dict[str, Any] = {"alarmMinutes": args.alarm, "download": "true"}
            if args.start_date:
                params["startDate"] = args.start_date
            content = client.request("GET", "/api/schedule/export-ics", params=params, expect_bytes=True)
            out_path = Path(args.out).resolve()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(content)
            res = {"success": True, "path": str(out_path), "bytes": len(content)}
            _print_json(res) if args.json else print(f"已导出日历文件: {out_path} ({len(content)} 字节)")
            return 0

        if args.cmd == "grades":
            params = {"refresh": "true"} if args.refresh else None
            d = client.request("GET", "/api/grades", params=params, timeout=40.0)
            if args.json:
                if args.required or args.term:
                    grades = d.get("grades") or []
                    if args.required:
                        grades = [g for g in grades if g.get("isRequired")]
                    if args.term:
                        grades = [g for g in grades if args.term in str(g.get("term", ""))]
                    d = dict(d)
                    d["grades"] = grades
                _print_json(d)
            else:
                print(_format_grades(d, term=args.term or None, only_required=args.required))
            return 0

        if args.cmd == "export-csv":
            params = {"onlyRequired": "true" if args.required else "false", "download": "true"}
            content = client.request("GET", "/api/grades/export-csv", params=params, expect_bytes=True)
            out_path = Path(args.out).resolve()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(content)
            res = {"success": True, "path": str(out_path), "bytes": len(content)}
            _print_json(res) if args.json else print(f"已导出成绩单 CSV: {out_path} ({len(content)} 字节)")
            return 0

        if args.cmd in ("study-plan", "plan"):
            params = {"refresh": "true"} if args.refresh else None
            d = client.request("GET", "/api/program/scheme", params=params, timeout=45.0)
            _print_json(d) if args.json else print(_format_study_plan(d))
            return 0

        if args.cmd == "exams":
            params = {"refresh": "true"} if args.refresh else None
            d = client.request("GET", "/api/exams", params=params, timeout=30.0)
            _print_json(d) if args.json else print(_format_exams(d))
            return 0

        if args.cmd == "buildings":
            d = client.request("GET", "/api/classrooms/buildings")
            _print_json(d)
            return 0

        if args.cmd == "classrooms":
            params: Dict[str, Any] = {
                "campus": args.campus,
                "building": args.building,
                "minCapacity": args.min_cap,
            }
            if args.date:
                params["date"] = args.date
            if args.session is not None:
                params["session"] = args.session
            if args.slot:
                params["timeSlot"] = args.slot
            if args.only_free:
                params["onlyFreeNow"] = "true"
            d = client.request("GET", "/api/classrooms/free", params=params, timeout=30.0)
            _print_json(d) if args.json else print(_format_classrooms(d))
            return 0

        if args.cmd == "todos":
            d = client.request("GET", "/api/todos")
            todos = d.get("todos") or []
            if args.course:
                kw = args.course.strip().lower()
                todos = [t for t in todos if kw in str(t.get("courseName", "")).lower()]
            if args.pending:
                todos = [t for t in todos if not t.get("completed")]
            if args.json:
                _print_json({"todos": todos, "count": len(todos)})
            else:
                if not todos:
                    print("暂无待办事项。")
                else:
                    for i, t in enumerate(todos, 1):
                        mark = "[x]" if t.get("completed") else "[ ]"
                        print(f"{i}. {mark} [{t.get('courseName', '通用')}] {t.get('title', '')} (id={t.get('id')})")
            return 0

        if args.cmd == "todo-add":
            cur = client.request("GET", "/api/todos").get("todos") or []
            now_id = hex(int(time.time() * 1000))[2:]
            mm_dd = time.strftime("%m/%d")
            item = {
                "id": now_id,
                "courseName": args.course.strip(),
                "title": args.title.strip(),
                "completed": False,
                "createdAt": mm_dd,
            }
            res = client.request("POST", "/api/todos", json_body={"todos": [item] + cur})
            _print_json({"success": res.get("success", True), "todo": item}) if args.json else print(f"已添加待办: [{item['courseName']}] {item['title']} (id={item['id']})")
            return 0

        if args.cmd == "todo-update":
            cur = client.request("GET", "/api/todos").get("todos") or []
            found = False
            next_list = []
            for t in cur:
                if str(t.get("id")) == args.id:
                    found = True
                    if args.delete:
                        continue
                    t = dict(t)
                    if args.completed is not None:
                        t["completed"] = args.completed == "true"
                    if args.title is not None:
                        t["title"] = args.title.strip()
                next_list.append(t)
            if not found:
                raise RuntimeError(f"未找到 id={args.id} 的待办事项")
            res = client.request("POST", "/api/todos", json_body={"todos": next_list})
            _print_json(res) if args.json else print("待办事项已更新。")
            return 0

        if args.cmd == "electricity":
            params = {"refresh": "true"} if args.refresh else None
            d = client.request("GET", "/api/electricity/status", params=params, timeout=30.0)
            if args.json:
                _print_json(d)
            else:
                air = d.get("air") or {}
                light = d.get("light") or {}
                print(
                    f"宿舍电费 ({d.get('roomDisplay') or '当前宿舍'}) | 绑定用户: {d.get('cusName', '')} ({d.get('cusNo', '')})\n"
                    f"- 空调电费: {air.get('balance', '--')} 度 (单价 {air.get('price', 0.5464)} 元/度)\n"
                    f"- 照明电费: {light.get('balance', '--')} 度 (单价 {light.get('price', 0.5464)} 元/度)"
                )
            return 0

        if args.cmd == "electricity-history":
            d = client.request("GET", "/api/electricity/history", params={"days": args.days})
            _print_json(d)
            return 0

        if args.cmd == "electricity-campuses":
            _print_json(client.request("GET", "/api/electricity/campuses"))
            return 0

        if args.cmd == "electricity-buildings":
            _print_json(client.request("GET", "/api/electricity/buildings", params={"schoolCode": args.campus}))
            return 0

        if args.cmd == "electricity-units":
            _print_json(client.request("GET", "/api/electricity/units", params={"schoolCode": args.campus, "regCode": args.building}))
            return 0

        if args.cmd == "electricity-bind":
            d = client.request(
                "POST",
                "/api/electricity/verify-room",
                json_body={
                    "schoolCode": args.campus,
                    "regCode": args.building,
                    "unitCode": args.unit,
                    "roomNo": args.room,
                },
            )
            _print_json(d)
            return 0

        if args.cmd == "electricity-recharge":
            d = client.request("POST", "/api/electricity/recharge", json_body={"type": args.type, "amount": args.amount})
            _print_json(d)
            return 0

        if args.cmd == "card":
            params = {"refresh": "true"} if args.refresh else None
            d = client.request("GET", "/api/wfw/card/status", params=params, timeout=30.0)
            if args.json:
                _print_json(d)
            else:
                lines = [
                    f"校园一卡通 | 余额: ¥{d.get('balance', '--')} | 状态: {d.get('cardStatus', '正常')} | 今日支出: ¥{d.get('todaySpent', '--')}",
                    f"近期流水 (显示前 {args.limit} 笔 / 共 {d.get('recordCount', 0)} 笔):",
                ]
                for i, r in enumerate((d.get("records") or [])[: args.limit], 1):
                    lines.append(
                        f"{i}. {r.get('merchant', '')} | {r.get('datetime') or r.get('date', '')} | ¥{r.get('amount', 0)} (余 ¥{r.get('balance', '--')})"
                    )
                print("\n".join(lines))
            return 0

        if args.cmd == "card-bookkeeping":
            params = {"refresh": "true"} if args.refresh else None
            d = client.request("GET", "/api/wfw/card/bookkeeping", params=params, timeout=30.0)
            _print_json(d)
            return 0

        if args.cmd == "card-note":
            d = client.request("POST", "/api/wfw/card/note", json_body={"recordId": args.id, "note": args.note, "tag": args.tag})
            _print_json(d)
            return 0

        if args.cmd == "network":
            params = {"refresh": "true"} if args.refresh else None
            d = client.request("GET", "/api/wfw/network/status", params=params, timeout=30.0)
            if args.json:
                _print_json(d)
            else:
                devs = d.get("devices") or []
                lines = [f"校园网在线终端: {d.get('deviceCount', len(devs))} / {d.get('maxDevices', 3)} 台"]
                for i, dev in enumerate(devs, 1):
                    lines.append(f"{i}. {dev.get('deviceType', '终端')} | IP: {dev.get('ip', '--')} | MAC: {dev.get('mac') or dev.get('deviceId', '--')}")
                print("\n".join(lines))
            return 0

        if args.cmd == "network-offline":
            mac = args.mac.replace(":", "").replace("-", "").upper().strip()
            d = client.request("POST", "/api/wfw/network/offline", json_body={"deviceId": mac, "ip": args.ip})
            _print_json(d)
            return 0

        if args.cmd == "bus":
            params = {"route": args.route} if args.route else None
            d = client.request("GET", "/api/wfw/bus/schedule", params=params)
            if args.json:
                _print_json(d)
            else:
                lines = [f"川大校车时刻表 ({d.get('dayTypeText', '')} · 当前时间 {d.get('currentTime', '')})"]
                for r in d.get("routes") or []:
                    nb = f"下一班 {r['nextBus']} ({r.get('countdownMinutes', 0)}分钟后)" if r.get("nextBus") else "今日已发完"
                    lines.append(f"- {r.get('name', '')} | {r.get('station', '')} | {nb}")
                    lines.append(f"  班次: {', '.join(r.get('timetable') or [])}")
                print("\n".join(lines))
            return 0

        if args.cmd == "lost-cards":
            params = {"student_id": args.student_id} if args.student_id else None
            d = client.request("GET", "/api/wfw/card/lost_found", params=params)
            _print_json(d)
            return 0

        if args.cmd == "library":
            params = {"refresh": "true"} if args.refresh else None
            d = client.request("GET", "/api/wfw/library/status", params=params, timeout=30.0)
            _print_json(d)
            return 0

        if args.cmd == "apps":
            if args.keyword:
                d = client.request("GET", "/api/wfw/apps/search", params={"keyword": args.keyword})
            else:
                params = {"refresh": "true"} if args.refresh else None
                d = client.request("GET", "/api/wfw/apps/all", params=params)
            _print_json(d)
            return 0

        if args.cmd == "grab-phases":
            _print_json(client.request("GET", "/api/grab/phases"))
            return 0

        if args.cmd == "grab-major":
            params = {"refresh": "true"} if args.refresh else None
            _print_json(client.request("GET", "/api/grab/major-id", params=params))
            return 0

        if args.cmd == "grab-search":
            params: Dict[str, Any] = {"keyword": args.keyword, "phase": args.phase}
            if args.major_id:
                params["majorId"] = args.major_id
            _print_json(client.request("GET", "/api/grab/search", params=params, timeout=30.0))
            return 0

        if args.cmd == "grab-selected":
            _print_json(client.request("GET", "/api/grab/selected", timeout=30.0))
            return 0

        if args.cmd == "sync-catalog":
            kws = [k.strip() for k in args.keywords.split(",") if k.strip()] if args.keywords else None
            res = client.request(
                "POST",
                "/api/engine/catalog/sync",
                json_body={"keywords": kws, "phase": args.phase, "delaySec": args.delay},
                timeout=180.0,
            )
            _print_json(res)
            return 0

        if args.cmd == "sync-selected":
            _print_json(client.request("POST", "/api/engine/selected/sync", timeout=40.0))
            return 0

        if args.cmd == "sentinel":
            if args.action == "status":
                _print_json(client.request("GET", "/api/engine/sentinel/status"))
            elif args.action == "events":
                _print_json(client.request("GET", "/api/engine/sentinel/events", params={"sinceId": args.since}))
            elif args.action == "start":
                wks = [k.strip() for k in args.watch.split(",") if k.strip()] if args.watch else None
                _print_json(client.request(
                    "POST",
                    "/api/engine/sentinel/start",
                    json_body={
                        "watchKeys": wks,
                        "intervalSec": args.interval,
                        "autoReplan": not args.no_replan,
                        "enableBeep": not args.no_beep,
                    },
                ))
            elif args.action == "stop":
                _print_json(client.request("POST", "/api/engine/sentinel/stop"))
            elif args.action == "tick":
                _print_json(client.request("POST", "/api/engine/sentinel/tick", timeout=60.0))
            return 0

        if args.cmd == "class-curriculum":
            if args.action == "subjects":
                _print_json(client.request("GET", "/api/academic/class-curriculum/subjects", params={"departmentNum": args.dept}))
            elif args.action == "classes":
                _print_json(client.request(
                    "GET",
                    "/api/academic/class-curriculum/classes",
                    params={"departmentNum": args.dept, "subjectNum": args.subject, "yearNum": args.year},
                ))
            elif args.action == "schedule":
                if not args.class_code:
                    raise RuntimeError("schedule 需要 --class-code")
                _print_json(client.request(
                    "GET",
                    "/api/academic/class-curriculum/schedule",
                    params={"planCode": args.term, "classCode": args.class_code},
                ))
            return 0

    except Exception as exc:
        if args.json:
            _print_json({"success": False, "error": str(exc)})
        else:
            print(f"[错误] {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
