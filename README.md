# SCU-Blade v3.0 — 四川大学个人教务查询与智能课程调度引擎

> 🔒 **开源脱敏声明**：本仓库仅包含纯源码、接口说明与单元测试，已彻底移除 `.auth_secret`、`.cred_master.secret`、`.credentials.json`、`server/data/` 个人快照与选课导出脚本 `exports/`，并已将示例文档中的学号、手机号、邮箱与本机路径全部替换为占位符。  
> 🛡️ **安全与合规边界**：已移除 `ddddocr` 与后台自动提交逻辑；后端与哨兵 100% 只读，遇验证码/限流/会话失效立即停机，仅辅助个人课表分析与合规查询。

> 从底层彻底重构的纯 Python 个人教务自动化引擎：已剥离全部原 DeepSeek Harness / Cordis / React WebUI / `ddddocr` 冗余代码，保留全套 DPAPI 加密与本地 API 鉴权安全模型，专为高效执行教务查询、严格溯源选课决策、自动排课调度、只读哨兵监控与浏览器 F12 脚本编译而生。

## 核心架构 (`server/`)

- `server/engine/models.py`: 24 周整数位掩码时间片 (`TimeSlot`)、多行合并课程模型 (`CourseSection`)、学生画像 (`StudentProfile`)、严格溯源口碑模型 (`ReputationEntry`)
- `server/engine/rules.py`: 精确 24 周冲突引擎 + 全量川大 `xkxzsm` 资格限制解析（校区/院系专业/班级/年级/修读类型/特殊标签强基拔尖/性别）+ 双栏空白跨专认定
- `server/engine/stores.py`: 原子持久化存储 (`student_profile.json` / `course_reputation.json` / `catalog_snapshot.json` / `selected_snapshot.json`) + 毫秒级离线多维查课
- `server/engine/sync.py`: 批量节流只读 URP 同步器（自动推导最小关键词集、已选课掉课/新中课 Diff）
- `server/engine/planner.py`: 全量口碑核查 (`audit`) + 必修课换老师扫描 (`swaps`) + 三阶段调度器 (`preselect`/`main`/`catchup`) + 四场景抽签应对剧本 + 自动双向互斥 DAG 数学自检
- `server/engine/script_compiler.py`: 确定性 F12 控制台脚本编译器（自动清洗注释 `*/`、DOM 折行课表同步、外置体育冲突保护、安全停机 `halt_guard`、`node --check` 语法硬校验）
- `server/engine/sentinel.py`: 后台只读哨兵守护进程（低频轮询掉课/新中课/余量开放，遇变更自动重排并重编 F12 脚本，遇会话失效优雅停机，零提交、零验证码）
- `server/routers/engine.py` & `server/routers/academic.py`: FastAPI REST + SSE 路由（含班级课表查询）
- `server/scu_cli.py` & `scu.bat`: 独立命令行工具（引擎命令本地零延迟进程内直出）
- `server/mcp_server.py`: MCP Stdio v3.0.0 服务端（36 个 `scu_*` 工具）

## 高频命令速查

```powershell
# 1. 本地零延迟决策与编译（无需启动后台服务）
.\scu.bat overview
.\scu.bat audit
.\scu.bat swaps
.\scu.bat schedule-plan --phase preselect
.\scu.bat schedule-plan --phase main
.\scu.bat schedule-plan --phase catchup
.\scu.bat compile-scripts --phase all
.\scu.bat query --bucket cross_major --no-exam --eligible --zero-conflict --verified
.\scu.bat reputation list

# 2. 微信扫码登录 & 在线只读同步 & 后台哨兵
.\scu.bat login-qr
.\scu.bat sync-selected
.\scu.bat sync-catalog
.\scu.bat sentinel start --interval 45
.\scu.bat sentinel status
.\scu.bat sentinel events
.\scu.bat sentinel stop

# 3. 自动化测试验证 (28 项全量测试)
cd server; .\.venv\Scripts\python.exe -m unittest discover -s . -p "test_*.py" -v
```

## 快速上手（本地配置）

1. 在 `server/` 下创建 Python 3.11+ 虚拟环境并安装依赖：
   ```powershell
   cd server
   py -3 -m venv .venv
   .\.venv\Scripts\pip install -r requirements.txt
   ```
2. 首次运行后通过 `.\scu.bat login-qr` 微信扫码登录，在本地生成受保护的 `server/data/` 快照与加密凭据（已列入 `.gitignore`，不会进入 Git）。
3. **测试验证**：
   ```powershell
   cd server
   .\.venv\Scripts\python.exe -m unittest discover -s . -p "test_*.py" -v
   ```

## 目录说明

- `server/`：FastAPI 服务、CLI (`scu_cli.py`)、MCP 服务端 (`mcp_server.py`) 与只读客户端
- `server/engine/`：24 周位掩码冲突引擎、资格解析、三阶段排课器、F12 脚本编译器与只读哨兵
- `server/routers/`：REST / SSE 路由
- `URP_API_SPEC.md`、`WFW_API_SPEC.md`、`ELECTRICITY_SPEC.md`：脱敏后的接口字段说明
- `skills/scu-urp/SKILL.md`：配套 Agent Skill 说明（路径已占位符化）
