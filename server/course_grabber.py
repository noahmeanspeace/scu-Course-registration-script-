"""
SCU-Blade v3.0 教务选课只读查询适配器 (替代原 1168 行 OCR 暴力提交模块)
安全改造：
- 彻底移除 ddddocr 验证码自动识别与 checkInputCodeAndSubmit 后台提交循环
- 仅保留只读查询能力：阶段元数据 (PHASE_META)、专业计划号探测 (fetch_major_id)、
  关键词查课 (search_courses)、已选课程查询 (get_selected_courses)
- 所有智能决策、冲突校验、双向互斥、只读哨兵监控与 F12 脚本编译由 server/engine/ 提供
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

import requests

from storage_utils import write_json_atomic

logger = logging.getLogger("SCUReadOnlyCatalog")

BASE_URL = "http://zhjw.scu.edu.cn"
COURSE_SELECT_URL = f"{BASE_URL}/student/courseSelect/courseSelect/index"
FREE_COURSE_SELECT_URL = f"{BASE_URL}/student/courseSelect/freeCourse/courseList"
PLAN_COURSE_SELECT_URL = f"{BASE_URL}/student/courseSelect/planCourse/courseList"
DEPART_COURSE_SELECT_URL = f"{BASE_URL}/student/courseSelect/departCourse/courseList"
SCHOOL_COURSE_SELECT_URL = f"{BASE_URL}/student/courseSelect/schoolCourse/courseList"

_FAJHH_PATTERNS = tuple(
    re.compile(p)
    for p in (
        r"fajhh=(\d+)",
        r"name[\"']fajhh[\"']\s+value[\"'](\d+)[\"']",
        r"value[\"'](\d+)[\"']\s+name[\"']fajhh[\"']",
        r"fajhh\s*=\s*[\"'](\d+)[\"']",
        r"fajhh[\"']?\s*:\s*[\"']?(\d+)[\"']?",
    )
)

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "X-Requested-With": "XMLHttpRequest",
    "Referer": COURSE_SELECT_URL,
}

PHASE_META = {
    "free": {
        "id": "free",
        "name": "自由选课(正选/补退选)",
        "dealType": "5",
        "url": FREE_COURSE_SELECT_URL,
        "listKey": "rwRxkZlList",
        "needMajorId": False,
    },
    "plan": {
        "id": "plan",
        "name": "培养方案选课",
        "dealType": "2",
        "url": PLAN_COURSE_SELECT_URL,
        "listKey": "rwfalist",
        "needMajorId": True,
    },
    "depart": {
        "id": "depart",
        "name": "院系课程",
        "dealType": "4",
        "url": DEPART_COURSE_SELECT_URL,
        "listKey": "rwXirxkZlList",
        "needMajorId": True,
    },
    "school": {
        "id": "school",
        "name": "校级公选课",
        "dealType": "3",
        "url": SCHOOL_COURSE_SELECT_URL,
        "listKey": "rwXarxkZlList",
        "needMajorId": False,
    },
}


@dataclass
class CourseItem:
    course_id: str
    seq_no: str
    name: str
    teacher: str = ""
    seats_free: int = 0
    capacity: int = 0
    classroom: str = ""
    plan_id: str = ""
    schedule: str = ""
    credit: float = 0.0
    campus: str = ""
    course_category: str = ""
    restriction: str = ""
    raw: dict = field(default_factory=dict)

    @property
    def kc_id(self) -> str:
        if self.plan_id:
            return f"{self.course_id}_{self.seq_no}_{self.plan_id}"
        return f"{self.course_id}_{self.seq_no}"

    @property
    def display_id(self) -> str:
        return f"{self.course_id}_{self.seq_no}"

    @classmethod
    def from_raw(cls, raw: dict) -> "CourseItem":
        c_id = str(raw.get("kch") or raw.get("KCH") or raw.get("courseNum") or "").strip()
        c_seq = str(raw.get("kxh") or raw.get("KXH") or raw.get("classNum") or "").strip()
        name = str(raw.get("kcm") or raw.get("KCM") or "").strip()
        teacher = str(raw.get("skjs") or raw.get("SKJS") or "").strip().rstrip("*")
        try:
            free = int(raw.get("bkskyl") or raw.get("BKSKYL") or 0)
        except (ValueError, TypeError):
            free = 0
        try:
            cap = int(raw.get("bkskrl") or raw.get("BKSKRL") or 0)
        except (ValueError, TypeError):
            cap = 0
        try:
            credit = float(raw.get("xf") or raw.get("XF") or 0.0)
        except (ValueError, TypeError):
            credit = 0.0

        classroom = str(raw.get("jasm") or raw.get("JASM") or "").strip()
        plan_id = str(raw.get("zxjxjhh") or raw.get("ZXJXJHH") or raw.get("termCode") or "").strip()
        campus = str(raw.get("kkxqm") or raw.get("xqm") or raw.get("xq") or raw.get("XQ") or "").strip()
        cat = str(raw.get("kclbmc") or raw.get("KCLBMC") or "").strip()
        restriction = str(raw.get("xkxzsm") or raw.get("XKXZSM") or "").strip()

        schedule = ""
        day = raw.get("skxq") or raw.get("SKXQ") or ""
        start = raw.get("skjc") or raw.get("SKJC") or ""
        cont = raw.get("cxjc") or raw.get("CXJC") or ""
        weeks = raw.get("zcsm") or raw.get("ZCSM") or ""
        if day and start:
            day_map = {"1": "周一", "2": "周二", "3": "周三", "4": "周四", "5": "周五", "6": "周六", "7": "周日"}
            day_name = day_map.get(str(day), f"周{day}")
            try:
                duration = int(str(cont)) if cont else 1
                end = int(str(start)) + duration - 1
                schedule = f"{day_name} 第{start}-{end}节 {weeks}".strip()
            except Exception:
                schedule = f"{day_name} 第{start}节 {weeks}".strip()

        return cls(
            course_id=c_id,
            seq_no=c_seq,
            name=name,
            teacher=teacher,
            seats_free=free,
            capacity=cap,
            classroom=classroom,
            plan_id=plan_id,
            schedule=schedule,
            credit=credit,
            campus=campus,
            course_category=cat,
            restriction=restriction,
            raw=raw,
        )


@dataclass
class GrabConfig:
    phase: str = "free"
    major_id: str = ""


class CourseGrabberManager:
    """只读选课目录查询器（兼容原导出名，彻底移除后台 OCR 自动提交与验证码绕过）"""

    def __init__(self, data_dir: str):
        self.data_dir = data_dir
        self.config_file = os.path.join(data_dir, "grab_config.json")
        self._lock = threading.RLock()
        self.config = GrabConfig()
        self._select_page_warm_at: Dict[int, float] = {}
        self._load_config()

    def _load_config(self) -> None:
        try:
            if os.path.exists(self.config_file):
                with open(self.config_file, "r", encoding="utf-8") as f:
                    d = json.load(f)
                    self.config = GrabConfig(
                        phase=str(d.get("phase", "free")),
                        major_id=str(d.get("major_id", "")),
                    )
        except Exception:
            pass

    def save_config(self, new_cfg: Optional[GrabConfig] = None) -> None:
        if new_cfg:
            self.config = new_cfg
        try:
            write_json_atomic(self.config_file, asdict(self.config))
        except Exception:
            pass

    def fetch_major_id(self, session: requests.Session, auto_save: bool = True) -> Optional[str]:
        try:
            resp = session.get(COURSE_SELECT_URL, headers=HTTP_HEADERS, timeout=12)
            self._select_page_warm_at[id(session)] = time.monotonic()
            html = resp.text
            for pat in _FAJHH_PATTERNS:
                m = pat.search(html)
                if m:
                    fajhh = m.group(1)
                    if auto_save and fajhh:
                        self.config.major_id = fajhh
                        self.save_config()
                    return fajhh
        except Exception as e:
            logger.warning(f"探测方案计划号异常: {e}")
        return self.config.major_id or None

    def search_courses(
        self,
        session: requests.Session,
        keyword: str,
        phase: str = "free",
        major_id: str = "",
    ) -> List[CourseItem]:
        clean_kw = keyword.strip()
        if not clean_kw:
            return []
        meta = PHASE_META.get(phase, PHASE_META["free"])
        fajhh = major_id.strip() or self.config.major_id or ""
        is_kch = clean_kw.replace(" ", "").isalnum() and clean_kw[:6].isdigit()

        payload = {
            "kkxsh": "",
            "kch": clean_kw if is_kch else "",
            "kcm": "" if is_kch else clean_kw,
            "skjs": "",
            "kclbdm": "",
            "xq": "0",
            "jc": "0",
        }
        if meta["needMajorId"] and fajhh:
            payload["fajhh"] = fajhh

        sid = id(session)
        now_mono = time.monotonic()
        if (now_mono - self._select_page_warm_at.get(sid, 0.0)) > 60.0:
            try:
                session.get(COURSE_SELECT_URL, headers=HTTP_HEADERS, timeout=10)
                self._select_page_warm_at[sid] = now_mono
            except Exception:
                pass

        resp = session.post(meta["url"], data=payload, headers=HTTP_HEADERS, timeout=15)
        if resp.status_code != 200 or "login" in resp.url:
            raise RuntimeError("教务系统会话已过期，请重新微信扫码登录")

        raw_text = resp.text.strip()
        if not raw_text or "login" in raw_text[:300]:
            raise RuntimeError("教务系统会话已过期，请重新微信扫码登录")

        data = json.loads(raw_text)
        raw_list = data.get(meta["listKey"], []) if isinstance(data, dict) else []
        if isinstance(raw_list, str):
            raw_list = json.loads(raw_list) if raw_list.strip() else []
        if not isinstance(raw_list, list):
            raw_list = []

        results = [CourseItem.from_raw(item) for item in raw_list if isinstance(item, dict)]
        if not is_kch:
            kw_low = clean_kw.lower()
            results = [
                c for c in results
                if kw_low in c.name.lower() or kw_low in c.teacher.lower() or kw_low in c.course_id.lower()
            ]
        return results

    def get_selected_courses(self, session: requests.Session) -> List[Dict[str, Any]]:
        payload = {"kkxsh": "", "kch": "", "kcm": "", "skjs": "", "kclbdm": "", "xq": "0", "jc": "0"}
        resp = session.post(FREE_COURSE_SELECT_URL, data=payload, headers=HTTP_HEADERS, timeout=12)
        if resp.status_code != 200:
            return []
        data = json.loads(resp.text)
        raw_selected = data.get("yxkclist", "")
        if isinstance(raw_selected, str) and raw_selected:
            selected_list = json.loads(raw_selected)
        elif isinstance(raw_selected, list):
            selected_list = raw_selected
        else:
            return []

        results = []
        for item in selected_list:
            if not isinstance(item, dict):
                continue
            id_obj = item.get("id", {})
            if isinstance(id_obj, dict):
                c_num = str(id_obj.get("coureNumber") or "")
                c_seq = str(id_obj.get("coureSequenceNumber") or "")
            else:
                c_num = str(item.get("coureNumber") or "")
                c_seq = str(item.get("coureSequenceNumber") or "")
            status_code = str(item.get("selectCourseStatusCode") or "")
            results.append({
                "courseId": c_num,
                "seqNo": c_seq,
                "name": str(item.get("courseName") or ""),
                "teacher": str(item.get("attendClassTeacher") or "").rstrip("* "),
                "credit": float(item.get("unit") or 0.0),
                "status": status_code,
                "statusName": "已选中" if status_code == "001" else str(item.get("selectCourseStatusName") or "处理中"),
                "raw": item,
            })
        return results

    def get_status_overview(self) -> Dict[str, Any]:
        return {
            "mode": "READ_ONLY_CATALOG",
            "isRunning": False,
            "elapsedFormatted": "00:00:00",
            "duration": "00:00:00",
            "hasScheduled": False,
            "isScheduled": False,
            "phase": self.config.phase,
            "majorId": self.config.major_id,
            "note": "已彻底移除后台 OCR 自动提交；请使用 /api/engine/* 智能调度、只读哨兵与 F12 脚本编译",
        }

    def get_scheduled_status(self) -> Dict[str, Any]:
        return {
            "hasScheduled": False,
            "isScheduled": False,
            "scheduledTime": "",
            "targetDateTime": "",
            "remainingSeconds": 0.0,
            "isWaiting": False,
            "formattedCountdown": "",
        }


try:
    from path_utils import get_data_dir

    _DEFAULT_DATA_DIR = get_data_dir()
except Exception:
    _DEFAULT_DATA_DIR = os.path.join(os.path.dirname(__file__), "data")

grabber_manager = CourseGrabberManager(_DEFAULT_DATA_DIR)
