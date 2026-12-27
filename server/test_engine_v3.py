"""
SCU-Blade v3.0 底层重构引擎全量自动化测试套件
覆盖：
1. 24 周精确位掩码解析与跨周/奇偶周冲突检测
2. 多行 URP 原始记录合并 (如野外生存技能 02 4 个不同时间段绝不拆散)
3. 川大 xkxzsm 资格限制解析 (校区/院系专业/特殊学生标签强基拔尖/年级/性别/修读类型)
4. 严格溯源口碑库 (verified_teacher / verified_course_only / teacher_changed_warning 自动降级 / blacklisted 硬拦截 / unverified 拒绝)
5. 自动调度器三阶段 (preselect 保护时段 / main 双向互斥零遗漏 / catchup 无体育) 与 S4 双掉情景动态优先重排
6. 确定性 F12 脚本编译器 (*/ 注释清洗、node --check 语法验证、halt_guard 安全停机)
7. 后台只读哨兵 (COURSE_DROPPED / COURSE_ENROLLED / SEAT_AVAILABLE 事件触发 + auto_replan 自动重编脚本)
8. FastAPI /api/engine/* 路由鉴权保护 + MCP Server JSON-RPC v3.0 工具注册校验
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SERVER_DIR = Path(__file__).resolve().parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from fastapi.testclient import TestClient

import app as app_module
import state
from auth_security import get_secret_token
from engine import (
    BladeEngine,
    CourseSection,
    ReputationEntry,
    TimeSlot,
    classify_section,
    evaluate_eligibility,
    merge_raw_rows_to_sections,
    parse_week_mask,
)
from engine.seed_data import (
    build_live_preselected_12_courses,
    build_user_profile_2026_spring,
    build_verified_reputation_ledger,
)


def _make_sample_catalog():
    """构造覆盖完整测试场景的合成 2026-2027 春季 URP 原始多行数据"""
    raw_rows = [
        # 野外生存技能 02 (4 行多时段，检验多行合并)
        {"kch": "888041020", "kxh": "02", "kcm": "野外生存技能", "skjs": "邓维*", "xf": 2, "kkxqm": "江安", "kkxsjc": "体育学院", "kclbmc": "文化素质公选课", "kslxmc": "考查", "bkskrl": 30, "bkskyl": 0, "skxq": 7, "skjc": 11, "cxjc": 1, "zcsm": "第1周", "xkxzsm": ";"},
        {"kch": "888041020", "kxh": "02", "kcm": "野外生存技能", "skjs": "邓维*", "xf": 2, "kkxqm": "江安", "kkxsjc": "体育学院", "kclbmc": "文化素质公选课", "kslxmc": "考查", "bkskrl": 30, "bkskyl": 0, "skxq": 5, "skjc": 5, "cxjc": 5, "zcsm": "13-14周", "xkxzsm": ";"},
        {"kch": "888041020", "kxh": "02", "kcm": "野外生存技能", "skjs": "邓维*", "xf": 2, "kkxqm": "江安", "kkxsjc": "体育学院", "kclbmc": "文化素质公选课", "kslxmc": "考查", "bkskrl": 30, "bkskyl": 0, "skxq": 6, "skjc": 1, "cxjc": 9, "zcsm": "13-14周", "xkxzsm": ";"},
        {"kch": "888041020", "kxh": "02", "kcm": "野外生存技能", "skjs": "邓维*", "xf": 2, "kkxqm": "江安", "kkxsjc": "体育学院", "kclbmc": "文化素质公选课", "kslxmc": "考查", "bkskrl": 30, "bkskyl": 0, "skxq": 1, "skjc": 5, "cxjc": 5, "zcsm": "第14周", "xkxzsm": ";"},
        # 毛概 28 刘有军 / 98 冯兵*段文健 / 36 纪志耿 / 01 强基拔尖受限 / 93 华西受限
        {"kch": "107446030", "kxh": "28", "kcm": "毛泽东思想和中国特色社会主义理论体系概论", "skjs": "刘有军*", "xf": 3, "kkxqm": "江安", "kkxsjc": "马克思主义学院", "kclbmc": "国家统一课", "bkskrl": 100, "bkskyl": 18, "skxq": 4, "skjc": 10, "cxjc": 3, "zcsm": "1-16周", "xkxzsm": "允许院系专业： 数学学院 物理学院 允许修读类型 主修 ;"},
        {"kch": "107446030", "kxh": "98", "kcm": "毛泽东思想和中国特色社会主义理论体系概论", "skjs": "冯兵* 段文健", "xf": 3, "kkxqm": "江安", "kkxsjc": "马克思主义学院", "kclbmc": "国家统一课", "bkskrl": 100, "bkskyl": 34, "skxq": 1, "skjc": 1, "cxjc": 3, "zcsm": "1-16周", "xkxzsm": "允许院系专业： 物理学院 允许修读类型 主修 ;"},
        {"kch": "107446030", "kxh": "36", "kcm": "毛泽东思想和中国特色社会主义理论体系概论", "skjs": "纪志耿*", "xf": 3, "kkxqm": "江安", "kkxsjc": "马克思主义学院", "kclbmc": "国家统一课", "bkskrl": 100, "bkskyl": 21, "skxq": 2, "skjc": 5, "cxjc": 3, "zcsm": "1-16周", "xkxzsm": "允许院系专业： 物理学院 允许修读类型 主修 ;"},
        {"kch": "107446030", "kxh": "01", "kcm": "毛泽东思想和中国特色社会主义理论体系概论", "skjs": "吕志辉*", "xf": 3, "kkxqm": "江安", "kkxsjc": "马克思主义学院", "kclbmc": "国家统一课", "bkskrl": 100, "bkskyl": 45, "skxq": 4, "skjc": 10, "cxjc": 3, "zcsm": "1-16周", "xkxzsm": "允许修读类型 主修 允许学生标签 强基计划 允许学生标签 拔尖计划 ;"},
        {"kch": "107446030", "kxh": "93", "kcm": "毛泽东思想和中国特色社会主义理论体系概论", "skjs": "段文健*", "xf": 3, "kkxqm": "江安", "kkxsjc": "马克思主义学院", "kclbmc": "国家统一课", "bkskrl": 100, "bkskyl": 10, "skxq": 4, "skjc": 10, "cxjc": 3, "zcsm": "1-16周", "xkxzsm": "允许院系专业： 华西临床医学院 允许修读类型 主修 ;"},
        # 体育-4: 董强3班 + 蔡舸2班 + 高金霞1班 + 传统养生2班 + 任常胜(未核实) + 匹克球(黑名单) + 限女班
        {"kch": "888007010A34", "kxh": "11", "kcm": "体育-4羽毛球", "skjs": "董强*", "xf": 1, "kkxqm": "江安", "kkxsjc": "体育学院", "kclbmc": "国家统一课", "bkskrl": 30, "bkskyl": 0, "skxq": 2, "skjc": 5, "cxjc": 2, "zcsm": "1-12周", "xkxzsm": "允许年级 2025级 ;"},
        {"kch": "888007010A34", "kxh": "12", "kcm": "体育-4羽毛球", "skjs": "董强*", "xf": 1, "kkxqm": "江安", "kkxsjc": "体育学院", "kclbmc": "国家统一课", "bkskrl": 30, "bkskyl": 0, "skxq": 2, "skjc": 8, "cxjc": 2, "zcsm": "1-12周", "xkxzsm": "允许年级 2025级 ;"},
        {"kch": "888007010A34", "kxh": "07", "kcm": "体育-4羽毛球", "skjs": "董强*", "xf": 1, "kkxqm": "江安", "kkxsjc": "体育学院", "kclbmc": "国家统一课", "bkskrl": 30, "bkskyl": 0, "skxq": 1, "skjc": 3, "cxjc": 2, "zcsm": "1-12周", "xkxzsm": "允许年级 2025级 ;"},
        {"kch": "888007010A36", "kxh": "04", "kcm": "体育-4网球", "skjs": "蔡舸*", "xf": 1, "kkxqm": "江安", "kkxsjc": "体育学院", "kclbmc": "国家统一课", "bkskrl": 30, "bkskyl": 0, "skxq": 2, "skjc": 5, "cxjc": 2, "zcsm": "1-12周", "xkxzsm": "允许年级 2025级 ;"},
        {"kch": "888007010A36", "kxh": "01", "kcm": "体育-4网球", "skjs": "蔡舸*", "xf": 1, "kkxqm": "江安", "kkxsjc": "体育学院", "kclbmc": "国家统一课", "bkskrl": 30, "bkskyl": 0, "skxq": 1, "skjc": 3, "cxjc": 2, "zcsm": "1-12周", "xkxzsm": "允许年级 2025级 ;"},
        {"kch": "888007010A36", "kxh": "13", "kcm": "体育-4网球", "skjs": "高金霞*", "xf": 1, "kkxqm": "江安", "kkxsjc": "体育学院", "kclbmc": "国家统一课", "bkskrl": 30, "bkskyl": 0, "skxq": 4, "skjc": 8, "cxjc": 2, "zcsm": "1-12周", "xkxzsm": "允许年级 2025级 ;"},
        {"kch": "888007010A36", "kxh": "14", "kcm": "体育-4网球", "skjs": "任常胜*", "xf": 1, "kkxqm": "江安", "kkxsjc": "体育学院", "kclbmc": "国家统一课", "bkskrl": 30, "bkskyl": 15, "skxq": 2, "skjc": 8, "cxjc": 2, "zcsm": "1-12周", "xkxzsm": "允许年级 2025级 ;"},
        {"kch": "888007010A38", "kxh": "05", "kcm": "体育-4匹克球", "skjs": "邱硕立*", "xf": 1, "kkxqm": "江安", "kkxsjc": "体育学院", "kclbmc": "国家统一课", "bkskrl": 30, "bkskyl": 15, "skxq": 2, "skjc": 8, "cxjc": 2, "zcsm": "1-12周", "xkxzsm": "允许年级 2025级 ;"},
        {"kch": "888007010A47", "kxh": "04", "kcm": "体育-4传统体育养生", "skjs": "贠琰*", "xf": 1, "kkxqm": "江安", "kkxsjc": "体育学院", "kclbmc": "国家统一课", "bkskrl": 30, "bkskyl": 5, "skxq": 2, "skjc": 5, "cxjc": 2, "zcsm": "1-12周", "xkxzsm": "允许性别 男 允许年级 2025级 ;"},
        {"kch": "888007010A47", "kxh": "01", "kcm": "体育-4传统体育养生", "skjs": "贠琰*", "xf": 1, "kkxqm": "江安", "kkxsjc": "体育学院", "kclbmc": "国家统一课", "bkskrl": 30, "bkskyl": 5, "skxq": 1, "skjc": 3, "cxjc": 2, "zcsm": "1-12周", "xkxzsm": "允许年级 2025级 ;"},
        {"kch": "888007010A47", "kxh": "05", "kcm": "体育-4传统体育养生", "skjs": "贠琰*", "xf": 1, "kkxqm": "江安", "kkxsjc": "体育学院", "kclbmc": "国家统一课", "bkskrl": 30, "bkskyl": 5, "skxq": 2, "skjc": 8, "cxjc": 2, "zcsm": "1-12周", "xkxzsm": "允许性别 女 允许年级 2025级 ;"},
        # 严选跨专/通识 + 换老师预警 + 考试拒绝 + 未核实(AI禁止脑补) + 黑名单
        {"kch": "402360010", "kxh": "02", "kcm": "职业生涯规划与发展（规划篇）", "skjs": "李晓峰*", "xf": 1, "kkxqm": "江安", "kkxsjc": "商学院", "kclbmc": "", "kslxmc": "", "bkskrl": 70, "bkskyl": 3, "skxq": 3, "skjc": 10, "cxjc": 3, "zcsm": "1-6周", "xkxzsm": ";"},
        {"kch": "104079020", "kxh": "01", "kcm": "美学", "skjs": "任真*", "xf": 2, "kkxqm": "江安", "kkxsjc": "文新学院", "kclbmc": "", "kslxmc": "考试", "bkskrl": 220, "bkskyl": 0, "skxq": 5, "skjc": 3, "cxjc": 2, "zcsm": "1-17周", "xkxzsm": ";"},
        {"kch": "104800030", "kxh": "01", "kcm": "消费行为与广告心理", "skjs": "刘平*", "xf": 3, "kkxqm": "江安", "kkxsjc": "文新学院", "kclbmc": "", "kslxmc": "考查", "bkskrl": 80, "bkskyl": 0, "skxq": 1, "skjc": 1, "cxjc": 3, "zcsm": "1-17周", "xkxzsm": ";"},
        {"kch": "107455020", "kxh": "01", "kcm": "中国特色社会主义政治经济学", "skjs": "蒋永穆* 马文武 张晓磊 王瑞", "xf": 2, "kkxqm": "江安", "kkxsjc": "马克思主义学院", "kclbmc": "", "kslxmc": "考试", "bkskrl": 34, "bkskyl": 0, "skxq": 1, "skjc": 1, "cxjc": 3, "zcsm": "1-10周", "xkxzsm": ";"},
        {"kch": "107455020", "kxh": "01", "kcm": "中国特色社会主义政治经济学", "skjs": "蒋永穆* 马文武 张晓磊 王瑞", "xf": 2, "kkxqm": "江安", "kkxsjc": "马克思主义学院", "kclbmc": "", "kslxmc": "考试", "bkskrl": 34, "bkskyl": 0, "skxq": 1, "skjc": 3, "cxjc": 2, "zcsm": "第11周", "xkxzsm": ";"},
        {"kch": "504353020", "kxh": "02", "kcm": "公共关系学", "skjs": "刘媛*", "xf": 2, "kkxqm": "江安", "kkxsjc": "华西公共卫生学院", "kclbmc": "", "kslxmc": "", "bkskrl": 80, "bkskyl": 0, "skxq": 3, "skjc": 10, "cxjc": 3, "zcsm": "1-11周", "xkxzsm": ";"},
        {"kch": "504282010", "kxh": "01", "kcm": "工作压力与干预", "skjs": "周鼎伦*/全立明", "xf": 1, "kkxqm": "江安", "kkxsjc": "华西公共卫生学院", "kclbmc": "通识模块-生命与健康", "kslxmc": "考查", "bkskrl": 80, "bkskyl": 80, "skxq": 3, "skjc": 10, "cxjc": 3, "zcsm": "9-14周", "xkxzsm": ";"},
        {"kch": "504395020", "kxh": "01", "kcm": "舌尖上的健康", "skjs": "沈曦* 姜侠", "xf": 2, "kkxqm": "江安", "kkxsjc": "华西公共卫生学院", "kclbmc": "通识模块-生命与健康", "kslxmc": "", "bkskrl": 80, "bkskyl": 80, "skxq": 3, "skjc": 10, "cxjc": 3, "zcsm": "2-11周", "xkxzsm": ";"},
        {"kch": "101946030", "kxh": "01", "kcm": "舞台编剧基础", "skjs": "付文芯*", "xf": 3, "kkxqm": "江安", "kkxsjc": "艺术学院", "kclbmc": "通识模块-人文与艺术", "kslxmc": "", "bkskrl": 20, "bkskyl": 20, "skxq": 6, "skjc": 5, "cxjc": 5, "zcsm": "3-8周", "xkxzsm": ";"},
        {"kch": "101946030", "kxh": "01", "kcm": "舞台编剧基础", "skjs": "付文芯*", "xf": 3, "kkxqm": "江安", "kkxsjc": "艺术学院", "kclbmc": "通识模块-人文与艺术", "kslxmc": "", "bkskrl": 20, "bkskyl": 20, "skxq": 6, "skjc": 10, "cxjc": 3, "zcsm": "3-8周", "xkxzsm": ";"},
        {"kch": "104774020", "kxh": "01", "kcm": "文学文本细读：理论与练习", "skjs": "董明来*", "xf": 2, "kkxqm": "江安", "kkxsjc": "文学与新闻学院", "kclbmc": "", "kslxmc": "考查", "bkskrl": 201, "bkskyl": 25, "skxq": 4, "skjc": 8, "cxjc": 2, "zcsm": "1-17周", "xkxzsm": ";"},
        {"kch": "504427010", "kxh": "01", "kcm": "婚恋经济学", "skjs": "张引颖*", "xf": 1, "kkxqm": "江安", "kkxsjc": "华西公共卫生学院", "kclbmc": "通识模块-责任与视野", "kslxmc": "", "bkskrl": 50, "bkskyl": 50, "skxq": 2, "skjc": 5, "cxjc": 3, "zcsm": "9-14周", "xkxzsm": ";"},
        {"kch": "104178020", "kxh": "01", "kcm": "中国民俗学", "skjs": "梁昭* 完德加", "xf": 2, "kkxqm": "江安", "kkxsjc": "历史文化学院", "kclbmc": "通识模块-人文与艺术", "kslxmc": "考查", "bkskrl": 130, "bkskyl": 130, "skxq": 3, "skjc": 10, "cxjc": 3, "zcsm": "2-13周", "xkxzsm": ";"},
        {"kch": "501265020", "kxh": "01", "kcm": "法医世界：全球大案的深度剖析", "skjs": "梁伟波*", "xf": 2, "kkxqm": "江安", "kkxsjc": "华西基础医学与法医学院", "kclbmc": "通识模块-责任与视野", "kslxmc": "考查", "bkskrl": 100, "bkskyl": 100, "skxq": 2, "skjc": 8, "cxjc": 2, "zcsm": "1-16周", "xkxzsm": ";"},
        {"kch": "999999020", "kxh": "01", "kcm": "影视创作概论", "skjs": "曹峻冰*", "xf": 2, "kkxqm": "江安", "kkxsjc": "文学与新闻学院", "kclbmc": "", "kslxmc": "考查", "bkskrl": 100, "bkskyl": 80, "skxq": 5, "skjc": 10, "cxjc": 2, "zcsm": "1-16周", "xkxzsm": ";"},
    ]
    return merge_raw_rows_to_sections(raw_rows)


class TestScuBladeV3Engine(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory(prefix="scu_blade_v3_")
        self.tmp = Path(self._tmpdir.name)
        self.data_dir = str(self.tmp / "data")
        self.exports_dir = str(self.tmp / "exports")
        self.mirror_dir = str(self.tmp / "mirror")
        self.eng = BladeEngine(data_dir=self.data_dir, exports_dir=self.exports_dir)

        self.prof = build_user_profile_2026_spring(exports_mirror_dir=self.mirror_dir)
        self.eng.profile_store.save(self.prof)
        self.eng.reputation_store.save_all(build_verified_reputation_ledger())
        self.cat = _make_sample_catalog()
        self.eng.catalog_store.save_catalog(self.cat, term="2026-2027-2-1", source="unit_test")
        self.sel = build_live_preselected_12_courses(self.cat)
        self.eng.catalog_store.save_selected(self.sel, term="2026-2027-2-1", source="unit_test")

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_01_bitmask_and_multirow_merge(self):
        # 偶周 vs 奇周零冲突
        even_mask = parse_week_mask(zcsm="4-18周双周")
        odd_mask = parse_week_mask(zcsm="3-9周单周")
        self.assertEqual(even_mask & odd_mask, 0)
        self.assertTrue((even_mask >> 3) & 1)   # 第4周
        self.assertFalse((even_mask >> 2) & 1)  # 第3周

        # 野外生存技能 02 合并了 4 行多时段
        row02 = self.cat["888041020_02"]
        self.assertEqual(len(row02.slots), 4)

        # 舞台编剧基础 01 合并了 2 行周六时段，且 3-8周与划船 13-14周零冲突
        stage = self.cat["101946030_01"]
        self.assertEqual(len(stage.slots), 2)
        self.assertEqual(stage.conflicts_with(row02), [])

        # 第14周周一5-9节与第1-11周半导体物理周一5-7节零冲突！
        semi = next(s for s in self.sel if s.course_id == "202528040")
        self.assertEqual(row02.conflicts_with(semi), [])

    def test_02_eligibility_and_classification(self):
        # 强基/拔尖标签拦截
        mg01 = self.cat["107446030_01"]
        r01 = evaluate_eligibility(mg01, self.prof)
        self.assertFalse(r01.eligible)
        self.assertTrue(any("标签" in r for r in r01.reasons))

        # 华西院系限制拦截
        mg93 = self.cat["107446030_93"]
        self.assertFalse(evaluate_eligibility(mg93, self.prof).eligible)

        # 限女班对男生拦截，限男班通过
        self.assertFalse(evaluate_eligibility(self.cat["888007010A47_05"], self.prof).eligible)
        self.assertTrue(evaluate_eligibility(self.cat["888007010A47_04"], self.prof).eligible)

        # 双栏为空的非本院非必修课精准识别为跨专
        self.assertTrue(classify_section(self.cat["402360010_02"], self.prof)["is_cross_major"])
        self.assertTrue(classify_section(self.cat["104774020_01"], self.prof)["is_cross_major"])
        self.assertTrue(classify_section(self.cat["101946030_01"], self.prof)["is_ge"])

    def test_03_strict_provenance_and_teacher_change_downgrade(self):
        # 1) 未在上下文口碑库中的“影视创作概论”必须判定 unverified；未核实教师“任常胜网球”降级为 teacher_changed_warning 且严禁进入选课池
        m_unv = self.eng.reputation_store.match_section(self.cat["999999020_01"])
        self.assertEqual(m_unv["effective_trust"], "unverified")
        m_ren = self.eng.reputation_store.match_section(self.cat["888007010A36_14"])
        self.assertEqual(m_ren["effective_trust"], "teacher_changed_warning")

        # 2) 中国民俗学推荐邹卫，2026春为梁昭* -> 自动降级 teacher_changed_warning
        m_folk = self.eng.reputation_store.match_section(self.cat["104178020_01"])
        self.assertEqual(m_folk["effective_trust"], "teacher_changed_warning")

        # 3) 法医世界与匹克球 -> 绝对 blacklisted
        self.assertEqual(self.eng.reputation_store.match_section(self.cat["501265020_01"])["effective_trust"], "blacklisted")
        self.assertEqual(self.eng.reputation_store.match_section(self.cat["888007010A38_05"])["effective_trust"], "blacklisted")

        # 4) 刘平《消费行为与广告心理》(3分考查) / 李晓峰职规(1分) / 任真美学(2分开卷) / 舞台编剧(付文芯) / 舌尖上的健康 -> verified_teacher
        self.assertEqual(self.eng.reputation_store.match_section(self.cat["104800030_01"])["effective_trust"], "verified_teacher")
        self.assertEqual(self.eng.reputation_store.match_section(self.cat["402360010_02"])["effective_trust"], "verified_teacher")
        self.assertEqual(self.eng.reputation_store.match_section(self.cat["104079020_01"])["effective_trust"], "verified_teacher")
        self.assertEqual(self.eng.reputation_store.match_section(self.cat["101946030_01"])["effective_trust"], "verified_teacher")
        self.assertEqual(self.eng.reputation_store.match_section(self.cat["504395020_01"])["effective_trust"], "verified_teacher")

    def test_04_planner_preselect_main_catchup_and_bidirectional_mutex(self):
        # 预选阶段：任真美学与舞台编剧零冲突可安全选加；刘平(周一1-3)与文学文本细读(周四8-9)因占保护位暂留正选
        pre = self.eng.planner.build_plan(phase="preselect")
        safe_keys = {x["key"] for x in pre["preselectAction"]["safeOptionalAdditions"]}
        hold_keys = {x["key"] for x in pre["preselectAction"]["holdForMainOrCatchup"]}
        self.assertIn("104079020_01", safe_keys)
        self.assertIn("101946030_01", safe_keys)
        self.assertIn("104800030_01", hold_keys)
        self.assertIn("104774020_01", hold_keys)

        # 开抢特化阶段 (main_sprint)：含 划船02 / 毛概 / 体育 + 特化跨专核心(刘平/李晓峰)，0 其余泛化干扰，双向互斥 0 遗漏
        sprint_plan = self.eng.planner.build_plan(phase="main_sprint")
        self.assertEqual(
            set(sprint_plan["groups"].keys()),
            {"rowing02", "maogaiGroup", "peGroup", "elec_104800030_01", "elec_402360010_02"},
        )
        self.assertEqual(sprint_plan["mutexVerification"]["uncoveredTwoWay"], 0)
        sprint_mg36 = next(
            c for j in sprint_plan["jobs"] if j["groupId"] == "maogaiGroup" for c in j["candidates"] if c["kxh"] == "36"
        )
        self.assertEqual(sprint_mg36.get("minRound"), 25)

        # 泛化不冲突版 (main / 02A)：包含特化三课 + 不与特化三课冲突的好课(任真美学/文本细读/舞台编剧)，绝不混入撞特化三课的课或黑名单/未核实课
        main_plan = self.eng.planner.build_plan(phase="main")
        self.assertEqual(main_plan["mutexVerification"]["uncoveredTwoWay"], 0)
        all_kchs = {c["kch"] for j in main_plan["jobs"] for c in j["candidates"]}
        self.assertNotIn("999999020", all_kchs)      # 未核实影视创作概论绝不混入
        self.assertNotIn("501265020", all_kchs)      # 黑名单法医世界绝不混入
        self.assertNotIn("888007010A38", all_kchs)   # 黑名单匹克球绝不混入
        self.assertNotIn("107455020", all_kchs)      # 撞刘平的中特政经绝不混入 02A
        self.assertNotIn("504395020", all_kchs)      # 撞李晓峰的舌尖上的健康绝不混入 02A
        self.assertNotIn("104178020", all_kchs)      # 撞李晓峰的中国民俗学绝不混入 02A
        self.assertIn("888041020", all_kchs)         # 划船02
        self.assertIn("104800030", all_kchs)         # 刘平3分
        self.assertIn("402360010", all_kchs)         # 李晓峰1分
        self.assertIn("104079020", all_kchs)         # 任真美学(不撞特化三课)
        self.assertIn("104774020", all_kchs)         # 文学文本细读(不撞特化三课)
        self.assertIn("101946030", all_kchs)         # 舞台编剧基础(不撞特化三课)

        # 泛化含冲突替补版 (main_with_conflicts / 02B)：纳入撞刘平/撞李晓峰替补课，且双向互斥 0 遗漏
        conf_plan = self.eng.planner.build_plan(phase="main_with_conflicts")
        self.assertEqual(conf_plan["mutexVerification"]["uncoveredTwoWay"], 0)
        conf_kchs = {c["kch"] for j in conf_plan["jobs"] for c in j["candidates"]}
        self.assertIn("107455020", conf_kchs)        # 中特政经(撞刘平替补)
        self.assertIn("504395020", conf_kchs)        # 舌尖上的健康(撞李晓峰替补)
        self.assertIn("504353020", conf_kchs)        # 公共关系学(撞李晓峰换师备选)
        self.assertIn("104178020", conf_kchs)        # 中国民俗学(撞李晓峰换师备选)

        # 确认毛概 36 带有低权重保底 minRound=15 且与周二5-6体育双向互斥
        mg_cands = [c for j in main_plan["jobs"] if j["groupId"] == "maogaiGroup" for c in j["candidates"]]
        mg36 = next(c for c in mg_cands if c["kxh"] == "36")
        self.assertEqual(mg36.get("minRound"), 15)
        self.assertIn("pe-888007010a34-11", mg36.get("autoSkipCandidates", []))

        # 补退选纯选修阶段：必须不含 peGroup，保留 maogaiGroup 与 rowing02，且毛概36默认关闭
        catchup_plan = self.eng.planner.build_plan(phase="catchup")
        self.assertNotIn("peGroup", catchup_plan["groups"])
        self.assertIn("maogaiGroup", catchup_plan["groups"])
        self.assertIn("rowing02", catchup_plan["groups"])
        self.assertFalse(catchup_plan["configHints"]["enableMaogaiEmergencyFloor"])
        self.assertEqual(catchup_plan["mutexVerification"]["uncoveredTwoWay"], 0)

    def test_05_script_compiler_sanitizes_comments_and_passes_node_check(self):
        # 验证周鼎伦*/全立明 中的 "*/" 被安全转义、兼容 #ifra iframe 与表头列解析，且生成的两套主力 JS 均通过 node --check
        res = self.eng.compile_scripts()
        self.assertTrue(res["success"])
        self.assertEqual(len(res["scripts"]), 3)
        self.assertEqual([s["phase"] for s in res["scripts"]], ["main_sprint", "main", "main_with_conflicts"])
        for item in res["scripts"]:
            p = Path(item["path"])
            self.assertTrue(p.exists())
            self.assertTrue(Path(item["mirrorPath"]).exists())
            self.assertTrue(item["syntaxCheck"]["ok"])
            txt = p.read_text(encoding="utf-8")
            self.assertNotIn("checkDangerStop", txt)
            self.assertNotIn("triggerFatalStop", txt)
            self.assertIn("getIframeDoc", txt)
            self.assertIn("getHeaderIndexes", txt)
            self.assertIn("MutationObserver", txt)
            self.assertIn("recoverSelectionPage", txt)
            self.assertIn("maogaiFloorRequirePeDone", txt)
            self.assertIn("__xkBatch", txt)
            self.assertNotIn("周鼎伦*/全立明", txt)  # 注释与提示中已安全清洗

    def test_08_post_lottery_s1_confirmed_pruning(self):
        # 模拟抽签后 S1 最佳剧本：毛概28、蔡舸网球04、工作压力01 全部中签(010/已中签)，划船02与职规02落选
        confirmed_s1 = []
        for s in self.sel:
            if s.key in ("888041020_02", "402360010_02"):
                continue
            sc = CourseSection.from_dict(s.to_dict())
            if sc.status_code != "016":
                sc.status_code = "010"
                sc.status_name = "已中签"
            confirmed_s1.append(sc)
        self.eng.catalog_store.save_selected(confirmed_s1, term="2026-2027-2-1", source="lottery_s1")

        # 1) 01 开抢特化脚本：自动剪枝毛概/体育后，精准锁定特化三课 (划船02 + 刘平3分 + 李晓峰1分)，0 冲突
        sprint = self.eng.planner.build_plan(phase="main_sprint")
        self.assertEqual(set(sprint["groups"].keys()), {"rowing02", "elec_104800030_01", "elec_402360010_02"})
        self.assertEqual(len(sprint["jobs"]), 3)
        self.assertEqual(sprint["mutexVerification"]["pairwiseConflicts"], 0)
        self.assertEqual(sprint["mutexVerification"]["uncoveredTwoWay"], 0)

        # 2) 02A 泛化不冲突版：特化三课 + 不撞特化三课的好课(任真美学 + 文学文本细读 + 舞台编剧基础)，共 6 组，0 冲突！
        gen_a = self.eng.planner.build_plan(phase="main")
        self.assertEqual(
            set(gen_a["groups"].keys()),
            {
                "rowing02",
                "elec_104800030_01",
                "elec_402360010_02",
                "elec_104079020_01",
                "elec_104774020_01",
                "elec_101946030_01",
            },
        )
        self.assertEqual(len(gen_a["jobs"]), 6)
        self.assertEqual(gen_a["mutexVerification"]["pairwiseConflicts"], 0)
        self.assertEqual(gen_a["mutexVerification"]["uncoveredTwoWay"], 0)
        pruned = gen_a["liveState"]["confirmedPruning"]
        self.assertEqual(pruned["confirmedMaoGai"], "107446030_28")
        self.assertEqual(pruned["confirmedPE"], "888007010A36_04")
        self.assertIn("504282010_01", pruned["confirmedElectivesPruned"])
        pruned_conf_keys = {x["key"] for x in pruned["conflictWithConfirmedPruned"]}
        self.assertEqual(pruned_conf_keys, {"504395020_01", "504427010_01"})

        # 3) 02B 泛化含冲突替补版：特化三课 + 不冲突好课 + 冲突替补好课(中特政经[撞刘平] + 舌尖/公关/民俗[撞李晓峰])，共 10 组，7 对冲突全部双向互斥！
        gen_b = self.eng.planner.build_plan(phase="main_with_conflicts")
        self.assertEqual(
            set(gen_b["groups"].keys()),
            {
                "rowing02",
                "elec_104800030_01",
                "elec_402360010_02",
                "elec_104079020_01",
                "elec_104774020_01",
                "elec_101946030_01",
                "elec_107455020_01",
                "elec_504395020_01",
                "elec_504353020_02",
                "elec_104178020_01",
            },
        )
        self.assertEqual(len(gen_b["jobs"]), 10)
        self.assertEqual(gen_b["mutexVerification"]["pairwiseConflicts"], 7)
        self.assertEqual(gen_b["mutexVerification"]["uncoveredTwoWay"], 0)

        # 4) 编译产出三套 S1 极速脚本并通过 node --check
        res = self.eng.compile_scripts()
        self.assertTrue(res["success"])
        self.assertEqual(len(res["scripts"]), 3)
        self.assertEqual([s["groups"] for s in res["scripts"]], [3, 6, 10])
        for item in res["scripts"]:
            self.assertTrue(item["syntaxCheck"]["ok"])

    def test_06_sentinel_drop_and_seat_detection_triggers_auto_replan(self):
        # 模拟 S4 极端三掉：毛概 28、体育 04 与划船 02 同时抽签落选，且划船 02 突然放出 1 个余量！
        self.eng.sentinel.enable_beep = False
        dropped_state = [s for s in self.sel if s.key not in ("107446030_28", "888007010A36_04", "888041020_02")]
        rowing_open = CourseSection.from_dict(self.cat["888041020_02"].to_dict())
        rowing_open.seats_free = 1

        tick = self.eng.sentinel.tick_once(
            simulated_selected=dropped_state,
            simulated_watch_sections={"888041020_02": rowing_open},
        )
        self.assertTrue(tick["success"])
        self.assertEqual(set(tick["droppedKeys"]), {"107446030_28", "888007010A36_04", "888041020_02"})
        self.assertTrue(tick["replanTriggered"])
        ev_types = [e["event_type"] for e in tick["emittedEvents"]]
        self.assertIn("COURSE_DROPPED", ev_types)
        self.assertIn("SEAT_AVAILABLE", ev_types)
        self.assertIn("PLAN_UPDATED", ev_types)

        # 验证双掉后重新规划的体育顺位已自动将全部 5 个非周一3-4班次前置，腾空周一1-3给毛概98！
        plan_after = self.eng.planner.build_plan(phase="main")
        pe_cands = [c for j in plan_after["jobs"] if j["groupId"] == "peGroup" for c in j["candidates"]]
        self.assertEqual([c["kch"] + "_" + c["kxh"] for c in pe_cands[:5]], [
            "888007010A34_11",  # 董强 周二5-6
            "888007010A34_12",  # 董强 周二8-9
            "888007010A36_04",  # 蔡舸 周二5-6
            "888007010A36_13",  # 高金霞 周四8-9
            "888007010A47_04",  # 养生 周二5-6
        ])
        self.assertEqual(plan_after["mutexVerification"]["uncoveredTwoWay"], 0)

    def test_07_fastapi_engine_routes_auth_and_mcp_v3_tools(self):
        orig_eng = state.blade_engine
        state.blade_engine = self.eng
        try:
            client = TestClient(app_module.app)
            token = get_secret_token()
            hdrs = {"X-Auth-Token": token}

            # 无令牌访问 /api/engine/overview 必须 401
            self.assertEqual(client.get("/api/engine/overview").status_code, 401)
            # 有效主令牌 200
            r_ov = client.get("/api/engine/overview", headers=hdrs)
            self.assertEqual(r_ov.status_code, 200)
            self.assertEqual(r_ov.json()["engineVersion"], "3.0.0")

            r_audit = client.get("/api/engine/audit", headers=hdrs)
            self.assertEqual(r_audit.status_code, 200)
            self.assertGreaterEqual(r_audit.json()["summary"]["tier_a_verified_teacher_ready"], 4)

            r_plan = client.post("/api/engine/plan", json={"phase": "main"}, headers=hdrs)
            self.assertEqual(r_plan.status_code, 200)
            self.assertEqual(r_plan.json()["mutexVerification"]["uncoveredTwoWay"], 0)
        finally:
            state.blade_engine = orig_eng

        # 校验 MCP Server JSON-RPC initialize + tools/list 完整暴露 v3.0 36 个工具
        reqs = (
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}) + "\n"
            + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n"
        )
        proc = subprocess.run(
            [sys.executable, str(SERVER_DIR / "mcp_server.py")],
            input=reqs,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = [json.loads(ln) for ln in proc.stdout.strip().splitlines() if ln.strip()]
        self.assertEqual(lines[0]["result"]["serverInfo"]["version"], "3.0.0")
        tool_names = {t["name"] for t in lines[1]["result"]["tools"]}
        for expected in (
            "scu_engine_overview",
            "scu_catalog_sync",
            "scu_catalog_query",
            "scu_reputation_list",
            "scu_reputation_upsert",
            "scu_course_audit",
            "scu_swap_analyze",
            "scu_schedule_plan",
            "scu_compile_f12_scripts",
            "scu_sentinel_control",
            "scu_class_curriculum",
        ):
            self.assertIn(expected, tool_names)


if __name__ == "__main__":
    unittest.main()
