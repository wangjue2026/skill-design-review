# Frieren Design 平台适配规程（纯浏览器沙箱专属）

> **定位声明**：本文件是 `design-review` 技能针对公司内部 **Frieren Design** 平台（`https://ui.sangfor.com.cn`）纯浏览器沙箱环境的按需适配规程。
> **非 Frieren Design 环境严禁读取或执行本规程**——本机 IDE / 终端环境继续严格遵守 `SKILL.md §0.1` 的「走查执行期零安装」红线。

---

## 1. 平台指纹识别（第一优先级自动激活）

在 `Step 0.4` 浏览器环境探测中，**本平台通道排在第一优先级**（覆盖 90%+ 高频使用场景）。当且仅当满足以下任一特征时，自动判定当前运行于 **Frieren Design 沙箱平台**，激活本适配规程：
1. **系统角色特征**：当前 Agent 的系统角色定义包含 `Frieren Design`（如「Frieren Design 的产品设计助手」）；
2. **MCP 工具特征**：当前会话已挂载 Frieren 平台 MCP 工具，包括 `frieren_preview_*`（如 `preview_get_context`）或 `frieren_workspace_*`（如 `workspace_register_artifact`）。

> ⛔ **首轮零动作红线仍然生效**：即使命中 Frieren Design 平台，首轮收到检视请求后仍必须严格先执行 `EXECUTION_FLOW.md Step 0.2`（输出完整 3 大维度选择卡片并立即结束本轮等待确认）及 `Step 0.3`（前置信息准入），**确认通过后进入 `Step 0.4` 时才执行下方浏览器初始化**。

---

## 2. Step 0.4 — 沙箱浏览器初始化与启动契约（受控白名单例外）

在 Frieren Design 沙箱中，常规本机 Chrome/Edge/Safari 不存在；允许按以下受控步骤利用公司内网镜像源在临时目录完成 Chromium 自举，并直接走 `playwright-core` 通道完成 P1 / P2 / P5 / P6 实证走查：

### 步骤 2.1：获取被检项目预览入口
- 若用户未另行指定目标 URL，调用 Frieren MCP 工具 `preview_get_context`，从返回的 `networkUrls` 中获取当前项目的预览地址与端口。
- 若预览服务未启动或 `networkUrls` 为空，先核查或提示预览状态；若连续 3 次不可达，按 §2.5 直接宣告失败终止。

### 步骤 2.2：一键初始化临时 Chromium（幂等，推荐优先调脚本）
在项目 workspace 根目录执行技能内置的引导脚本（将 `<skill目录>` 替换为本技能实际所在路径）：

```bash
node <skill目录>/scripts/frieren_bootstrap.mjs prepare --workspace "$(pwd)"
```

脚本会自动且幂等地完成以下全部动作，并输出包含 `executablePath`、`launchOptions`、`contextOptions` 的 JSON：
1. 在 workspace 内创建隔离临时目录 `browser-tmp/`，写入 `package.json`：`{"name":"browser-tmp","private":true}`；**严禁修改项目根目录 `package.json`，严禁执行任何全局安装（`-g`）**；
2. 若尚未安装，自动执行：
   ```bash
   npm install --no-audit --no-fund --registry http://npm.uedc.sangfor.com.cn/ @sparticuz/chromium
   ```
   *(注：可通过环境变量 `DR_FRIEREN_NPM_REGISTRY` 覆盖内网镜像源地址)*；
3. 调用 `@sparticuz/chromium` 的 `chromium.executablePath()` 解压 Chromium 二进制；
4. **自动处理 `chown EINVAL` 沙箱报错**：若 `executablePath()` 报 `chown EINVAL` 或产出 0 字节文件，自动创建 `$TMPDIR/fonts` 与 `$TMPDIR/libGLESv2.so`、设置 `FONTCONFIG_PATH=/etc/fonts`、删除 0 字节 `$TMPDIR/chromium` 后自动重试。

> **兜底说明**：若极少数环境下无法直接调用上述 `.mjs` 脚本，AI 必须严格逐条手工执行上述 1~4 步（不得省略 `chown EINVAL` 补救步骤，不得污染项目根 `package.json`）。

### 步骤 2.3：使用 workspace 内 `playwright-core` 启动与复用唯一会话（硬参数契约）
获取 `executablePath` 后，使用 workspace 内已有的 `playwright-core` 启动浏览器，**所有参数必须严格遵守以下契约**：

| 参数项 | 硬性要求 |
|:---|:---|
| **驱动包** | 使用 workspace 内 `playwright-core`（由 `frieren_bootstrap.mjs` 返回的 `playwrightCorePath` 或 `require('playwright-core')` 加载） |
| **可执行文件** | `executablePath` 取自 `@sparticuz/chromium` 的 `chromium.executablePath()`；同时确保 `FONTCONFIG_PATH=/etc/fonts` |
| **启动参数（`args`）** | **仅限以下 5 项，严禁传入 `chromium.args`**：<br>`--no-sandbox`、`--disable-setuid-sandbox`、`--disable-dev-shm-usage`、`--disable-gpu`、`--font-render-hinting=none` |
| **User-Agent** | 使用常规桌面 Chrome UA（如 `Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36`） |
| **视口与 DPR** | 视口固定 `1440×900`（`viewport: { width: 1440, height: 900 }`），`deviceScaleFactor: 1` |
| **网络代理（`proxy`）** | 读取环境变量 `http_proxy` / `HTTPS_PROXY` 配置 Playwright `proxy`（如有 `no_proxy` / `NO_PROXY` 一并配置 `bypass`） |
| **会话复用** | **P1 / P2 / P5 / P6 全程复用同一个浏览器与页面会话**，严禁每趟关闭重开 |
| **取证环境声明** | 按 `SKILL.md §0.3` 在 `issues.json` 的 `scenario` 字段末尾追加：<br>`〔取证执行器：Frieren 沙箱 Chromium (playwright-core) · 实测视口 1440×900 CSS px @DPR 1〕` |

**参考启动骨架（与 `frieren_bootstrap.mjs prepare` 输出直接对接）**：
```javascript
process.env.FONTCONFIG_PATH = '/etc/fonts';
const { chromium } = require('playwright-core');

const proxyServer =
  process.env.http_proxy || process.env.HTTP_PROXY ||
  process.env.https_proxy || process.env.HTTPS_PROXY;
const proxyBypass = process.env.no_proxy || process.env.NO_PROXY;

const browser = await chromium.launch({
  executablePath, // 来自 frieren_bootstrap.mjs prepare 输出
  headless: true,
  args: [
    '--no-sandbox',
    '--disable-setuid-sandbox',
    '--disable-dev-shm-usage',
    '--disable-gpu',
    '--font-render-hinting=none',
  ],
  ...(proxyServer
    ? { proxy: { server: proxyServer, ...(proxyBypass ? { bypass: proxyBypass } : {}) } }
    : {}),
});

const context = await browser.newContext({
  viewport: { width: 1440, height: 900 },
  deviceScaleFactor: 1,
  userAgent:
    'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
});
const page = await context.newPage();
```

> **中文输入与防误判纪律不变**：使用 Playwright 走查时，中文输入一律使用 `fillChineseText(...)` / `locator.fill(...)` 或 `SKILL.md §2` 的 DOM 注入 + `input/change` 事件派发，严禁向物理按键 API 传中文或降级为拼音；所有禁用/截断元素仍须真实 `hover` + `click` 反证。

### 步骤 2.4：高精度反证取证助手（保障维度 3 与本机 `browser_runner.py` 精度齐平）
在 Frieren 平台使用 `playwright-core` 执行 P2 / P5 / P6 走查时，**强烈推荐直接导入技能内置的零依赖助手 `scripts/frieren_probe_helpers.mjs`**，避免手写 Playwright 脚本时漏捕一闪而过的 Toast、被 disabled 按钮阻塞悬停超时或漏检遮挡：

| 导出函数 | 等价能力 | 适用场景 |
| :--- | :--- | :--- |
| `inspectHitTest(page, selector)` | `hit_self` / `blocked_by` | 判定按钮是否被遮罩挡住点不到 |
| `probeHoverTooltip(page, selector)` | 真实悬停 `tooltip_text` | 支持 disabled 按钮真实坐标悬停，捕获自定义 Tooltip / `aria-describedby` |
| `clickWithEffect(page, selector)` | `effect` 差分捕获 | 点击前后挂载 `MutationObserver` 捕获瞬态 Toast/弹层/红字报错/新开页签 |
| `verifyDisabledOrTruncated(page, selector)` | 禁用/截断一键反证门禁 | 顺序执行真实 `hover` + 坐标 `click`，返回 `has_explanation` 与 `verdict_hint` |
| `fillChineseText(page, selector, text)` | 中文安全输入 | 优先 `locator.fill`，受控组件异常自动回退原生 setter + `input`/`change` 派发 |
| `getAnnotatedRect(page, selector)` | 批注物理像素坐标 | 自动换算 `rect * DPR`，直接喂给 `auto_annotate.py` |

**调用示例（ESM）**：
```javascript
import {
  clickWithEffect,
  verifyDisabledOrTruncated,
  fillChineseText,
  getAnnotatedRect,
} from '<skill目录>/scripts/frieren_probe_helpers.mjs';

// 1. 表单中文输入 + 点击提交捕获瞬态 Toast / 红字校验报错
await fillChineseText(page, 'input[placeholder*="搜索"]', '研发部');
const submitRes = await clickWithEffect(page, 'button:has-text("保存")');
// 读取 submitRes.hit_self / submitRes.effect.new_overlays / submitRes.effect.validation_errors

// 2. 置灰/截断按钮反证（真实坐标悬停 + 真实点击双证留痕）
const disabledCheck = await verifyDisabledOrTruncated(page, 'button[disabled]');
// 仅当 disabledCheck.has_explanation === false 时才可判定「无原因说明」

// 3. 提取精确批注坐标喂给 auto_annotate.py
const { rect } = await getAnnotatedRect(page, 'button[disabled]');
```

### 步骤 2.5：失败阻断铁律（绝不读源码替代）
- 若 `@sparticuz/chromium` 安装/解压失败、`playwright-core` 启动异常，或 `preview_get_context` 返回的 `networkUrls` 连续 3 次无法访问：
  - **立即按 `SKILL.md §0.2` 输出【任务失败诊断与处理建议卡片】（如实附报错信息与排查步骤）并终止本次检视任务**；
  - **严禁降级去读前端源码拼凑静态分析报告**。

---

## 3. P8 收口清理（必须执行，防污染工作区）

所有浏览器走查与截图取证（P1 / P2 / P5 / P6）完成后，在 `EXECUTION_FLOW.md P8` 阶段必须依次执行：
1. 关闭 Playwright 浏览器会话（`await browser.close()`）；
2. 删除临时目录 `browser-tmp/`（推荐使用脚本安全清理）：
   ```bash
   node <skill目录>/scripts/frieren_bootstrap.mjs cleanup --workspace "$(pwd)"
   ```
   确认 workspace 根目录 `package.json` 未被改动、无残留 `browser-tmp/` 目录。

*(注：若后续进入阶段 5「答辩复议模式」需要浏览器二次实证走查，可按需重新执行 `prepare` 并在二次实证结束后再次 `cleanup`。)*

---

## 4. P9 报告编译与平台产物注册（必须执行）

1. 仍严格按 `P0 ~ P9` 流程填报 `issues.json` 并调用 `python3 <skill目录>/scripts/report_builder.py <任务目录>/issues.json --ledger <任务目录> --model "<模型名>"` 编译生成 HTML 报告（会同步产出普通版 `.html` 与内嵌截图单文件版 `_standalone.html`）；
2. 报告编译通过（退出码 `0`）后，**自动调用 Frieren MCP 工具 `workspace_register_artifact` 注册生成的 HTML 报告**（优先注册单文件版 `_standalone.html` 或同时注册两份报告，确保在 Frieren Design 平台内直接预览无截图断链）。
