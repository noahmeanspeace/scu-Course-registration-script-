"""
SCU-Blade v3.0 智能决策、自动查课、口碑台账、脚本编译与只读哨兵路由 (/api/engine/*)
全部端点均自动受 SecurityAuthMiddleware (Master Token / Client-Bound Token / Short-Lived SSE Ticket) 保护。
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

import state
from engine import (
    ReputationEntry,
    SessionExpiredError,
    sync_catalog_from_urp,
    sync_selected_from_urp,
)

router = APIRouter(prefix="/api/engine", tags=["SCU-Blade v3.0"])


class ReputationUpsertRequest(BaseModel):
    entryId: str
    courseName: str
    courseId: str = ""
    seqNo: str = ""
    teachers: List[str] = Field(default_factory=list)
    categoryHint: str = "general"
    trustLevel: str = "verified_teacher"
    sourceType: str = "user_confirmed"
    priority: int = 50
    notes: str = ""
    tags: List[str] = Field(default_factory=list)


class BlacklistRequest(BaseModel):
    courseName: str
    courseId: str = ""
    teachers: List[str] = Field(default_factory=list)
    notes: str = "用户明确拉黑避雷"
    categoryHint: str = "general"


class CatalogSyncRequest(BaseModel):
    keywords: Optional[List[str]] = None
    phase: str = "free"
    majorId: str = ""
    delaySec: float = 0.35


class PlanRequest(BaseModel):
    phase: str = "main"
    includeCourseOnlyTierB: bool = True
    includeWeekendArts: bool = True
    includeMaogaiEmergencyFloor: bool = True
    preferMonSafePeWhenMaogaiMissing: bool = True


class CompileScriptsRequest(BaseModel):
    phases: List[str] = Field(default_factory=lambda: ["main_sprint", "main", "main_with_conflicts"])
    includeCourseOnlyTierB: bool = True
    includeWeekendArts: bool = True
    includeMaogaiEmergencyFloor: bool = True
    outputDir: Optional[str] = None
    mirrorDir: Optional[str] = None


class SentinelStartRequest(BaseModel):
    watchKeys: Optional[List[str]] = None
    intervalSec: float = 45.0
    autoReplan: bool = True
    enableBeep: bool = True


# ================== 1. 引擎总览与学生档案 ==================

@router.get("/overview")
async def engine_overview_api():
    return state.blade_engine.get_overview()


@router.get("/profile")
async def engine_get_profile_api():
    return state.blade_engine.profile_store.load().to_dict()


@router.put("/profile")
def engine_patch_profile_api(updates: Dict[str, Any] = Body(...)):
    updated = state.blade_engine.profile_store.patch(updates)
    return {"success": True, "profile": updated.to_dict()}


# ================== 2. 严格溯源口碑台账 CRUD ==================

@router.get("/reputation")
async def engine_list_reputation_api(
    trustLevel: Optional[str] = Query(default=None),
    category: Optional[str] = Query(default=None),
    sourceType: Optional[str] = Query(default=None),
    keyword: Optional[str] = Query(default=None),
):
    entries = state.blade_engine.reputation_store.list_entries(
        trust_level=trustLevel,
        category_hint=category,
        source_type=sourceType,
        keyword=keyword,
    )
    return {"count": len(entries), "entries": [e.to_dict() for e in entries]}


@router.post("/reputation")
def engine_upsert_reputation_api(req: ReputationUpsertRequest):
    entry = ReputationEntry(
        entry_id=req.entryId.strip(),
        course_name=req.courseName.strip(),
        course_id=req.courseId.strip().upper(),
        seq_no=req.seqNo.strip(),
        teachers=[t.strip() for t in req.teachers if t.strip()],
        category_hint=req.categoryHint.strip(),
        trust_level=req.trustLevel.strip(),
        source_type=req.sourceType.strip(),
        priority=int(req.priority),
        notes=req.notes.strip(),
        tags=[t.strip() for t in req.tags if t.strip()],
    )
    if not entry.entry_id or not entry.course_name:
        raise HTTPException(status_code=400, detail="entryId 与 courseName 均不能为空")
    saved = state.blade_engine.reputation_store.upsert(entry)
    return {"success": True, "entry": saved.to_dict()}


@router.post("/reputation/blacklist")
def engine_blacklist_api(req: BlacklistRequest):
    if not req.courseName.strip():
        raise HTTPException(status_code=400, detail="courseName 不能为空")
    saved = state.blade_engine.reputation_store.blacklist(
        course_name=req.courseName,
        course_id=req.courseId,
        teachers=req.teachers,
        notes=req.notes,
        category_hint=req.categoryHint,
    )
    return {"success": True, "entry": saved.to_dict()}


@router.delete("/reputation/{entry_id}")
def engine_delete_reputation_api(entry_id: str):
    ok = state.blade_engine.reputation_store.delete(entry_id)
    if not ok:
        raise HTTPException(status_code=404, detail=f"未找到口碑条目 {entry_id}")
    return {"success": True, "deleted": entry_id}


# ================== 3. 自动只读同步与离线极速查询 ==================

@router.post("/catalog/sync")
def engine_sync_catalog_api(req: CatalogSyncRequest = Body(default=CatalogSyncRequest())):
    state.ensure_authenticated()
    try:
        return sync_catalog_from_urp(
            session=state.client.session,
            catalog_store=state.blade_engine.catalog_store,
            profile_store=state.blade_engine.profile_store,
            reputation_store=state.blade_engine.reputation_store,
            keywords=req.keywords,
            phase=req.phase,
            major_id=req.majorId,
            delay_sec=req.delaySec,
        )
    except SessionExpiredError as exc:
        raise HTTPException(status_code=401, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"批量同步课程库失败: {exc}")


@router.post("/selected/sync")
def engine_sync_selected_api():
    state.ensure_authenticated()
    try:
        return sync_selected_from_urp(
            session=state.client.session,
            catalog_store=state.blade_engine.catalog_store,
            profile_store=state.blade_engine.profile_store,
        )
    except SessionExpiredError as exc:
        raise HTTPException(status_code=401, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"同步已选课程失败: {exc}")


@router.get("/catalog/query")
def engine_query_catalog_api(
    keyword: str = Query(default=""),
    courseId: str = Query(default=""),
    teacher: str = Query(default=""),
    campus: Optional[str] = Query(default=None),
    bucket: Optional[str] = Query(default=None, description="ge | cross_major | pe | maogai | all"),
    noExam: bool = Query(default=False),
    eligibleOnly: bool = Query(default=False),
    zeroConflict: bool = Query(default=False),
    verifiedOnly: bool = Query(default=False),
    minSeats: Optional[int] = Query(default=None),
    limit: int = Query(default=80, ge=1, le=500),
):
    prof = state.blade_engine.profile_store.load()
    rows = state.blade_engine.catalog_store.query(
        profile=prof,
        reputation_store=state.blade_engine.reputation_store,
        keyword=keyword,
        course_id=courseId,
        teacher=teacher,
        campus=campus,
        bucket=bucket,
        no_exam=noExam,
        eligible_only=eligibleOnly,
        zero_conflict=zeroConflict,
        verified_only=verifiedOnly,
        min_seats=minSeats,
        limit=limit,
    )
    return {
        "count": len(rows),
        "catalogMeta": state.blade_engine.catalog_store.load_catalog_meta(),
        "results": rows,
    }


# ================== 4. 全量口碑核查、换老师扫描与自动排课调度 ==================

@router.get("/audit")
def engine_audit_api():
    return state.blade_engine.planner.audit_reputation()


@router.get("/swaps")
def engine_swaps_api():
    return state.blade_engine.planner.analyze_swaps()


@router.post("/plan")
def engine_plan_api(req: PlanRequest = Body(default=PlanRequest())):
    try:
        return state.blade_engine.planner.build_plan(
            phase=req.phase,
            include_course_only_tier_b=req.includeCourseOnlyTierB,
            include_weekend_arts=req.includeWeekendArts,
            include_maogai_emergency_floor=req.includeMaogaiEmergencyFloor,
            prefer_mon_safe_pe_when_maogai_missing=req.preferMonSafePeWhenMaogaiMissing,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/scripts/compile")
def engine_compile_scripts_api(req: CompileScriptsRequest = Body(default=CompileScriptsRequest())):
    try:
        return state.blade_engine.compile_scripts(
            phases=req.phases,
            include_course_only_tier_b=req.includeCourseOnlyTierB,
            include_weekend_arts=req.includeWeekendArts,
            include_maogai_emergency_floor=req.includeMaogaiEmergencyFloor,
            output_dir=req.outputDir,
            mirror_dir=req.mirrorDir,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"编译 F12 脚本失败: {exc}")


# ================== 5. 后台只读哨兵 (零提交、零验证码) ==================

@router.get("/sentinel/status")
async def engine_sentinel_status_api():
    return state.blade_engine.sentinel.get_status()


@router.get("/sentinel/events")
async def engine_sentinel_events_api(
    sinceId: int = Query(default=0),
    limit: int = Query(default=50, ge=1, le=200),
):
    events = state.blade_engine.sentinel.get_events(since_id=sinceId, limit=limit)
    return {"count": len(events), "events": events, "status": state.blade_engine.sentinel.get_status()}


@router.post("/sentinel/start")
def engine_sentinel_start_api(req: SentinelStartRequest = Body(default=SentinelStartRequest())):
    state.ensure_authenticated()
    return state.blade_engine.sentinel.start(
        session_provider=lambda: state.client.session if state.client.is_logged_in else None,
        watch_keys=req.watchKeys,
        interval_sec=req.intervalSec,
        auto_replan=req.autoReplan,
        enable_beep=req.enableBeep,
    )


@router.post("/sentinel/stop")
def engine_sentinel_stop_api():
    return state.blade_engine.sentinel.stop()


@router.post("/sentinel/tick")
def engine_sentinel_tick_api():
    state.ensure_authenticated()
    try:
        return state.blade_engine.sentinel.tick_once(session=state.client.session)
    except SessionExpiredError as exc:
        raise HTTPException(status_code=401, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"哨兵巡检失败: {exc}")


@router.get("/sentinel/stream")
async def engine_sentinel_stream_api(request: Request):
    """通过 SSE 实时推送哨兵掉课/中课/余量开放/自动重排告警事件"""
    async def event_gen():
        loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue(maxsize=100)
        state.blade_engine.sentinel.subscribe(q, loop)
        try:
            for item in state.blade_engine.sentinel.get_events(limit=15):
                yield f"data: {json.dumps({'type': 'event', 'event': item}, ensure_ascii=False)}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15.0)
                    yield f"data: {json.dumps({'type': 'event', 'event': ev}, ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
        finally:
            state.blade_engine.sentinel.unsubscribe(q)

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"},
    )
