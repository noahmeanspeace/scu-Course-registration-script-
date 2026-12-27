"""
SCU-Blade v3.0 智能课程决策与自动调度引擎 (自动进行课程调度)
核心能力：
1. audit_reputation(): 对用户上下文口碑库 100% 逐条核查（绝不遗漏、绝不混入未核实课）
2. analyze_swaps(): 自动扫描全部预置/已选必修课的平行班换老师与冲突空间
3. build_plan(phase="preselect" | "main_sprint" | "main" | "catchup"):
   - 站在用户视角统筹 4 种抽签结果场景（双留 / 掉体育 / 掉毛概 / 体育+毛概双掉）
   - main_sprint (正选极速抢核心): 仅盯 划船02 + 毛概 + 体育，0 无关轮询，用于开抢最困难手速阶段
   - main (正选全量好课): 过了最困难阶段后，正选全量核实好课都抢（含核心兜底 + 舞台编剧等全部严选跨专/通识）
   - catchup (补退选好课捡漏): 排除体育并带外置体育 DOM 冲突表，全量好课持续捡漏
   - 体育-4 严格遵循用户顺位(董强→蔡舸→高金霞→传统养生)，同师内优先周二5-6/周二8-9腾空周一1-3给毛概98
   - 毛概三层止损体系：28刘有军(首选·0冲突) → 98冯兵*段文健(备选·周一1-3) → 36纪志耿(低权重最后保底，须体育稳妥且前两项连续多轮无果才触发)
   - 划船 02 全阶段 (预选/正选/补退选) 必追
   - 严格溯源选修池 (默认 strict_verified_only=True，绝不注入未验教务库自选课) + 3+1 / 2+2 跨专学分组合求解
   - 基于 24 周精确位掩码矩阵自动计算 **双向对称互斥关系** (autoSkipGroups / autoSkipCandidates)，杜绝单向漏配 Bug！
"""
from __future__ import annotations

import datetime
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from .models import CourseSection, ReputationEntry, StudentProfile
from .rules import (
    check_reserved_slot_conflicts,
    check_schedule_conflicts,
    classify_section,
    evaluate_eligibility,
)
from .stores import CatalogStore, ProfileStore, ReputationStore


def _now_iso() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _slug_id(prefix: str, section: CourseSection) -> str:
    return f"{prefix}-{section.course_id.lower()}-{section.seq_no.lower()}"


# 用户指定的开抢特化核心三课（除划船02外，另两门为刘平3分纯跨专 + 李晓峰1分纯跨专）
SPRINT_CORE_ELECTIVE_KEYS = ("104800030_01", "402360010_02")
# 泛化冲突替补版(02B)中允许纳入的「原口碑换师但时间撞特化三课」备选课
CONFLICT_BACKUP_TIER_C_KEYS = ("504353020_02", "104178020_01")


class CoursePlanner:
    def __init__(
        self,
        profile_store: ProfileStore,
        reputation_store: ReputationStore,
        catalog_store: CatalogStore,
    ):
        self.profile_store = profile_store
        self.reputation_store = reputation_store
        self.catalog_store = catalog_store

    def _split_base_and_risk(
        self,
        profile: StudentProfile,
        selected: Sequence[CourseSection],
    ) -> Tuple[List[CourseSection], List[CourseSection]]:
        """将当前已选课程拆分为『固定必修底座 (Base 7)』与『可变动/抽签风险课程』"""
        must_keep = {c.upper() for c in profile.must_keep_course_ids}
        base: List[CourseSection] = []
        variable: List[CourseSection] = []
        for s in selected:
            if s.course_id.upper() in must_keep:
                base.append(s)
            else:
                variable.append(s)
        return base, variable

    @staticmethod
    def _is_confirmed_selected(sec: CourseSection) -> bool:
        """判断某门已选课是否已确认落袋（置入 / 已中签 / 已选定），而非仍处抽签风险期的拟选/预选志愿"""
        sc = str(sec.status_code or "").strip()
        sn = str(sec.status_name or "").strip()
        if sc in ("016", "010", "002"):
            return True
        if any(tok in sn for tok in ("置入", "已中签", "中签", "已选定", "选中")):
            return True
        return False

    # ================== 1. 全量严格溯源口碑台账核查 ==================

    def audit_reputation(
        self,
        profile: Optional[StudentProfile] = None,
        catalog: Optional[Dict[str, CourseSection]] = None,
        selected: Optional[List[CourseSection]] = None,
    ) -> Dict[str, Any]:
        prof = profile or self.profile_store.load()
        cat = catalog if catalog is not None else self.catalog_store.load_catalog()
        sel = selected if selected is not None else self.catalog_store.load_selected()
        entries = self.reputation_store.list_entries()

        base_sections, _ = self._split_base_and_risk(prof, sel)
        rowing_sec = cat.get("888041020_02")
        mg28_sec = cat.get("107446030_28")
        # 基准冲突检测集合：固定底座 7 门 + 划船 02 + 毛概 28（最核心不冲突基线）
        core_baseline = list(base_sections)
        if rowing_sec and all(s.key != rowing_sec.key for s in core_baseline):
            core_baseline.append(rowing_sec)
        if mg28_sec and all(s.key != mg28_sec.key for s in core_baseline):
            core_baseline.append(mg28_sec)

        completed_ids = {c.upper() for c in prof.completed_course_ids}
        completed_names = set(prof.completed_course_names)
        selected_keys = {s.key for s in sel}

        buckets: Dict[str, List[Dict[str, Any]]] = {
            "tier_a_verified_teacher_ready": [],
            "tier_b_course_only_ready": [],
            "tier_c_teacher_changed_warning": [],
            "pe_verified_ready": [],
            "maogai_options": [],
            "required_keep_verified": [],
            "conflict_or_exam_rejected": [],
            "restricted_or_campus_mismatch": [],
            "already_completed": [],
            "not_offered_this_term": [],
            "blacklisted": [],
        }

        all_sections = list(cat.values())

        for entry in entries:
            if entry.trust_level == "blacklisted":
                buckets["blacklisted"].append(entry.to_dict())
                continue

            if (entry.course_id and entry.course_id.upper() in completed_ids) or (entry.course_name in completed_names):
                buckets["already_completed"].append(entry.to_dict())
                continue

            # 在 catalog 中找出与本口碑条目对应的所有班次
            matched_secs: List[CourseSection] = []
            for sec in all_sections:
                if entry.course_id:
                    if sec.course_id.upper() != entry.course_id.upper():
                        continue
                    if entry.seq_no and sec.seq_no.zfill(2) != entry.seq_no.zfill(2):
                        continue
                    matched_secs.append(sec)
                elif entry.course_name:
                    en = entry.course_name.strip()
                    if en == sec.name or (len(en) >= 3 and en in sec.name):
                        matched_secs.append(sec)

            if not matched_secs:
                buckets["not_offered_this_term"].append({
                    "entry": entry.to_dict(),
                    "reason": f"{prof.target_term} 教务快照中未开课",
                })
                continue

            matched_secs.sort(key=lambda s: s.key)
            for sec in matched_secs:
                cls = classify_section(sec, prof)
                elig = evaluate_eligibility(sec, prof)
                rep = self.reputation_store.match_section(sec, entries=[entry])

                # 计算冲突：PE/毛概/必修课仅相对 Base7(+划船) 检测，不和自己撞
                ignore_ids = [sec.course_id]
                baseline_for_sec = base_sections if cls["is_maogai"] or cls["is_ideology"] or cls["bucket"] == "major" else core_baseline
                if cls["is_pe"] and rowing_sec:
                    baseline_for_sec = list(base_sections) + [rowing_sec]
                if sec.key == "888041020_02":
                    baseline_for_sec = list(base_sections)

                conflicts = check_schedule_conflicts(sec, baseline_for_sec, ignore_course_ids=ignore_ids)
                reserved_hits = check_reserved_slot_conflicts(sec, prof.preselect_reserved_slots)

                record = {
                    "key": sec.key,
                    "name": sec.name,
                    "teacher": sec.teacher_clean,
                    "credit": sec.credit,
                    "campus": sec.campus,
                    "bucket": cls["bucket"],
                    "category": sec.category or "(空-跨专)",
                    "examType": sec.exam_type or "无笔试/空",
                    "capacity": sec.capacity,
                    "seatsFree": sec.seats_free,
                    "schedule": sec.schedule_summary,
                    "alreadyInSelected": sec.key in selected_keys,
                    "effectiveTrust": rep["effective_trust"],
                    "sourceType": entry.source_type,
                    "entryId": entry.entry_id,
                    "notes": entry.notes,
                    "repReason": rep["reason"],
                    "eligible": elig.eligible,
                    "eligibilityReasons": elig.reasons,
                    "conflicts": conflicts,
                    "reservedSlotHits": reserved_hits,
                }

                # 分类归桶
                if cls["is_maogai"]:
                    if elig.eligible and not conflicts and rep["effective_trust"] in ("verified_teacher", "caution"):
                        buckets["maogai_options"].append(record)
                    continue

                if entry.category_hint == "required":
                    if rep["effective_trust"] == "verified_teacher":
                        buckets["required_keep_verified"].append(record)
                    continue

                if cls["is_pe"]:
                    if rep["effective_trust"] == "verified_teacher" and elig.eligible and not conflicts:
                        buckets["pe_verified_ready"].append(record)
                    elif rep["effective_trust"] == "verified_teacher":
                        target_b = "restricted_or_campus_mismatch" if not elig.eligible else "conflict_or_exam_rejected"
                        buckets[target_b].append(record)
                    continue

                # 通识 / 跨专选修
                if not elig.eligible:
                    buckets["restricted_or_campus_mismatch"].append(record)
                    continue

                allow_open_book = (
                    rep["effective_trust"] in ("verified_teacher", "verified_course_only")
                    and any(t in ("allow_exam", "open_book") for t in (entry.tags or []))
                )
                if prof.no_exam_for_electives and cls["is_exam"] and not allow_open_book:
                    record["rejectReason"] = "URP标注考试(用户要求通识跨专不要考试)"
                    buckets["conflict_or_exam_rejected"].append(record)
                    continue

                if conflicts:
                    record["rejectReason"] = "与底座课表/划船02/毛概28时间冲突"
                    buckets["conflict_or_exam_rejected"].append(record)
                    continue

                if rep["effective_trust"] == "verified_teacher":
                    buckets["tier_a_verified_teacher_ready"].append(record)
                elif rep["effective_trust"] == "verified_course_only":
                    buckets["tier_b_course_only_ready"].append(record)
                elif rep["effective_trust"] == "teacher_changed_warning":
                    buckets["tier_c_teacher_changed_warning"].append(record)

        # 去重（防止多条目命中同一班次时重复展示）
        for bname, items in buckets.items():
            if bname in ("blacklisted", "already_completed", "not_offered_this_term"):
                continue
            dedup: Dict[str, Dict[str, Any]] = {}
            for it in items:
                k = it["key"]
                if k not in dedup:
                    dedup[k] = it
            buckets[bname] = list(dedup.values())

        return {
            "generatedAt": _now_iso(),
            "term": prof.target_term,
            "strictVerifiedOnly": prof.strict_verified_only,
            "summary": {k: len(v) for k, v in buckets.items()},
            "buckets": buckets,
        }

    # ================== 2. 预置/必修课平行班换老师深度扫描 ==================

    def analyze_swaps(
        self,
        profile: Optional[StudentProfile] = None,
        catalog: Optional[Dict[str, CourseSection]] = None,
        selected: Optional[List[CourseSection]] = None,
    ) -> Dict[str, Any]:
        prof = profile or self.profile_store.load()
        cat = catalog if catalog is not None else self.catalog_store.load_catalog()
        sel = selected if selected is not None else self.catalog_store.load_selected()
        rep_entries = self.reputation_store.list_entries()
        rowing_sec = cat.get("888041020_02")

        # 扫描当前所有必修课（含毛概、习概、专业必修）
        target_courses = [
            s for s in sel
            if s.course_property == "必修" or s.course_id.upper() in {c.upper() for c in prof.must_keep_course_ids} or s.course_id == "107446030"
        ]
        # 若毛概掉了也要自动纳入扫描，方便止损！
        if not any(s.course_id == "107446030" for s in target_courses):
            mg28 = cat.get("107446030_28")
            if mg28:
                target_courses.append(mg28)

        report: List[Dict[str, Any]] = []
        for cur in target_courses:
            others = [s for s in sel if s.course_id.upper() != cur.course_id.upper()]
            if rowing_sec and all(s.key != rowing_sec.key for s in others):
                others_plus_rowing = others + [rowing_sec]
            else:
                others_plus_rowing = others

            parallels = [s for s in cat.values() if s.course_id.upper() == cur.course_id.upper()]
            parallels.sort(key=lambda s: s.seq_no)

            eligible_zero_conf: List[Dict[str, Any]] = []
            eligible_conflict: List[Dict[str, Any]] = []
            restricted_count = 0

            for p in parallels:
                elig = evaluate_eligibility(p, prof)
                if not elig.eligible:
                    restricted_count += 1
                    continue
                rep = self.reputation_store.match_section(p, entries=rep_entries)
                conf = check_schedule_conflicts(p, others, ignore_course_ids=[cur.course_id])
                conf_row = bool(rowing_sec and p.conflicts_with(rowing_sec))
                item = {
                    "key": p.key,
                    "seqNo": p.seq_no,
                    "isCurrent": p.key == cur.key,
                    "teacher": p.teacher_clean,
                    "schedule": p.schedule_summary,
                    "capacity": p.capacity,
                    "seatsFree": p.seats_free,
                    "reputation": rep["effective_trust"],
                    "repNotes": (rep["entry"] or {}).get("notes", "") if rep["entry"] else "",
                    "conflictsWithOther": conf,
                    "conflictsWithRowing02": conf_row,
                }
                if not conf:
                    eligible_zero_conf.append(item)
                else:
                    eligible_conflict.append(item)

            cur_rep = self.reputation_store.match_section(cur, entries=rep_entries)
            report.append({
                "courseId": cur.course_id,
                "name": cur.name,
                "currentKey": cur.key,
                "currentTeacher": cur.teacher_clean,
                "currentSchedule": cur.schedule_summary,
                "currentReputation": cur_rep["effective_trust"],
                "totalSections": len(parallels),
                "restrictedSections": restricted_count,
                "eligibleZeroConflict": eligible_zero_conf,
                "eligibleWithConflictCount": len(eligible_conflict),
            })

        return {
            "generatedAt": _now_iso(),
            "term": prof.target_term,
            "coursesAnalyzed": len(report),
            "swaps": report,
        }

    # ================== 3. 体育-4 与毛概智能排序辅助 ==================

    def _build_pe_candidates(
        self,
        prof: StudentProfile,
        cat: Dict[str, CourseSection],
        base_sections: List[CourseSection],
        rowing_sec: Optional[CourseSection],
        prefer_mon_safe_first: bool = False,
    ) -> List[Dict[str, Any]]:
        """
        严格仅从用户确认的体育好老师 + 传统体育养生保底中构建零冲突候选列表。
        同老师内部优先周二5-6 -> 周二8-9 -> 周四8-9 -> 周一3-4（保留周一1-3给毛概98）。
        若 prefer_mon_safe_first=True（双掉急救场景），进一步将非周一3-4的高优先级班次前置。
        """
        rep_entries = self.reputation_store.list_entries()
        baseline = list(base_sections) + ([rowing_sec] if rowing_sec else [])

        # (course_id, teacher_substr) -> rank
        teacher_rank_map: List[Tuple[str, str, int, str]] = []
        for rule in prof.pe_priority_rules:
            teacher_rank_map.append((
                str(rule.get("course_id") or "").upper(),
                str(rule.get("teacher") or "").strip(),
                int(rule.get("rank", 99)),
                str(rule.get("label") or ""),
            ))

        ranked: List[Tuple[Tuple[int, int, int, str], CourseSection, str]] = []
        for sec in cat.values():
            cls = classify_section(sec, prof)
            if not cls["is_pe"]:
                continue
            rep = self.reputation_store.match_section(sec, entries=rep_entries)
            if rep["effective_trust"] == "blacklisted":
                continue
            if prof.strict_verified_only and rep["effective_trust"] != "verified_teacher":
                continue
            elig = evaluate_eligibility(sec, prof)
            if not elig.eligible:
                continue
            if check_schedule_conflicts(sec, baseline):
                continue

            matched_rank = 99
            matched_label = ""
            for cid, t_name, rnk, lbl in teacher_rank_map:
                if cid == sec.course_id.upper() and (not t_name or t_name in sec.teacher):
                    if rnk < matched_rank:
                        matched_rank = rnk
                        matched_label = lbl
            if matched_rank >= 99:
                continue

            # 时段评分：优先周二5-6(0) -> 周二8-9(1) -> 周四8-9(2) -> 周一3-4(10，因撞毛概98)
            is_mon34 = any(sl.day == 1 and sl.start_session <= 4 and sl.end_session >= 3 for sl in sec.slots)
            is_tue56 = any(sl.day == 2 and sl.start_session == 5 for sl in sec.slots)
            is_tue89 = any(sl.day == 2 and sl.start_session == 8 for sl in sec.slots)
            slot_score = 0 if is_tue56 else (1 if is_tue89 else (10 if is_mon34 else 2))

            sort_key = (
                (1 if (prefer_mon_safe_first and is_mon34) else 0),
                matched_rank,
                slot_score,
                sec.key,
            )
            ranked.append((sort_key, sec, matched_label or sec.name))

        ranked.sort(key=lambda x: x[0])
        out: List[Dict[str, Any]] = []
        for _, sec, label in ranked:
            is_mon34 = any(sl.day == 1 and sl.start_session <= 4 and sl.end_session >= 3 for sl in sec.slots)
            gender_hint = "(男)" if "男" in sec.restriction else ""
            out.append({
                "id": _slug_id("pe", sec),
                "section": sec,
                "note": f"{sec.teacher_clean} {sec.schedule_summary}{gender_hint} [{label}]",
                "isMon34": is_mon34,
            })
        return out

    def _build_maogai_candidates(
        self,
        prof: StudentProfile,
        cat: Dict[str, CourseSection],
        base_sections: List[CourseSection],
        include_emergency_floor: bool = True,
    ) -> List[Dict[str, Any]]:
        """构建毛概止损三层候选：28刘有军(首选) -> 98冯兵*段文健(备选) -> 36纪志耿(可选应急兜底)"""
        out: List[Dict[str, Any]] = []
        for item in sorted(prof.maogai_priority_sections, key=lambda x: int(x.get("rank", 99))):
            role = str(item.get("role") or "backup")
            if role == "emergency_floor" and not include_emergency_floor:
                continue
            kch = str(item.get("course_id") or "107446030").upper()
            kxh = str(item.get("seq_no") or "").zfill(2)
            key = f"{kch}_{kxh}"
            sec = cat.get(key)
            if not sec:
                continue
            elig = evaluate_eligibility(sec, prof)
            if not elig.eligible:
                continue
            if check_schedule_conflicts(sec, base_sections, ignore_course_ids=[kch]):
                continue
            out.append({
                "id": f"maogai-{kxh}",
                "role": role,
                "section": sec,
                "note": f"{sec.teacher_clean} {sec.schedule_summary} | {item.get('note', '')}".strip(" |"),
            })
        return out

    # ================== 4. 自动计算严格双向互斥 DAG ==================

    @staticmethod
    def _compute_bidirectional_mutex(
        groups: Dict[str, Dict[str, Any]],
        jobs: List[Dict[str, Any]],
        section_by_cand_id: Dict[str, CourseSection],
    ) -> Dict[str, Any]:
        """
        基于所有候选班次的 24 周精确位掩码，自动计算所有跨组冲突的双向 autoSkipGroups / autoSkipCandidates。
        同时执行数学自检，保证 uncovered_two_way == 0！
        """
        # 收集每个唯一 candidate id 的引用列表（同一个 candidate 如 maogai-28 可能出现在主次两个 job 中）
        cand_refs: Dict[str, List[Tuple[str, Dict[str, Any]]]] = {}
        group_to_cand_ids: Dict[str, Set[str]] = {}

        for job in jobs:
            gid = job["groupId"]
            group_to_cand_ids.setdefault(gid, set())
            for cand in job["candidates"]:
                cid = cand["id"]
                cand_refs.setdefault(cid, []).append((gid, cand))
                group_to_cand_ids[gid].add(cid)

        unique_cids = list(cand_refs.keys())
        conflict_adj: Dict[str, Set[str]] = {cid: set() for cid in unique_cids}

        for i in range(len(unique_cids)):
            cid_a = unique_cids[i]
            sec_a = section_by_cand_id[cid_a]
            gid_a = cand_refs[cid_a][0][0]
            for j in range(i + 1, len(unique_cids)):
                cid_b = unique_cids[j]
                gid_b = cand_refs[cid_b][0][0]
                if gid_a == gid_b:
                    continue
                sec_b = section_by_cand_id[cid_b]
                if sec_a.conflicts_with(sec_b):
                    conflict_adj[cid_a].add(cid_b)
                    conflict_adj[cid_b].add(cid_a)

        # 将冲突边压缩为最简洁的 autoSkipGroups (当目标组所有候选都与自己冲突时) + autoSkipCandidates
        for cid, refs in cand_refs.items():
            conflicts = conflict_adj[cid]
            if not conflicts:
                continue
            by_target_group: Dict[str, Set[str]] = {}
            for other_cid in conflicts:
                other_gid = cand_refs[other_cid][0][0]
                by_target_group.setdefault(other_gid, set()).add(other_cid)

            skip_groups: List[str] = []
            skip_cands: List[str] = []
            for t_gid, hit_cids in sorted(by_target_group.items()):
                all_in_group = group_to_cand_ids.get(t_gid, set())
                if all_in_group and hit_cids == all_in_group:
                    skip_groups.append(t_gid)
                else:
                    skip_cands.extend(sorted(hit_cids))

            for _, cand_obj in refs:
                if skip_groups:
                    cand_obj["autoSkipGroups"] = list(skip_groups)
                if skip_cands:
                    cand_obj["autoSkipCandidates"] = list(skip_cands)

        # 数学断言自检：验证每一对跨组冲突候选都满足双向覆盖
        uncovered: List[str] = []
        for cid_a in unique_cids:
            gid_a, obj_a = cand_refs[cid_a][0]
            for cid_b in conflict_adj[cid_a]:
                if cid_a >= cid_b:
                    continue
                gid_b, obj_b = cand_refs[cid_b][0]
                a_skips_b = (gid_b in obj_a.get("autoSkipGroups", [])) or (cid_b in obj_a.get("autoSkipCandidates", []))
                b_skips_a = (gid_a in obj_b.get("autoSkipGroups", [])) or (cid_a in obj_b.get("autoSkipCandidates", []))
                if not a_skips_b or not b_skips_a:
                    uncovered.append(f"{cid_a}({gid_a}) <-> {cid_b}({gid_b})")

        return {
            "uniqueCandidates": len(unique_cids),
            "pairwiseConflicts": sum(len(v) for v in conflict_adj.values()) // 2,
            "uncoveredTwoWay": len(uncovered),
            "uncoveredDetails": uncovered,
        }

    # ================== 5. 3+1 / 2+2 跨专与通识学分组合求解 ==================

    @staticmethod
    def _solve_credit_combos(
        current_selected: Sequence[CourseSection],
        ready_electives: Sequence[Dict[str, Any]],
        profile: StudentProfile,
    ) -> Dict[str, Any]:
        cur_credits = round(sum(s.credit for s in current_selected), 2)
        headroom = round(profile.credit_cap - cur_credits, 2)

        cross_ready = [e for e in ready_electives if e["bucket"] == "cross_major"]
        ge_ready = [e for e in ready_electives if e["bucket"] == "ge"]

        cross_credits_available = sum(e["credit"] for e in cross_ready)
        ge_credits_available = sum(e["credit"] for e in ge_ready)

        notes: List[str] = []
        cross_desc = " + ".join(f"{e['name']}({e['credit']:g}分)" for e in cross_ready) or "暂无"
        if cross_credits_available < profile.cross_major_needed_credits:
            notes.append(
                f"本学期(2026春)在严格溯源+零冲突约束下，当前已核实跨专池合计 {cross_credits_available:.1f} 学分"
                f"（{cross_desc}）；按「跨专不着急、之后学年也能修」原则，"
                f"建议本学期稳稳拿下这 {cross_credits_available:.1f} 学分，后续大三/大四望江再轻松补齐剩余 {max(0.0, profile.cross_major_needed_credits - cross_credits_available):.1f} 学分凑满 4 学分。"
            )
        else:
            notes.append(f"本学期严格溯源跨专池已满足 4 学分要求（{cross_desc}），可直接凑齐 2+2 或 3+1。")

        if ge_credits_available >= 2.0:
            notes.append(
                f"通识池充足（含划船02 2分 + 工作压力1分 + 舌尖上的健康2分 + 舞台编剧基础3分艺术通识 + 婚恋经济学1分），"
                f"抽中或抢中任意 1 门即可补齐通识最后 1 学分缺口！"
            )

        return {
            "currentSelectedCredits": cur_credits,
            "creditCap": profile.credit_cap,
            "remainingHeadroom": headroom,
            "crossMajorTarget": profile.cross_major_needed_credits,
            "crossMajorCombosAllowed": list(profile.cross_major_combos),
            "crossMajorAvailableThisTerm": [
                {"key": e["key"], "name": e["name"], "teacher": e["teacher"], "credit": e["credit"], "trust": e["effectiveTrust"]}
                for e in cross_ready
            ],
            "geAvailableThisTerm": [
                {"key": e["key"], "name": e["name"], "teacher": e["teacher"], "credit": e["credit"], "trust": e["effectiveTrust"]}
                for e in ge_ready
            ],
            "strategyNotes": notes,
        }

    # ================== 6. 核心统一调度入口 (preselect / main / catchup) ==================

    def build_plan(
        self,
        phase: str = "main",
        include_course_only_tier_b: bool = True,
        include_weekend_arts: bool = True,
        include_maogai_emergency_floor: bool = True,
        prefer_mon_safe_pe_when_maogai_missing: bool = True,
        profile: Optional[StudentProfile] = None,
        catalog: Optional[Dict[str, CourseSection]] = None,
        selected: Optional[List[CourseSection]] = None,
    ) -> Dict[str, Any]:
        """
        自动生成面向 preselect / main_sprint / main / catchup 四阶段的完整最优调度方案：
        - 自动感知当前已选课状态（是否已有毛概/体育/划船）
        - 自动生成 4 种抽签结果应对预案（S1双留 / S2掉体育 / S3掉毛概 / S4体育+毛概双掉）
        - main_sprint 仅编排核心三组（划船02 / 毛概 / 体育），用于正选开抢最困难手速争夺阶段
        - main / catchup 编排全量严格核实好课（含舞台编剧基础）
        - 自动构建可直接喂给 F12ScriptCompiler 的 JOBS / GROUPS / 双向互斥 DAG
        """
        norm_phase = (phase or "main").strip().lower()
        if norm_phase not in ("preselect", "main_sprint", "main", "main_with_conflicts", "catchup"):
            raise ValueError(
                f"不支持的调度阶段: {phase}，可选值: preselect | main_sprint | main | main_with_conflicts | catchup"
            )

        prof = profile or self.profile_store.load()
        cat = catalog if catalog is not None else self.catalog_store.load_catalog()
        sel = selected if selected is not None else self.catalog_store.load_selected()

        base_sections, variable_sections = self._split_base_and_risk(prof, sel)
        rowing_sec = cat.get("888041020_02")

        has_maogai = any(s.course_id == "107446030" for s in sel)
        cur_maogai = next((s for s in sel if s.course_id == "107446030"), None)
        has_pe = any(classify_section(s, prof)["is_pe"] for s in sel)
        cur_pe = next((s for s in sel if classify_section(s, prof)["is_pe"]), None)
        has_rowing = any(s.key == "888041020_02" for s in sel)

        audit = self.audit_reputation(profile=prof, catalog=cat, selected=sel)
        tier_a = audit["buckets"]["tier_a_verified_teacher_ready"]
        tier_b = audit["buckets"]["tier_b_course_only_ready"] if include_course_only_tier_b else []

        # 过滤周末艺术通识开关
        elective_pool: List[Dict[str, Any]] = []
        for item in tier_a + tier_b:
            if item["key"] == "888041020_02":
                continue  # 划船 02 单独放在 Tier 1
            if not include_weekend_arts and item["key"] == "101946030_01":
                continue
            elective_pool.append(item)

        credit_plan = self._solve_credit_combos(sel, audit["buckets"]["tier_a_verified_teacher_ready"] + tier_b, prof)

        # ---------- 预选阶段策略 (preselect) ----------
        if norm_phase == "preselect":
            safe_additions = []
            hold_for_main = []
            for item in elective_pool:
                if item["alreadyInSelected"]:
                    continue
                sec = cat.get(item["key"])
                if not sec:
                    continue
                conf_live = check_schedule_conflicts(sec, sel)
                res_hits = item["reservedSlotHits"]
                if conf_live:
                    hold_for_main.append({
                        **item,
                        "reason": f"与当前已预选课冲突({conf_live[0]['withName']} {conf_live[0]['details'][0]})；留作正选/补退选自动互斥替补",
                    })
                elif res_hits:
                    hold_for_main.append({
                        **item,
                        "reason": f"侵占预选保护时段({' / '.join(res_hits)})；预选暂不填，待正选体育稳妥后再抢！",
                    })
                elif round(credit_plan["currentSelectedCredits"] + item["credit"], 2) > prof.credit_cap:
                    hold_for_main.append({
                        **item,
                        "reason": f"超过学分上限 {prof.credit_cap}",
                    })
                else:
                    safe_additions.append({
                        **item,
                        "projectedCredits": round(credit_plan["currentSelectedCredits"] + item["credit"], 2),
                        "recommendation": (
                            "用户已确认不冲突可要：与底座、毛概、体育、划船02及全部保护时段 100% 零冲突，"
                            "建议直接加入预选（总学分 30.0/32.0，仍留 2.0 分给正选跨专），抽中即白捡 3 分无笔试人文艺术通识。"
                            if item["key"] == "101946030_01"
                            else "零冲突且不占保护时段，可直接加入预选把握选择权。"
                        ),
                    })

            scenarios = self._build_four_lottery_scenarios(prof, cur_maogai, cur_pe, has_rowing)
            return {
                "phase": "preselect",
                "generatedAt": _now_iso(),
                "term": prof.target_term,
                "liveState": {
                    "selectedCount": len(sel),
                    "totalCredits": credit_plan["currentSelectedCredits"],
                    "creditCap": prof.credit_cap,
                    "headroomCredits": credit_plan["remainingHeadroom"],
                    "currentMaoGai": cur_maogai.to_dict() if cur_maogai else None,
                    "currentPE": cur_pe.to_dict() if cur_pe else None,
                    "hasRowing02": has_rowing,
                },
                "preselectAction": {
                    "keepCurrent12": [
                        {
                            "key": s.key,
                            "name": s.name,
                            "teacher": s.teacher_clean,
                            "credit": s.credit,
                            "schedule": s.schedule_summary,
                            "role": "固定底座" if s.course_id.upper() in {c.upper() for c in prof.must_keep_course_ids} else "预选志愿(抽签风险)",
                        }
                        for s in sel
                    ],
                    "pePreselectTradeoff": {
                        "currentChoice": "888007010A36_04 体育-4网球(蔡舸·周二5-6)",
                        "whyCurrentIsOptimal": (
                            "羽毛球抽签中签率极低，预选放蔡舸网球(周二5-6)中签率显著更高；"
                            "且周二5-6与毛概28(周四10-12)和毛概98(周一1-3)均100%零冲突！"
                            "若蔡舸落选，正选脚本第一时间按「董强羽毛球3班 → 蔡舸网球2班 → 高金霞网球1班 → 传统养生2班」全自动扫荡抢回。"
                        ),
                        "highUpsideAlternative": (
                            "888007010A34_12 体育-4羽毛球(董强·周二8-9)：你的第一顺位且与全部3个已知毛概(28/98/36)均零冲突，"
                            "但羽毛球抽签掉课概率更高，仅适合愿意赌一把抽签、落选靠正选抢回的策略。"
                        ),
                    },
                    "safeOptionalAdditions": safe_additions,
                    "holdForMainOrCatchup": hold_for_main,
                    "reservedSlotsProtected": prof.preselect_reserved_slots,
                },
                "fourLotteryScenarios": scenarios,
                "creditSolver": credit_plan,
                "teacherChangedWarnings": audit["buckets"]["tier_c_teacher_changed_warning"],
            }

        # ---------- 正选特化 (main_sprint) / 泛化不冲突 (main) / 泛化含冲突替补 (main_with_conflicts) / 补退选 (catchup) ----------
        is_main_like = norm_phase in ("main_sprint", "main", "main_with_conflicts")
        is_sprint = norm_phase == "main_sprint"
        is_with_conflicts = norm_phase == "main_with_conflicts"
        groups: Dict[str, Dict[str, Any]] = {}
        jobs: List[Dict[str, Any]] = []
        section_by_cand_id: Dict[str, CourseSection] = {}

        # 编译期中签裁剪：对于已确认落袋（置入 / 已中签）的课程及其冲突项，直接从脚本查询池中剪枝，
        # 彻底杜绝「自由选课页 DOM 无已选课表」时浪费宝贵查询次数去刷已中签或必然冲突的课！
        confirmed_selected = [s for s in sel if self._is_confirmed_selected(s)]
        confirmed_keys = {s.key for s in confirmed_selected}
        confirmed_maogai = next((s for s in confirmed_selected if s.course_id == "107446030"), None)
        confirmed_pe = next((s for s in confirmed_selected if classify_section(s, prof)["is_pe"]), None)
        confirmed_rowing = "888041020_02" in confirmed_keys
        pruned_summary: Dict[str, Any] = {
            "confirmedCount": len(confirmed_selected),
            "confirmedMaoGai": confirmed_maogai.key if confirmed_maogai else None,
            "confirmedPE": confirmed_pe.key if confirmed_pe else None,
            "confirmedRowing02": confirmed_rowing,
            "confirmedElectivesPruned": [],
            "conflictWithConfirmedPruned": [],
        }

        # A. Tier 1 — 划船 02 (开抢瞬间秒空、与全部体育/毛概零冲突，未中签则全阶段首查必追!)
        if rowing_sec and not confirmed_rowing:
            groups["rowing02"] = {
                "label": "划船02 (野外生存技能·邓维 2分考查·全阶段必追)",
                "mode": "one",
                "tier": 1,
            }
            cid = "rowing-02-c1"
            section_by_cand_id[cid] = rowing_sec
            jobs.append({
                "id": "rowing-02",
                "groupId": "rowing02",
                "search": {"kch": rowing_sec.course_id, "kcm": rowing_sec.name},
                "candidates": [{
                    "id": cid,
                    "kch": rowing_sec.course_id,
                    "kxh": rowing_sec.seq_no,
                    "courseName": rowing_sec.name,
                    "teacher": rowing_sec.teacher_clean,
                    "schedule": rowing_sec.schedule_summary,
                    "note": "邓维 划船/桨板 2分考查公选",
                }],
            })

        # B. Tier 1 — 毛概止损与好老师抢回 (若已中签保留则编译期跳过，0 无效查询!)
        maogai_cands = [] if confirmed_maogai else self._build_maogai_candidates(
            prof, cat, base_sections,
            include_emergency_floor=include_maogai_emergency_floor,
        )
        mg_primary = [c for c in maogai_cands if c["role"] == "primary"]
        mg_backup = [c for c in maogai_cands if c["role"] == "backup"]
        mg_floor = [c for c in maogai_cands if c["role"] == "emergency_floor"]

        # 纪志耿36 低权重轮次门控：极速手速版需连续 25 轮、正选全量版 15 轮、补退选默认关闭(仅手动开启后 30 轮触发)
        floor_min_round = 25 if is_sprint else (15 if norm_phase == "main" else 30)

        if maogai_cands:
            floor_label = (
                " → 纪志耿36低权重保底" if (mg_floor and is_main_like)
                else (" (含36低权重保底·默认关)" if mg_floor else "")
            )
            groups["maogaiGroup"] = {
                "label": "毛概 (刘有军28首选 → 冯兵*段文健98备选" + floor_label + ")",
                "mode": "one",
                "tier": 1,
            }
            if is_main_like and mg_primary:
                # 正选阶段拆分为前后两段：先秒查 28 刘有军(与所有体育零冲突)，再全力保体育，最后才升级到 98 / 低权重36
                c0 = mg_primary[0]
                sec0: CourseSection = c0["section"]
                section_by_cand_id[c0["id"]] = sec0
                jobs.append({
                    "id": "maogai-primary",
                    "groupId": "maogaiGroup",
                    "search": {"kch": sec0.course_id, "kcm": sec0.name},
                    "candidates": [{
                        "id": c0["id"],
                        "kch": sec0.course_id,
                        "kxh": sec0.seq_no,
                        "courseName": sec0.name,
                        "teacher": sec0.teacher_clean,
                        "schedule": sec0.schedule_summary,
                        "role": "primary",
                        "note": c0["note"],
                    }],
                })

        # C. Tier 1 — 体育-4 (仅正选 main_sprint / main 且体育未中签确认时编排；已中签或补退选自动跳过!)
        pe_cands: List[Dict[str, Any]] = []
        if is_main_like and not confirmed_pe:
            prefer_mon_safe = prefer_mon_safe_pe_when_maogai_missing and (not has_maogai)
            pe_cands = self._build_pe_candidates(prof, cat, base_sections, rowing_sec, prefer_mon_safe_first=prefer_mon_safe)
            if pe_cands:
                groups["peGroup"] = {
                    "label": "体育-4 (董强羽毛球3 → 蔡舸网球2 → 高金霞网球1 → 传统养生2)",
                    "mode": "one",
                    "tier": 1,
                }
                # 按 kch（双掉急救模式下按 (isMon34, kch) 拆分，确保非周一3-4好老师全扫完才动周一3-4！）合并查询 Job
                pe_jobs_order: List[Tuple[int, str]] = []
                pe_by_bucket: Dict[Tuple[int, str], List[Dict[str, Any]]] = {}
                for pc in pe_cands:
                    b_key = (1 if (prefer_mon_safe and pc["isMon34"]) else 0, pc["section"].course_id)
                    if b_key not in pe_by_bucket:
                        pe_jobs_order.append(b_key)
                        pe_by_bucket[b_key] = []
                    pe_by_bucket[b_key].append(pc)

                for mon_flag, kch in pe_jobs_order:
                    clist = pe_by_bucket[(mon_flag, kch)]
                    sec_first: CourseSection = clist[0]["section"]
                    job_cands = []
                    for pc in clist:
                        s: CourseSection = pc["section"]
                        section_by_cand_id[pc["id"]] = s
                        job_cands.append({
                            "id": pc["id"],
                            "kch": s.course_id,
                            "kxh": s.seq_no,
                            "courseName": s.name,
                            "teacher": s.teacher_clean,
                            "schedule": s.schedule_summary,
                            "note": pc["note"],
                        })
                    suffix = "-mon34" if mon_flag else ""
                    jobs.append({
                        "id": f"pe-{kch.lower()}{suffix}",
                        "groupId": "peGroup",
                        "search": {"kch": kch, "kcm": sec_first.name},
                        "candidates": job_cands,
                    })

        # D. Tier 1 — 毛概备选止损 Job (正选在体育后升级 98 / 低权重36；补退选合并为单一高效 Job 28→98→可选低权重36)
        if not confirmed_maogai and ((is_main_like and (mg_backup or mg_floor)) or (norm_phase == "catchup" and maogai_cands)):
            escalation_cands = []
            for item in mg_primary + mg_backup + mg_floor:
                s: CourseSection = item["section"]
                section_by_cand_id[item["id"]] = s
                cand_entry: Dict[str, Any] = {
                    "id": item["id"],
                    "kch": s.course_id,
                    "kxh": s.seq_no,
                    "courseName": s.name,
                    "teacher": s.teacher_clean,
                    "schedule": s.schedule_summary,
                    "role": item["role"],
                    "note": item["note"],
                }
                if item["role"] == "emergency_floor":
                    cand_entry["minRound"] = floor_min_round
                escalation_cands.append(cand_entry)

            sec_mg = (mg_primary or mg_backup or mg_floor)[0]["section"]
            jobs.append({
                "id": "maogai-escalation" if is_main_like else "maogai-recovery",
                "groupId": "maogaiGroup",
                "search": {"kch": sec_mg.course_id, "kcm": sec_mg.name},
                "candidates": escalation_cands,
            })

        # D2. Tier 1 — 开抢特化跨专核心两门（刘平 3分 + 李晓峰职规 1分，与划船 02 组成特化核心三课！）
        sprint_core_sections: List[CourseSection] = []
        if rowing_sec:
            sprint_core_sections.append(rowing_sec)
        for core_k in SPRINT_CORE_ELECTIVE_KEYS:
            csec = cat.get(core_k)
            if csec:
                sprint_core_sections.append(csec)

        elective_by_key: Dict[str, Dict[str, Any]] = {it["key"]: it for it in elective_pool}
        tier_c_by_key: Dict[str, Dict[str, Any]] = {
            it["key"]: it for it in audit["buckets"]["tier_c_teacher_changed_warning"]
        }

        def _append_elective_job(
            sec: CourseSection,
            item: Dict[str, Any],
            tier_num: int,
            extra_note_suffix: str = "",
        ) -> None:
            gid = f"elec_{sec.course_id.lower()}_{sec.seq_no.lower()}"
            if gid in groups:
                return
            eff_trust = item.get("effectiveTrust", "verified_teacher")
            if eff_trust == "verified_teacher":
                trust_tag = "严选同师"
            elif eff_trust == "verified_course_only":
                trust_tag = "口碑推荐课"
            else:
                trust_tag = "换师备选"
            bucket_label = "跨专" if item.get("bucket") == "cross_major" else "通识"
            tier_prefix = "特化核心·" if tier_num == 1 else ("冲突替补·" if tier_num == 3 else "")
            groups[gid] = {
                "label": f"{sec.name} ({tier_prefix}{bucket_label}{sec.credit:g}分·{trust_tag})",
                "mode": "one",
                "tier": tier_num,
                "effectiveTrust": eff_trust,
                "bucket": item.get("bucket", "cross_major"),
            }
            cid = _slug_id("elec", sec)
            section_by_cand_id[cid] = sec
            note_txt = f"{sec.teacher_clean} {sec.credit:g}分{bucket_label} {sec.schedule_summary} [{trust_tag}]"
            if extra_note_suffix:
                note_txt += f" {extra_note_suffix}"
            jobs.append({
                "id": f"job-{sec.course_id.lower()}-{sec.seq_no.lower()}",
                "groupId": gid,
                "search": {"kch": sec.course_id, "kcm": sec.name.split("：", 1)[0][:12]},
                "candidates": [{
                    "id": cid,
                    "kch": sec.course_id,
                    "kxh": sec.seq_no,
                    "courseName": sec.name,
                    "teacher": sec.teacher_clean,
                    "schedule": sec.schedule_summary,
                    "effectiveTrust": eff_trust,
                    "note": note_txt,
                }],
            })

        # 先编排特化核心跨专两门 (104800030_01 刘平 -> 402360010_02 李晓峰)，全阶段均位于 Tier 1 最前排！
        hard_core_confirmed = list(base_sections)
        if confirmed_maogai and all(s.key != confirmed_maogai.key for s in hard_core_confirmed):
            hard_core_confirmed.append(confirmed_maogai)
        if confirmed_pe and all(s.key != confirmed_pe.key for s in hard_core_confirmed):
            hard_core_confirmed.append(confirmed_pe)

        for core_k in SPRINT_CORE_ELECTIVE_KEYS:
            item = elective_by_key.get(core_k)
            sec = cat.get(core_k)
            if not item or not sec:
                continue
            if sec.key in confirmed_keys:
                pruned_summary["confirmedElectivesPruned"].append(sec.key)
                continue
            conf_locked = check_schedule_conflicts(sec, confirmed_selected)
            if conf_locked:
                pruned_summary["conflictWithConfirmedPruned"].append({
                    "key": sec.key,
                    "name": sec.name,
                    "withKey": conf_locked[0]["withKey"],
                    "withName": conf_locked[0]["withName"],
                })
                continue
            _append_elective_job(sec, item, tier_num=1, extra_note_suffix="[特化核心]")

        # E. Tier 2 (不与特化三课冲突的好课) & Tier 3 (仅 main_with_conflicts: 与特化三课冲突的替补好课，自动双向互斥！)
        if not is_sprint:
            def _elec_sort_key(it: Dict[str, Any]) -> Tuple[int, int, str]:
                is_cross = 0 if it["bucket"] == "cross_major" else 1
                trust_order = 0 if it["effectiveTrust"] == "verified_teacher" else 1
                return (is_cross, trust_order, it["key"])

            remaining_pool = [it for it in elective_pool if it["key"] not in SPRINT_CORE_ELECTIVE_KEYS]
            non_conflict_items: List[Tuple[CourseSection, Dict[str, Any]]] = []
            conflict_backup_items: List[Tuple[CourseSection, Dict[str, Any], List[Dict[str, Any]], bool]] = []

            for item in sorted(remaining_pool, key=_elec_sort_key):
                sec = cat.get(item["key"])
                if not sec:
                    continue
                if sec.key in confirmed_keys:
                    pruned_summary["confirmedElectivesPruned"].append(sec.key)
                    continue
                conf_core3 = check_schedule_conflicts(sec, sprint_core_sections, ignore_course_ids=[sec.course_id])
                if not conf_core3:
                    # 不与特化三课冲突：按完整已中签表严格剪枝，进入 Tier 2（02A 与 02B 均包含）
                    conf_locked = check_schedule_conflicts(sec, confirmed_selected)
                    if conf_locked:
                        pruned_summary["conflictWithConfirmedPruned"].append({
                            "key": sec.key,
                            "name": sec.name,
                            "withKey": conf_locked[0]["withKey"],
                            "withName": conf_locked[0]["withName"],
                        })
                        continue
                    non_conflict_items.append((sec, item))
                else:
                    # 与特化三课冲突：在 02A (main) 中严禁混入；在 02B (main_with_conflicts) 中作为 Tier 3 冲突替补纳入！
                    if is_with_conflicts:
                        conf_hard = check_schedule_conflicts(sec, hard_core_confirmed)
                        if conf_hard:
                            continue
                        hits_opt_ge = bool(check_schedule_conflicts(sec, confirmed_selected))
                        conflict_backup_items.append((sec, item, conf_core3, hits_opt_ge))
                    else:
                        conf_locked = check_schedule_conflicts(sec, confirmed_selected)
                        if conf_locked:
                            pruned_summary["conflictWithConfirmedPruned"].append({
                                "key": sec.key,
                                "name": sec.name,
                                "withKey": conf_locked[0]["withKey"],
                                "withName": conf_locked[0]["withName"],
                            })

            # 02B 额外补齐明确的「撞特化三课」换师备选课（如公共关系学/中国民俗学，明确标注[换师备选]）
            if is_with_conflicts:
                for ck in CONFLICT_BACKUP_TIER_C_KEYS:
                    item = tier_c_by_key.get(ck)
                    sec = cat.get(ck)
                    if not item or not sec or sec.key in confirmed_keys:
                        continue
                    if check_schedule_conflicts(sec, hard_core_confirmed):
                        continue
                    conf_core3 = check_schedule_conflicts(sec, sprint_core_sections, ignore_course_ids=[sec.course_id])
                    if conf_core3:
                        hits_opt_ge = bool(check_schedule_conflicts(sec, confirmed_selected))
                        conflict_backup_items.append((sec, item, conf_core3, hits_opt_ge))

            # 先写 Tier 2（不与特化三课冲突的好课）
            for sec, item in non_conflict_items:
                _append_elective_job(sec, item, tier_num=2, extra_note_suffix="[不撞特化三课]")

            # 再写 Tier 3（仅 02B: 与特化三课冲突的替补好课，靠双向互斥矩阵防撞）
            for sec, item, conf_core3, hits_opt_ge in conflict_backup_items:
                hit_names = "/".join(sorted({x["withName"][:6] for x in conf_core3}))
                opt_hint = "·退工作压力后生效" if hits_opt_ge else ""
                _append_elective_job(
                    sec,
                    item,
                    tier_num=3,
                    extra_note_suffix=f"[撞特化:{hit_names}{opt_hint}]",
                )

        # F. 数学计算双向互斥矩阵 + 零遗漏断言
        mutex_stats = self._compute_bidirectional_mutex(groups, jobs, section_by_cand_id)
        if mutex_stats["uncoveredTwoWay"] != 0:
            raise RuntimeError(f"双向互斥自检失败: {mutex_stats['uncoveredDetails']}")

        # G. 补退选阶段自动注入外部体育-4 DOM 冲突表（当用户正选已持某体育班时，补退选脚本自动跳过撞车选修/毛概98）
        external_dom_conflicts: Dict[str, List[str]] = {}
        if norm_phase == "catchup":
            all_pe_pool = self._build_pe_candidates(prof, cat, base_sections, rowing_sec, prefer_mon_safe_first=False)
            for pc in all_pe_pool:
                pe_sec: CourseSection = pc["section"]
                hit_cids: List[str] = []
                for cid, c_sec in section_by_cand_id.items():
                    if pe_sec.conflicts_with(c_sec):
                        hit_cids.append(cid)
                if hit_cids:
                    external_dom_conflicts[pe_sec.key] = sorted(hit_cids)

        return {
            "phase": norm_phase,
            "generatedAt": _now_iso(),
            "term": prof.target_term,
            "strictVerifiedOnly": prof.strict_verified_only,
            "liveState": {
                "selectedCount": len(sel),
                "totalCredits": credit_plan["currentSelectedCredits"],
                "hasMaoGai": has_maogai,
                "currentMaoGai": cur_maogai.key if cur_maogai else None,
                "hasPE": has_pe,
                "currentPE": cur_pe.key if cur_pe else None,
                "hasRowing02": has_rowing,
                "confirmedPruning": pruned_summary,
            },
            "configHints": {
                "peFirstGate": is_main_like,
                "maogaiSoloRounds": 0 if is_sprint else (6 if norm_phase == "main" else 4),
                "enableMaogaiEmergencyFloor": bool(mg_floor) and is_main_like,
                "maogaiFloorAfterRounds": floor_min_round,
                "maogaiFloorRequirePeDone": is_main_like,
            },
            "groups": groups,
            "jobs": jobs,
            "externalDomConflicts": external_dom_conflicts,
            "mutexVerification": mutex_stats,
            "fourLotteryScenarios": self._build_four_lottery_scenarios(prof, cur_maogai, cur_pe, has_rowing),
            "creditSolver": credit_plan,
            "teacherChangedWarnings": audit["buckets"]["tier_c_teacher_changed_warning"],
        }

    @staticmethod
    def _build_four_lottery_scenarios(
        prof: StudentProfile,
        cur_maogai: Optional[CourseSection],
        cur_pe: Optional[CourseSection],
        has_rowing: bool,
    ) -> List[Dict[str, Any]]:
        """站在用户视角拆解抽签后的全部 4 种结果应对剧本"""
        return [
            {
                "scenario": "S1_BOTH_SURVIVED",
                "title": "最佳情况：毛概28(刘有军) 与 体育-4(蔡舸04) 全部中签保留",
                "action": (
                    "1) 毛概28与体育04全部不动（已锁定好老师）；"
                    "2) 正选直接跳过毛概与体育（0次无效查询），全火力冲刺划船02 + 文学文本细读(2分跨专) + 舞台编剧基础(3分人文艺术通识，可选)；"
                    "3) 补退选末期看已中选修多退少补。"
                ),
            },
            {
                "scenario": "S2_PE_DROPPED_ONLY",
                "title": "掉体育、保毛概：毛概28存活，体育-4落选（高危！正选是体育最后机会）",
                "action": (
                    "1) 因补退选无法抢体育，正选脚本自动触发 peFirstGate=true，100% 火力先锁体育-4："
                    "董强羽毛球(11周二5-6 → 12周二8-9 → 07周一3-4) → 蔡舸网球(04周二5-6 → 01周一3-4) → 高金霞网球(13周四8-9) → 传统养生(04/01)；"
                    "2) 体育一抢中立即解锁划船02 + 第二梯队严选跨专/通识。"
                ),
            },
            {
                "scenario": "S3_MAOGAI_DROPPED_ONLY",
                "title": "掉毛概、保体育：体育-4存活，毛概28落选（止损抢回剧本）",
                "action": (
                    "1) 脚本自动识别体育已选并跳过体育组；"
                    "2) 前6轮专注高频抢回「107446030-28 刘有军」(周四10-12，0冲突) → 「107446030-98 冯兵*段文健」(周一1-3，与周二5-6体育零冲突)；"
                    "3) 若正选前12轮28/98均满，允许按需触发36纪志耿(仅非周二5-6体育时)或直接留到补退选用02号脚本+哨兵持续捡漏刘有军28！"
                ),
            },
            {
                "scenario": "S4_BOTH_DROPPED",
                "title": "极端双掉：毛概28 与 体育-4 同时落选（程序同步双救剧本）",
                "action": (
                    "1) 第1个查询立刻探测毛概28(刘有军，与8个体育班全零冲突，有余量秒抢)；"
                    "2) 紧接着 peFirstGate=true 锁死体育-4，且优先非周一3-4班次（董强11/12、蔡舸04、高金霞13），"
                    "天然保留周一1-3给毛概98；"
                    "3) 若体育中了周一3-4(如董强07)，双向互斥自动禁用毛概98、继续专攻刘有军28（并允许12轮后应急保底36纪志耿，补退选再换回28刘有军）；"
                    "4) 体育和毛概全部落袋后再释放第二梯队，划船02全程伴随监控。"
                ),
            },
        ]
