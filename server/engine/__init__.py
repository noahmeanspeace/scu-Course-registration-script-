"""
SCU-Blade v3.0 统一引擎门面 (BladeEngine)
将 ProfileStore、ReputationStore、CatalogStore、CoursePlanner、F12ScriptCompiler、CourseSentinel 聚合为单一入口，
同时支持：
- FastAPI 后端路由直接调用 (/api/engine/*)
- CLI 本地零延迟直调（无需等待守护进程冷启动！）
- MCP Server 原生调用 (scu_* 工具集)
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from path_utils import get_base_dir, get_data_dir

from .models import CourseSection, ReputationEntry, StudentProfile, TimeSlot
from .planner import CoursePlanner
from .rules import (
    check_reserved_slot_conflicts,
    check_schedule_conflicts,
    classify_section,
    evaluate_eligibility,
    merge_raw_rows_to_sections,
    parse_week_mask,
)
from .script_compiler import compile_and_save_scripts, compile_f12_script
from .sentinel import CourseSentinel
from .stores import CatalogStore, ProfileStore, ReputationStore
from .sync import (
    PHASE_ENDPOINTS,
    SessionExpiredError,
    derive_smart_sync_keywords,
    fetch_urp_course_rows,
    fetch_urp_selected_sections,
    sync_catalog_from_urp,
    sync_selected_from_urp,
)


class BladeEngine:
    def __init__(self, data_dir: Optional[str] = None, exports_dir: Optional[str] = None):
        self.data_dir = data_dir or get_data_dir()
        os.makedirs(self.data_dir, exist_ok=True)
        if exports_dir:
            self.exports_dir = exports_dir
        else:
            self.exports_dir = str((get_base_dir().parent / "exports").resolve())
        os.makedirs(self.exports_dir, exist_ok=True)

        self.profile_store = ProfileStore(self.data_dir)
        self.reputation_store = ReputationStore(self.data_dir)
        self.catalog_store = CatalogStore(self.data_dir)
        self.planner = CoursePlanner(self.profile_store, self.reputation_store, self.catalog_store)
        self.sentinel = CourseSentinel(
            data_dir=self.data_dir,
            exports_dir=self.exports_dir,
            profile_store=self.profile_store,
            reputation_store=self.reputation_store,
            catalog_store=self.catalog_store,
            planner=self.planner,
        )

    def get_overview(self) -> Dict[str, Any]:
        prof = self.profile_store.load()
        cat_meta = self.catalog_store.load_catalog_meta()
        sel_meta = self.catalog_store.load_selected_meta()
        rep_entries = self.reputation_store.list_entries()
        return {
            "engineVersion": "3.0.0",
            "dataDir": self.data_dir,
            "exportsDir": self.exports_dir,
            "profile": {
                "studentId": prof.student_id,
                "name": prof.name,
                "college": prof.college,
                "major": prof.major,
                "grade": prof.grade,
                "campus": prof.campus,
                "targetTerm": prof.target_term,
                "creditCap": prof.credit_cap,
                "strictVerifiedOnly": prof.strict_verified_only,
                "noExamForElectives": prof.no_exam_for_electives,
            },
            "catalog": cat_meta,
            "selected": sel_meta,
            "reputationCount": len(rep_entries),
            "sentinel": self.sentinel.get_status(),
        }

    def compile_scripts(
        self,
        phases: Optional[List[str]] = None,
        include_course_only_tier_b: bool = True,
        include_weekend_arts: bool = True,
        include_maogai_emergency_floor: bool = True,
        output_dir: Optional[str] = None,
        mirror_dir: Optional[str] = None,
    ) -> Dict[str, Any]:
        prof = self.profile_store.load()
        target_phases = phases or ["main_sprint", "main", "main_with_conflicts"]
        plans: Dict[str, Dict[str, Any]] = {}
        for ph in target_phases:
            if ph in ("main_sprint", "main", "main_with_conflicts", "catchup"):
                plans[ph] = self.planner.build_plan(
                    phase=ph,
                    include_course_only_tier_b=include_course_only_tier_b,
                    include_weekend_arts=include_weekend_arts,
                    include_maogai_emergency_floor=include_maogai_emergency_floor,
                    profile=prof,
                )
        return compile_and_save_scripts(
            plans,
            output_dir=output_dir or self.exports_dir,
            mirror_dir=mirror_dir if mirror_dir is not None else prof.exports_mirror_dir,
        )


_default_engine: Optional[BladeEngine] = None


def get_engine() -> BladeEngine:
    global _default_engine
    if _default_engine is None:
        _default_engine = BladeEngine()
    return _default_engine


__all__ = [
    "BladeEngine",
    "CatalogStore",
    "CoursePlanner",
    "CourseSection",
    "CourseSentinel",
    "PHASE_ENDPOINTS",
    "ProfileStore",
    "ReputationEntry",
    "ReputationStore",
    "SessionExpiredError",
    "StudentProfile",
    "TimeSlot",
    "check_reserved_slot_conflicts",
    "check_schedule_conflicts",
    "classify_section",
    "compile_and_save_scripts",
    "compile_f12_script",
    "derive_smart_sync_keywords",
    "evaluate_eligibility",
    "fetch_urp_course_rows",
    "fetch_urp_selected_sections",
    "get_engine",
    "merge_raw_rows_to_sections",
    "parse_week_mask",
    "sync_catalog_from_urp",
    "sync_selected_from_urp",
]
