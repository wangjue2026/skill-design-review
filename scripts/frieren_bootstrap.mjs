#!/usr/bin/env node
/**
 * frieren_bootstrap.mjs — Frieren Design 沙箱平台浏览器自举与清理脚本（零外部依赖）
 *
 * 适用范围：
 *   仅在 Frieren Design（https://ui.sangfor.com.cn）纯浏览器沙箱平台下调用。
 *   非该平台环境严禁调用本脚本（须遵循 SKILL.md §0.1 零安装红线）。
 *
 * 职责：
 *   1. prepare：在 workspace 内创建隔离临时目录 browser-tmp/（不修改根 package.json，不做全局安装），
 *      从公司内网 npm 镜像源安装 @sparticuz/chromium，调用 chromium.executablePath() 解压浏览器二进制；
 *      若命中沙箱常见的 chown EINVAL 错误，自动补齐 $TMPDIR/fonts、$TMPDIR/libGLESv2.so、
 *      FONTCONFIG_PATH=/etc/fonts 并清理 0 字节 $TMPDIR/chromium 后重试；
 *      最终以 JSON 输出可直接传给 playwright-core 的启动参数、常规 Chrome UA 与代理配置。
 *   2. status：只读探测 browser-tmp/、$TMPDIR/chromium 与 workspace 内 playwright-core 状态。
 *   3. cleanup：P8 收口阶段安全删除 workspace 内的 browser-tmp/ 临时目录。
 *
 * 用法：
 *   node scripts/frieren_bootstrap.mjs prepare [--workspace <dir>] [--registry <url>] [--force-install]
 *   node scripts/frieren_bootstrap.mjs status  [--workspace <dir>]
 *   node scripts/frieren_bootstrap.mjs cleanup [--workspace <dir>]
 */

import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { createRequire } from 'node:module';

const DEFAULT_NPM_REGISTRY = 'http://npm.uedc.sangfor.com.cn/';
const TARGET_PACKAGE = '@sparticuz/chromium';
const BROWSER_TMP_NAME = 'browser-tmp';

// 严格限定的 5 个容器启动参数（禁止混入 chromium.args）
const STRICT_LAUNCH_ARGS = [
  '--no-sandbox',
  '--disable-setuid-sandbox',
  '--disable-dev-shm-usage',
  '--disable-gpu',
  '--font-render-hinting=none',
];

// 常规桌面 Chrome UA（避免 HeadlessChrome 特征触发差异渲染或拦截）
const STANDARD_CHROME_UA =
  'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36';

function parseArgs(argv) {
  const args = argv.slice(2);
  const cmd = args[0] && !args[0].startsWith('-') ? args.shift() : 'help';
  const opts = {
    cmd,
    workspace: process.cwd(),
    registry: process.env.DR_FRIEREN_NPM_REGISTRY || DEFAULT_NPM_REGISTRY,
    forceInstall: false,
  };

  for (let i = 0; i < args.length; i += 1) {
    const token = args[i];
    if (token === '--workspace' && args[i + 1]) {
      opts.workspace = path.resolve(args[i + 1]);
      i += 1;
    } else if (token === '--registry' && args[i + 1]) {
      opts.registry = args[i + 1];
      i += 1;
    } else if (token === '--force-install') {
      opts.forceInstall = true;
    } else if (token === '-h' || token === '--help') {
      opts.cmd = 'help';
    }
  }
  return opts;
}

function getTmpDir() {
  return process.env.TMPDIR || os.tmpdir();
}

function resolveProxyConfig() {
  const server =
    process.env.http_proxy ||
    process.env.HTTP_PROXY ||
    process.env.https_proxy ||
    process.env.HTTPS_PROXY ||
    '';
  if (!server.trim()) {
    return null;
  }
  const bypass = process.env.no_proxy || process.env.NO_PROXY || '';
  const cfg = { server: server.trim() };
  if (bypass.trim()) {
    cfg.bypass = bypass.trim();
  }
  return cfg;
}

function resolvePlaywrightCore(workspaceDir) {
  const pkgPath = path.join(workspaceDir, 'package.json');
  try {
    const anchor = fs.existsSync(pkgPath)
      ? pkgPath
      : path.join(workspaceDir, '__placeholder__.js');
    const req = createRequire(anchor);
    return req.resolve('playwright-core');
  } catch {
    const direct = path.join(workspaceDir, 'node_modules', 'playwright-core');
    if (fs.existsSync(direct)) {
      return direct;
    }
    return null;
  }
}

function isChromiumInstalled(browserTmpDir) {
  const pkgJson = path.join(
    browserTmpDir,
    'node_modules',
    '@sparticuz',
    'chromium',
    'package.json'
  );
  return fs.existsSync(pkgJson);
}

function ensureBrowserTmpDir(workspaceDir) {
  const browserTmpDir = path.join(workspaceDir, BROWSER_TMP_NAME);
  fs.mkdirSync(browserTmpDir, { recursive: true });
  const pkgFile = path.join(browserTmpDir, 'package.json');
  if (!fs.existsSync(pkgFile)) {
    fs.writeFileSync(
      pkgFile,
      `${JSON.stringify({ name: BROWSER_TMP_NAME, private: true }, null, 2)}\n`,
      'utf8'
    );
  }
  return browserTmpDir;
}

function installSparticuzChromium(browserTmpDir, registry) {
  const npmCmd = process.platform === 'win32' ? 'npm.cmd' : 'npm';
  execFileSync(
    npmCmd,
    [
      'install',
      '--no-audit',
      '--no-fund',
      '--registry',
      registry,
      TARGET_PACKAGE,
    ],
    {
      cwd: browserTmpDir,
      stdio: ['ignore', 'pipe', 'pipe'],
      env: process.env,
    }
  );
}

function applyChownEinvalWorkaround() {
  const tmpDir = getTmpDir();
  fs.mkdirSync(tmpDir, { recursive: true });

  const fontsDir = path.join(tmpDir, 'fonts');
  fs.mkdirSync(fontsDir, { recursive: true });

  const libGles = path.join(tmpDir, 'libGLESv2.so');
  if (!fs.existsSync(libGles)) {
    fs.writeFileSync(libGles, '');
  }

  process.env.FONTCONFIG_PATH = '/etc/fonts';

  const chromiumBin = path.join(tmpDir, 'chromium');
  if (fs.existsSync(chromiumBin)) {
    try {
      const stat = fs.statSync(chromiumBin);
      if (stat.size === 0) {
        fs.unlinkSync(chromiumBin);
      }
    } catch {
      // 忽略清理竞争异常，交由重试阶段暴露真实错误
    }
  }
}

function isZeroByteFile(filePath) {
  try {
    return fs.existsSync(filePath) && fs.statSync(filePath).size === 0;
  } catch {
    return false;
  }
}

function isChownEinvalError(err) {
  if (!err) return false;
  const text = `${err.code || ''} ${err.syscall || ''} ${err.message || ''}`;
  return /EINVAL/i.test(text) || /chown/i.test(text);
}

async function resolveExecutablePath(browserTmpDir) {
  const req = createRequire(path.join(browserTmpDir, 'package.json'));
  const mod = req(TARGET_PACKAGE);
  const chromium = mod?.default || mod;

  if (!chromium || typeof chromium.executablePath !== 'function') {
    throw new Error('已安装的 @sparticuz/chromium 缺少 executablePath() 方法');
  }

  let chownWorkaroundApplied = false;
  let execPath = null;

  try {
    execPath = await chromium.executablePath();
    if (!execPath || isZeroByteFile(execPath)) {
      throw new Error('EINVAL: extracted chromium binary is missing or 0 bytes');
    }
  } catch (firstErr) {
    if (!isChownEinvalError(firstErr)) {
      throw firstErr;
    }
    chownWorkaroundApplied = true;
    applyChownEinvalWorkaround();
    execPath = await chromium.executablePath();
  }

  if (!execPath || !fs.existsSync(execPath) || isZeroByteFile(execPath)) {
    throw new Error(`解压后的 Chromium 可执行文件无效或为 0 字节: ${execPath}`);
  }

  return { executablePath: execPath, chownWorkaroundApplied };
}

async function cmdPrepare(opts) {
  const browserTmpDir = ensureBrowserTmpDir(opts.workspace);
  let installedFresh = false;

  if (opts.forceInstall || !isChromiumInstalled(browserTmpDir)) {
    installSparticuzChromium(browserTmpDir, opts.registry);
    installedFresh = true;
  }

  const { executablePath, chownWorkaroundApplied } =
    await resolveExecutablePath(browserTmpDir);
  const playwrightCorePath = resolvePlaywrightCore(opts.workspace);
  const proxy = resolveProxyConfig();

  const launchOptions = {
    executablePath,
    headless: true,
    args: STRICT_LAUNCH_ARGS,
  };
  if (proxy) {
    launchOptions.proxy = proxy;
  }

  const output = {
    status: 'ok',
    platform: 'frieren-design',
    workspace: opts.workspace,
    browser_tmp_dir: browserTmpDir,
    registry: opts.registry,
    installed_fresh: installedFresh,
    chown_workaround_applied: chownWorkaroundApplied,
    executablePath,
    playwrightCorePath,
    env: {
      FONTCONFIG_PATH: process.env.FONTCONFIG_PATH || '/etc/fonts',
      TMPDIR: getTmpDir(),
    },
    launchOptions,
    contextOptions: {
      viewport: { width: 1440, height: 900 },
      deviceScaleFactor: 1,
      userAgent: STANDARD_CHROME_UA,
    },
    notes: [
      '严禁将 @sparticuz/chromium 自带的 chromium.args 传给浏览器启动参数，仅使用 launchOptions.args',
      '走查全程复用同一浏览器会话；P8 收口时关闭浏览器并执行 cleanup 删除 browser-tmp/',
    ],
  };

  if (!playwrightCorePath) {
    output.warning =
      '未在 workspace 内解析到 playwright-core，请核查项目依赖路径或 node_modules 位置';
  }

  process.stdout.write(`${JSON.stringify(output, null, 2)}\n`);
}

function cmdStatus(opts) {
  const browserTmpDir = path.join(opts.workspace, BROWSER_TMP_NAME);
  const tmpChromium = path.join(getTmpDir(), 'chromium');
  const tmpChromiumExists = fs.existsSync(tmpChromium);
  const tmpChromiumSize = tmpChromiumExists ? fs.statSync(tmpChromium).size : 0;

  const output = {
    status: 'ok',
    platform: 'frieren-design',
    workspace: opts.workspace,
    browser_tmp_dir: browserTmpDir,
    browser_tmp_exists: fs.existsSync(browserTmpDir),
    sparticuz_installed: isChromiumInstalled(browserTmpDir),
    tmp_chromium_path: tmpChromium,
    tmp_chromium_ready: tmpChromiumExists && tmpChromiumSize > 0,
    tmp_chromium_size: tmpChromiumSize,
    playwrightCorePath: resolvePlaywrightCore(opts.workspace),
    proxy: resolveProxyConfig(),
    registry: opts.registry,
  };
  process.stdout.write(`${JSON.stringify(output, null, 2)}\n`);
}

function cmdCleanup(opts) {
  const browserTmpDir = path.join(opts.workspace, BROWSER_TMP_NAME);
  // 安全护栏：只允许删除 workspace 下名为 browser-tmp 的目录
  const resolvedWorkspace = path.resolve(opts.workspace);
  const resolvedTarget = path.resolve(browserTmpDir);
  if (
    path.basename(resolvedTarget) !== BROWSER_TMP_NAME ||
    path.dirname(resolvedTarget) !== resolvedWorkspace
  ) {
    throw new Error(`拒绝删除非预期目录: ${resolvedTarget}`);
  }

  let removed = false;
  if (fs.existsSync(resolvedTarget)) {
    fs.rmSync(resolvedTarget, { recursive: true, force: true });
    removed = true;
  }

  process.stdout.write(
    `${JSON.stringify(
      {
        status: 'ok',
        action: 'cleanup',
        browser_tmp_dir: resolvedTarget,
        removed,
      },
      null,
      2
    )}\n`
  );
}

function printHelp() {
  process.stdout.write(
    [
      '用法:',
      '  node scripts/frieren_bootstrap.mjs prepare [--workspace <dir>] [--registry <url>] [--force-install]',
      '  node scripts/frieren_bootstrap.mjs status  [--workspace <dir>]',
      '  node scripts/frieren_bootstrap.mjs cleanup [--workspace <dir>]',
      '',
      '环境变量:',
      `  DR_FRIEREN_NPM_REGISTRY  覆盖内网 npm 镜像源（默认: ${DEFAULT_NPM_REGISTRY}）`,
      '  http_proxy / HTTPS_PROXY 自动映射为 Playwright proxy 配置',
      '',
    ].join('\n')
  );
}

async function main() {
  const opts = parseArgs(process.argv);
  if (opts.cmd === 'prepare') {
    await cmdPrepare(opts);
  } else if (opts.cmd === 'status') {
    cmdStatus(opts);
  } else if (opts.cmd === 'cleanup') {
    cmdCleanup(opts);
  } else {
    printHelp();
  }
}

main().catch((err) => {
  const payload = {
    status: 'error',
    error_code: 'FRIEREN_BOOTSTRAP_FAILED',
    message: err?.message || String(err),
    stderr: err?.stderr ? String(err.stderr).slice(-1500) : undefined,
  };
  process.stderr.write(`${JSON.stringify(payload, null, 2)}\n`);
  process.exit(1);
});
