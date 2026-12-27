---
name: scu-urp
description: >-
  SCU-Blade v3.0 personal Sichuan University (四川大学 / 川大) academic, campus microservice,
  and automated course-scheduling engine. Use whenever the user asks to query SCU URP
  (schedule, grades/GPA, study plan, exams, class curriculum, free classrooms, course catalog),
  manage campus services (electricity, campus card, network, shuttle bus, library),
  run provenance-verified course audits/swaps/scheduling (preselect/main/catchup),
  compile browser F12 selection scripts, or control the read-only sentinel watcher.
---

# SCU-Blade v3.0 — 四川大学教务查询与智能课程调度引擎

本地程序根目录：`<PROJECT_ROOT>`（纯 Python 3.11 + FastAPI + CLI + MCP Stdio，已彻底剥离原 DSH/Cordis 前端与 ddddocr 验证码提交冗余）。

## 硬性铁律（接手必读）

1. **严禁脑补未核实选修课**：`strict_verified_only=True` 为默认硬门槛。推荐、排课、编译脚本时只能使用 `server/data/course_reputation.json` 中已登记的上下文口碑课程/教师（小红书 / 校园集市 / 用户原收藏 ZIP / 用户明确点名），**绝不自行从教务库挑冷门课混入**。如遇本学期换老师，系统自动标为 `teacher_changed_warning` 独立提示。
2. **零验证码绕过 / 只读安全底线**：已彻底删除 `ddddocr` 与后台自动提交。后端与哨兵 100% 只读；所有实际选课点击仅通过编译出的浏览器 F12 脚本在用户本人已登录浏览器中执行，遇验证码/限流/会话失效立刻红字停机。
3. **禁止擅自重爬小红书**：口碑库已沉淀全部上下文信息，除非用户明确要求，不要再开浏览器去爬小红书。
4. **零明文泄露**：严禁在回复或日志中输出 `.auth_secret`、`.cred_master.secret` 或明文 Cookies。

## 调用方式

优先调用已注册的 36 个 `scu_*` MCP 工具；若需命令行直调：

```powershell
# 本地极速直出（零延迟，无需启动后台服务）
& '<PROJECT_ROOT>\scu.bat' overview
& '<PROJECT_ROOT>\scu.bat' audit
& '<PROJECT_ROOT>\scu.bat' swaps
& '<PROJECT_ROOT>\scu.bat' schedule-plan --phase preselect|main|catchup
& '<PROJECT_ROOT>\scu.bat' compile-scripts --phase all
& '<PROJECT_ROOT>\scu.bat' query --bucket cross_major --no-exam --eligible --zero-conflict --verified
& '<PROJECT_ROOT>\scu.bat' reputation list|add|blacklist|delete
```

## 登录与在线同步 / 只读哨兵

1. 微信扫码免密登录：`qr-new --out "<artifact_dir>\wechat_qr.jpg"` -> 用户扫码 -> `qr-status --code <code>`（或直接 `login-qr`）。
2. 如需在多条命令间保持登录态与只读哨兵后台常驻，用 `IsDaemon=true` 启动：
   ```powershell
   cd '<PROJECT_ROOT>\server'; .\.venv\Scripts\python.exe app.py
   ```
3. 在线批量同步与只读哨兵：
   - 刷新已选课并输出掉课/新中课 Diff：`sync-selected`（MCP: `scu_catalog_sync(selectedOnly=true)`）
   - 批量只读同步课程库与余量：`sync-catalog`（MCP: `scu_catalog_sync`）
   - 启停后台只读哨兵（掉课/新中课自动重排重编脚本 + 余量开放告警）：`sentinel start|stop|status|tick|events`（MCP: `scu_sentinel_control`）
   - 任意学院/专业/年级行政班课表：`class-curriculum subjects|classes|schedule`（MCP: `scu_class_curriculum`）
4. 常规教务与校园微服务查询：`status` / `schedule` / `export-ics` / `grades` / `export-csv` / `study-plan` / `exams` / `classrooms` / `todos` / `electricity` / `card` / `network` / `bus` / `library` / `lost-cards`。
