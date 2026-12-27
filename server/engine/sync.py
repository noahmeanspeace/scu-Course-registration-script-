"""
SCU-Blade v3.0 自动只读信息同步引擎 (自动查信息)
- 绝不提交选课、绝不拉取或识别验证码、绝不触发教务处高频风控
- 自动从口碑库 + 当前课表 + 体育/划船目标推导最小去重关键词集合
- 支持批量节流拉取 URP 自由选课/培养方案/院系/校级公选列表并自动合并多行排课
- 自动刷新已选课列表并输出结构化变更 Diff（新增/掉课/状态变化）
"""
from __future__ import annotations

import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import requests

from .models import CourseSection, StudentProfile
from .rules import merge_raw_rows_to_sections
from .stores import CatalogStore, ProfileStore, ReputationStore

BASE_URP = "http://zhjw.scu.edu.cn"
COURSE_SELECT_INDEX_URL = f"{BASE_URP}/student/courseSelect/courseSelect/index"

PHASE_ENDPOINTS: Dict[str, Dict[str, Any]] = {
    "free": {
        "id": "free",
        "name": "自由选课(正选/补退选)",
        "url": f"{BASE_URP}/student/courseSelect/freeCourse/courseList",
        "listKey": "rwRxkZlList",
        "needMajorId": False,
    },
    "plan": {
        "id": "plan",
        "name": "培养方案选课",
        "url": f"{BASE_URP}/student/courseSelect/planCourse/courseList",
        "listKey": "rwfalist",
        "needMajorId": True,
    },
    "depart": {
        "id": "depart",
        "name": "院系课程",
        "url": f"{BASE_URP}/student/courseSelect/departCourse/courseList",
        "listKey": "rwXirxkZlList",
        "needMajorId": True,
    },
    "school": {
        "id": "school",
        "name": "校级公选课",
        "url": f"{BASE_URP}/student/courseSelect/schoolCourse/courseList",
        "listKey": "rwXarxkZlList",
        "needMajorId": False,
    },
}

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "X-Requested-With": "XMLHttpRequest",
    "Referer": COURSE_SELECT_INDEX_URL,
}


class SessionExpiredError(RuntimeError):
    """URP 会话失效异常（供哨兵与同步器精准识别并优雅暂停）"""


def _parse_json_list(val: Any) -> List[Dict[str, Any]]:
    import json

    if isinstance(val, list):
        return [x for x in val if isinstance(x, dict)]
    if isinstance(val, str) and val.strip():
        try:
            parsed = json.loads(val)
            if isinstance(parsed, list):
                return [x for x in parsed if isinstance(x, dict)]
        except Exception:
            return []
    return []


def _check_urp_response(resp: requests.Response) -> Dict[str, Any]:
    if resp.status_code in (302, 401, 403) or "login" in str(resp.url).lower():
        raise SessionExpiredError("教务系统会话已失效，请重新微信扫码登录")
    if resp.status_code != 200:
        raise RuntimeError(f"教务处接口返回异常状态码 HTTP {resp.status_code}")
    raw = resp.text.strip()
    if not raw or "login" in raw[:300].lower() or "统一身份认证" in raw[:400]:
        raise SessionExpiredError("教务系统响应重定向至登录页，会话已失效")
    try:
        data = resp.json()
    except Exception as exc:
        raise RuntimeError(f"教务处响应非合法 JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise RuntimeError("教务处响应结构异常")
    return data


def warm_course_select_page(session: requests.Session) -> None:
    """只读预热选课主页（URP 选课列表接口要求当前 Session 先访问过 index）"""
    resp = session.get(COURSE_SELECT_INDEX_URL, headers=DEFAULT_HEADERS, timeout=12)
    if resp.status_code in (302, 401, 403) or "login" in str(resp.url).lower() or "统一身份认证" in resp.text[:400]:
        raise SessionExpiredError("教务系统会话已失效，无法进入选课中心")


def fetch_urp_course_rows(
    session: requests.Session,
    keyword: str,
    phase: str = "free",
    major_id: str = "",
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    只读查询单关键词课程列表，同时返回 (候选行列表, yxkclist已选行列表)。
    支持按纯数字课程号 (kch) 或课程名 (kcm) 查询。
    """
    meta = PHASE_ENDPOINTS.get(phase, PHASE_ENDPOINTS["free"])
    clean_kw = str(keyword or "").strip()
    is_kch = bool(clean_kw) and clean_kw.replace(" ", "").isalnum() and clean_kw[:6].isdigit()

    payload: Dict[str, str] = {
        "kkxsh": "",
        "kch": clean_kw if is_kch else "",
        "kcm": "" if is_kch else clean_kw,
        "skjs": "",
        "kclbdm": "",
        "xq": "0",
        "jc": "0",
    }
    if meta["needMajorId"] and major_id:
        payload["fajhh"] = major_id

    resp = session.post(meta["url"], data=payload, headers=DEFAULT_HEADERS, timeout=15)
    data = _check_urp_response(resp)
    rows = _parse_json_list(data.get(meta["listKey"]))
    selected_rows = _parse_json_list(data.get("yxkclist"))
    return rows, selected_rows


def fetch_urp_selected_sections(
    session: requests.Session,
    catalog_fallback: Optional[Dict[str, CourseSection]] = None,
) -> List[CourseSection]:
    """只读拉取当前 URP 已选/置入/预选课程列表，自动合并多时段并补全目录元数据"""
    warm_course_select_page(session)
    _, selected_rows = fetch_urp_course_rows(session, keyword="", phase="free")
    merged = merge_raw_rows_to_sections(selected_rows)
    sections = list(merged.values())
    if catalog_fallback:
        for sec in sections:
            cat = catalog_fallback.get(sec.key)
            if cat:
                if not sec.slots and cat.slots:
                    sec.slots = cat.slots
                if not sec.category and cat.category:
                    sec.category = cat.category
                if not sec.category2 and cat.category2:
                    sec.category2 = cat.category2
                if not sec.exam_type and cat.exam_type:
                    sec.exam_type = cat.exam_type
                if not sec.college and cat.college:
                    sec.college = cat.college
                if not sec.capacity and cat.capacity:
                    sec.capacity = cat.capacity
                sec.seats_free = cat.seats_free
    sections.sort(key=lambda s: s.key)
    return sections


def derive_smart_sync_keywords(
    profile: StudentProfile,
    reputation_store: ReputationStore,
    selected: Sequence[CourseSection],
) -> List[str]:
    """
    自动推导最小精准同步关键词集合（绝不无意义穷举）：
    1. 体育-4 + 划船 02
    2. 毛概/习概/当前已选必修课课程号（用于换老师扫描与余量追踪）
    3. 口碑库中所有非黑名单条目的课程号或核心课名
    """
    ordered: List[str] = []
    seen = set()

    def _add(kw: str) -> None:
        k = str(kw or "").strip()
        if k and k not in seen:
            seen.add(k)
            ordered.append(k)

    _add("107446030")      # 毛概
    _add("888007010A34")   # 体育-4羽毛球
    _add("888007010A36")   # 体育-4网球
    _add("888007010A47")   # 体育-4传统体育养生
    _add("888041020")      # 野外生存技能 (划船02)

    for k in profile.must_keep_course_ids:
        _add(k)
    for sec in selected:
        _add(sec.course_id)

    for entry in reputation_store.list_entries():
        if entry.trust_level == "blacklisted":
            continue
        if entry.course_id:
            _add(entry.course_id)
        elif entry.course_name:
            _add(entry.course_name.split("：", 1)[0][:10])

    return ordered


def sync_selected_from_urp(
    session: requests.Session,
    catalog_store: CatalogStore,
    profile_store: ProfileStore,
) -> Dict[str, Any]:
    """拉取最新已选课程并对比旧快照，输出精准新增/掉课 Diff"""
    profile = profile_store.load()
    prev_selected = catalog_store.load_selected()
    prev_map = {s.key: s for s in prev_selected}
    catalog = catalog_store.load_catalog()

    current = fetch_urp_selected_sections(session, catalog_fallback=catalog)
    cur_map = {s.key: s for s in current}

    dropped = [prev_map[k].to_dict() for k in sorted(set(prev_map) - set(cur_map))]
    added = [cur_map[k].to_dict() for k in sorted(set(cur_map) - set(prev_map))]
    status_changed = []
    for k in sorted(set(prev_map) & set(cur_map)):
        if prev_map[k].status_code != cur_map[k].status_code:
            status_changed.append({
                "key": k,
                "name": cur_map[k].name,
                "fromStatus": prev_map[k].status_code,
                "toStatus": cur_map[k].status_code,
            })

    catalog_store.save_selected(current, term=profile.target_term, source="urp_live_sync")
    return {
        "success": True,
        "count": len(current),
        "totalCredits": round(sum(s.credit for s in current), 2),
        "dropped": dropped,
        "added": added,
        "statusChanged": status_changed,
        "courses": [s.to_dict() for s in current],
    }


def sync_catalog_from_urp(
    session: requests.Session,
    catalog_store: CatalogStore,
    profile_store: ProfileStore,
    reputation_store: ReputationStore,
    keywords: Optional[Sequence[str]] = None,
    phase: str = "free",
    major_id: str = "",
    delay_sec: float = 0.35,
    on_progress: Optional[Callable[[int, int, str, int], None]] = None,
) -> Dict[str, Any]:
    """
    批量节流只读同步 URP 课程库（并附带刷新一次已选课）：
    - 未指定 keywords 时自动采用 derive_smart_sync_keywords() 精准同步所有相关课程
    - 自动合并多行排课，增量写入 catalog_snapshot.json
    """
    profile = profile_store.load()
    selected = catalog_store.load_selected()
    kw_list = [str(k).strip() for k in keywords if str(k).strip()] if keywords else derive_smart_sync_keywords(
        profile, reputation_store, selected
    )
    if not kw_list:
        return {"success": True, "keywordsQueried": 0, "sectionsUpdated": 0, "totalCatalog": len(catalog_store.load_catalog())}

    warm_course_select_page(session)
    merged_batch: Dict[str, CourseSection] = {}
    latest_selected_rows: List[Dict[str, Any]] = []
    errors: List[Dict[str, str]] = []
    safe_delay = max(0.2, float(delay_sec))

    for idx, kw in enumerate(kw_list, 1):
        try:
            rows, sel_rows = fetch_urp_course_rows(session, keyword=kw, phase=phase, major_id=major_id)
            if sel_rows:
                latest_selected_rows = sel_rows
            secs = merge_raw_rows_to_sections(rows, keyword=kw)
            for k, s in secs.items():
                if k in merged_batch:
                    old = merged_batch[k]
                    for okw in old.keywords:
                        if okw not in s.keywords:
                            s.keywords.append(okw)
                    sigs = {(sl.day, sl.start_session, sl.end_session, sl.week_mask) for sl in s.slots}
                    for sl in old.slots:
                        sig = (sl.day, sl.start_session, sl.end_session, sl.week_mask)
                        if sig not in sigs:
                            s.slots.append(sl)
                            sigs.add(sig)
                merged_batch[k] = s
            if on_progress:
                on_progress(idx, len(kw_list), kw, len(secs))
        except SessionExpiredError:
            raise
        except Exception as exc:
            errors.append({"keyword": kw, "error": str(exc)})

        if idx < len(kw_list):
            time.sleep(safe_delay)

    total_catalog = catalog_store.upsert_catalog_sections(
        merged_batch,
        term=profile.target_term,
        source=f"urp_batch_sync:{phase}",
    )

    selected_synced = 0
    if latest_selected_rows:
        catalog_now = catalog_store.load_catalog()
        sel_sections = list(merge_raw_rows_to_sections(latest_selected_rows).values())
        for sec in sel_sections:
            cat = catalog_now.get(sec.key)
            if cat and not sec.slots:
                sec.slots = cat.slots
        sel_sections.sort(key=lambda s: s.key)
        catalog_store.save_selected(sel_sections, term=profile.target_term, source="urp_batch_sync")
        selected_synced = len(sel_sections)

    return {
        "success": True,
        "phase": phase,
        "keywordsQueried": len(kw_list),
        "sectionsUpdated": len(merged_batch),
        "totalCatalog": total_catalog,
        "selectedSynced": selected_synced,
        "errors": errors,
    }
