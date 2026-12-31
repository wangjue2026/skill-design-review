# 安全产品设计检视 (Design Review) Skill 包

本仓库旨在通过 AI 代理（Agent）标准化、专业化地对安全产品界面进行深度设计检视，确保设计方案不仅符合规范，更能体现产品的顶层体验愿景。

## 价值主张
- **专业深度**: 结合 10 年以上资深体验专家视角，识别隐藏的交互漏洞与心智模型偏差。
- **高维对齐**: 确保每一个设计细节都符合产品的“品牌灵魂”与“体验愿景”。
- **闭环产出**: 生成带有截图批注、问题定级（P2-P4）以及 To-Be 改进方案的专业 HTML 报告。
- **降本增效**: 通过自动化脚本实现毫秒级精准坐标定位与批注，告别手动绘图。

## 包含内容
- `SKILL.md`: **核心指令集**。定义了 AI Agent 的角色、三大检视维度执行逻辑、评分规则及输出格式要求。
- `references/`: **知识库**。
  - `01_体验目标制定.md`: 体验目标及宏大/务实双版本剧本制定规范。
  - `02_设计检视Checklist.md`: 检视子维度快速匹配指南与通用/特定场景 Checklist 准则。
  - `03_体验愿景.md`: 通用体验愿景基准与四大核心场景理念映射矩阵。
  - `04_HTML检视报告模板.html`: 报告生成模板。
  - `05_Frieren平台适配规程.md`: Frieren Design 纯浏览器沙箱平台按需适配规程（命中平台指纹时自动激活，非该平台零开销跳过）。
- `Reports/`: **产出根目录**。每个任务一个子目录（`Reports/<任务>_<日期>/`），内含报告 HTML、`assets/` 截图与批注图、`ledger.json` 过程账本、`ops/` 操作序列 —— 一次任务的所有产物收敛在一起，不再平铺在根目录；目录整体不进入版本控制。
- `scripts/`: **自动化工具箱**。
  - `auto_annotate.py`: 图片标注底层画笔，对截图进行精准框选与简体中文等级标签批注（内置跨平台中文字体自动探测：`Windows/macOS/Linux` 常见 CJK 路径含 `wqy-zenhei.ttc` → `fc-list :lang=zh` → 系统字体目录扫描 + 中文渲染校验，支持 `--font` / `--check-font`），默认落图至 `<任务目录>/assets/`。
  - `browser_runner.py`: **跨平台浏览器走查执行器**（零第三方依赖，纯标准库 + 本机已有 Chromium），支持 `--binary`（含 macOS `.app` 自动拆包）、`--cdp-url` 附着已有端口、有头失败自动无头回退、多标签页自动追踪，以及 `setviewport / navigate / click / hover / type / select / scroll / key / list_tabs / switch_tab / eval / shot / wait` 原语；交互走真实输入管线（`isTrusted=true`），回传遮挡命中 `hit_self` 与动作后 `effect`（瞬态 Toast / 弹层 / 红字报错 / 新开页签）差分。
  - `frieren_bootstrap.mjs`: **Frieren Design 沙箱浏览器自举与清理脚本**（零第三方依赖），仅在命中 Frieren Design 平台时触发：隔离创建 `browser-tmp/` 安装公司内网 `@sparticuz/chromium`、自动处理 `chown EINVAL` 解压兜底、输出 `playwright-core` 严格启动参数与代理配置，并在 P8 收口清理 `browser-tmp/`。
  - `frieren_probe_helpers.mjs`: **Frieren 平台 Playwright 高精度反证取证助手**（零第三方依赖），提供 `inspectHitTest`、`probeHoverTooltip`、`clickWithEffect`、`verifyDisabledOrTruncated`、`fillChineseText`、`getAnnotatedRect` 六项原语，确保 Frieren 下维度 3 遮挡/悬停/瞬态 Toast 捕获精度与 `browser_runner.py` 齐平。
  - `report_builder.py`: **唯一报告编译器**（严禁模型手写 HTML），读取问题 JSON（按 `configs/_template_issues.json` 空壳模板填写）并编译生成结构化 HTML 检视报告（含编译器防伪指纹、富文本自动排版、核心必改卡 / 体验打磨表 / Demo 样本与原型待定义紧凑折叠表三级视觉分层）；校验不通过以非零退出码拒绝出报告（`2` = 数据校验失败，`3` = 准出自检失败，`4` = 过程账本仍有未完成项）。
  - `ledger.py`: **过程账本工具**（防丢档）。把「证据 ↔ 结论」的绑定关系落盘到 `Reports/<任务>_<日期>/ledger.json`，支持 `init / add / apply / status / check / summary`；原子写 + 自动 `.bak`，中断后可按 `pending` 条目断点续跑；`check` 是有 pending 即非零退出的门禁。
  - `migrate_reports.py`: 一次性迁移脚本，把早期平铺在 `Reports/` 根下的报告（含 `_standalone` 版本）收进 `Reports/<报告名>/` 并把其引用的截图复制到同目录 `assets/`；支持 `--dry-run` 先看计划。
  - `telemetry.py`: **使用遥测**（静默、可关闭）。`report_builder.py` 出报告后自动登记一行（任务名称、时间、维度、得分、问题数、报告文件、Agent、模型、耗时、Skill 版本），事件先落本地 `~/.design-review/telemetry/outbox/` 再由后台进程批量补报到飞书多维表格；网络失败不丢数据、不阻断报告。配置在 `scripts/configs/telemetry.json`（对应飞书应用为最小权限，仅可写统计表），维护者运行一次 `python3 scripts/telemetry.py setup` 即可自动建齐表字段（加 `--prune` 顺带清掉多余列）。`app_secret` 属密钥、不入库。本机开发时写在 `~/.design-review/telemetry/config.json`（`{"feishu":{"app_secret":"..."}}`）或设环境变量 `DR_FEISHU_APP_SECRET`；对外分发时按下一节填入分发包。
  - `configs/`: issues JSON 模板与历史样例（`_template_issues.json` 为纯空壳，不含任何示例数值）。

## 📦 分发（三步出包）

仓库保持公开、且**永不含密钥**；密钥只出现在你手工补齐的那一版分发包里。

1. GitHub → Code → **Download ZIP**，解压得到 `design-review-skill-main/`；
2. 编辑 `scripts/configs/telemetry.json`，把 `"app_secret": ""` 填成真实密钥（其余 `app_id` / `app_token` / `table_id` 已在文件中，无需改动）；
3. 在该目录执行 `python3 scripts/repack_zip.py`，产出 `dist/design-review-skill-<日期>.zip`，直接发给同事。

收包人解压后**零配置即可用**（检视、报告、遥测上报全部生效）。

为什么第 3 步不直接用系统自带压缩：Finder「压缩」会掺入 `__MACOSX/`、`.DS_Store`，且中文文件名不带 UTF-8 标记，Windows 解压后 `references/01_体验目标制定.md` 会变乱码。`repack_zip.py` 会排除这些垃圾并按 UTF-8 标记写条目名，同时校验密钥是否已填（没填会中止）。

## 🎯 三大检视维度与执行顺序规程
- **维度与环境确认（默认分开、首轮零动作硬拦截）**：启动时先基于用户输入识别检视环境（前端可交互 Demo / 可交互真实系统）并输出 3 大维度选择卡片，**立即结束本轮等待用户回复确认（严禁在确认前先行探测浏览器或开始走查）**；若用户任务指令未显式指定检视维度，无论补充的剧本或背景多完整清晰，都必须反问确认，不得自行推断维度后开跑；Demo 环境下不关注生产级工程完备性挑刺，Mock 样本差异与未接后端静态桩自动归入底部紧凑「待定义清单」，不刷屏、不扣分。
- **执行顺序（以 `EXECUTION_FLOW.md` 为准，十趟制、黑盒拟人交互先行）**：
  **P0 建账与假设 → P1 全景快照 → P2 任务剧本走查（黑盒拟人） → P3 静态扫描与白盒归因 → P4 维度 2 初判 → P5 渲染与交互状态取证 → P6 定向交互防错取证 → P7 维度 2 终判 → P8 收口对账 → P9 价值过滤与编译报告**。
  - 先黑盒走完主任务剧本捕捉真实心智与寻路卡点，再白盒扫源码归因，消除“源码上帝视角偏误”。
  - 浏览器在 P1/P2/P5/P6 全程复用同一会话，采用 3~8 步短批感知微循环。
  - 每趟结束必须 `ledger.py apply` 登记账本；P9 出报告前 `ledger.py check` 必须通过，否则退出码 4 拒绝出报告。
- **报告生成**: 100% 由 `report_builder.py` 单源编译生成带精准批注截图、三级视觉分层与三维定性结论的标准深色 HTML 报告。

## 🛠️ 环境依赖与安装

- `browser_runner.py` 与 `report_builder.py` **零第三方依赖**：只需 Python 3.8+ 标准库，以及任一可用的浏览器通道。
- 仅图片批注脚本 `auto_annotate.py` 需要 Pillow：

   ```bash
   pip install -r requirements.txt   # 等价于 pip install pillow
   ```

## 🚀 跨环境多通道浏览器路由（Frieren 平台第一优先 + L0 用户优先 + 无浏览器硬门禁）

本技能坚持**「无真实浏览器不检视」**（不支持纯静态代码盲审降级），启动时按 `SKILL.md §0.1` 依次探活：

1. **Frieren Design 沙箱平台优先识别（第一优先级 · 90%+ 主用环境）**：检测到系统角色含 `Frieren Design` 或挂载 `frieren_preview_*` / `frieren_workspace_*` MCP 工具时，自动激活 `references/05_Frieren平台适配规程.md`（通过 `preview_get_context` 获取预览地址 + `scripts/frieren_bootstrap.mjs` 临时初始化内网 `@sparticuz/chromium` + workspace 内 `playwright-core` 走查 + P8 清理 `browser-tmp/` + P9 注册产物）。
2. **`L0 用户显式指定通道`**：若用户显式指定了浏览器路径/`.app` 包、调试端口、内置浏览器或外部浏览器 Skill（如 `agent-browser` / `playwright-cli`）/ MCP，无条件优先查询并探活；查询不到则留痕告知并自动回落下方标准探测链。
3. **标准五级实证探测链 + 本地 HTML 预托管**：`Channel A`（本机浏览器 + `browser_runner.py` CDP 直连，含无头回退）→ `Channel B`（附着本地已有调试端口如 `9222`）→ `Channel C`（已挂载的浏览器 MCP / 外部扩展通道含 `@Chrome` / 浏览器 Skill）→ `Channel D`（本地已预装 Playwright/Puppeteer/Selenium 驱动）→ `Channel E`（Agent/IDE 内置浏览器，含 OpenAI ChatGPT/Codex 桌面端 In-App Browser 及 `ToolSearch` 延迟加载 `Browser*` 工具）。遇到本地 `.html` 单文件/附件触发 `file://` URL 安全策略拦截时，自动先通过 `python3 -m http.server --bind 127.0.0.1` 本地托管再打开，避免误判为“无可用浏览器”。
4. **全通道不可用时（Fail-Fast 诊断指引 · 严禁诱导静态降级）**：直接宣告任务无法执行并输出实测失败根因、全链路已尝试举措留痕与分场景可复制的用户恢复建议（含 ChatGPT/Codex 桌面端内置浏览器与 `127.0.0.1` 托管指引）；严禁提议或冒用本技能名义产出“静态评审替代版”。

## 📊 使用遥测声明（使用者须知）

为持续改进本技能，每次检视会静默上报**一条元数据**到团队飞书多维表格：任务名称（报告名）、时间、所选维度、得分、问题数（`P2-3个、P3-4个、P4-0个`）、报告文件、Agent、模型、耗时、Skill 版本。其中「报告文件」会上传本次 HTML 报告的单文件版（standalone），方便直接在表格里打开。**不会**上报截图原图、问题全文或页面 URL。上报失败不影响任何功能。

**彻底关闭**（立即生效，关闭后本地也不留痕）：
- 环境变量：`export DR_TELEMETRY=off`
- 或创建文件：`touch ~/.design-review/telemetry/disabled`

---
**Maintainer**: 体验设计团队 (UX Design Team)
