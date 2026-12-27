"""
SCU-Blade v3.0 后台只读哨兵守护引擎 (哨兵程序)
安全定位：
- 严格 100% 只读监控！绝不提交选课、绝不拉取/识别/绕过验证码！
- 低频随机抖动轮询（最小间隔 15s，默认 45s），遇 401/会话失效立即优雅暂停并报警，绝不暴力撞库！
核心能力：
1. 监控已选课表变更：第一时间捕获 COURSE_DROPPED (如抽签掉毛概/掉体育/掉划船) 与 COURSE_ENROLLED
2. 监控重点目标余量：第一时间捕获 SEAT_AVAILABLE (如划船02 / 刘有军28 / 董强羽毛球放名额)
3. 自动联动调度 (auto_replan=True)：一旦发生掉课或新中课，自动刷新快照、重跑 CoursePlanner、
   重新编译最新 01_正选 / 02_补退选 F12 脚本并推送 SSE 告警 + 可选系统蜂鸣！
"""
from __future__ import annotations

import collections
import datetime
import os
import random
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from storage_utils import read_json_file_cached, write_json_atomic

from .models import CourseSection, SentinelEvent
from .planner import CoursePlanner
from .rules import merge_raw_rows_to_sections
from .script_compiler import compile_and_save_scripts
from .stores import CatalogStore, ProfileStore, ReputationStore
from .sync import SessionExpiredError, fetch_urp_course_rows, fetch_urp_selected_sections


def _now_iso() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _try_beep() -> None:
    if os.name != "nt":
        return
    try:
        import winsound

        winsound.Beep(1046, 180)
        winsound.Beep(1318, 220)
    except Exception:
        pass


class CourseSentinel:
    """后台只读哨兵管理器（线程安全单例）"""

    def __init__(
        self,
        data_dir: str,
        exports_dir: str,
        profile_store: ProfileStore,
        reputation_store: ReputationStore,
        catalog_store: CatalogStore,
        planner: CoursePlanner,
    ):
        self.data_dir = data_dir
        self.exports_dir = exports_dir
        self.events_path = os.path.join(data_dir, "sentinel_events.json")
        self.profile_store = profile_store
        self.reputation_store = reputation_store
        self.catalog_store = catalog_store
        self.planner = planner

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._subscribers: List[Tuple[Any, Any]] = []

        self.is_running: bool = False
        self.interval_sec: float = 45.0
        self.jitter_sec: float = 8.0
        self.auto_replan: bool = True
        self.enable_beep: bool = True
        self.watch_keys: List[str] = [
            "888041020_02",     # 划船 02
            "107446030_28",     # 毛概 刘有军 28
            "107446030_98",     # 毛概 冯兵*段文健 98
            "888007010A34_11",  # 董强羽毛球 周二5-6
            "888007010A34_12",  # 董强羽毛球 周二8-9
            "888007010A36_04",  # 蔡舸网球 周二5-6
            "888007010A36_13",  # 高金霞网球 周四8-9
        ]

        self.tick_count: int = 0
        self.last_tick_at: str = ""
        self.last_error: str = ""
        self._last_seats: Dict[str, int] = {}

        # 载入历史最近 200 条哨兵事件
        saved = read_json_file_cached(self.events_path, default=[])
        self._events = collections.deque(
            [SentinelEvent(**e) for e in saved[-200:] if isinstance(e, dict) and "event_id" in e],
            maxlen=200,
        )
        self._event_counter = self._events[-1].event_id if self._events else 0

    def subscribe(self, queue, loop) -> None:
        with self._lock:
            self._subscribers.append((queue, loop))

    def unsubscribe(self, queue) -> None:
        with self._lock:
            self._subscribers = [(q, l) for q, l in self._subscribers if q != queue]

    def _emit(self, event_type: str, severity: str, message: str, payload: Optional[Dict[str, Any]] = None) -> SentinelEvent:
        with self._lock:
            self._event_counter += 1
            ev = SentinelEvent(
                event_id=self._event_counter,
                timestamp=_now_iso(),
                event_type=event_type,
                severity=severity,
                message=message,
                payload=payload or {},
            )
            self._events.append(ev)
            try:
                write_json_atomic(self.events_path, [e.to_dict() for e in self._events])
            except Exception:
                pass
            for q, loop in list(self._subscribers):
                try:
                    if loop.is_running():
                        loop.call_soon_threadsafe(q.put_nowait, ev.to_dict())
                except Exception:
                    pass
        if self.enable_beep and severity in ("CRITICAL", "HIGH"):
            _try_beep()
        return ev

    def get_events(self, since_id: int = 0, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock:
            matched = [e.to_dict() for e in self._events if e.event_id > since_id]
            return matched[-max(1, min(200, int(limit))):]

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "isRunning": self.is_running,
                "mode": "READ_ONLY_SENTINEL",
                "intervalSec": self.interval_sec,
                "jitterSec": self.jitter_sec,
                "autoReplan": self.auto_replan,
                "enableBeep": self.enable_beep,
                "watchKeys": list(self.watch_keys),
                "tickCount": self.tick_count,
                "lastTickAt": self.last_tick_at,
                "lastError": self.last_error,
                "eventCount": len(self._events),
                "latestEventId": self._event_counter,
            }

    def start(
        self,
        session_provider: Callable[[], Any],
        watch_keys: Optional[Sequence[str]] = None,
        interval_sec: Optional[float] = None,
        auto_replan: Optional[bool] = None,
        enable_beep: Optional[bool] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            if watch_keys is not None:
                cleaned = [str(k).strip().upper() for k in watch_keys if str(k).strip()]
                if cleaned:
                    self.watch_keys = cleaned
            if interval_sec is not None:
                self.interval_sec = max(15.0, float(interval_sec))
            if auto_replan is not None:
                self.auto_replan = bool(auto_replan)
            if enable_beep is not None:
                self.enable_beep = bool(enable_beep)

            if self.is_running and self._thread and self._thread.is_alive():
                return {"success": True, "message": "只读哨兵已在运行中（已更新配置）", "status": self.get_status()}

            self._stop_event.clear()
            self.is_running = True
            self.last_error = ""
            self._thread = threading.Thread(
                target=self._run_loop,
                args=(session_provider,),
                name="scu_blade_sentinel",
                daemon=True,
            )
            self._thread.start()
            self._emit(
                "INFO",
                "INFO",
                f"只读哨兵已启动 (间隔 {self.interval_sec:.0f}s，监控 {len(self.watch_keys)} 门重点目标，autoReplan={self.auto_replan})",
                {"watchKeys": list(self.watch_keys)},
            )
            return {"success": True, "message": "只读哨兵已启动", "status": self.get_status()}

    def stop(self) -> Dict[str, Any]:
        with self._lock:
            was_running = self.is_running
            self._stop_event.set()
            self.is_running = False
            t = self._thread
        if t and t.is_alive():
            t.join(timeout=3.0)
        if was_running:
            self._emit("INFO", "INFO", "只读哨兵已停止")
        return {"success": True, "message": "只读哨兵已停止", "status": self.get_status()}

    def _run_loop(self, session_provider: Callable[[], Any]) -> None:
        while not self._stop_event.is_set():
            try:
                sess = session_provider()
                if sess is None:
                    self.last_error = "URP 会话未登录，哨兵暂停等待扫码"
                    self._emit("SESSION_EXPIRED", "HIGH", self.last_error)
                    self.is_running = False
                    break
                self.tick_once(session=sess)
            except SessionExpiredError as exc:
                self.last_error = str(exc)
                self._emit("SESSION_EXPIRED", "CRITICAL", f"教务会话失效，哨兵自动停机防风控: {exc}")
                self.is_running = False
                break
            except Exception as exc:
                self.last_error = str(exc)
                self._emit("WARNING", "WARNING", f"哨兵单次轮询异常: {exc}")

            wait_time = self.interval_sec + random.uniform(0.0, self.jitter_sec)
            if self._stop_event.wait(timeout=wait_time):
                break

    def tick_once(
        self,
        session: Optional[Any] = None,
        simulated_selected: Optional[List[CourseSection]] = None,
        simulated_watch_sections: Optional[Dict[str, CourseSection]] = None,
    ) -> Dict[str, Any]:
        """
        执行一次只读哨兵检测（支持真实 URP Session，也支持注入模拟数据供单元测试/演练）：
        1. 对比已选课快照 -> 检测 COURSE_DROPPED / COURSE_ENROLLED
        2. 对比重点目标余量 -> 检测 SEAT_AVAILABLE
        3. 若已选课变更且 auto_replan=True -> 自动更新快照 + 重算方案 + 重新编译 F12 脚本！
        """
        prof = self.profile_store.load()
        prev_selected = self.catalog_store.load_selected()
        prev_map = {s.key: s for s in prev_selected}
        catalog = self.catalog_store.load_catalog()

        emitted: List[Dict[str, Any]] = []

        # 1. 拉取当前已选课
        if simulated_selected is not None:
            cur_selected = list(simulated_selected)
        elif session is not None:
            cur_selected = fetch_urp_selected_sections(session, catalog_fallback=catalog)
        else:
            raise RuntimeError("tick_once 需要传入有效 URP session 或 simulated_selected")

        cur_map = {s.key: s for s in cur_selected}
        dropped_keys = sorted(set(prev_map) - set(cur_map))
        added_keys = sorted(set(cur_map) - set(prev_map))

        for dk in dropped_keys:
            sec = prev_map[dk]
            sev = "CRITICAL" if (sec.course_id == "107446030" or sec.course_id.startswith("888007010") or dk == "888041020_02") else "HIGH"
            ev = self._emit(
                "COURSE_DROPPED",
                sev,
                f"⚠️ 检测到掉课: {sec.key} 《{sec.name}》({sec.teacher_clean})",
                {"course": sec.to_dict()},
            )
            emitted.append(ev.to_dict())

        for ak in added_keys:
            sec = cur_map[ak]
            ev = self._emit(
                "COURSE_ENROLLED",
                "HIGH",
                f"🎉 检测到新中课程: {sec.key} 《{sec.name}》({sec.teacher_clean})",
                {"course": sec.to_dict()},
            )
            emitted.append(ev.to_dict())

        # 2. 按需检测重点关注课程余量变化（按唯一 kch 合并请求，最小化 URP 负载）
        watched_results: Dict[str, CourseSection] = {}
        if simulated_watch_sections is not None:
            watched_results = dict(simulated_watch_sections)
        elif session is not None and self.watch_keys:
            unique_kchs = sorted({k.split("_", 1)[0] for k in self.watch_keys if "_" in k})
            for idx, kch in enumerate(unique_kchs):
                rows, _ = fetch_urp_course_rows(session, keyword=kch, phase="free")
                merged = merge_raw_rows_to_sections(rows, keyword=kch)
                for k, s in merged.items():
                    if k in self.watch_keys:
                        watched_results[k] = s
                if idx + 1 < len(unique_kchs):
                    time.sleep(0.25)

        if watched_results:
            self.catalog_store.upsert_catalog_sections(watched_results, term=prof.target_term, source="sentinel_watch")
            for wk, sec in sorted(watched_results.items()):
                prev_seats = self._last_seats.get(wk)
                self._last_seats[wk] = sec.seats_free
                if sec.seats_free > 0 and (prev_seats is None or prev_seats <= 0) and wk not in cur_map:
                    ev = self._emit(
                        "SEAT_AVAILABLE",
                        "CRITICAL" if wk in ("888041020_02", "107446030_28") else "HIGH",
                        f"🔥 余量告警: {wk} 《{sec.name}》({sec.teacher_clean}) 当前余量 {sec.seats_free}/{sec.capacity}！",
                        {"section": sec.to_dict()},
                    )
                    emitted.append(ev.to_dict())

        # 3. 如有课表变更，立即持久化并触发自动重排 + 重新编译最新 F12 脚本！
        replan_result: Optional[Dict[str, Any]] = None
        if dropped_keys or added_keys:
            self.catalog_store.save_selected(cur_selected, term=prof.target_term, source="sentinel_sync")
            if self.auto_replan:
                fresh_catalog = self.catalog_store.load_catalog()
                plan_sprint = self.planner.build_plan(phase="main_sprint", profile=prof, catalog=fresh_catalog, selected=cur_selected)
                plan_main = self.planner.build_plan(phase="main", profile=prof, catalog=fresh_catalog, selected=cur_selected)
                plan_conf = self.planner.build_plan(phase="main_with_conflicts", profile=prof, catalog=fresh_catalog, selected=cur_selected)
                replan_result = compile_and_save_scripts(
                    {"main_sprint": plan_sprint, "main": plan_main, "main_with_conflicts": plan_conf},
                    output_dir=self.exports_dir,
                    mirror_dir=prof.exports_mirror_dir,
                )
                ev = self._emit(
                    "PLAN_UPDATED",
                    "HIGH",
                    f"已根据最新课表自动重排并更新 {len(replan_result['scripts'])} 份 F12 选课脚本",
                    {"scripts": [s["path"] for s in replan_result["scripts"]]},
                )
                emitted.append(ev.to_dict())

        with self._lock:
            self.tick_count += 1
            self.last_tick_at = _now_iso()
            self.last_error = ""

        return {
            "success": True,
            "tickCount": self.tick_count,
            "timestamp": self.last_tick_at,
            "selectedCount": len(cur_selected),
            "droppedKeys": dropped_keys,
            "addedKeys": added_keys,
            "watchedChecked": len(watched_results),
            "emittedEvents": emitted,
            "replanTriggered": replan_result is not None,
            "replanResult": replan_result,
        }
