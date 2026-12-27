"""
SCU-Blade v3.0 核心领域数据模型
- 24 周精确位掩码时间片 (TimeSlot)
- 多行排课自动合并的标准化课程班次 (CourseSection)
- 学生档案与选课硬规则 (StudentProfile)
- 严格溯源分级口碑库条目 (ReputationEntry)
- 调度方案、冲突矩阵与哨兵事件模型 (SchedulePlan / SentinelEvent)
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

DAY_NAMES = {
    1: "周一",
    2: "周二",
    3: "周三",
    4: "周四",
    5: "周五",
    6: "周六",
    7: "周日",
}

TRUST_LEVELS = (
    "verified_teacher",         # 课程+任课教师均在用户上下文(小红书/集市/原收藏/点名)中明确核实
    "verified_course_only",     # 课程名在用户上下文中明确推荐，但来源未写明具体教师
    "teacher_changed_warning",  # 上下文推荐了该课程的A老师，但本学期URP为B老师（默认不混入）
    "caution",                  # 已知谨慎/一般评价（如高分需每节发言、给分偏低）
    "blacklisted",              # 用户或口碑明确拉黑避雷
)


@dataclass
class TimeSlot:
    day: int                    # 1..7 (周一..周日), 0=无固定时间
    start_session: int          # 1..12, 0=无固定节次
    end_session: int            # 1..12
    week_mask: int              # 24位整数位掩码: bit (w-1) == 1 表示第 w 周上课
    weeks_desc: str = ""        # 如 "1-16周" / "4-18周双周"
    campus: str = ""
    building: str = ""
    classroom: str = ""

    @property
    def is_scheduled(self) -> bool:
        return self.day >= 1 and self.start_session >= 1 and self.end_session >= self.start_session and self.week_mask > 0

    @property
    def session_mask(self) -> int:
        if not self.is_scheduled:
            return 0
        mask = 0
        for s in range(self.start_session, self.end_session + 1):
            mask |= 1 << (s - 1)
        return mask

    def weeks_list(self) -> List[int]:
        return [w for w in range(1, 25) if (self.week_mask >> (w - 1)) & 1]

    def conflicts_with(self, other: "TimeSlot") -> bool:
        if not self.is_scheduled or not other.is_scheduled:
            return False
        if self.day != other.day:
            return False
        if self.start_session > other.end_session or other.start_session > self.end_session:
            return False
        return (self.week_mask & other.week_mask) != 0

    def overlap_detail(self, other: "TimeSlot") -> Optional[str]:
        if not self.conflicts_with(other):
            return None
        s = max(self.start_session, other.start_session)
        e = min(self.end_session, other.end_session)
        common_mask = self.week_mask & other.week_mask
        common_weeks = [w for w in range(1, 25) if (common_mask >> (w - 1)) & 1]
        if len(common_weeks) > 4:
            w_str = f"第{common_weeks[0]}-{common_weeks[-1]}周等{len(common_weeks)}周"
        else:
            w_str = "第" + ",".join(str(w) for w in common_weeks) + "周"
        return f"{DAY_NAMES.get(self.day, f'周{self.day}')}第{s}-{e}节({w_str})"

    def format_short(self) -> str:
        if not self.is_scheduled:
            return self.weeks_desc or "无固定时间"
        d_str = DAY_NAMES.get(self.day, f"周{self.day}")
        s_str = f"{self.start_session}-{self.end_session}节" if self.end_session != self.start_session else f"{self.start_session}节"
        w_str = f"({self.weeks_desc})" if self.weeks_desc else ""
        return f"{d_str} {s_str}{w_str}"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "TimeSlot":
        return cls(
            day=int(d.get("day", 0) or 0),
            start_session=int(d.get("start_session", 0) or 0),
            end_session=int(d.get("end_session", 0) or 0),
            week_mask=int(d.get("week_mask", 0) or 0),
            weeks_desc=str(d.get("weeks_desc") or ""),
            campus=str(d.get("campus") or ""),
            building=str(d.get("building") or ""),
            classroom=str(d.get("classroom") or ""),
        )


@dataclass
class CourseSection:
    course_id: str                              # kch 课程号 (大写去空格)
    seq_no: str                                 # kxh 课序号 (两位补零如 "02")
    name: str                                   # kcm 课程名
    teacher: str = ""                           # skjs 完整教师字符串 (保留原多人名单，去首尾空格)
    credit: float = 0.0                         # xf 学分
    campus: str = ""                            # kkxqm / xqm 校区
    college: str = ""                           # kkxsjc 开课学院
    category: str = ""                          # kclbmc 课程类别1
    category2: str = ""                         # tskclbmc / tykclbmc / kclbmc2 课程类别2
    exam_type: str = ""                         # kslxmc: 考试 / 考查 / ""
    course_property: str = ""                   # kcxzmc: 必修 / 选修 / 任选
    capacity: int = 0                           # bkskrl 课容量
    seats_free: int = 0                         # bkskyl 课余量
    restriction: str = ""                       # xkxzsm 选课限制说明
    plan_id: str = ""                           # zxjxjhh 执行教学计划号 (如 2026-2027-2-1)
    status_code: str = ""                       # 001=选中, 016=置入/预选
    status_name: str = ""                       # 已选中 / 置入 / 预选
    slots: List[TimeSlot] = field(default_factory=list)
    keywords: List[str] = field(default_factory=list)

    @property
    def key(self) -> str:
        return f"{self.course_id.upper()}_{self.seq_no.zfill(2)}"

    @property
    def kc_id(self) -> str:
        return f"{self.course_id}_{self.seq_no}_{self.plan_id}" if self.plan_id else f"{self.course_id}_{self.seq_no}"

    @property
    def teacher_clean(self) -> str:
        return self.teacher.replace("*", "").strip()

    @property
    def teachers_list(self) -> List[str]:
        raw = self.teacher.replace("*", " ").replace(",", " ").replace("，", " ").replace("/", " ")
        return [t.strip() for t in raw.split() if t.strip()]

    @property
    def schedule_summary(self) -> str:
        if not self.slots:
            return "无固定时间"
        seen: List[str] = []
        for s in self.slots:
            txt = s.format_short()
            if txt not in seen:
                seen.append(txt)
        return " ; ".join(seen)

    def conflicts_with(self, other: "CourseSection") -> List[str]:
        reasons: List[str] = []
        for a in self.slots:
            for b in other.slots:
                detail = a.overlap_detail(b)
                if detail and detail not in reasons:
                    reasons.append(detail)
        return reasons

    def to_dict(self) -> Dict[str, Any]:
        return {
            "key": self.key,
            "course_id": self.course_id,
            "seq_no": self.seq_no,
            "name": self.name,
            "teacher": self.teacher,
            "credit": self.credit,
            "campus": self.campus,
            "college": self.college,
            "category": self.category,
            "category2": self.category2,
            "exam_type": self.exam_type,
            "course_property": self.course_property,
            "capacity": self.capacity,
            "seats_free": self.seats_free,
            "restriction": self.restriction,
            "plan_id": self.plan_id,
            "status_code": self.status_code,
            "status_name": self.status_name,
            "schedule_summary": self.schedule_summary,
            "slots": [s.to_dict() for s in self.slots],
            "keywords": list(self.keywords),
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "CourseSection":
        return cls(
            course_id=str(d.get("course_id") or "").strip().upper(),
            seq_no=str(d.get("seq_no") or "").strip().zfill(2) if str(d.get("seq_no") or "").strip() else "",
            name=str(d.get("name") or "").strip(),
            teacher=str(d.get("teacher") or "").strip(),
            credit=float(d.get("credit") or 0.0),
            campus=str(d.get("campus") or "").strip(),
            college=str(d.get("college") or "").strip(),
            category=str(d.get("category") or "").strip(),
            category2=str(d.get("category2") or "").strip(),
            exam_type=str(d.get("exam_type") or "").strip(),
            course_property=str(d.get("course_property") or "").strip(),
            capacity=int(d.get("capacity") or 0),
            seats_free=int(d.get("seats_free") or 0),
            restriction=str(d.get("restriction") or "").strip(),
            plan_id=str(d.get("plan_id") or "").strip(),
            status_code=str(d.get("status_code") or "").strip(),
            status_name=str(d.get("status_name") or "").strip(),
            slots=[TimeSlot.from_dict(s) for s in (d.get("slots") or []) if isinstance(s, dict)],
            keywords=[str(k) for k in (d.get("keywords") or []) if k],
        )


@dataclass
class StudentProfile:
    student_id: str = ""
    name: str = ""
    college: str = ""
    major: str = ""
    major_code: str = ""
    class_major_code: str = ""
    department_num: str = ""
    grade: str = ""                                 # 如 "2025级"
    study_type: str = "主修"
    gender: str = "男"                              # "男" | "女" | ""
    campus: str = "江安"
    target_term: str = "2026-2027-2-1"
    student_tags: List[str] = field(default_factory=list)   # 如 ["强基计划"]，空表示普通主修生
    credit_cap: float = 32.0
    exempted_english: bool = True
    ge_needed_courses: int = 1
    cross_major_needed_credits: float = 4.0
    cross_major_combos: List[str] = field(default_factory=lambda: ["3+1", "2+2"])
    no_exam_for_electives: bool = True
    strict_verified_only: bool = True
    completed_course_names: List[str] = field(default_factory=list)
    completed_course_ids: List[str] = field(default_factory=list)
    pe_priority_rules: List[Dict[str, Any]] = field(default_factory=list)
    maogai_priority_sections: List[Dict[str, Any]] = field(default_factory=list)
    must_keep_course_ids: List[str] = field(default_factory=list)
    always_chase_keys: List[str] = field(default_factory=list)
    preselect_reserved_slots: List[Dict[str, Any]] = field(default_factory=list)
    exports_mirror_dir: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "StudentProfile":
        valid_fields = {f for f in cls.__dataclass_fields__}
        filtered = {k: v for k, v in d.items() if k in valid_fields}
        return cls(**filtered)


@dataclass
class ReputationEntry:
    entry_id: str
    course_name: str
    course_id: str = ""
    seq_no: str = ""
    teachers: List[str] = field(default_factory=list)
    category_hint: str = ""                 # ge | cross_major | pe | maogai | required | general
    trust_level: str = "verified_teacher"   # TRUST_LEVELS
    source_type: str = "xiaohongshu"        # xiaohongshu | campus_market | user_zip | user_confirmed
    priority: int = 50                      # 越小优先级越高 (1..999)
    notes: str = ""
    tags: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "ReputationEntry":
        return cls(
            entry_id=str(d.get("entry_id") or "").strip(),
            course_name=str(d.get("course_name") or "").strip(),
            course_id=str(d.get("course_id") or "").strip().upper(),
            seq_no=str(d.get("seq_no") or "").strip(),
            teachers=[str(t).strip() for t in (d.get("teachers") or []) if str(t).strip()],
            category_hint=str(d.get("category_hint") or "").strip(),
            trust_level=str(d.get("trust_level") or "verified_teacher").strip(),
            source_type=str(d.get("source_type") or "xiaohongshu").strip(),
            priority=int(d.get("priority", 50)),
            notes=str(d.get("notes") or "").strip(),
            tags=[str(t).strip() for t in (d.get("tags") or []) if str(t).strip()],
        )


@dataclass
class EligibilityResult:
    eligible: bool
    reasons: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class SentinelEvent:
    event_id: int
    timestamp: str
    event_type: str      # COURSE_DROPPED | COURSE_ENROLLED | SEAT_AVAILABLE | PLAN_UPDATED | SESSION_EXPIRED | INFO
    severity: str        # CRITICAL | HIGH | INFO | WARNING
    message: str
    payload: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
