"""
SCU-Blade v3.0 数学规则引擎
1. 24 周精确位掩码解析 (支持 skzc 二进制串、中文周次描述如 "1-16周" / "4-18周双周" / "2,11,13周" / "第14周")
2. 多行 URP 原始记录合并为标准 CourseSection (绝不拆散多时间段课程)
3. 详尽的川大 xkxzsm 选课限制解析 (院系/专业/班级/年级/修读类型/特殊学生标签/性别/校区/禁止项)
4. 跨专(双栏为空且非本院非体育非国家统一课) / 通识 / 美育 / 考试类型精准分类
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .models import CourseSection, EligibilityResult, StudentProfile, TimeSlot

_RE_BINARY_WEEKS = re.compile(r"^[01]{8,24}$")
_RE_RANGE_WEEKS = re.compile(r"(\d+)\s*[-~至]\s*(\d+)\s*周?(单周|双周|单|双)?")
_RE_SINGLE_WEEK = re.compile(r"(?<!\d)(\d{1,2})(?!\d)")
_RE_CLAUSE_SPLIT = re.compile(r"(?=(?:不允许|禁止|允许)(?:院系专业|院系|专业|班级|年级|修读类型|学生标签|特殊学生类型|性别|修读方案))")


def parse_week_mask(skzc: Any = "", zcsm: Any = "", default_end_week: int = 16) -> int:
    """将 URP skzc (24位01串) 或 zcsm (中文描述) 精准解析为 24 位整数位掩码"""
    raw_bin = str(skzc or "").strip()
    if _RE_BINARY_WEEKS.match(raw_bin):
        mask = 0
        for idx, ch in enumerate(raw_bin[:24]):
            if ch == "1":
                mask |= 1 << idx
        if mask > 0:
            return mask

    desc = str(zcsm or "").strip()
    if desc:
        mask = 0
        # 处理逗号/顿号/空格分隔的混合表达式，如 "1-2,6-14周" / "2,11,13周" / "4-18周双周"
        parity_global = ""
        if "双周" in desc or desc.endswith("双"):
            parity_global = "even"
        elif "单周" in desc or desc.endswith("单"):
            parity_global = "odd"

        tokens = re.split(r"[,，、;；\s]+", desc)
        for tok in tokens:
            t = tok.strip()
            if not t:
                continue
            m = _RE_RANGE_WEEKS.search(t)
            if m:
                a, b = int(m.group(1)), int(m.group(2))
                p = m.group(3) or ""
                step = 2 if ("单" in p or "双" in p or parity_global) else 1
                want_odd = ("单" in p) or (not p and parity_global == "odd")
                want_even = ("双" in p) or (not p and parity_global == "even")
                for w in range(max(1, a), min(24, b) + 1):
                    if want_odd and w % 2 == 0:
                        continue
                    if want_even and w % 2 == 1:
                        continue
                    mask |= 1 << (w - 1)
                continue
            for sm in _RE_SINGLE_WEEK.finditer(t):
                w = int(sm.group(1))
                if 1 <= w <= 24:
                    mask |= 1 << (w - 1)
        if mask > 0:
            return mask

    # 兜底默认 1..default_end_week 周
    mask = 0
    for w in range(1, min(24, max(1, default_end_week)) + 1):
        mask |= 1 << (w - 1)
    return mask


def build_slot_from_raw(raw: Dict[str, Any]) -> TimeSlot:
    """从 URP 选课列表行 (rwRxkZlList) 或已选课 timeAndPlaceList 条目构建 TimeSlot"""
    day_val = raw.get("skxq") if raw.get("skxq") not in (None, "") else raw.get("classDay")
    start_val = raw.get("skjc") if raw.get("skjc") not in (None, "") else raw.get("classSessions")
    cont_val = raw.get("cxjc") if raw.get("cxjc") not in (None, "") else raw.get("continuingSession")
    skzc = raw.get("skzc") if raw.get("skzc") not in (None, "") else raw.get("classWeek")
    zcsm = raw.get("zcsm") if raw.get("zcsm") not in (None, "") else raw.get("weekDescription")

    try:
        day = int(str(day_val).strip()) if day_val not in (None, "") else 0
    except ValueError:
        day = 0
    try:
        start = int(str(start_val).strip()) if start_val not in (None, "") else 0
    except ValueError:
        start = 0
    try:
        cont = int(str(cont_val).strip()) if cont_val not in (None, "") else 1
    except ValueError:
        cont = 1

    end = start + max(1, cont) - 1 if start > 0 else 0
    w_mask = parse_week_mask(skzc, zcsm) if (day > 0 and start > 0) else 0
    campus = str(raw.get("kkxqm") or raw.get("xqm") or raw.get("campusName") or "").strip()
    building = str(raw.get("jxlm") or raw.get("teachingBuildingName") or "").strip()
    classroom = str(raw.get("jasm") or raw.get("classroomName") or "").strip()

    return TimeSlot(
        day=day,
        start_session=start,
        end_session=end,
        week_mask=w_mask,
        weeks_desc=str(zcsm or "").strip(),
        campus=campus,
        building=building,
        classroom=classroom,
    )


def merge_raw_rows_to_sections(
    rows: Iterable[Dict[str, Any]],
    keyword: str = "",
) -> Dict[str, CourseSection]:
    """
    将 URP 选课查询返回的原始多行数据合并为以 kch_kxh 为键的 CourseSection 字典。
    自动去重相同 (day, start, end, week_mask) 的时间片，保留完整的跨周/多时段排课。
    """
    merged: Dict[str, CourseSection] = {}
    for item in rows:
        if not isinstance(item, dict):
            continue
        raw = item.get("raw") if isinstance(item.get("raw"), dict) else item
        # 兼容选课查询行 (kch/kxh) 与已选课程行 (id.coureNumber/coureSequenceNumber)
        id_obj = raw.get("id") if isinstance(raw.get("id"), dict) else {}
        kch = str(
            raw.get("kch") or raw.get("KCH") or id_obj.get("coureNumber") or item.get("courseId") or ""
        ).strip().upper()
        kxh = str(
            raw.get("kxh") or raw.get("KXH") or id_obj.get("coureSequenceNumber") or item.get("seqNo") or ""
        ).strip()
        if not kch or not kxh:
            continue
        kxh_pad = kxh.zfill(2) if kxh.isdigit() else kxh
        key = f"{kch}_{kxh_pad}"

        name = str(raw.get("kcm") or raw.get("KCM") or raw.get("courseName") or item.get("name") or "").strip()
        teacher = str(
            raw.get("skjs") or raw.get("SKJS") or raw.get("attendClassTeacher") or item.get("teacher") or ""
        ).strip()
        try:
            credit = float(raw.get("xf") if raw.get("xf") not in (None, "") else (raw.get("unit") or item.get("credit") or 0.0))
        except (ValueError, TypeError):
            credit = 0.0
        try:
            cap = int(raw.get("bkskrl") or raw.get("BKSKRL") or item.get("capacity") or 0)
        except (ValueError, TypeError):
            cap = 0
        try:
            rem = int(raw.get("bkskyl") if raw.get("bkskyl") not in (None, "") else (item.get("seatsFree") or 0))
        except (ValueError, TypeError):
            rem = 0

        campus = str(raw.get("kkxqm") or raw.get("xqm") or item.get("campus") or "").strip()
        college = str(raw.get("kkxsjc") or raw.get("kkxsm") or "").strip()
        cat1 = str(raw.get("kclbmc") or raw.get("courseCategoryName") or item.get("courseCategory") or "").strip()
        cat2 = str(raw.get("tskclbmc") or raw.get("tykclbmc") or raw.get("kclbmc2") or "").strip()
        exam = str(raw.get("kslxmc") or raw.get("examTypeName") or "").strip()
        prop = str(raw.get("kcxzmc") or raw.get("coursePropertiesName") or "").strip()
        restr = str(raw.get("xkxzsm") or raw.get("restrictedCondition") or item.get("restriction") or "").strip()
        plan_id = str(
            raw.get("zxjxjhh") or id_obj.get("executiveEducationPlanNumber") or item.get("planId") or ""
        ).strip()
        status_code = str(raw.get("selectCourseStatusCode") or item.get("status") or "").strip()
        status_name = str(raw.get("selectCourseStatusName") or item.get("statusName") or "").strip()

        # 提取时间片（支持已选课 timeAndPlaceList 与查询行单条排课）
        new_slots: List[TimeSlot] = []
        tp_list = raw.get("timeAndPlaceList")
        if isinstance(tp_list, list) and tp_list:
            for tp in tp_list:
                if isinstance(tp, dict):
                    s = build_slot_from_raw(tp)
                    if s.campus and not campus:
                        campus = s.campus
                    new_slots.append(s)
        else:
            s = build_slot_from_raw(raw)
            if s.is_scheduled:
                new_slots.append(s)

        if key not in merged:
            merged[key] = CourseSection(
                course_id=kch,
                seq_no=kxh_pad,
                name=name,
                teacher=teacher,
                credit=credit,
                campus=campus,
                college=college,
                category=cat1,
                category2=cat2,
                exam_type=exam,
                course_property=prop,
                capacity=cap,
                seats_free=rem,
                restriction=restr,
                plan_id=plan_id,
                status_code=status_code,
                status_name=status_name,
                slots=[],
                keywords=[keyword] if keyword else [],
            )
        sec = merged[key]
        if keyword and keyword not in sec.keywords:
            sec.keywords.append(keyword)
        # 若新行含更完整元数据则补充
        if not sec.campus and campus:
            sec.campus = campus
        if not sec.college and college:
            sec.college = college
        if not sec.exam_type and exam:
            sec.exam_type = exam
        if not sec.category and cat1:
            sec.category = cat1
        if not sec.category2 and cat2:
            sec.category2 = cat2
        if cap > sec.capacity:
            sec.capacity = cap
        # 始终刷新实时余量（最新查询优先）
        if raw.get("bkskyl") not in (None, ""):
            sec.seats_free = rem

        existing_sigs = {(sl.day, sl.start_session, sl.end_session, sl.week_mask) for sl in sec.slots}
        for sl in new_slots:
            sig = (sl.day, sl.start_session, sl.end_session, sl.week_mask)
            if sig not in existing_sigs:
                sec.slots.append(sl)
                existing_sigs.add(sig)

    return merged


def classify_section(section: CourseSection, profile: StudentProfile) -> Dict[str, Any]:
    """
    精准分类川大课程属性：
    - is_pe: 体育课 (888007010* 或课名以 体育- 开头)
    - is_english: 英语类课程
    - is_ge: 通识核心 / 文化素质公选 / 通识教育先导课 / 美育
    - is_aesthetic: 是否明确属于美育/艺术人文类
    - is_cross_major: 川大跨专认定硬条件 -> 课程类别两栏 (kclbmc & tskclbmc/kclbmc2) 均为空，
                      且非本学院、非体育、非国家统一思政/军理/英语
    - is_exam: URP 明确标注 考试
    """
    cat1 = (section.category or "").strip()
    cat2 = (section.category2 or "").strip()
    name = section.name or ""
    kch = section.course_id.upper()
    college = section.college or ""

    is_pe = kch.startswith("888007010") or name.startswith("体育-")
    is_maogai = kch == "107446030" or "毛泽东思想和中国特色社会主义" in name
    is_xigai = kch == "107447030" or "习近平新时代中国特色社会主义" in name
    is_ideology = is_maogai or is_xigai or kch == "107118000" or cat1 == "国家统一课"
    is_english = any(tok in name for tok in ("大学英语", "学术英语", "跨文化实用交际英语", "通用学术英语"))

    is_ge = (
        ("通识" in cat1)
        or ("文化素质" in cat1)
        or ("通识" in cat2)
        or ("文化素质" in cat2)
        or kch.startswith("99900")
    )
    is_aesthetic = (
        ("美育" in name)
        or ("艺术" in cat1)
        or ("艺术" in cat2)
        or ("美学" in name)
        or ("音乐" in name)
        or ("美术" in name)
        or ("编剧" in name)
        or ("戏剧" in name)
    )

    home_college = (profile.college or "").strip()
    same_college = bool(home_college and college and (home_college in college or college in home_college))
    is_cross_major = (
        not cat1
        and not cat2
        and not is_pe
        and not is_ideology
        and not is_english
        and not same_college
        and (section.course_property != "必修")
    )

    is_exam = (section.exam_type or "").strip() == "考试"
    is_no_exam = not is_exam

    if is_pe:
        bucket = "pe"
    elif is_maogai:
        bucket = "maogai"
    elif is_ideology:
        bucket = "ideology"
    elif is_ge:
        bucket = "ge"
    elif is_cross_major:
        bucket = "cross_major"
    elif same_college:
        bucket = "major"
    else:
        bucket = "other"

    return {
        "bucket": bucket,
        "is_pe": is_pe,
        "is_maogai": is_maogai,
        "is_xigai": is_xigai,
        "is_ideology": is_ideology,
        "is_english": is_english,
        "is_ge": is_ge,
        "is_aesthetic": is_aesthetic,
        "is_cross_major": is_cross_major,
        "is_exam": is_exam,
        "is_no_exam": is_no_exam,
    }


def evaluate_eligibility(section: CourseSection, profile: StudentProfile) -> EligibilityResult:
    """
    严格按川大教务处 xkxzsm 规则与学生档案判定是否可选。
    绝不漏判：院系专业、特殊学生标签(强基/拔尖/吴玉章)、年级、修读类型、性别、班级、校区。
    """
    reasons: List[str] = []
    warnings: List[str] = []

    # 1. 校区校验
    if profile.campus and section.campus and section.campus != profile.campus:
        reasons.append(f"校区不符({section.campus}≠{profile.campus})")

    # 2. 解析 xkxzsm 选课限制
    raw_xz = (section.restriction or "").replace("\r", "\n")
    # 剥离分号后的教学备注（如 ";14-15周实践，不在课堂上课"）
    rule_part = raw_xz.split(";", 1)[0].strip()
    if rule_part:
        clauses = [c.strip() for c in _RE_CLAUSE_SPLIT.split(rule_part) if c.strip()]
        allowed_grades: List[str] = []
        allowed_tags: List[str] = []
        allowed_depts: List[str] = []
        allowed_majors: List[str] = []
        allowed_study_types: List[str] = []
        allowed_genders: List[str] = []
        allowed_classes: List[str] = []
        allowed_plans: List[str] = []
        forbidden_chunks: List[str] = []

        for cl in clauses:
            clean = re.sub(r"\s+", " ", cl).strip()
            if clean.startswith(("不允许", "禁止")):
                forbidden_chunks.append(clean)
            elif clean.startswith("允许院系专业"):
                allowed_depts.append(clean)
            elif clean.startswith("允许院系"):
                allowed_depts.append(clean)
            elif clean.startswith("允许专业"):
                allowed_majors.append(clean)
            elif clean.startswith("允许班级"):
                allowed_classes.append(clean)
            elif clean.startswith("允许年级"):
                allowed_grades.extend(re.findall(r"\d{4}级?", clean))
            elif clean.startswith("允许修读类型"):
                allowed_study_types.append(clean)
            elif clean.startswith(("允许学生标签", "允许特殊学生类型")):
                val = re.sub(r"^允许(?:学生标签|特殊学生类型)[：:\s]*", "", clean).strip()
                if val:
                    allowed_tags.append(val)
            elif clean.startswith("允许性别"):
                val = re.sub(r"^允许性别[：:\s]*", "", clean).strip()
                if val:
                    allowed_genders.append(val)
            elif clean.startswith("允许修读方案"):
                allowed_plans.append(clean)

        # 2a. 允许院系/院系专业
        if allowed_depts:
            dept_text = " ".join(allowed_depts)
            ok_dept = False
            if profile.college and profile.college in dept_text:
                ok_dept = True
            if profile.major and profile.major in dept_text:
                ok_dept = True
            if not ok_dept:
                reasons.append(f"限院系专业({dept_text[:48]})")

        # 2b. 允许专业
        if allowed_majors:
            maj_text = " ".join(allowed_majors)
            if not (profile.major and profile.major in maj_text):
                reasons.append(f"限专业({maj_text[:40]})")

        # 2c. 允许班级
        if allowed_classes:
            cls_text = " ".join(allowed_classes)
            reasons.append(f"限指定行政班({cls_text[:40]})")

        # 2d. 允许修读方案
        if allowed_plans:
            plan_text = " ".join(allowed_plans)
            if not (profile.major and profile.major in plan_text):
                reasons.append(f"限修读方案({plan_text[:40]})")

        # 2e. 允许年级
        if allowed_grades and profile.grade:
            grade_num = re.sub(r"[^\d]", "", profile.grade)
            norm_allowed = {re.sub(r"[^\d]", "", g) for g in allowed_grades}
            if grade_num and grade_num not in norm_allowed:
                reasons.append(f"限年级({','.join(sorted(norm_allowed))})")

        # 2f. 允许修读类型
        if allowed_study_types and profile.study_type:
            st_text = " ".join(allowed_study_types)
            if profile.study_type not in st_text:
                reasons.append(f"限修读类型({st_text[:30]})")

        # 2g. 允许学生标签（拔尖/强基/吴玉章等）
        if allowed_tags:
            user_tags = set(profile.student_tags or [])
            if not any(any(ut in tag or tag in ut for ut in user_tags) for tag in allowed_tags):
                reasons.append(f"限特殊学生标签({','.join(allowed_tags[:3])})")

        # 2h. 允许性别
        if allowed_genders and profile.gender:
            g_text = " ".join(allowed_genders)
            if profile.gender not in g_text:
                reasons.append(f"限性别({g_text})")

        # 2i. 禁止项
        for fb in forbidden_chunks:
            if (profile.college and profile.college in fb) or (profile.major and profile.major in fb):
                reasons.append(f"命中禁止院系/专业({fb[:40]})")
            elif profile.grade and re.sub(r"[^\d]", "", profile.grade) in fb:
                reasons.append(f"命中禁止年级({fb[:40]})")

    # 3. 无固定上课时间警告
    if not any(s.is_scheduled for s in section.slots):
        warnings.append("无固定上课时间(实践/慕课/待定)")

    return EligibilityResult(eligible=len(reasons) == 0, reasons=reasons, warnings=warnings)


def check_schedule_conflicts(
    candidate: CourseSection,
    occupied_sections: Iterable[CourseSection],
    ignore_course_ids: Optional[Iterable[str]] = None,
) -> List[Dict[str, Any]]:
    """计算候选课程与一组已排定课程的精确 24 周冲突详情"""
    ignore_set = {c.upper() for c in (ignore_course_ids or [])}
    conflicts: List[Dict[str, Any]] = []
    for occ in occupied_sections:
        if occ.course_id.upper() in ignore_set or occ.key == candidate.key:
            continue
        details = candidate.conflicts_with(occ)
        if details:
            conflicts.append({
                "withKey": occ.key,
                "withName": occ.name,
                "withTeacher": occ.teacher_clean,
                "details": details,
            })
    return conflicts


def check_reserved_slot_conflicts(
    candidate: CourseSection,
    reserved_slots: List[Dict[str, Any]],
) -> List[str]:
    """检测候选课程是否侵占了预选阶段需要保留的兜底黄金时段（如周一1-4/周二8-9/周四8-9）"""
    hits: List[str] = []
    for rs in reserved_slots or []:
        slot = TimeSlot(
            day=int(rs.get("day", 0)),
            start_session=int(rs.get("start_session", 0)),
            end_session=int(rs.get("end_session", 0)),
            week_mask=parse_week_mask(zcsm=rs.get("weeks_desc") or "1-16周"),
            weeks_desc=str(rs.get("weeks_desc") or "1-16周"),
        )
        for cslot in candidate.slots:
            if cslot.conflicts_with(slot):
                label = str(rs.get("label") or slot.format_short())
                if label not in hits:
                    hits.append(label)
                break
    return hits
