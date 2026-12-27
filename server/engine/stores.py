"""
SCU-Blade v3.0 持久化存储层
- ProfileStore: 学生画像与选课硬规则 (student_profile.json)
- ReputationStore: 严格溯源分级口碑库 (course_reputation.json) + 自动教师变更降级校验
- CatalogStore: 课程库快照 (catalog_snapshot.json) & 已选课快照 (selected_snapshot.json) + 极速离线多维筛选
"""
from __future__ import annotations

import datetime
import json
import os
import threading
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from storage_utils import read_json_file_cached, write_json_atomic

from .models import CourseSection, ReputationEntry, StudentProfile, TimeSlot
from .rules import (
    check_schedule_conflicts,
    classify_section,
    evaluate_eligibility,
    merge_raw_rows_to_sections,
)


def _now_iso() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _norm_teacher(t: str) -> str:
    return str(t or "").replace("*", "").replace(" ", "").strip()


class ProfileStore:
    def __init__(self, data_dir: str):
        self.file_path = os.path.join(data_dir, "student_profile.json")
        self._lock = threading.RLock()

    def load(self) -> StudentProfile:
        with self._lock:
            raw = read_json_file_cached(self.file_path, default=None)
            if isinstance(raw, dict):
                return StudentProfile.from_dict(raw)
            return StudentProfile()

    def save(self, profile: StudentProfile) -> bool:
        with self._lock:
            return write_json_atomic(self.file_path, profile.to_dict())

    def patch(self, updates: Dict[str, Any]) -> StudentProfile:
        with self._lock:
            prof = self.load()
            data = prof.to_dict()
            for k, v in updates.items():
                if k in data and v is not None:
                    data[k] = v
            updated = StudentProfile.from_dict(data)
            self.save(updated)
            return updated


class ReputationStore:
    """
    严格溯源口碑库：
    - 只记录真实来源（xiaohongshu / campus_market / user_zip / user_confirmed）
    - match_section() 在核验课程时，若口碑条目明确指定了教师列表 (teachers)，
      但本学期 URP 任课教师与指定名单无交集，则自动降级为 teacher_changed_warning，
      绝对防止“换老师后仍被误判为好课”！
    """

    def __init__(self, data_dir: str):
        self.file_path = os.path.join(data_dir, "course_reputation.json")
        self._lock = threading.RLock()

    def list_entries(
        self,
        trust_level: Optional[str] = None,
        category_hint: Optional[str] = None,
        source_type: Optional[str] = None,
        keyword: Optional[str] = None,
    ) -> List[ReputationEntry]:
        with self._lock:
            raw = read_json_file_cached(self.file_path, default=[])
            entries = [ReputationEntry.from_dict(x) for x in raw if isinstance(x, dict)]

        if trust_level:
            entries = [e for e in entries if e.trust_level == trust_level]
        if category_hint:
            entries = [e for e in entries if e.category_hint == category_hint]
        if source_type:
            entries = [e for e in entries if e.source_type == source_type]
        if keyword:
            kw = keyword.strip().lower()
            entries = [
                e for e in entries
                if kw in e.course_name.lower()
                or kw in e.course_id.lower()
                or kw in e.notes.lower()
                or any(kw in t.lower() for t in e.teachers)
                or any(kw in tg.lower() for tg in e.tags)
            ]
        entries.sort(key=lambda e: (e.priority, e.entry_id))
        return entries

    def save_all(self, entries: List[ReputationEntry]) -> bool:
        with self._lock:
            payload = [e.to_dict() for e in entries]
            return write_json_atomic(self.file_path, payload)

    def upsert(self, entry: ReputationEntry) -> ReputationEntry:
        with self._lock:
            entries = self.list_entries()
            replaced = False
            for idx, existing in enumerate(entries):
                if existing.entry_id == entry.entry_id:
                    entries[idx] = entry
                    replaced = True
                    break
            if not replaced:
                entries.append(entry)
            self.save_all(entries)
            return entry

    def delete(self, entry_id: str) -> bool:
        with self._lock:
            entries = self.list_entries()
            next_entries = [e for e in entries if e.entry_id != entry_id]
            if len(next_entries) == len(entries):
                return False
            self.save_all(next_entries)
            return True

    def blacklist(
        self,
        course_name: str,
        course_id: str = "",
        teachers: Optional[List[str]] = None,
        notes: str = "用户明确拉黑避雷",
        category_hint: str = "general",
    ) -> ReputationEntry:
        slug_base = (course_id or course_name).strip().replace(" ", "_")
        if teachers:
            slug_base += "_" + "_".join(teachers)
        entry = ReputationEntry(
            entry_id=f"blk_{slug_base}",
            course_name=course_name.strip(),
            course_id=course_id.strip().upper(),
            teachers=list(teachers or []),
            category_hint=category_hint,
            trust_level="blacklisted",
            source_type="user_confirmed",
            priority=999,
            notes=notes,
            tags=["blacklisted"],
        )
        return self.upsert(entry)

    def match_section(
        self,
        section: CourseSection,
        entries: Optional[List[ReputationEntry]] = None,
    ) -> Dict[str, Any]:
        """
        将任意 URP 课程班次与口碑库进行严格溯源比对，返回：
        {
          "matched": bool,
          "effective_trust": "verified_teacher" | "verified_course_only" | "teacher_changed_warning" | "caution" | "blacklisted" | "unverified",
          "entry": dict | None,
          "reason": str,
        }
        """
        pool = entries if entries is not None else self.list_entries()
        sec_kch = section.course_id.upper()
        sec_kxh = section.seq_no.zfill(2)
        sec_name = section.name
        sec_teachers = {_norm_teacher(t) for t in section.teachers_list if _norm_teacher(t)}
        sec_teacher_joined = _norm_teacher(section.teacher)

        def _course_matches(e: ReputationEntry) -> bool:
            if e.course_id and sec_kch == e.course_id.upper():
                if e.seq_no and e.seq_no.zfill(2) != sec_kxh:
                    return False
                return True
            if e.course_id and e.course_id.endswith("*"):
                if sec_kch.startswith(e.course_id[:-1].upper()):
                    return True
            if not e.course_id and e.course_name:
                # 精确或前导核心课名匹配（如 "文学文本细读" 匹配 "文学文本细读：理论与练习"）
                en = e.course_name.strip()
                if en == sec_name or (len(en) >= 3 and en in sec_name):
                    return True
            return False

        def _teacher_matches(e: ReputationEntry) -> bool:
            if not e.teachers:
                return False
            for want in e.teachers:
                nw = _norm_teacher(want)
                if not nw:
                    continue
                if nw in sec_teachers or nw in sec_teacher_joined:
                    return True
            return False

        # 1. 黑名单绝对最高优先级（课程级拉黑或教师级拉黑）
        for e in pool:
            if e.trust_level != "blacklisted":
                continue
            c_hit = _course_matches(e)
            if not c_hit and e.course_name and e.course_name in sec_name:
                c_hit = True
            if c_hit:
                if not e.teachers or _teacher_matches(e):
                    return {
                        "matched": True,
                        "effective_trust": "blacklisted",
                        "entry": e.to_dict(),
                        "reason": f"命中黑名单: {e.notes or e.course_name}",
                    }
            elif not e.course_id and not e.course_name and e.teachers and _teacher_matches(e):
                return {
                    "matched": True,
                    "effective_trust": "blacklisted",
                    "entry": e.to_dict(),
                    "reason": f"命中拉黑教师({','.join(e.teachers)}): {e.notes}",
                }

        # 2. 匹配正向/谨慎口碑条目（按 priority 升序）
        candidate_matches: List[Tuple[int, str, ReputationEntry, str]] = []
        for e in pool:
            if e.trust_level == "blacklisted":
                continue
            if not _course_matches(e):
                continue

            if e.trust_level == "caution":
                if not e.teachers or _teacher_matches(e):
                    candidate_matches.append((300 + e.priority, "caution", e, f"已知谨慎评价: {e.notes}"))
                continue

            if e.teachers:
                if _teacher_matches(e):
                    # 若同时含拉黑/低分合作教师(如 冯兵* 段文健)，仍保留条目但附带备注
                    candidate_matches.append((e.priority, "verified_teacher", e, f"课程与教师均核实({e.source_type}): {e.notes}"))
                else:
                    candidate_matches.append((
                        500 + e.priority,
                        "teacher_changed_warning",
                        e,
                        f"口碑推荐教师为 {'/'.join(e.teachers)}，但本学期URP为 {section.teacher_clean or '未知'}",
                    ))
            else:
                eff = "verified_course_only" if e.trust_level != "teacher_changed_warning" else "teacher_changed_warning"
                candidate_matches.append((200 + e.priority, eff, e, f"来源({e.source_type})仅具名课程未指定教师: {e.notes}"))

        if not candidate_matches:
            return {
                "matched": False,
                "effective_trust": "unverified",
                "entry": None,
                "reason": "不在用户上下文口碑库中(严禁AI脑补推荐)",
            }

        candidate_matches.sort(key=lambda x: x[0])
        _, eff_trust, best_entry, reason = candidate_matches[0]
        return {
            "matched": True,
            "effective_trust": eff_trust,
            "entry": best_entry.to_dict(),
            "reason": reason,
        }


class CatalogStore:
    """
    本地课程快照与已选课快照高速存储：
    - catalog_snapshot.json: 全量已合并的 CourseSection 字典（支持在线增量合并 + 离线秒级查询）
    - selected_snapshot.json: 当前已选/预选课程列表（支持在线同步 + 离线调度）
    """

    def __init__(self, data_dir: str):
        self.catalog_path = os.path.join(data_dir, "catalog_snapshot.json")
        self.selected_path = os.path.join(data_dir, "selected_snapshot.json")
        self._lock = threading.RLock()

    def load_catalog_meta(self) -> Dict[str, Any]:
        with self._lock:
            raw = read_json_file_cached(self.catalog_path, default={})
            if not isinstance(raw, dict):
                return {"updatedAt": "", "term": "", "count": 0, "sections": {}}
            sections = raw.get("sections") or {}
            return {
                "updatedAt": raw.get("updatedAt", ""),
                "term": raw.get("term", ""),
                "source": raw.get("source", ""),
                "count": len(sections),
            }

    def load_catalog(self) -> Dict[str, CourseSection]:
        with self._lock:
            raw = read_json_file_cached(self.catalog_path, default={})
            sections_raw = raw.get("sections") if isinstance(raw, dict) else {}
            out: Dict[str, CourseSection] = {}
            if isinstance(sections_raw, dict):
                for k, v in sections_raw.items():
                    if isinstance(v, dict):
                        sec = CourseSection.from_dict(v)
                        out[sec.key] = sec
            return out

    def save_catalog(
        self,
        sections: Dict[str, CourseSection],
        term: str = "2026-2027-2-1",
        source: str = "urp_sync",
    ) -> bool:
        with self._lock:
            payload = {
                "updatedAt": _now_iso(),
                "term": term,
                "source": source,
                "count": len(sections),
                "sections": {k: v.to_dict() for k, v in sorted(sections.items())},
            }
            return write_json_atomic(self.catalog_path, payload)

    def upsert_catalog_sections(
        self,
        new_sections: Dict[str, CourseSection],
        term: str = "2026-2027-2-1",
        source: str = "urp_sync",
    ) -> int:
        with self._lock:
            cur = self.load_catalog()
            for k, sec in new_sections.items():
                if k in cur:
                    old = cur[k]
                    # 保留历史关键词并刷新最新时间片/余量
                    for kw in old.keywords:
                        if kw not in sec.keywords:
                            sec.keywords.append(kw)
                    if not sec.slots and old.slots:
                        sec.slots = old.slots
                cur[k] = sec
            self.save_catalog(cur, term=term, source=source)
            return len(cur)

    def load_selected_meta(self) -> Dict[str, Any]:
        with self._lock:
            raw = read_json_file_cached(self.selected_path, default={})
            if not isinstance(raw, dict):
                return {"updatedAt": "", "term": "", "count": 0, "totalCredits": 0.0}
            courses = raw.get("courses") or []
            total_cr = round(sum(float(c.get("credit") or 0.0) for c in courses if isinstance(c, dict)), 2)
            return {
                "updatedAt": raw.get("updatedAt", ""),
                "term": raw.get("term", ""),
                "source": raw.get("source", ""),
                "count": len(courses),
                "totalCredits": total_cr,
            }

    def load_selected(self) -> List[CourseSection]:
        with self._lock:
            raw = read_json_file_cached(self.selected_path, default={})
            courses_raw = raw.get("courses") if isinstance(raw, dict) else []
            return [CourseSection.from_dict(c) for c in courses_raw if isinstance(c, dict)]

    def save_selected(
        self,
        courses: List[CourseSection],
        term: str = "2026-2027-2-1",
        source: str = "urp_sync",
    ) -> bool:
        with self._lock:
            payload = {
                "updatedAt": _now_iso(),
                "term": term,
                "source": source,
                "count": len(courses),
                "totalCredits": round(sum(c.credit for c in courses), 2),
                "courses": [c.to_dict() for c in courses],
            }
            return write_json_atomic(self.selected_path, payload)

    def import_raw_dumps(
        self,
        free_search_path: Optional[str] = None,
        preassigned_alts_path: Optional[str] = None,
        term: str = "2026-2027-2-1",
    ) -> int:
        """从现有本地抓取快照 (search_results_free.json + preassigned_alts_raw.json) 一键合并导入标准化课程库"""
        combined: Dict[str, CourseSection] = self.load_catalog()

        def _ingest_grouped_payload(mapping: Dict[str, Any]) -> None:
            for kw, payload in mapping.items():
                if isinstance(payload, list):
                    rows = payload
                elif isinstance(payload, dict):
                    rows = payload.get("courses") or payload.get("rwRxkZlList") or payload.get("rwRxkzgxkList") or []
                else:
                    continue
                secs = merge_raw_rows_to_sections(rows, keyword=str(kw))
                for k, s in secs.items():
                    if k in combined:
                        old = combined[k]
                        for old_kw in old.keywords:
                            if old_kw not in s.keywords:
                                s.keywords.append(old_kw)
                        # 合并所有唯一时间片
                        sigs = {(sl.day, sl.start_session, sl.end_session, sl.week_mask) for sl in s.slots}
                        for sl in old.slots:
                            sig = (sl.day, sl.start_session, sl.end_session, sl.week_mask)
                            if sig not in sigs:
                                s.slots.append(sl)
                                sigs.add(sig)
                    combined[k] = s

        if free_search_path and Path(free_search_path).exists():
            data = json.loads(Path(free_search_path).read_text(encoding="utf-8"))
            _ingest_grouped_payload(data.get("results") if isinstance(data.get("results"), dict) else data)

        if preassigned_alts_path and Path(preassigned_alts_path).exists():
            data = json.loads(Path(preassigned_alts_path).read_text(encoding="utf-8"))
            if isinstance(data, dict):
                _ingest_grouped_payload(data)

        self.save_catalog(combined, term=term, source="snapshot_import")
        return len(combined)

    def query(
        self,
        profile: StudentProfile,
        reputation_store: ReputationStore,
        keyword: str = "",
        course_id: str = "",
        teacher: str = "",
        campus: Optional[str] = None,
        bucket: Optional[str] = None,          # ge | cross_major | pe | maogai | all
        no_exam: bool = False,
        eligible_only: bool = False,
        zero_conflict: bool = False,
        verified_only: bool = False,
        min_seats: Optional[int] = None,
        limit: int = 80,
    ) -> List[Dict[str, Any]]:
        """毫秒级本地多维查询与实时冲突/资格/溯源标注"""
        catalog = self.load_catalog()
        selected = self.load_selected() if zero_conflict else []
        rep_entries = reputation_store.list_entries()

        kw_low = keyword.strip().lower()
        kch_up = course_id.strip().upper()
        teacher_low = teacher.strip().lower()
        want_campus = (campus if campus is not None else "").strip()

        results: List[Dict[str, Any]] = []
        for sec in catalog.values():
            if kch_up and kch_up not in sec.course_id.upper():
                continue
            if kw_low and not (
                kw_low in sec.name.lower()
                or kw_low in sec.course_id.lower()
                or kw_low in sec.teacher.lower()
                or any(kw_low in k.lower() for k in sec.keywords)
            ):
                continue
            if teacher_low and teacher_low not in sec.teacher.lower():
                continue
            if want_campus and sec.campus != want_campus:
                continue
            if min_seats is not None and sec.seats_free < min_seats:
                continue

            cls = classify_section(sec, profile)
            if bucket and bucket != "all" and cls["bucket"] != bucket:
                continue
            if no_exam and cls["is_exam"]:
                continue

            elig = evaluate_eligibility(sec, profile)
            if eligible_only and not elig.eligible:
                continue

            rep = reputation_store.match_section(sec, entries=rep_entries)
            if verified_only and rep["effective_trust"] not in ("verified_teacher", "verified_course_only"):
                continue

            conflicts = check_schedule_conflicts(sec, selected) if zero_conflict else []
            if zero_conflict and conflicts:
                continue

            results.append({
                "section": sec.to_dict(),
                "classification": cls,
                "eligibility": elig.to_dict(),
                "reputation": rep,
                "conflicts": conflicts,
            })

        trust_rank = {
            "verified_teacher": 0,
            "verified_course_only": 1,
            "teacher_changed_warning": 2,
            "caution": 3,
            "unverified": 4,
            "blacklisted": 5,
        }
        results.sort(
            key=lambda r: (
                trust_rank.get(r["reputation"]["effective_trust"], 9),
                0 if r["eligibility"]["eligible"] else 1,
                -r["section"]["seats_free"],
                r["section"]["key"],
            )
        )
        return results[: max(1, min(500, int(limit)))]
