"""
SCU 选课只读查询兼容路由 (/api/grab/*)
已彻底剥离原 OCR 暴力提交与队列轮询逻辑，仅提供只读查课、已选查询与阶段元数据接口。
智能调度、口碑台账、哨兵监控与 F12 脚本编译请使用 /api/engine/*。
"""
from typing import Optional

from fastapi import APIRouter, HTTPException, Query

import state
from course_grabber import PHASE_META, grabber_manager

router = APIRouter()


@router.get("/api/grab/phases")
async def get_grab_phases_api():
    """获取四川大学支持的选课查询阶段元数据"""
    return {
        "currentPhase": grabber_manager.config.phase,
        "current_phase": grabber_manager.config.phase,
        "phases": list(PHASE_META.values()),
    }


@router.get("/api/grab/major-id")
def get_major_id_api(refresh: bool = Query(default=False, description="是否重新从教务处探测")):
    """获取当前学生的方案计划号 (fajhh)"""
    state.ensure_authenticated()
    major_id = grabber_manager.config.major_id
    if refresh or not major_id:
        try:
            detected = grabber_manager.fetch_major_id(state.client.session, auto_save=True)
            if detected:
                major_id = detected
        except Exception:
            pass
    return {
        "majorId": major_id or "",
        "username": state.client.username,
        "studentName": state.client.student_name,
    }


@router.get("/api/grab/search")
def search_courses_api(
    keyword: str = Query(..., description="课程名称或课程号"),
    phase: str = Query(default="free", description="选课阶段 (free, plan, depart, school)"),
    majorId: Optional[str] = Query(default=None, description="自定义方案计划号"),
):
    """按关键词只读检索课程列表与实时余量"""
    state.ensure_authenticated()
    if not keyword.strip():
        return {"courses": [], "count": 0}
    try:
        fajhh = majorId.strip() if majorId else (grabber_manager.config.major_id or "")
        courses = grabber_manager.search_courses(
            session=state.client.session,
            keyword=keyword,
            phase=phase,
            major_id=fajhh,
        )
        data = [
            {
                "kcId": c.kc_id,
                "displayId": c.display_id,
                "courseId": c.course_id,
                "seqNo": c.seq_no,
                "name": c.name,
                "teacher": c.teacher,
                "seatsFree": c.seats_free,
                "capacity": c.capacity,
                "classroom": c.classroom,
                "planId": c.plan_id,
                "schedule": c.schedule,
                "credit": c.credit,
                "campus": c.campus,
                "courseCategory": c.course_category,
                "restriction": c.restriction,
                "raw": c.raw,
            }
            for c in courses
        ]
        return {"success": True, "keyword": keyword, "phase": phase, "count": len(data), "courses": data}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"检索课程失败: {str(e)}")


@router.get("/api/grab/selected")
def get_selected_courses_api():
    """获取当前教务系统已选课程列表"""
    state.ensure_authenticated()
    try:
        courses = grabber_manager.get_selected_courses(state.client.session)
        return {"success": True, "count": len(courses), "courses": courses}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取已选课程列表失败: {str(e)}")


@router.get("/api/grab/status")
async def get_grab_status_api():
    return grabber_manager.get_status_overview()
