"""
SCU-Blade v3.0 浏览器 F12 选课脚本确定性编译器
特性：
1. 直接从 CoursePlanner 输出的 SchedulePlan 编译生成纯原生 ES6 浏览器 F12 控制台脚本（复制粘贴回车即运行）：
   - main_sprint -> 01_开抢特化_划船毛概体育_2026春.js（开抢特化手速版：S1中签态仅单点极限爆破划船02）
   - main        -> 02_后续泛化_正选补退选全好课_2026春.js（后续泛化持续版：S1精简4门零冲突全好课，正选后期与补退选通用）
   - catchup     -> 03_补退选纯选修捡漏_2026春.js（可选按需单独编译的纯无体育版）
2. 完整兼容川大 URP 真实 `#ifra` iframe + `top.document` 双文档架构（查询表单在 `#ifra`、提交按钮兼容 `top`/`#ifra`、提交后自动点击「返回选课/继续选课」恢复选课页）
3. `MutationObserver` + `jQuery.active` 在途请求协同等待：有余量当毫秒 0 延迟触发勾选提交，遇教务慢响应绝不误把加载空表当成无余量
4. 基于表头列名精准定位「课程号 / 课序号 / 课余量」（兼容 `20/点击查看` 及折行 `(kch_kxh)`，绝不把学分/课容量误判为余量）
5. 行级增量反馈 Diff（剔除自身 HUD，绝不被页面静态文字误触发），支持 `alert`/`confirm` 弹窗接管与跨脚本共享已中课缓存
6. 自动清洗注释中的 "*/" 防止块注释提前闭合；完整双向互斥矩阵 (autoSkipGroups / autoSkipCandidates) 直接内嵌并自检
7. 不加入额外的停机拦截限制代码，所有教务反馈均在控制台清晰打印，由用户自行决定与处理
8. 若本机安装 Node.js，编译后自动执行 `node --check` 语法硬校验
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List


def _safe_comment(text: str) -> str:
    """防止教师名里的 '*' 与 '/' 拼接成 '*/' 提前结束 JS 块注释"""
    return str(text or "").replace("*/", "* /").replace("/*", "/ *")


def _node_syntax_check(file_path: Path) -> Dict[str, Any]:
    node_bin = shutil.which("node")
    if not node_bin:
        return {"checked": False, "ok": True, "detail": "node not installed"}
    proc = subprocess.run(
        [node_bin, "--check", str(file_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    return {
        "checked": True,
        "ok": proc.returncode == 0,
        "detail": (proc.stderr or proc.stdout or "OK").strip(),
    }


PHASE_META: Dict[str, Dict[str, Any]] = {
    "main_sprint": {
        "fileName": "01_开抢特化_划船刘平职规_2026春.js",
        "modeName": "开抢特化手速版·划船02+刘平3分+李晓峰职规",
        "doneBanner": "🎉 特化核心三课（划船02 / 刘平 / 李晓峰职规）已全部锁死！可按需切换【02A_后续泛化_不与特化三课冲突_2026春.js】继续捡漏额外好课！",
    },
    "main": {
        "fileName": "02A_后续泛化_不与特化三课冲突_2026春.js",
        "modeName": "后续泛化A版·特化三课+不冲突好课(能抢则抢)",
        "doneBanner": "🎉 泛化A版全部零冲突好课均已锁死，自动结束！",
    },
    "main_with_conflicts": {
        "fileName": "02B_后续泛化_含特化冲突替补_2026春.js",
        "modeName": "后续泛化B版·特化三课+含冲突替补好课(双向互斥)",
        "doneBanner": "🎉 泛化B版全部目标组均已完成或互斥跳过，自动结束！",
    },
    "catchup": {
        "fileName": "03_补退选纯选修捡漏_2026春.js",
        "modeName": "补退选纯选修捡漏版（无体育组）",
        "doneBanner": "🎉 补退选全部目标组已完成或互斥跳过，自动结束！",
    },
}


def compile_f12_script(plan: Dict[str, Any]) -> str:
    """将 SchedulePlan (phase='main_sprint' | 'main' | 'main_with_conflicts' | 'catchup') 编译为独立可粘贴的浏览器 F12 控制台脚本"""
    phase = str(plan.get("phase") or "main").lower()
    if phase not in PHASE_META:
        raise ValueError(f"仅支持编译 main_sprint / main / main_with_conflicts / catchup 阶段的 F12 脚本，收到: {phase}")

    meta = PHASE_META[phase]
    is_sprint = phase == "main_sprint"
    is_main_like = phase in ("main_sprint", "main", "main_with_conflicts")
    groups_map = plan.get("groups") or {}
    group_keys = set(groups_map.keys())

    if is_sprint and "peGroup" not in group_keys and "maogaiGroup" not in group_keys:
        mode_name = f"开抢特化手速版·S1核心{len(group_keys)}课极限抢夺(划船02+刘平+李晓峰)"
        done_banner = meta["doneBanner"]
    elif phase == "main" and "peGroup" not in group_keys and "maogaiGroup" not in group_keys:
        mode_name = f"后续泛化A版·特化三课+不冲突好课(共{len(group_keys)}门·0冲突)"
        done_banner = meta["doneBanner"]
    elif phase == "main_with_conflicts" and "peGroup" not in group_keys and "maogaiGroup" not in group_keys:
        mode_name = f"后续泛化B版·特化三课+含冲突替补好课(共{len(group_keys)}门·双向互斥)"
        done_banner = meta["doneBanner"]
    else:
        mode_name = meta["modeName"]
        done_banner = meta["doneBanner"]

    storage_key = f"__scu_blade_v3_{phase}_2026_spring"
    shared_done_key = "__scu_blade_v3_shared_done_2026_spring"
    hints = plan.get("configHints") or {}

    config_obj = {
        "modeName": mode_name,
        "phase": phase,
        "storageKey": storage_key,
        "sharedDoneKey": shared_done_key,
        "doneBanner": done_banner,
        "peFirstGate": bool(hints.get("peFirstGate", is_main_like)),
        "catchupSkipPE": False,
        "maogaiSoloRounds": int(hints.get("maogaiSoloRounds", 0 if is_sprint else (6 if is_main_like else 4))),
        "enableMaogaiEmergencyFloor": bool(hints.get("enableMaogaiEmergencyFloor", is_main_like)),
        "maogaiFloorAfterRounds": int(hints.get("maogaiFloorAfterRounds", 25 if is_sprint else (15 if is_main_like else 30))),
        "maogaiFloorRequirePeDone": bool(hints.get("maogaiFloorRequirePeDone", is_main_like)),
        "queryDwellMs": 900 if is_sprint else (1100 if is_main_like else 1400),
        "queryMaxWaitMs": 2600 if is_sprint else (3000 if is_main_like else 3600),
        "minScanDelayMs": 90 if is_sprint else (120 if is_main_like else 150),
        "scanIntervalMs": 40 if is_sprint else (50 if is_main_like else 70),
        "submitResultWaitMs": 5500 if is_sprint else (6000 if is_main_like else 6500),
        "betweenQueryMinMs": 140 if is_sprint else (220 if is_main_like else 450),
        "betweenQueryJitterMs": 90 if is_sprint else (160 if is_main_like else 300),
        "minSubmitIntervalMs": 2500,
        "pageRecoveryWaitMs": 800,
        "transientCooldownTier1Ms": 1200 if is_sprint else (4000 if is_main_like else 12000),
        "transientCooldownTier2Ms": 6000 if is_main_like else 18000,
        "maxTransientRetriesTier1": 999 if is_sprint else 6,
        "maxTransientRetriesTier2": 5,
        "enableSound": True,
    }

    groups_clean: Dict[str, Dict[str, Any]] = {}
    for gid, g in groups_map.items():
        groups_clean[gid] = {
            "label": _safe_comment(g.get("label", gid)),
            "mode": g.get("mode", "one"),
            "tier": int(g.get("tier", 2)),
        }

    jobs_clean: List[Dict[str, Any]] = []
    header_lines: List[str] = []
    for job in plan.get("jobs") or []:
        cands_clean = []
        for c in job.get("candidates") or []:
            c_obj: Dict[str, Any] = {
                "id": c["id"],
                "kch": c["kch"],
                "kxh": c["kxh"],
                "courseName": c["courseName"],
                "note": _safe_comment(c.get("note", "")),
            }
            if c.get("role"):
                c_obj["role"] = c["role"]
            if c.get("minRound"):
                c_obj["minRound"] = int(c["minRound"])
            if c.get("autoSkipGroups"):
                c_obj["autoSkipGroups"] = list(c["autoSkipGroups"])
            if c.get("autoSkipCandidates"):
                c_obj["autoSkipCandidates"] = list(c["autoSkipCandidates"])
            cands_clean.append(c_obj)
            role_tag = f" [role={c['role']}, minRound={c.get('minRound', 0)}]" if c.get("role") == "emergency_floor" else ""
            header_lines.append(
                f"   *   - [{job['groupId']}] {c['kch']}-{c['kxh']} {c['courseName']} ({_safe_comment(c.get('note', ''))}){role_tag}"
            )
        jobs_clean.append({
            "id": job["id"],
            "groupId": job["groupId"],
            "search": job["search"],
            "candidates": cands_clean,
        })

    mutex_meta = plan.get("mutexVerification") or {}
    generated_at = _safe_comment(plan.get("generatedAt", ""))
    term = _safe_comment(plan.get("term", "2026-2027-2-1"))
    header_block = "\n".join(header_lines)

    config_json = json.dumps(config_obj, ensure_ascii=False, indent=2)
    groups_json = json.dumps(groups_clean, ensure_ascii=False, indent=2)
    jobs_json = json.dumps(jobs_clean, ensure_ascii=False, indent=2)
    ext_conflicts_json = json.dumps(plan.get("externalDomConflicts") or {}, ensure_ascii=False, indent=2)

    js = f"""(() => {{
  "use strict";

  /*
   * ============================================================================
   * 四川大学选课页控制台脚本【{_safe_comment(mode_name)}】
   * 学期: {term} | 生成时间: {generated_at}
   * 严格溯源: strictVerifiedOnly={plan.get("strictVerifiedOnly", True)} | 双向互斥自检: uncoveredTwoWay={mutex_meta.get("uncoveredTwoWay", 0)}
   *
   * 【使用方式】
   *   1. 进入川大教务处「选课管理 -> 自由选课」页面
   *   2. 按 F12 打开 Console 控制台，整段复制粘贴回车即可直接运行（自动兼容 top 与 #ifra iframe）
   *   3. 控制台命令：
   *      __xkBatch.status()       查看当前进度
   *      __xkBatch.pause()        暂停
   *      __xkBatch.resume()       继续
   *      __xkBatch.stop()         停止
   *      __xkBatch.clearFailed()  清除失败与冷却记录
   *      __xkBatch.reset()        清空本地记录并重置
   *
   * 【已编排目标清单】
{header_block}
   * ============================================================================
   */

  function getHostWin() {{
    try {{ if (typeof top !== "undefined" && top && top.document) return top; }} catch (_) {{}}
    return window;
  }}

  function getHostDoc() {{
    try {{ return getHostWin().document || document; }} catch (_) {{ return document; }}
  }}

  function getIframeWin() {{
    try {{ return getHostDoc().getElementById("ifra")?.contentWindow || null; }} catch (_) {{ return null; }}
  }}

  function getIframeDoc() {{
    try {{ return getIframeWin()?.document || null; }} catch (_) {{ return null; }}
  }}

  const HOST_WIN = getHostWin();
  for (const w of [HOST_WIN, window]) {{
    try {{
      w.__SCU_BLADE_V3_INSTANCE__?.stop?.("被新实例替换");
      w.__xkBatch?.stop?.();
      if (w.__xkFast && w.__xkFast !== w.__xkBatch) w.__xkFast.stop?.();
    }} catch (_) {{}}
  }}

  const CONFIG = {config_json};

  const GROUPS = {groups_json};

  const JOBS = {jobs_json};

  const EXTERNAL_DOM_CONFLICTS = {ext_conflicts_json};

  const COURSE_NAME_TO_KCH = {{}};
  for (const job of JOBS) {{
    for (const c of job.candidates) {{
      COURSE_NAME_TO_KCH[c.courseName] = c.kch;
    }}
  }}
  // 跨脚本/补退选同步识别已选体育与核心课程的名称映射
  COURSE_NAME_TO_KCH["体育-4羽毛球"] = "888007010A34";
  COURSE_NAME_TO_KCH["体育-4网球"] = "888007010A36";
  COURSE_NAME_TO_KCH["体育-4传统体育养生"] = "888007010A47";
  COURSE_NAME_TO_KCH["野外生存技能"] = "888041020";
  COURSE_NAME_TO_KCH["毛泽东思想和中国特色社会主义理论体系概论"] = "107446030";
  COURSE_NAME_TO_KCH["舞台编剧基础"] = "101946030";

  const TAG = "[xkBatch·" + CONFIG.phase + "]";
  const log = (...a) => console.log("%c" + TAG, "color:#16a34a;font-weight:bold", ...a);
  const warn = (...a) => console.warn(TAG, ...a);

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const normText = (v) => String(v || "").replace(/\\s+/g, " ").trim();
  const compactText = (v) => String(v || "").replace(/\\s+/g, "").trim();
  const normNo = (v) => String(v || "").replace(/\\s+/g, "").trim().toUpperCase();
  const padKxh = (v) => {{
    const s = String(v || "").trim();
    return /^\\d+$/.test(s) ? s.padStart(2, "0") : s;
  }};

  const runId = `${{Date.now()}}-${{Math.random().toString(36).slice(2)}}`;
  const feedbackRecords = [];
  let querySequence = 0;
  let lastConsumedQuerySequence = 0;
  let totalQueries = 0;
  let totalQueryMs = 0;

  function beep() {{
    if (!CONFIG.enableSound) return;
    try {{
      const Ctx = HOST_WIN.AudioContext || HOST_WIN.webkitAudioContext || window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      const ctx = new Ctx();
      const notes = [[880, 0, 0.12], [1174, 0.14, 0.18], [1396, 0.34, 0.2]];
      for (const [freq, start, dur] of notes) {{
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = "sine";
        osc.frequency.setValueAtTime(freq, ctx.currentTime + start);
        gain.gain.setValueAtTime(0.14, ctx.currentTime + start);
        gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + start + dur);
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start(ctx.currentTime + start);
        osc.stop(ctx.currentTime + start + dur + 0.02);
      }}
    }} catch (_) {{}}
  }}

  // ================== 弹窗接管（防 alert 阻塞并记录教务反馈） ==================
  function recordFeedback(source, message) {{
    const text = normText(message);
    if (!text) return;
    feedbackRecords.push({{ at: Date.now(), source, text }});
    if (feedbackRecords.length > 100) feedbackRecords.splice(0, feedbackRecords.length - 100);
    log(`[${{source}}]`, text);
  }}

  function patchDialogs(win, source) {{
    if (!win) return;
    try {{
      if (win.__xkBatchDialogHookRunId === runId) return;
      win.__xkBatchDialogHookRunId = runId;
      win.alert = (message) => recordFeedback(`${{source}}:alert`, message);
      win.confirm = (message) => {{
        recordFeedback(`${{source}}:confirm`, message);
        return true;
      }};
    }} catch (_) {{}}
  }}

  function installDialogHooks() {{
    patchDialogs(HOST_WIN, "top");
    patchDialogs(getIframeWin(), "iframe");
  }}

  // ================== 状态持久化 + 跨脚本已中课共享 ==================
  function loadSharedDone() {{
    try {{
      const raw = HOST_WIN.localStorage.getItem(CONFIG.sharedDoneKey);
      const parsed = raw ? JSON.parse(raw) : {{}};
      return parsed && typeof parsed === "object" ? parsed : {{}};
    }} catch (_) {{
      return {{}};
    }}
  }}

  function recordSharedDone(courseKey, label) {{
    try {{
      const cur = loadSharedDone();
      cur[courseKey] = {{ label, at: new Date().toISOString() }};
      HOST_WIN.localStorage.setItem(CONFIG.sharedDoneKey, JSON.stringify(cur));
    }} catch (_) {{}}
  }}

  function loadState() {{
    const base = {{
      doneGroups: {{}},
      doneCandidates: {{}},
      skippedGroups: {{}},
      skippedCandidates: {{}},
      permFailed: {{}},
      transientRetries: {{}},
      cooldownUntil: {{}},
      round: 0,
      lastEvent: "初始化就绪",
    }};
    try {{
      const raw = HOST_WIN.localStorage.getItem(CONFIG.storageKey);
      if (raw) return Object.assign(base, JSON.parse(raw));
    }} catch (_) {{}}
    return base;
  }}

  let state = loadState();
  let running = true;
  let paused = false;
  let lastSubmitAt = 0;

  function saveState() {{
    try {{ HOST_WIN.localStorage.setItem(CONFIG.storageKey, JSON.stringify(state)); }} catch (_) {{}}
  }}

  function resetState() {{
    try {{ HOST_WIN.localStorage.removeItem(CONFIG.storageKey); }} catch (_) {{}}
    try {{ HOST_WIN.localStorage.removeItem(CONFIG.sharedDoneKey); }} catch (_) {{}}
    state = loadState();
    saveState();
    updateHud();
    log("已重置本地与跨脚本共享运行状态");
  }}

  function getGroupOfCandidate(cid) {{
    for (const j of JOBS) {{
      if (j.candidates.some((c) => c.id === cid)) return j.groupId;
    }}
    return null;
  }}

  function markCandidateEnrolled(cand, sourceTag) {{
    const gid = getGroupOfCandidate(cand.id);
    const courseKey = `${{normNo(cand.kch)}}_${{padKxh(cand.kxh)}}`;
    if (gid) state.doneGroups[gid] = `${{courseKey}} (${{sourceTag}})`;
    state.doneCandidates[cand.id] = sourceTag;
    for (const sg of cand.autoSkipGroups || []) {{
      if (!state.doneGroups[sg]) state.skippedGroups[sg] = `互斥于 ${{cand.courseName}}_${{cand.kxh}}`;
    }}
    for (const sc of cand.autoSkipCandidates || []) {{
      state.skippedCandidates[sc] = `互斥于 ${{cand.courseName}}_${{cand.kxh}}`;
    }}
    state.lastEvent = `已锁定 ${{cand.courseName}}_${{cand.kxh}} (${{sourceTag}})`;
    recordSharedDone(courseKey, `${{cand.courseName}} (${{sourceTag}})`);
    saveState();
  }}

  // ================== 双文档 DOM + 跨脚本共享课表同步 ==================
  function extractKeysFromSelectedText(rawText, found) {{
    const text = normText(rawText);
    const compact = compactText(rawText);

    const kchRe = /([0-9]{{9}}[A-Z0-9]{{0,4}})[_\\-\\s]+(\\d{{2,3}})/gi;
    let m;
    while ((m = kchRe.exec(text)) !== null) {{
      found.add(`${{normNo(m[1])}}_${{padKxh(m[2])}}`);
    }}

    for (const [cname, kch] of Object.entries(COURSE_NAME_TO_KCH)) {{
      const cnameCompact = compactText(cname);
      if (!cnameCompact) continue;
      let idx = compact.indexOf(cnameCompact);
      while (idx !== -1) {{
        const tail = compact.slice(idx + cnameCompact.length, idx + cnameCompact.length + 10);
        const sm = tail.match(/^[_\\-](\\d{{2,3}})/);
        if (sm) found.add(`${{normNo(kch)}}_${{padKxh(sm[1])}}`);
        idx = compact.indexOf(cnameCompact, idx + cnameCompact.length);
      }}
    }}

    if (/体育-4[^_\\s]{{0,12}}_\\d{{2}}/.test(compact) || /888007010A\\d{{2}}[_\\-]\\d{{2}}/i.test(compact)) {{
      found.add("__ANY_PE4__");
    }}
    if (/毛泽东思想和中国特色社会主义理论体系概论_\\d{{2}}/.test(compact) || /107446030[_\\-]\\d{{2}}/.test(compact)) {{
      found.add("__ANY_MAOGAI__");
    }}
  }}

  function collectSelectedKeysFromDoc(doc, found) {{
    if (!doc) return;
    const excludeRoot = doc.querySelector("#xirxkxkbody");
    const hudNode = doc.getElementById("__scu_blade_v3_hud");
    const containers = Array.from(doc.querySelectorAll("table, .fc-view-container, #selectedCourse, #yxkclist, #kcb, #courseTable"));
    for (const el of containers) {{
      if (hudNode && (el === hudNode || el.contains(hudNode) || hudNode.contains(el))) continue;
      if (excludeRoot && (el === excludeRoot || el.contains(excludeRoot) || excludeRoot.contains(el))) continue;
      const txt = el.innerText || "";
      if (txt.length > 10) extractKeysFromSelectedText(txt, found);
    }}
  }}

  function collectSelectedKeysFromDom() {{
    const found = new Set();
    // 1. 载入脚本 1 与脚本 2 之间共享的已抢中记录
    for (const k of Object.keys(loadSharedDone())) {{
      found.add(normNo(k));
    }}
    // 2. 扫描双文档中非搜索区的已选课表
    const docs = [getHostDoc(), getIframeDoc(), document];
    const seen = new Set();
    for (const d of docs) {{
      if (!d || seen.has(d)) continue;
      seen.add(d);
      try {{ collectSelectedKeysFromDoc(d, found); }} catch (_) {{}}
    }}
    return found;
  }}

  function syncFromSelectedDom() {{
    const found = collectSelectedKeysFromDom();
    if (!found.size) return;

    for (const job of JOBS) {{
      for (const cand of job.candidates) {{
        const key = `${{normNo(cand.kch)}}_${{padKxh(cand.kxh)}}`;
        if (found.has(key)) {{
          if (!state.doneCandidates[cand.id]) {{
            log("同步检测到已选课程:", key, cand.courseName);
          }}
          markCandidateEnrolled(cand, "已选同步");
        }}
      }}
    }}

    for (const [extKey, skipIds] of Object.entries(EXTERNAL_DOM_CONFLICTS)) {{
      if (found.has(extKey)) {{
        for (const sc of skipIds) {{
          if (!state.skippedCandidates[sc]) {{
            state.skippedCandidates[sc] = `冲突于已选 ${{extKey}}`;
          }}
        }}
        saveState();
      }}
    }}

    if ((found.has("__ANY_PE4__") || CONFIG.catchupSkipPE) && GROUPS.peGroup && !state.doneGroups.peGroup && !state.skippedGroups.peGroup) {{
      if (found.has("__ANY_PE4__")) state.doneGroups.peGroup = "DOM已存在体育-4";
      else state.skippedGroups.peGroup = "补退选跳过体育组";
      saveState();
    }}
    if (found.has("__ANY_MAOGAI__") && GROUPS.maogaiGroup && !state.doneGroups.maogaiGroup) {{
      state.doneGroups.maogaiGroup = "DOM已存在毛概";
      saveState();
    }}
  }}

  // ================== 查询、表头精准解析与提交恢复 (兼容 #ifra + top) ==================
  function getInputs(doc) {{
    if (!doc) return null;
    const kch = doc.getElementById("kch") || doc.querySelector('input[name="kch"], input[id*="kch"]');
    const kcm = doc.getElementById("kcm") || doc.querySelector('input[name="kcm"], input[id*="kcm"]');
    return (kch || kcm) ? {{ kch, kcm }} : null;
  }}

  function findQueryButton(doc) {{
    if (!doc) return null;
    return (
      doc.getElementById("queryButton") ||
      doc.querySelector('button[name="queryButton"], input[name="queryButton"], button[onclick*="query"], input[value="查询"]') ||
      Array.from(doc.querySelectorAll("button, input[type=button], input[type=submit], a")).find((el) =>
        normText(el.value || el.innerText) === "查询"
      ) ||
      Array.from(doc.querySelectorAll("button, input[type=button], input[type=submit], a")).find((el) =>
        normText(el.value || el.innerText).includes("查询")
      ) ||
      null
    );
  }}

  function getSearchDoc() {{
    const iframeDoc = getIframeDoc();
    if (iframeDoc && (getInputs(iframeDoc) || findQueryButton(iframeDoc) || iframeDoc.getElementById("xirxkxkbody"))) {{
      return iframeDoc;
    }}
    const hostDoc = getHostDoc();
    if (hostDoc && (getInputs(hostDoc) || findQueryButton(hostDoc) || hostDoc.getElementById("xirxkxkbody"))) {{
      return hostDoc;
    }}
    return document;
  }}

  function getJqueryActiveCount() {{
    let hasJq = false;
    let active = 0;
    for (const w of [getIframeWin(), HOST_WIN, window]) {{
      try {{
        if (w && w.jQuery && typeof w.jQuery.active === "number") {{
          hasJq = true;
          active += w.jQuery.active;
        }}
      }} catch (_) {{}}
    }}
    return hasJq ? active : null;
  }}

  function fillInput(input, value) {{
    if (!input) return;
    const nextVal = value || "";
    if (input.value === nextVal) return;
    const proto = Object.getPrototypeOf(input);
    const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
    if (setter) setter.call(input, nextVal);
    else input.value = nextVal;
    const EventCtor = input.ownerDocument?.defaultView?.Event || Event;
    input.dispatchEvent(new EventCtor("input", {{ bubbles: true }}));
    input.dispatchEvent(new EventCtor("change", {{ bubbles: true }}));
  }}

  function findReturnControl() {{
    const docs = [getHostDoc(), getIframeDoc(), document].filter(Boolean);
    for (const doc of docs) {{
      const el = Array.from(doc.querySelectorAll("a, button, input[type=button], input[type=submit]")).find((item) =>
        /去选课|返回选课|继续选课/.test(normText(item.value || item.innerText))
      );
      if (el) return el;
    }}
    return null;
  }}

  async function recoverSelectionPage() {{
    for (let attempt = 0; attempt < 6 && running; attempt += 1) {{
      installDialogHooks();
      const doc = getSearchDoc();
      if (doc && getInputs(doc) && findQueryButton(doc)) return doc;
      const ret = findReturnControl();
      if (ret) ret.click();
      await sleep(CONFIG.pageRecoveryWaitMs);
    }}
    return null;
  }}

  function getResultRows(doc) {{
    if (!doc) return [];
    const body = doc.getElementById("xirxkxkbody");
    if (body) return Array.from(body.querySelectorAll("tr"));
    return Array.from(doc.querySelectorAll("table tbody tr"));
  }}

  function getTableSignature(doc) {{
    const rows = getResultRows(doc);
    return rows.length + "::" + rows.slice(0, 6).map((r) => compactText(r.innerText).slice(0, 48)).join("|");
  }}

  function getHeaderIndexes(table) {{
    const headerRow =
      table?.querySelector("thead tr") ||
      Array.from(table?.querySelectorAll("tr") || []).find((r) => r.querySelectorAll("th").length > 0);
    if (!headerRow) return {{}};
    const headers = Array.from(headerRow.children).map((c) => normText(c.innerText));
    const find = (...names) => headers.findIndex((txt) => names.some((n) => txt.includes(n)));
    return {{
      courseNo: find("课程号", "课号"),
      courseName: find("课程名"),
      sectionNo: find("课序号", "课堂号", "教学班号"),
      seats: find("课余量", "余量", "可选人数"),
    }};
  }}

  function cellText(row, idx) {{
    return idx >= 0 ? normText(row.cells?.[idx]?.innerText) : "";
  }}

  function parseSeatsValue(text) {{
    const s = normText(text);
    const m = s.match(/^(-?\\d+)\\s*(?:\\/|$)/);
    return m ? Number(m[1]) : null;
  }}

  function readRowData(row) {{
    const table = row.closest("table");
    const idx = getHeaderIndexes(table);
    const rawText = normText(row.innerText);
    const cb = row.querySelector('input[type="checkbox"], input[type="radio"]');
    return {{
      row,
      cb,
      rawText,
      compactRaw: compactText(row.innerText).toUpperCase(),
      courseNo: normNo(cellText(row, idx.courseNo)),
      courseName: cellText(row, idx.courseName),
      sectionNo: padKxh(cellText(row, idx.sectionNo)),
      seats: idx.seats >= 0 ? parseSeatsValue(cellText(row, idx.seats)) : null,
      hasStructuredColumns: idx.courseNo >= 0 && idx.sectionNo >= 0,
      hasSeatsColumn: idx.seats >= 0,
    }};
  }}

  function matchRowForCandidate(rows, cand) {{
    const targetKch = normNo(cand.kch);
    const targetKxh = padKxh(cand.kxh);
    for (const tr of rows) {{
      const d = readRowData(tr);
      const cbVal = d.cb ? normNo(d.cb.value || "") : "";
      let matched = false;
      if (d.hasStructuredColumns) {{
        matched = d.courseNo === targetKch && d.sectionNo === targetKxh;
      }} else {{
        const exactTag = `(${{targetKch}}_${{targetKxh}})`;
        const exactPlain = `${{targetKch}}_${{targetKxh}}`;
        const hasKch = cbVal.includes(targetKch) || d.compactRaw.includes(targetKch);
        const hasKxh = cbVal.includes(`_${{targetKxh}}`)
          || d.compactRaw.includes(exactTag)
          || d.compactRaw.includes(exactPlain)
          || Array.from(tr.cells || []).some((td) => padKxh(normText(td.innerText)) === targetKxh);
        matched = hasKch && hasKxh;
      }}
      if (!matched) continue;
      const disabled = !d.cb || d.cb.disabled;
      return {{ tr, cb: d.cb, seats: d.seats, hasSeatsColumn: d.hasSeatsColumn, disabled, rowText: d.rawText }};
    }}
    return null;
  }}

  function isRowSelectableWithSeat(match) {{
    if (!match || match.disabled) return false;
    if (match.hasSeatsColumn) return match.seats !== null && match.seats > 0;
    return match.seats === null || match.seats > 0;
  }}

  function clickPickRow(match) {{
    if (match.cb && !match.cb.disabled) {{
      if (!match.cb.checked) match.cb.click();
      return true;
    }}
    const firstCell = match.tr?.cells?.[0];
    const ctrl =
      match.tr?.querySelector('input[type="checkbox"]:not([disabled]), input[type="radio"]:not([disabled])') ||
      firstCell?.querySelector('input:not([type="submit"]):not([disabled]), a, button:not([type="submit"]):not([disabled])') ||
      firstCell ||
      null;
    if (!ctrl) return false;
    ctrl.click();
    return true;
  }}

  function findSubmitButton() {{
    const hostDoc = getHostDoc();
    const iframeDoc = getIframeDoc();
    const direct = hostDoc?.getElementById("submitButton") || iframeDoc?.getElementById("submitButton");
    if (direct) return direct;
    const docs = [hostDoc, iframeDoc].filter(Boolean);
    for (const exact of [true, false]) {{
      for (const doc of docs) {{
        const btn = Array.from(doc.querySelectorAll("button, input[type=button], input[type=submit], a")).find((el) => {{
          const label = normText(el.value || el.innerText);
          return exact ? /^(提交|确认选课|提交选课)$/.test(label) : /提交|确认选课/.test(label);
        }});
        if (btn) return btn;
      }}
    }}
    return null;
  }}

  function collectFeedbackLines() {{
    const lines = [];
    const selectors = "[role=alert], .alert, .message, .messager-body, .layui-layer-content, .ui-dialog-content, .bootbox-body, .modal-body, #msg";
    for (const doc of [getHostDoc(), getIframeDoc()]) {{
      if (!doc) continue;
      const hudNode = doc.getElementById("__scu_blade_v3_hud");
      try {{
        for (const el of doc.querySelectorAll(selectors)) {{
          if (hudNode && (el === hudNode || hudNode.contains(el))) continue;
          const t = normText(el.innerText);
          if (t) lines.push(t);
        }}
        if (doc.body) {{
          const hudPrevDisplay = hudNode ? hudNode.style.display : null;
          if (hudNode) hudNode.style.display = "none";
          const rawBody = doc.body.innerText || "";
          if (hudNode) hudNode.style.display = hudPrevDisplay;
          for (const rawLine of rawBody.split(/\\r?\\n/)) {{
            const ln = normText(rawLine);
            if (ln.length >= 2 && ln.length <= 240) lines.push(ln);
          }}
        }}
      }} catch (_) {{}}
    }}
    return lines;
  }}

  async function runQuery(search, activeCands) {{
    const doc = await recoverSelectionPage();
    if (!doc) {{
      throw new Error("未找到选课查询页（#ifra / #queryButton），请确认位于「自由选课」页面");
    }}
    const inputs = getInputs(doc);
    const queryBtn = findQueryButton(doc);
    if (!queryBtn || queryBtn.disabled) {{
      throw new Error("查询按钮不可用 (#queryButton)");
    }}
    const startedAt = Date.now();
    const prevSig = getTableSignature(doc);
    const tbody = doc.getElementById("xirxkxkbody") || doc.querySelector("table tbody");
    const observeTarget = (tbody && tbody.parentElement) || tbody || null;

    let mutated = false;
    let sawAjaxActive = false;
    let wakeResolve = null;
    let observer = null;
    if (observeTarget) {{
      const ObsCtor = doc.defaultView?.MutationObserver || window.MutationObserver;
      if (ObsCtor) {{
        observer = new ObsCtor(() => {{
          mutated = true;
          if (wakeResolve) {{
            const fn = wakeResolve;
            wakeResolve = null;
            fn();
          }}
        }});
        observer.observe(observeTarget, {{ childList: true, subtree: true }});
      }}
    }}

    if (inputs?.kch && search.kch) {{
      fillInput(inputs.kch, search.kch);
      if (inputs.kcm) fillInput(inputs.kcm, "");
    }} else {{
      if (inputs?.kch) fillInput(inputs.kch, "");
      if (inputs?.kcm) fillInput(inputs.kcm, search.kcm || "");
    }}
    queryBtn.click();
    querySequence += 1;

    try {{
      const maxDeadline = startedAt + CONFIG.queryMaxWaitMs;
      const dwellDeadline = startedAt + CONFIG.queryDwellMs;

      await new Promise((resolve) => {{
        wakeResolve = resolve;
        setTimeout(resolve, CONFIG.minScanDelayMs);
      }});

      while (Date.now() < maxDeadline && running) {{
        const jqActive = getJqueryActiveCount();
        if (jqActive !== null && jqActive > 0) sawAjaxActive = true;

        const curDoc = getSearchDoc();
        const curSig = getTableSignature(curDoc);
        const rows = getResultRows(curDoc);
        const bodyTxt = compactText(rows.map((r) => r.innerText || "").join(" "));
        const isLoading = /加载中|查询中|loading/i.test(bodyTxt);
        const tableUpdated = mutated || curSig !== prevSig;

        // 1. 最高优：一旦看到真实有余量的目标行（且不是加载中），0ms 立刻返回开抢！
        if (!isLoading && (tableUpdated || (Date.now() - startedAt >= CONFIG.minScanDelayMs && (jqActive === null || jqActive === 0)))) {{
          for (const cand of activeCands || []) {{
            const hit = matchRowForCandidate(rows, cand);
            if (isRowSelectableWithSeat(hit)) {{
              totalQueries += 1;
              totalQueryMs += (Date.now() - startedAt);
              return rows;
            }}
          }}
        }}

        // 2. 如果 jQuery 在途请求已归零且 DOM 已刷新，说明本轮 AJAX 已完整返回（无余量）-> 立刻结束不空等！
        if (!isLoading && jqActive === 0 && (sawAjaxActive || tableUpdated) && Date.now() - startedAt >= CONFIG.minScanDelayMs + 40) {{
          totalQueries += 1;
          totalQueryMs += (Date.now() - startedAt);
          return rows;
        }}

        // 3. 若页面不含 jQuery（或未检测到 ajax 活跃），按安全 dwell 时间窗口收尾（且不截断在途请求）
        if (!isLoading && (jqActive === null || jqActive === 0) && Date.now() >= dwellDeadline) {{
          totalQueries += 1;
          totalQueryMs += (Date.now() - startedAt);
          return rows;
        }}

        await new Promise((resolve) => {{
          wakeResolve = resolve;
          setTimeout(resolve, CONFIG.scanIntervalMs);
        }});
      }}
      totalQueries += 1;
      totalQueryMs += (Date.now() - startedAt);
      return getResultRows(getSearchDoc());
    }} finally {{
      try {{ observer?.disconnect(); }} catch (_) {{}}
    }}
  }}

  async function submitCandidate(match, cand) {{
    // 单次查询仅允许一次提交，防止页面刷新前重复提交
    if (querySequence <= lastConsumedQuerySequence) return "TRANSIENT";
    lastConsumedQuerySequence = querySequence;

    const searchDoc = getSearchDoc();
    if (searchDoc) {{
      searchDoc.querySelectorAll("#xirxkxkbody input[type='checkbox']:checked").forEach((box) => {{
        if (box !== match.cb) box.click();
      }});
    }}
    if (!clickPickRow(match)) {{
      warn("找到了课程但未能勾选控件:", cand.kch + "-" + cand.kxh);
      return "TRANSIENT";
    }}
    await sleep(50);

    installDialogHooks();
    const submitBtn = findSubmitButton();
    if (!submitBtn || submitBtn.disabled) {{
      warn("未找到可用提交按钮 #submitButton");
      return "TRANSIENT";
    }}

    const baselineLines = new Set(collectFeedbackLines());
    const startedAt = Date.now();
    lastSubmitAt = startedAt;
    submitBtn.click();
    log("🚀 检测到余量，已提交:", cand.kch + "-" + cand.kxh, cand.courseName, cand.note);

    const deadline = Date.now() + CONFIG.submitResultWaitMs;
    while (Date.now() < deadline && running) {{
      await sleep(140);
      installDialogHooks();

      const dialogTxt = feedbackRecords.filter((r) => r.at >= startedAt).map((r) => r.text).join(" ");
      const newLines = collectFeedbackLines().filter((ln) => !baselineLines.has(ln)).join(" ");
      const merged = normText(dialogTxt + " " + newLines);

      if (/选课成功|选择成功|成功选上|提交成功|操作成功|已经选过|已选过|已选此课|已选本课程|不能重复选择|重复选课/.test(merged)) {{
        markCandidateEnrolled(cand, "提交成功");
        beep();
        await recoverSelectionPage();
        return "SUCCESS";
      }}
      if (/时间冲突|不满足选课限制|超出.{0,6}(学分|门数)|已修读|非本专业|资格不符|不允许/.test(merged)) {{
        state.permFailed[cand.id] = merged.slice(0, 120);
        saveState();
        warn("❌ 系统未接受（永久条件跳过）:", cand.id, merged.slice(0, 100));
        await recoverSelectionPage();
        return "PERMANENT";
      }}
      if (/课余量不足|没有课余量|暂无余量|人数已满|已满|选课失败|选择失败|提交失败|繁忙|超时|操作频繁|请稍后|验证码|未登录|登录失效/.test(merged)) {{
        warn("⚠️ 本次提交返回提示:", cand.id, merged.slice(0, 100));
        await recoverSelectionPage();
        return "TRANSIENT";
      }}
    }}

    await recoverSelectionPage();
    syncFromSelectedDom();
    if (state.doneCandidates[cand.id]) {{
      beep();
      return "SUCCESS";
    }}
    return "TRANSIENT";
  }}

  // ================== 候选资格、低权重保底与梯队门控 ==================
  function isCandidateRunnable(cand, groupTier) {{
    const gid = getGroupOfCandidate(cand.id);
    if (!gid) return false;
    if (state.doneGroups[gid] || state.skippedGroups[gid]) return false;
    if (state.doneCandidates[cand.id] || state.skippedCandidates[cand.id]) return false;
    if (state.permFailed[cand.id]) return false;

    // 低权重保底班次（如毛概36纪志耿）：仅抢不到 28/98 时才启用，且绝不抢占未稳的周二5-6体育
    if (cand.role === "emergency_floor") {{
      if (!CONFIG.enableMaogaiEmergencyFloor) return false;
      const floorRound = Math.max(CONFIG.maogaiFloorAfterRounds, cand.minRound || 0);
      if (state.round < floorRound) return false;
      if (
        CONFIG.maogaiFloorRequirePeDone
        && GROUPS.peGroup
        && !state.doneGroups.peGroup
        && state.round < floorRound + 15
      ) {{
        return false;
      }}
    }} else if (cand.minRound && state.round < cand.minRound) {{
      return false;
    }}

    const cd = state.cooldownUntil[cand.id] || 0;
    if (cd > Date.now()) return false;

    // 梯队门控 1: 体育未稳且仍有可运行体育候选前，不把查询火力分散给第二梯队
    const hasAnyActivePe = JOBS.some((j) => j.groupId === "peGroup" && j.candidates.some((c) =>
      !state.doneCandidates[c.id] && !state.skippedCandidates[c.id] && !state.permFailed[c.id]
    ));
    if (groupTier >= 2 && CONFIG.peFirstGate && GROUPS.peGroup && !state.doneGroups.peGroup && !state.skippedGroups.peGroup && hasAnyActivePe) {{
      return false;
    }}
    // 梯队门控 2: 毛概未稳前，前 maogaiSoloRounds 轮专攻第一梯队
    if (
      groupTier >= 2
      && GROUPS.maogaiGroup
      && !state.doneGroups.maogaiGroup
      && state.round < CONFIG.maogaiSoloRounds
    ) {{
      return false;
    }}
    return true;
  }}

  // ================== 悬浮 HUD 控制面板（挂载于 top.document，不随 iframe 刷新消失） ==================
  let hudEl = null;
  function mountHud() {{
    const hostDoc = getHostDoc();
    if (!hostDoc?.body) return;
    const old = hostDoc.getElementById("__scu_blade_v3_hud");
    if (old) old.remove();
    hudEl = hostDoc.createElement("div");
    hudEl.id = "__scu_blade_v3_hud";
    hudEl.style.cssText = [
      "position:fixed", "right:14px", "bottom:14px", "z-index:999999",
      "width:360px", "max-height:72vh", "overflow:auto",
      "background:rgba(15,23,42,0.93)", "color:#e2e8f0",
      "border:1px solid #334155", "border-radius:10px",
      "padding:10px 12px", "font:12px/1.5 system-ui,sans-serif",
      "box-shadow:0 10px 30px rgba(0,0,0,0.45)",
    ].join(";");
    hostDoc.body.appendChild(hudEl);
    updateHud();
  }}

  function updateHud() {{
    if (!hudEl) return;
    const rows = Object.entries(GROUPS).map(([gid, g]) => {{
      let badge = "⏳ 监控中";
      let color = "#94a3b8";
      if (state.doneGroups[gid]) {{ badge = "✅ " + state.doneGroups[gid]; color = "#4ade80"; }}
      else if (state.skippedGroups[gid]) {{ badge = "⏭ " + state.skippedGroups[gid]; color = "#facc15"; }}
      return `<div style="margin:2px 0;color:${{color}}"><b>[T${{g.tier}}]</b> ${{g.label}}<br/><span style="opacity:.9">&nbsp;&nbsp;${{badge}}</span></div>`;
    }}).join("");

    const avgMs = totalQueries > 0 ? Math.round(totalQueryMs / totalQueries) : 0;
    hudEl.style.borderColor = !running ? "#94a3b8" : (paused ? "#f59e0b" : "#22c55e");
    hudEl.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px">
        <strong style="color:#38bdf8">${{CONFIG.modeName}}</strong>
        <span style="font-size:11px;opacity:.85">轮次 #${{state.round}} · ${{totalQueries}}次/${{avgMs}}ms</span>
      </div>
      <div style="font-size:11px;margin-bottom:6px;color:#cbd5e1">${{state.lastEvent}}</div>
      <div style="border-top:1px solid #334155;padding-top:6px;margin-bottom:8px">${{rows}}</div>
      <div style="display:flex;gap:6px">
        <button id="__blade_pause" style="flex:1;padding:4px;border-radius:5px;border:0;background:#334155;color:#fff;cursor:pointer">${{paused ? "继续" : "暂停"}}</button>
        <button id="__blade_reset" style="flex:1;padding:4px;border-radius:5px;border:0;background:#475569;color:#fff;cursor:pointer">重置</button>
        <button id="__blade_stop" style="flex:1;padding:4px;border-radius:5px;border:0;background:#b91c1c;color:#fff;cursor:pointer">停止</button>
      </div>
    `;
    const pBtn = hudEl.querySelector("#__blade_pause");
    const rBtn = hudEl.querySelector("#__blade_reset");
    const sBtn = hudEl.querySelector("#__blade_stop");
    if (pBtn) pBtn.onclick = () => {{ paused = !paused; updateHud(); }};
    if (rBtn) rBtn.onclick = () => resetState();
    if (sBtn) sBtn.onclick = () => {{ running = false; state.lastEvent = "已手动停止"; updateHud(); }};
  }}

  // ================== 主调度循环 ==================
  async function mainLoop() {{
    installDialogHooks();
    mountHud();
    syncFromSelectedDom();
    updateHud();
    log("启动成功 | 模式:", CONFIG.modeName, "| 组数:", Object.keys(GROUPS).length, "| 轮询任务:", JOBS.length);

    while (running) {{
      if (paused) {{
        await sleep(250);
        continue;
      }}
      installDialogHooks();
      syncFromSelectedDom();
      state.round += 1;
      let ranAny = false;

      for (const job of JOBS) {{
        if (!running || paused) break;
        const gMeta = GROUPS[job.groupId];
        if (!gMeta) continue;
        const activeCands = job.candidates.filter((c) => isCandidateRunnable(c, gMeta.tier));
        if (!activeCands.length) continue;

        // 节流放在查询之前：确保拿到余量行后零延迟立刻勾选提交！
        const submitGap = Date.now() - lastSubmitAt;
        if (lastSubmitAt > 0 && submitGap < CONFIG.minSubmitIntervalMs) {{
          await sleep(CONFIG.minSubmitIntervalMs - submitGap);
        }}
        if (!running || paused) break;

        ranAny = true;
        state.lastEvent = `查询: ${{job.search.kch}} (${{gMeta.label.slice(0, 20)}})`;
        updateHud();

        let rows = [];
        try {{
          rows = await runQuery(job.search, activeCands);
        }} catch (err) {{
          warn("查询异常:", err.message || err);
          await sleep(CONFIG.pageRecoveryWaitMs);
          continue;
        }}
        if (!running) break;

        for (const cand of activeCands) {{
          if (!running || !isCandidateRunnable(cand, gMeta.tier)) continue;
          const m = matchRowForCandidate(rows, cand);
          if (!isRowSelectableWithSeat(m)) continue;

          const res = await submitCandidate(m, cand);
          if (res === "SUCCESS") break;
          if (res === "TRANSIENT") {{
            const cnt = (state.transientRetries[cand.id] || 0) + 1;
            state.transientRetries[cand.id] = cnt;
            const cd = gMeta.tier === 1 ? CONFIG.transientCooldownTier1Ms : CONFIG.transientCooldownTier2Ms;
            const maxR = gMeta.tier === 1 ? CONFIG.maxTransientRetriesTier1 : CONFIG.maxTransientRetriesTier2;
            state.cooldownUntil[cand.id] = Date.now() + (cnt >= maxR ? cd * 2 : cd);
            saveState();
            break;
          }}
        }}

        const jitter = Math.floor(Math.random() * CONFIG.betweenQueryJitterMs);
        await sleep(CONFIG.betweenQueryMinMs + jitter);
      }}

      saveState();
      updateHud();

      const allDoneOrSkipped = Object.keys(GROUPS).every((gid) => state.doneGroups[gid] || state.skippedGroups[gid]);
      if (allDoneOrSkipped) {{
        state.lastEvent = CONFIG.doneBanner;
        saveState();
        updateHud();
        beep();
        log(state.lastEvent);
        break;
      }}

      if (!ranAny) {{
        state.lastEvent = "全部剩余目标冷却中，待机等待...";
        updateHud();
        await sleep(500);
      }}
    }}
  }}

  const api = {{
    stop(reason = "手动停止") {{ running = false; state.lastEvent = reason; updateHud(); log("已停止:", reason); }},
    pause() {{ paused = true; updateHud(); }},
    resume() {{ paused = false; updateHud(); }},
    reset: resetState,
    clearFailed() {{
      state.permFailed = {{}};
      state.cooldownUntil = {{}};
      saveState();
      updateHud();
      log("已清除永久失败与冷却记录");
    }},
    status() {{
      const snap = JSON.parse(JSON.stringify(state));
      log("当前状态:", snap);
      return snap;
    }},
    getState: () => JSON.parse(JSON.stringify(state)),
    CONFIG,
    GROUPS,
    JOBS,
  }};
  HOST_WIN.__SCU_BLADE_V3_INSTANCE__ = api;
  HOST_WIN.__xkBatch = api;
  HOST_WIN.__xkFast = api;
  if (window !== HOST_WIN) {{
    window.__SCU_BLADE_V3_INSTANCE__ = api;
    window.__xkBatch = api;
    window.__xkFast = api;
  }}

  mainLoop().catch((e) => {{
    running = false;
    warn("主循环异常退出:", e && e.message ? e.message : String(e));
    updateHud();
  }});
}})();
"""
    return js


def compile_and_save_scripts(
    plans: Dict[str, Dict[str, Any]],
    output_dir: str,
    mirror_dir: str = "",
) -> Dict[str, Any]:
    """批量编译并持久化 main_sprint / main (及可选 catchup) F12 脚本，同时镜像到选课工作区并运行 node --check 语法校验"""
    out_root = Path(output_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    mirror_root = Path(mirror_dir).resolve() if (mirror_dir or "").strip() else None
    if mirror_root:
        mirror_root.mkdir(parents=True, exist_ok=True)

    artifacts: List[Dict[str, Any]] = []
    for phase, plan in plans.items():
        if phase not in PHASE_META:
            continue
        code = compile_f12_script(plan)
        fname = PHASE_META[phase]["fileName"]
        primary_path = out_root / fname
        primary_path.write_text(code, encoding="utf-8")

        mirrored_path = ""
        if mirror_root and mirror_root != out_root:
            mp = mirror_root / fname
            mp.write_text(code, encoding="utf-8")
            mirrored_path = str(mp)

        syntax = _node_syntax_check(primary_path)
        if syntax["checked"] and not syntax["ok"]:
            raise RuntimeError(f"编译后的脚本 {fname} 未通过 node --check 语法检查: {syntax['detail']}")

        artifacts.append({
            "phase": phase,
            "fileName": fname,
            "path": str(primary_path),
            "mirrorPath": mirrored_path,
            "bytes": len(code.encode("utf-8")),
            "groups": len(plan.get("groups") or {}),
            "jobs": len(plan.get("jobs") or {}),
            "mutexVerification": plan.get("mutexVerification") or {},
            "syntaxCheck": syntax,
        })

    return {
        "success": True,
        "outputDir": str(out_root),
        "mirrorDir": str(mirror_root) if mirror_root else "",
        "scripts": artifacts,
    }
