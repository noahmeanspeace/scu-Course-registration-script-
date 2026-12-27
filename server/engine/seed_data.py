"""
SCU-Blade v3.0 配置与口碑库模板（开源脱敏版）

说明：
- 开源版本已移除个人真实选课档案、已修课程列表、个人偏好规则及第三方教师评价/黑名单。
- 本地使用时，请通过微信扫码登录与只读同步接口自动生成 server/data/student_profile.json，
  并按需通过 `scu.bat reputation add` 维护你自己的课程口碑记录。
"""
from __future__ import annotations

from typing import List

from .models import CourseSection, ReputationEntry, StudentProfile, TimeSlot


def build_user_profile_2026_spring(exports_mirror_dir: str = "") -> StudentProfile:
    """返回一个通用的占位学生档案模板（不包含任何真实个人信息）。"""
    return StudentProfile(
        student_id="2020000000000",
        name="示例同学",
        college="示例学院",
        major="示例专业",
        major_code="000000",
        class_major_code="0000001",
        department_num="000",
        grade="2025级",
        study_type="主修",
        gender="未知",
        campus="江安",
        target_term="2026-2027-2-1",
        student_tags=[],
        credit_cap=32.0,
        exempted_english=False,
        ge_needed_courses=0,
        cross_major_needed_credits=0.0,
        cross_major_combos=[],
        no_exam_for_electives=True,
        strict_verified_only=True,
        completed_course_names=[],
        completed_course_ids=[],
        pe_priority_rules=[],
        maogai_priority_sections=[],
        must_keep_course_ids=[],
        always_chase_keys=[],
        preselect_reserved_slots=[],
        exports_mirror_dir=exports_mirror_dir,
    )


def build_verified_reputation_ledger() -> List[ReputationEntry]:
    """返回空的口碑库模板；请按需自行录入经核实的课程/教师记录。"""
    return []


def build_live_preselected_12_courses(catalog: dict[str, CourseSection]) -> List[CourseSection]:
    """返回空的预选课程快照模板；实际数据由本地登录同步生成。"""
    return []


def build_fallback_catalog_sections() -> List[CourseSection]:
    """返回空的兜底课程清单模板。"""
    return []
