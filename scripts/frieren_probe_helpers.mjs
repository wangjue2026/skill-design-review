#!/usr/bin/env node
/**
 * frieren_probe_helpers.mjs — Frieren Design 平台 Playwright 高精度反证取证助手（零外部依赖）
 *
 * 定位：
 *   在 Frieren Design 沙箱平台下使用 workspace 内 playwright-core 走查时，补齐与本机
 *   browser_runner.py 等价的高精度取证原语，保障维度 3 检视真实性与低误报率：
 *     1. inspectHitTest()            — 遮挡命中检测（等价 hit_self / blocked_by）
 *     2. probeHoverTooltip()         — 反证式真实悬停采样（支持 disabled 按钮坐标悬停，防漏判自定义 Tooltip）
 *     3. clickWithEffect()           — 真实点击 + MutationObserver 瞬态 Toast/弹层/红字报错/新页签捕获
 *     4. verifyDisabledOrTruncated() — 一键完成置灰/截断元素「真实 hover + 真实 click」硬门禁反证
 *     5. fillChineseText()           — 中文安全输入（优先 locator.fill，兜底原生 setter + input/change 派发，严禁拼音降级）
 *     6. getAnnotatedRect()          — 自动换算 rect * DPR，输出可直接传给 auto_annotate.py 的 [x1, y1, x2, y2]
 *
 * 用法（在走查脚本中按需 import）：
 *   import {
 *     inspectHitTest,
 *     probeHoverTooltip,
 *     clickWithEffect,
 *     verifyDisabledOrTruncated,
 *     fillChineseText,
 *     getAnnotatedRect,
 *   } from '<skill目录>/scripts/frieren_probe_helpers.mjs';
 */

const OVERLAY_SELECTORS = [
  '[role="tooltip"]',
  '[role="alert"]',
  '[role="status"]',
  '[role="dialog"]',
  '[role="alertdialog"]',
  '[role="menu"]',
  '[role="listbox"]',
  '.el-tooltip__popper',
  '.el-popper',
  '.el-message',
  '.el-notification',
  '.el-message-box',
  '.el-popover',
  '.ant-tooltip',
  '.ant-message',
  '.ant-notification',
  '.ant-modal',
  '.ant-popover',
  '[data-tippy-root]',
  '.tippy-box',
  '.toast',
  '.snackbar',
  '.tooltip',
].join(',');

const VALIDATION_ERROR_SELECTORS = [
  '.el-form-item__error',
  '.ant-form-item-explain-error',
  '.ant-form-explain',
  '[aria-invalid="true"]',
  '.is-error',
  '.has-error',
  '.error-message',
  '.field-error',
  '.invalid-feedback',
].join(',');

/**
 * 1. 遮挡命中检测（等价 browser_runner.py 的 hit_self / blocked_by）
 */
export async function inspectHitTest(page, selector) {
  return page.evaluate((sel) => {
    const el = document.querySelector(sel);
    if (!el) {
      return {
        found: false,
        visible: false,
        disabled: false,
        rect: null,
        hit_self: false,
        blocked_by: null,
      };
    }

    el.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
    const r = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    const visible =
      r.width > 0 &&
      r.height > 0 &&
      style.visibility !== 'hidden' &&
      style.display !== 'none' &&
      parseFloat(style.opacity || '1') > 0;

    const disabled =
      Boolean(el.disabled) ||
      el.getAttribute('aria-disabled') === 'true' ||
      style.pointerEvents === 'none' ||
      el.classList.contains('is-disabled') ||
      el.classList.contains('disabled');

    const cx = Math.round(r.left + r.width / 2);
    const cy = Math.round(r.top + r.height / 2);
    const topEl = visible ? document.elementFromPoint(cx, cy) : null;
    const hitSelf = Boolean(
      topEl && (topEl === el || el.contains(topEl) || topEl.contains(el))
    );

    const describeEl = (node) => {
      if (!node) return null;
      const tag = node.tagName ? node.tagName.toLowerCase() : 'node';
      const id = node.id ? `#${node.id}` : '';
      const cls =
        typeof node.className === 'string' && node.className.trim()
          ? '.' + node.className.trim().split(/\s+/).slice(0, 3).join('.')
          : '';
      const txt = (node.innerText || node.textContent || '').trim().slice(0, 40);
      return `${tag}${id}${cls}${txt ? `("${txt}")` : ''}`;
    };

    return {
      found: true,
      visible,
      disabled,
      rect: {
        left: r.left,
        top: r.top,
        right: r.right,
        bottom: r.bottom,
        width: r.width,
        height: r.height,
        cx,
        cy,
      },
      hit_self: hitSelf,
      blocked_by: hitSelf ? null : describeEl(topEl),
      native_title: el.getAttribute('title') || el.getAttribute('aria-label') || '',
    };
  }, selector);
}

async function _snapshotVisibleOverlays(page) {
  return page.evaluate((overlaySel) => {
    const isVis = (node) => {
      const r = node.getBoundingClientRect();
      const s = window.getComputedStyle(node);
      return (
        r.width > 0 &&
        r.height > 0 &&
        s.display !== 'none' &&
        s.visibility !== 'hidden' &&
        parseFloat(s.opacity || '1') > 0
      );
    };
    const texts = new Set();
    document.querySelectorAll(overlaySel).forEach((node) => {
      if (!isVis(node)) return;
      const t = (node.innerText || node.textContent || '').trim();
      if (t) texts.add(t.slice(0, 200));
    });
    return Array.from(texts);
  }, OVERLAY_SELECTORS);
}

/**
 * 2. 反证式真实悬停采样（支持 disabled 按钮通过真实鼠标坐标悬停，防止 Playwright 拒绝 hover）
 */
export async function probeHoverTooltip(page, selector, { waitMs = 400 } = {}) {
  const hit = await inspectHitTest(page, selector);
  if (!hit.found || !hit.visible || !hit.rect) {
    return {
      found: hit.found,
      visible: hit.visible,
      hit,
      tooltip_text: '',
      native_title: hit.native_title || '',
      new_overlays: [],
    };
  }

  const before = new Set(await _snapshotVisibleOverlays(page));

  // 先移开鼠标再精准移动到目标中心，确保触发 mouseenter / mouseover 与外层 wrapper Tooltip
  await page.mouse.move(1, 1);
  await page.mouse.move(hit.rect.cx, hit.rect.cy, { steps: 4 });
  await page.waitForTimeout(waitMs);

  const after = await _snapshotVisibleOverlays(page);
  const newOverlays = after.filter((t) => !before.has(t));

  // 同时检查 aria-describedby 关联节点（无障碍 Tooltip 常见实现）
  const describedText = await page.evaluate((sel) => {
    const el = document.querySelector(sel);
    if (!el) return '';
    const ids = (el.getAttribute('aria-describedby') || '').trim().split(/\s+/).filter(Boolean);
    const parts = [];
    for (const id of ids) {
      const target = document.getElementById(id);
      if (target) {
        const t = (target.innerText || target.textContent || '').trim();
        if (t) parts.push(t.slice(0, 200));
      }
    }
    return parts.join(' | ');
  }, selector);

  const tooltipCandidates = [...newOverlays];
  if (describedText && !tooltipCandidates.includes(describedText)) {
    tooltipCandidates.push(describedText);
  }
  const tooltipText = tooltipCandidates.join(' | ') || hit.native_title || '';

  return {
    found: true,
    visible: true,
    hit,
    tooltip_text: tooltipText,
    native_title: hit.native_title || '',
    new_overlays: newOverlays,
  };
}

/**
 * 3. 真实点击 + 瞬态 effect 差分捕获（Toast / 弹层 / 字段红字报错 / 新开页签）
 */
export async function clickWithEffect(
  page,
  selector,
  { observeMs = 1200, useMouseCoords = false } = {}
) {
  const hit = await inspectHitTest(page, selector);
  if (!hit.found || !hit.visible || !hit.rect) {
    return {
      clicked: false,
      hit_self: false,
      blocked_by: hit.blocked_by,
      url_before: page.url(),
      url_after: page.url(),
      new_tab_opened: false,
      effect: { new_overlays: [], validation_errors: [], new_texts: [] },
    };
  }

  const urlBefore = page.url();

  // 点击前挂载瞬态 DOM 观察器，实时记录一闪而过的 Toast / 弹层 / 校验报错
  await page.evaluate(
    ({ overlaySel, errSel }) => {
      const isVis = (node) => {
        if (!node || node.nodeType !== 1) return false;
        const r = node.getBoundingClientRect();
        const s = window.getComputedStyle(node);
        return (
          r.width > 0 &&
          r.height > 0 &&
          s.display !== 'none' &&
          s.visibility !== 'hidden' &&
          parseFloat(s.opacity || '1') > 0
        );
      };

      const snapSet = (sel) => {
        const s = new Set();
        document.querySelectorAll(sel).forEach((n) => {
          if (isVis(n)) {
            const t = (n.innerText || n.textContent || '').trim();
            if (t) s.add(t.slice(0, 200));
          }
        });
        return s;
      };

      const state = {
        baseOverlays: snapSet(overlaySel),
        baseErrors: snapSet(errSel),
        seenOverlays: new Set(),
        seenErrors: new Set(),
        seenTexts: new Set(),
      };

      const collect = () => {
        document.querySelectorAll(overlaySel).forEach((n) => {
          if (!isVis(n)) return;
          const t = (n.innerText || n.textContent || '').trim().slice(0, 200);
          if (t && !state.baseOverlays.has(t)) state.seenOverlays.add(t);
        });
        document.querySelectorAll(errSel).forEach((n) => {
          if (!isVis(n)) return;
          const t = (n.innerText || n.textContent || '').trim().slice(0, 200);
          if (t && !state.baseErrors.has(t)) state.seenErrors.add(t);
        });
      };

      const observer = new MutationObserver((mutations) => {
        collect();
        for (const m of mutations) {
          for (const node of m.addedNodes || []) {
            if (node.nodeType === 1 && isVis(node)) {
              const t = (node.innerText || node.textContent || '').trim().slice(0, 200);
              if (t) state.seenTexts.add(t);
            }
          }
        }
      });

      observer.observe(document.body || document.documentElement, {
        childList: true,
        subtree: true,
        attributes: true,
        attributeFilter: ['class', 'style', 'aria-hidden', 'aria-invalid', 'open'],
      });

      window.__drEffectProbe = { observer, state, collect };
    },
    { overlaySel: OVERLAY_SELECTORS, errSel: VALIDATION_ERROR_SELECTORS }
  );

  // 监听是否触发新开页签（target="_blank" / window.open）
  let newTabOpened = false;
  let newPageUrl = null;
  const ctx = page.context?.();
  const pageWait = ctx
    ? ctx
        .waitForEvent('page', { timeout: Math.min(observeMs, 1500) })
        .then((p) => {
          newTabOpened = true;
          newPageUrl = p.url();
          return p;
        })
        .catch(() => null)
    : Promise.resolve(null);

  // 执行真实点击（disabled 元素或显式要求时使用真实坐标点击，避免 Playwright 卡住等待可用态）
  if (useMouseCoords || hit.disabled) {
    await page.mouse.click(hit.rect.cx, hit.rect.cy);
  } else {
    try {
      await page.locator(selector).first().click({ timeout: 5000 });
    } catch {
      await page.mouse.click(hit.rect.cx, hit.rect.cy);
    }
  }

  await page.waitForTimeout(observeMs);
  await pageWait;

  // 若点击导致整页导航，安全回退空 effect 并如实标记 URL 变化
  let effect = { new_overlays: [], validation_errors: [], new_texts: [] };
  try {
    effect = await page.evaluate(() => {
      const probe = window.__drEffectProbe;
      if (!probe) {
        return { new_overlays: [], validation_errors: [], new_texts: [] };
      }
      probe.collect();
      probe.observer.disconnect();
      const out = {
        new_overlays: Array.from(probe.state.seenOverlays).slice(0, 15),
        validation_errors: Array.from(probe.state.seenErrors).slice(0, 15),
        new_texts: Array.from(probe.state.seenTexts).slice(0, 15),
      };
      delete window.__drEffectProbe;
      return out;
    });
  } catch {
    // 页面发生跳转重建上下文属正常现象
  }

  return {
    clicked: true,
    hit_self: hit.hit_self,
    blocked_by: hit.blocked_by,
    url_before: urlBefore,
    url_after: page.url(),
    url_changed: page.url() !== urlBefore,
    new_tab_opened: newTabOpened,
    new_tab_url: newPageUrl,
    effect,
  };
}

/**
 * 4. 置灰 / 禁用 / 截断元素一键反证门禁（真实 hover + 真实 click 双证留痕）
 */
export async function verifyDisabledOrTruncated(page, selector, opts = {}) {
  const hoverRes = await probeHoverTooltip(page, selector, {
    waitMs: opts.hoverWaitMs ?? 400,
  });
  const clickRes = await clickWithEffect(page, selector, {
    observeMs: opts.clickObserveMs ?? 800,
    useMouseCoords: true,
  });

  const hasTooltip = Boolean(hoverRes.tooltip_text && hoverRes.tooltip_text.trim());
  const hasClickFeedback = Boolean(
    clickRes.url_changed ||
      clickRes.new_tab_opened ||
      clickRes.effect.new_overlays.length > 0 ||
      clickRes.effect.validation_errors.length > 0 ||
      clickRes.effect.new_texts.length > 0
  );

  return {
    selector,
    disabled: Boolean(hoverRes.hit?.disabled),
    hit_self: clickRes.hit_self,
    blocked_by: clickRes.blocked_by,
    tooltip_text: hoverRes.tooltip_text,
    effect: clickRes.effect,
    has_explanation: hasTooltip || hasClickFeedback,
    verdict_hint:
      hasTooltip || hasClickFeedback
        ? '已实测捕获到解释或反馈，不得判为无提示/无解释'
        : '真实 hover 与真实 click 均无浮层与反馈，满足「无解释/无反馈」实证门槛',
  };
}

/**
 * 5. 中文安全输入（严禁使用物理按键 API 或降级拼音）
 */
export async function fillChineseText(page, selector, text) {
  const loc = page.locator(selector).first();
  let method = 'playwright_fill';

  try {
    await loc.click({ timeout: 4000 });
    await loc.fill(text, { timeout: 4000 });
    const val = await loc.inputValue().catch(() => null);
    if (val === text) {
      return { ok: true, method, actual_value: val };
    }
  } catch {
    // 回退至 DOM 原生 setter 注入 + 标准事件派发
  }

  method = 'dom_setter_dispatch';
  const actual = await page.evaluate(
    ({ sel, value }) => {
      const el = document.querySelector(sel);
      if (!el) return null;
      el.focus();
      const proto =
        el.tagName === 'TEXTAREA'
          ? window.HTMLTextAreaElement.prototype
          : window.HTMLInputElement.prototype;
      const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
      if (setter) {
        setter.call(el, value);
      } else {
        el.value = value;
      }
      el.dispatchEvent(new Event('input', { bubbles: true }));
      el.dispatchEvent(new Event('change', { bubbles: true }));
      return el.value;
    },
    { sel: selector, value: text }
  );

  return { ok: actual === text, method, actual_value: actual };
}

/**
 * 6. 自动换算 auto_annotate.py 所需的物理像素坐标 [x1, y1, x2, y2]
 */
export async function getAnnotatedRect(page, selector, { fullPage = false } = {}) {
  return page.evaluate(
    ({ sel, isFull }) => {
      const el = document.querySelector(sel);
      if (!el) return null;
      const r = el.getBoundingClientRect();
      const dpr = window.devicePixelRatio || 1;
      const ox = isFull ? window.scrollX : 0;
      const oy = isFull ? window.scrollY : 0;
      return {
        rect: [
          Math.round((r.left + ox) * dpr),
          Math.round((r.top + oy) * dpr),
          Math.round((r.right + ox) * dpr),
          Math.round((r.bottom + oy) * dpr),
        ],
        dpr,
      };
    },
    { sel: selector, isFull: fullPage }
  );
}
