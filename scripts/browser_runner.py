#!/usr/bin/env python3
"""
browser_runner.py — 跨平台浏览器走查执行器（零第三方依赖）

用途：
  在设计检视走查（SKILL.md §0.2 L1「独立浏览器窗口」）中，拉起一个独立可控的
  浏览器窗口，并通过 CDP 完成：视口设定 / 导航 / 取值 / 中文注入 / 截图 / 关闭。

为什么不用 Playwright / Puppeteer：
  它们是需要下载安装的第三方包。本脚本只用 Python 标准库 + 系统上「已经存在」的
  浏览器二进制，因此在任意环境都能直接跑，不需要用户安装任何东西。

设计红线（与 SKILL.md 一致）：
  - 绝不安装任何浏览器扩展、npm 包或业务软件；
  - 找不到可用浏览器 → 脚本明确报告失败，由 AI 回落 IDE 内置浏览器，不做任何安装尝试。

用法：
  python3 scripts/browser_runner.py detect
  python3 scripts/browser_runner.py probe  --url https://example.com
  python3 scripts/browser_runner.py run    --ops ops.json        # 推荐：一次调用跑完整段走查
  python3 scripts/browser_runner.py shot   --url https://example.com --out Reports/assets/x.png
  python3 scripts/browser_runner.py eval   --script "return document.title"
  python3 scripts/browser_runner.py setviewport --width 1440 --height 900
  python3 scripts/browser_runner.py status
  python3 scripts/browser_runner.py stop

关于 run 与分散调用的取舍：
  部分执行环境会在单条 shell 命令结束后回收其子进程，导致浏览器无法跨调用存活。
  因此走查一律优先使用 run：在同一次调用内拉起浏览器并顺序执行整段操作序列。
  分散命令（probe/shot/eval）仅适用于「进程不会被回收」的环境，用于交互式补拍。
"""

import os
import sys
import json
import time
import socket
import struct
import base64
import shutil
import tempfile
import argparse
import platform
import subprocess
import urllib.request
import urllib.error

# 会话状态与临时 profile 统一放在系统临时目录（跨环境可写，不污染项目与用户目录）
RUNTIME_DIR = os.path.join(tempfile.gettempdir(), 'design_review_runner')
STATE_FILE = os.path.join(RUNTIME_DIR, 'browser_session.json')
PROFILE_ROOT = os.path.join(RUNTIME_DIR, 'profiles')
LOG_ROOT = os.path.join(RUNTIME_DIR, 'logs')
STDERR_TAIL_LIMIT = 1500


class LaunchError(RuntimeError):
    """浏览器拉不起来时的结构化失败：机器可读 code + 可原样粘贴给排查方的 diag。"""

    def __init__(self, code, message, diag=None):
        super().__init__(message)
        self.code = code
        self.diag = diag or {}


# ──────────────────────────────────────────────────────────────
#  1. 浏览器二进制探测（跨平台，含 Playwright / Puppeteer 已下载的缓存）
# ──────────────────────────────────────────────────────────────

def _playwright_browser_candidates():
    """Playwright 缓存里已下载的 Chrome for Testing（用户机器上可能已存在，无需安装）。"""
    home = os.path.expanduser('~')
    system = platform.system()
    if system == 'Darwin':
        cache = os.path.join(home, 'Library', 'Caches', 'ms-playwright')
        rel = 'chrome-mac/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing'
        rel_arm = 'chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing'
        # 旧版本目录名形如 chrome-mac-x64
        rels = [rel, rel_arm, 'chrome-mac-x64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing']
    elif system == 'Windows':
        cache = os.path.join(os.environ.get('LOCALAPPDATA', ''), 'ms-playwright')
        rels = ['chrome-win/chrome.exe']
    else:
        cache = os.path.join(home, '.cache', 'ms-playwright')
        rels = ['chrome-linux/chrome']

    out = []
    if not os.path.isdir(cache):
        return out
    try:
        entries = sorted(os.listdir(cache))
    except OSError:
        return out
    for entry in entries:
        if not entry.startswith('chromium-') or 'headless' in entry:
            continue
        for rel in rels:
            p = os.path.join(cache, entry, rel)
            if os.path.exists(p):
                out.append(p)
    return out


def _puppeteer_browser_candidates():
    """Puppeteer 缓存里已下载的 Chrome。"""
    home = os.path.expanduser('~')
    system = platform.system()
    if system == 'Darwin':
        base = os.path.join(home, '.cache', 'puppeteer', 'chrome')
    elif system == 'Windows':
        base = os.path.join(home, '.cache', 'puppeteer', 'chrome')
    else:
        base = os.path.join(home, '.cache', 'puppeteer', 'chrome')

    out = []
    if not os.path.isdir(base):
        return out
    for root, dirs, files in os.walk(base):
        for fn in files:
            if fn in ('Google Chrome for Testing', 'chrome', 'chrome.exe'):
                out.append(os.path.join(root, fn))
    return out


def detect_browsers():
    """返回本机已存在的可用浏览器二进制路径列表（按推荐优先级排序）。"""
    home = os.path.expanduser('~')
    system = platform.system()
    candidates = []

    if system == 'Darwin':
        candidates += [
            '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
            '/Applications/Google Chrome Canary.app/Contents/MacOS/Google Chrome Canary',
            '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge',
            '/Applications/Chromium.app/Contents/MacOS/Chromium',
            '/Applications/Brave Browser.app/Contents/MacOS/Brave Browser',
        ]
    elif system == 'Windows':
        pf = os.environ.get('ProgramFiles', r'C:\Program Files')
        pf86 = os.environ.get('ProgramFiles(x86)', r'C:\Program Files (x86)')
        local = os.environ.get('LOCALAPPDATA', '')
        candidates += [
            os.path.join(pf, r'Google\Chrome\Application\chrome.exe'),
            os.path.join(pf86, r'Google\Chrome\Application\chrome.exe'),
            os.path.join(local, r'Google\Chrome\Application\chrome.exe'),
            os.path.join(pf86, r'Microsoft\Edge\Application\msedge.exe'),
            os.path.join(pf, r'Microsoft\Edge\Application\msedge.exe'),
        ]
    else:
        for name in ('google-chrome', 'google-chrome-stable', 'chromium',
                     'chromium-browser', 'microsoft-edge', 'microsoft-edge-stable'):
            for d in os.environ.get('PATH', '').split(os.pathsep):
                p = os.path.join(d, name)
                if os.path.exists(p):
                    candidates.append(p)
        candidates += [
            '/usr/bin/google-chrome', '/usr/bin/chromium',
            '/usr/bin/chromium-browser', '/snap/bin/chromium',
        ]

    # Playwright / Puppeteer 缓存（用户机器上可能早已存在）
    candidates += _playwright_browser_candidates()
    candidates += _puppeteer_browser_candidates()

    seen, result = set(), []
    for c in candidates:
        c = os.path.abspath(c)
        if c in seen:
            continue
        if os.path.exists(c):
            seen.add(c)
            result.append(c)
    return result


# ──────────────────────────────────────────────────────────────
#  2. 极简 WebSocket 客户端（CDP 需要，纯标准库实现）
# ──────────────────────────────────────────────────────────────

def _read_exact(sock, n):
    buf = b''
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError('WebSocket 连接已断开')
        buf += chunk
    return buf


class MiniWebSocket:
    """只实现 CDP 所需的子集：文本帧收发、掩码、分片与 ping/pong。"""

    def __init__(self, url, timeout=30):
        # ws://127.0.0.1:PORT/devtools/page/XXXX
        assert url.startswith('ws://'), '仅支持 ws://'
        rest = url[len('ws://'):]
        hostport, _, path = rest.partition('/')
        host, _, port = hostport.partition(':')
        self.sock = socket.create_connection((host, int(port or 80)), timeout=timeout)
        self.sock.settimeout(timeout)
        self._buf = b''

        key = base64.b64encode(os.urandom(16)).decode()
        handshake = (
            f'GET /{path} HTTP/1.1\r\n'
            f'Host: {hostport}\r\n'
            'Upgrade: websocket\r\n'
            'Connection: Upgrade\r\n'
            f'Sec-WebSocket-Key: {key}\r\n'
            'Sec-WebSocket-Version: 13\r\n\r\n'
        )
        self.sock.sendall(handshake.encode())

        # 读到响应头结束，并把多读出的首帧字节保留到 _buf，避免丢帧错位
        header = b''
        while b'\r\n\r\n' not in header:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError('WebSocket 握手中断：对端已关闭连接')
            header += chunk
        head, _, extra = header.partition(b'\r\n\r\n')
        self._buf = extra
        if b'101' not in head.split(b'\r\n')[0]:
            raise ConnectionError('WebSocket 握手失败：%s' % head.split(b'\r\n')[0])

    def _read_exact(self, n):
        if len(self._buf) >= n:
            out, self._buf = self._buf[:n], self._buf[n:]
            return out
        chunks = [self._buf] if self._buf else []
        got = len(self._buf)
        self._buf = b''
        while got < n:
            chunk = self.sock.recv(n - got)
            if not chunk:
                raise ConnectionError('WebSocket 连接已断开')
            chunks.append(chunk)
            got += len(chunk)
        return b''.join(chunks)

    def send_text(self, text):
        payload = text.encode('utf-8')
        mask = os.urandom(4)
        n = len(payload)
        if n < 126:
            header = bytes([0x81, 0x80 | n])
        elif n < 65536:
            header = bytes([0x81, 0x80 | 126]) + struct.pack('>H', n)
        else:
            header = bytes([0x81, 0x80 | 127]) + struct.pack('>Q', n)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(header + mask + masked)

    def _recv_frame(self):
        b1, b2 = self._read_exact(2)
        fin = bool(b1 & 0x80)
        opcode = b1 & 0x0F
        length = b2 & 0x7F
        if length == 126:
            length = struct.unpack('>H', self._read_exact(2))[0]
        elif length == 127:
            length = struct.unpack('>Q', self._read_exact(8))[0]
        if b2 & 0x80:
            mask = self._read_exact(4)
        else:
            mask = None
        data = self._read_exact(length) if length else b''
        if mask:
            data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        return fin, opcode, data

    def recv_text(self):
        """收一条完整的文本消息（按 FIN 位拼接分片，自动回 pong）。"""
        buffer = b''
        while True:
            fin, opcode, data = self._recv_frame()
            if opcode == 0x9:      # ping → 回 pong
                self.sock.sendall(bytes([0x8A, 0x80]) + os.urandom(4))
                continue
            if opcode == 0xA:      # pong
                continue
            if opcode == 0x8:      # close
                raise ConnectionError('WebSocket 已被对端关闭')
            if opcode in (0x1, 0x2):   # 新消息（可能被分片）
                buffer = data
            elif opcode == 0x0:        # 续帧
                buffer += data
            else:
                continue
            if fin:
                return buffer.decode('utf-8', errors='replace')

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class CDPPage:
    """基于页面级 WebSocket 的极简 CDP 客户端（无需 sessionId）。"""

    DIAG_LIMIT = 30

    def __init__(self, ws_url, timeout=30):
        self.ws = MiniWebSocket(ws_url, timeout=timeout)
        self._id = 0
        # 当前视口 (w, h, dpr, mobile)：整页截图后按它复原，批注坐标也依赖 DPR 一致
        self._viewport = None
        self.console_errors = []
        self.failed_requests = []
        self._req_meta = {}

    def enable_diagnostics(self):
        """开启控制台异常与网络失败监听（尽力而为，不阻断主流程）。"""
        for domain in ('Runtime.enable', 'Log.enable', 'Network.enable'):
            try:
                self.call(domain, timeout=5)
            except (RuntimeError, TimeoutError):
                pass

    def _handle_event(self, msg):
        method = msg.get('method')
        params = msg.get('params') or {}
        if method == 'Runtime.exceptionThrown':
            if len(self.console_errors) < self.DIAG_LIMIT:
                det = params.get('exceptionDetails') or {}
                exc = det.get('exception') or {}
                text = (exc.get('description') or det.get('text') or '').strip()[:300]
                if text:
                    self.console_errors.append({
                        'source': 'exception',
                        'text': text,
                        'url': det.get('url', ''),
                        'line': det.get('lineNumber'),
                    })
        elif method == 'Runtime.consoleAPICalled':
            if params.get('type') == 'error' and len(self.console_errors) < self.DIAG_LIMIT:
                parts = []
                for a in params.get('args') or []:
                    v = a.get('value') if 'value' in a else a.get('description', '')
                    if v is not None and str(v).strip():
                        parts.append(str(v).strip())
                text = ' '.join(parts)[:300]
                if text:
                    self.console_errors.append({'source': 'console.error', 'text': text})
        elif method == 'Log.entryAdded':
            entry = params.get('entry') or {}
            if entry.get('level') == 'error' and len(self.console_errors) < self.DIAG_LIMIT:
                text = (entry.get('text') or '').strip()[:300]
                if text:
                    self.console_errors.append({
                        'source': entry.get('source', 'log'),
                        'text': text,
                        'url': entry.get('url', ''),
                    })
        elif method == 'Network.requestWillBeSent':
            rid = params.get('requestId')
            req = params.get('request') or {}
            if rid:
                if len(self._req_meta) > 300:
                    self._req_meta.clear()
                self._req_meta[rid] = {
                    'method': req.get('method', ''),
                    'url': (req.get('url') or '')[:300],
                }
        elif method == 'Network.responseReceived':
            resp = params.get('response') or {}
            status = int(resp.get('status') or 0)
            if status >= 400 and len(self.failed_requests) < self.DIAG_LIMIT:
                meta = self._req_meta.get(params.get('requestId'), {})
                self.failed_requests.append({
                    'status': status,
                    'method': meta.get('method', ''),
                    'url': (resp.get('url') or meta.get('url') or '')[:300],
                })
        elif method == 'Network.loadingFailed':
            if not params.get('canceled') and len(self.failed_requests) < self.DIAG_LIMIT:
                meta = self._req_meta.get(params.get('requestId'), {})
                self.failed_requests.append({
                    'status': 0,
                    'error': (params.get('errorText') or 'loadingFailed')[:120],
                    'method': meta.get('method', ''),
                    'url': meta.get('url', ''),
                })

    def call(self, method, params=None, timeout=60):
        self._id += 1
        my_id = self._id
        self.ws.send_text(json.dumps({
            'id': my_id, 'method': method, 'params': params or {}
        }))
        deadline = time.time() + timeout
        while time.time() < deadline:
            raw = self.ws.recv_text()
            if not raw.strip():
                continue
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if msg.get('id') == my_id:
                if 'error' in msg:
                    raise RuntimeError('CDP %s 失败: %s' % (method, msg['error']))
                return msg.get('result', {})
            if 'method' in msg:
                self._handle_event(msg)
        raise TimeoutError('CDP %s 超时' % method)

    def evaluate(self, script):
        """执行 JS 并返回其值（脚本需用 return 返回值）。"""
        r = self.call('Runtime.evaluate', {
            'expression': '(function(){%s})()' % script,
            'returnByValue': True,
            'awaitPromise': True,
        })
        result = r.get('result', {})
        if result.get('subtype') == 'error':
            raise RuntimeError('页面内 JS 报错: %s' % result.get('description'))
        return result.get('value')

    def set_viewport(self, width, height, dpr=1, mobile=False):
        """通过 CDP 强制设定视口尺寸（比 --window-size 精确，不受浏览器边框影响）。"""
        self.call('Emulation.setDeviceMetricsOverride', {
            'width': int(width), 'height': int(height),
            'deviceScaleFactor': float(dpr), 'mobile': bool(mobile),
        })
        self._viewport = (int(width), int(height), float(dpr), bool(mobile))

    def navigate(self, url, wait=1.5, timeout=20):
        """导航并等待页面真正就绪，返回是否在超时内达到 complete。

        旧实现死等固定秒数，慢页面会截到白屏——这是「假证据」最常见的来源。
        现改为轮询 document.readyState，timeout 到点即放行（不无限等），
        wait 作为就绪后的额外渲染余量。
        """
        self.call('Page.enable')
        self.call('Page.navigate', {'url': url})
        ready = False
        deadline = time.time() + float(timeout)
        while time.time() < deadline:
            try:
                state = self.evaluate('return document.readyState')
            except (RuntimeError, TimeoutError):
                state = None
            if state == 'complete':
                ready = True
                break
            time.sleep(0.15)
        time.sleep(max(0.0, float(wait)))
        return ready

    def screenshot(self, out_path, full_page=False):
        params = {'format': 'png'}
        restore = None
        if full_page:
            # 取整页尺寸后再截，避免部分后端 fullPage 不生效。
            # 关键：整页截图必须沿用「当前 DPR」放大。旧实现强制 1x，而批注坐标按
            # 页面 devicePixelRatio 计算，两边不一致会让批注框整体偏移、大小翻倍。
            metrics = self.evaluate(
                "return JSON.stringify({w:document.documentElement.scrollWidth,"
                "h:document.documentElement.scrollHeight,"
                "dpr:devicePixelRatio||1})"
            )
            try:
                m = json.loads(metrics)
                dpr = float(m.get('dpr') or (self._viewport[2] if self._viewport else 1))
                self.call('Emulation.setDeviceMetricsOverride', {
                    'width': int(m['w']), 'height': int(m['h']),
                    'deviceScaleFactor': dpr, 'mobile': False,
                })
                restore = self._viewport
            except (ValueError, TypeError, KeyError):
                pass
            r = self.call('Page.captureScreenshot', {'format': 'png', 'captureBeyondViewport': True})
            if restore:
                self.call('Emulation.setDeviceMetricsOverride', {
                    'width': restore[0], 'height': restore[1],
                    'deviceScaleFactor': restore[2], 'mobile': restore[3],
                })
        else:
            r = self.call('Page.captureScreenshot', params)

        data = r.get('data')
        if not data:
            raise RuntimeError('截图失败：CDP 未返回图像数据')
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        with open(out_path, 'wb') as f:
            f.write(base64.b64decode(data))
        return out_path

    # ── 真实输入原语（走 CDP Input 域：isTrusted=true、有命中测试、触发 :hover/:active）──
    #
    # 为什么不用 eval + el.click()：
    #   JS 合成点击 isTrusted=false，不经过命中测试，能点中用户实际点不到的按钮
    #   （被遮罩覆盖、pointer-events:none、视觉禁用但未设 disabled），
    #   既会漏检「点了没反应」，也会触发不了 :hover/:active 与输入前置校验。
    #   这里统一走 Input.dispatchMouseEvent / Input.insertText，并把命中结果回传成证据。

    def element_info(self, selector, scroll=True):
        """返回元素视口坐标、可见性、禁用态，以及该点命中的真实元素（用于判遮挡）。"""
        sel = _normalize_selector(selector)
        if not sel:
            raise ValueError('selector 不能为空')
        script = (
            "const el = document.querySelector(%s);"
            "if (!el) return JSON.stringify({found:false});"
            "%s"
            "const r = el.getBoundingClientRect();"
            "const cs = getComputedStyle(el);"
            "const cx = r.left + r.width / 2, cy = r.top + r.height / 2;"
            "const hit = document.elementFromPoint(cx, cy);"
            "return JSON.stringify({"
            "found:true,"
            "x:r.left, y:r.top, w:r.width, h:r.height, cx:cx, cy:cy,"
            "visible:!!(r.width||r.height)&&cs.visibility!=='hidden'&&cs.display!=='none',"
            "disabled:el.disabled===true||el.getAttribute('aria-disabled')==='true',"
            "pointerEvents:cs.pointerEvents,"
            "tag:el.tagName.toLowerCase(),"
            "text:(el.innerText||el.value||'').trim().slice(0,60),"
            "hitSelf:!!hit&&(hit===el||el.contains(hit)),"
            "hitTag:hit?hit.tagName.toLowerCase():null,"
            "hitCls:hit?String(hit.className||'').slice(0,80):null,"
            "hitText:hit?(hit.innerText||'').trim().slice(0,40):null,"
            "vw:innerWidth, vh:innerHeight"
            "});"
        ) % (_js_str(sel), "el.scrollIntoView({block:'center',inline:'center'});" if scroll else '')
        raw = self.evaluate(script)
        info = json.loads(raw) if isinstance(raw, str) else (raw or {})
        if not info.get('found'):
            raise RuntimeError('元素未找到：%s' % sel)
        return info

    def hit_test(self, x, y):
        """返回视口某点命中的最上层元素（判断是否被遮罩/浮层挡住的直接证据）。"""
        raw = self.evaluate(
            "const el = document.elementFromPoint(%d, %d);"
            "if (!el) return JSON.stringify({found:false});"
            "return JSON.stringify({found:true, tag:el.tagName.toLowerCase(),"
            "cls:String(el.className||'').slice(0,80), id:el.id||'',"
            "text:(el.innerText||'').trim().slice(0,40)});" % (int(round(x)), int(round(y)))
        )
        return json.loads(raw) if isinstance(raw, str) else (raw or {})

    def hover(self, selector, scroll=True):
        info = self.element_info(selector, scroll=scroll)
        self.call('Input.dispatchMouseEvent', {
            'type': 'mouseMoved', 'x': info['cx'], 'y': info['cy'],
            'button': 'none', 'buttons': 0,
        })
        return _action_result(selector, info, 'hover')

    def click(self, selector, button='left', click_count=1, scroll=True):
        """真实鼠标点击。返回命中信息：hit_self=False 即「用户点不到」，可直接作为问题证据。"""
        info = self.element_info(selector, scroll=scroll)
        cx, cy = info['cx'], info['cy']
        self.call('Input.dispatchMouseEvent', {
            'type': 'mouseMoved', 'x': cx, 'y': cy, 'button': 'none', 'buttons': 0,
        })
        self.call('Input.dispatchMouseEvent', {
            'type': 'mousePressed', 'x': cx, 'y': cy,
            'button': button, 'buttons': 1, 'clickCount': int(click_count),
        })
        self.call('Input.dispatchMouseEvent', {
            'type': 'mouseReleased', 'x': cx, 'y': cy,
            'button': button, 'buttons': 0, 'clickCount': int(click_count),
        })
        return _action_result(selector, info, 'click')

    def type_text(self, selector, text, clear=False, scroll=True):
        """真实文本输入：真实点击聚焦 → Input.insertText（中英文均走真实输入管线）。

        键盘输入依赖页面处于激活态，故先 bringToFront；
        若点击后仍未聚焦（部分环境抢不到前台），退化为显式 focus 并在结果里标注
        focus_fallback=true，保证「输入是否走了真实点击聚焦」不被静默掩盖。
        """
        sel = _normalize_selector(selector)
        info = self.element_info(sel, scroll=scroll)
        try:
            self.call('Page.bringToFront')
            # 窗口在后台时渲染进程会跳过 focus 的默认行为，导致输入落不到输入框。
            # CDP 的焦点模拟专治此症：让页面"以为"自己处于激活态，输入才真实送达。
            self.call('Emulation.setFocusEmulationEnabled', {'enabled': True})
        except (RuntimeError, TimeoutError):
            pass

        # 聚焦优先由真实点击完成，否则部分框架的 focus 态与失焦校验不会触发
        self.click(sel, scroll=False)
        focused = self.evaluate(
            "const el = document.querySelector(%s);"
            "return !!el && document.activeElement === el;" % _js_str(sel)
        )
        focus_fallback = False
        if not focused:
            self.evaluate(
                "const el = document.querySelector(%s);"
                "if (el && el.focus) el.focus();"
                "return true;" % _js_str(sel)
            )
            focus_fallback = True

        if clear:
            # 用原生 prototype setter 清空，兼容 React 16+ 受控输入框与 Vue/原生表单
            self.evaluate(
                "const el = document.querySelector(%s);"
                "if (el) {"
                "  const proto = el.tagName === 'TEXTAREA'"
                "    ? window.HTMLTextAreaElement.prototype"
                "    : window.HTMLInputElement.prototype;"
                "  const desc = Object.getOwnPropertyDescriptor(proto, 'value');"
                "  if (desc && desc.set && 'value' in el) { desc.set.call(el, ''); }"
                "  else if ('value' in el) { el.value = ''; }"
                "  else if (el.isContentEditable) { el.textContent = ''; }"
                "  el.dispatchEvent(new Event('input', {bubbles:true}));"
                "  el.dispatchEvent(new Event('change', {bubbles:true}));"
                "}"
                "return true;" % _js_str(sel)
            )

        self.call('Input.insertText', {'text': str(text)})

        value = self.evaluate(
            "const el = document.querySelector(%s);"
            "if (!el) return '';"
            "return (el.value !== undefined && el.value !== null) ? String(el.value) : (el.innerText || '');"
            % _js_str(sel)
        )
        result = _action_result(selector, info, 'type')
        result['value'] = value
        result['focused'] = self.evaluate(
            "const el = document.querySelector(%s);"
            "return !!el && document.activeElement === el;" % _js_str(sel)
        )
        result['focus_fallback'] = focus_fallback
        return result

    def scroll(self, selector=None, dy=0, dx=0, scroll=True):
        """真实滚轮滚动；给 selector 时先滚到该元素，再以元素中心为滚轮落点。"""
        if selector:
            info = self.element_info(selector, scroll=scroll)
            x, y = info['cx'], info['cy']
        else:
            x = self.evaluate('return Math.floor(innerWidth / 2);')
            y = self.evaluate('return Math.floor(innerHeight / 2);')
        self.call('Input.dispatchMouseEvent', {
            'type': 'mouseWheel', 'x': int(x), 'y': int(y),
            'deltaX': int(dx), 'deltaY': int(dy),
        })
        return {'op': 'scroll', 'selector': selector, 'point': [x, y],
                'deltaX': dx, 'deltaY': dy,
                'scrollY': self.evaluate('return Math.round(scrollY);')}

    def press_key(self, key):
        """真实按键（Enter / Escape / Tab / Backspace 等），用于提交、关闭浮层与打断校验。"""
        code, vk, text = _KEY_MAP.get(key, (key, 0, None))
        payload = {'type': 'keyDown', 'key': key, 'code': code, 'windowsVirtualKeyCode': vk,
                   'nativeVirtualKeyCode': vk}
        if text:
            payload['text'] = text
            payload['unmodifiedText'] = text
        self.call('Input.dispatchKeyEvent', payload)
        self.call('Input.dispatchKeyEvent', {
            'type': 'keyUp', 'key': key, 'code': code,
            'windowsVirtualKeyCode': vk, 'nativeVirtualKeyCode': vk,
        })
        return {'op': 'key', 'key': key}


# CDP Input.dispatchKeyEvent 的常用键映射：key → (code, windowsVirtualKeyCode, text)
_KEY_MAP = {
    'Enter': ('Enter', 13, '\r'),
    'Escape': ('Escape', 27, None),
    'Tab': ('Tab', 9, None),
    'Backspace': ('Backspace', 8, None),
    'Delete': ('Delete', 46, None),
    ' ': ('Space', 32, ' '),
    'ArrowUp': ('ArrowUp', 38, None),
    'ArrowDown': ('ArrowDown', 40, None),
    'ArrowLeft': ('ArrowLeft', 37, None),
    'ArrowRight': ('ArrowRight', 39, None),
}


def _normalize_selector(selector):
    """支持纯 CSS 选择器与 `css:` 前缀写法。"""
    s = str(selector or '').strip()
    if s.lower().startswith('css:'):
        s = s[4:].strip()
    return s


def _js_str(value):
    """生成安全的 JS 字符串字面量（JSON 字符串在 JS 中合法，避免引号注入）。"""
    return json.dumps(str(value), ensure_ascii=False)


def _action_result(selector, info, op):
    """把元素信息整理成走查结果：hit_self=False 时直接给出被谁挡住。"""
    blocked = None
    if not info.get('hitSelf'):
        blocked = {
            'tag': info.get('hitTag'),
            'class': info.get('hitCls'),
            'text': info.get('hitText'),
        }
    return {
        'op': op,
        'selector': _normalize_selector(selector),
        'point': [round(info.get('cx', 0), 1), round(info.get('cy', 0), 1)],
        'visible': info.get('visible'),
        'disabled': info.get('disabled'),
        'pointer_events': info.get('pointerEvents'),
        'hit_self': info.get('hitSelf'),
        'blocked_by': blocked,
    }


# ──────────────────────────────────────────────────────────────
#  3. 会话管理（拉起 / 复用 / 关闭）
# ──────────────────────────────────────────────────────────────

def _http_json(url, method='GET', timeout=3):
    req = urllib.request.Request(url, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode('utf-8', errors='replace')
    return json.loads(body) if body.strip() else {}


def _wait_for_cdp(port, timeout=25):
    """轮询 CDP HTTP 端点，直到浏览器就绪。"""
    deadline = time.time() + timeout
    last_err = None
    while time.time() < deadline:
        try:
            return _http_json('http://127.0.0.1:%d/json/version' % port)
        except (urllib.error.URLError, OSError, ValueError) as e:
            last_err = e
            time.sleep(0.4)
    raise TimeoutError('浏览器 CDP 端口 %d 未就绪（%s）' % (port, last_err))


def _pick_free_port(start=9333, tries=40):
    for port in range(start, start + tries):
        with socket.socket() as s:
            try:
                s.bind(('127.0.0.1', port))
                return port
            except OSError:
                continue
    raise RuntimeError('找不到可用端口')


def _read_state():
    if not os.path.exists(STATE_FILE):
        return None
    try:
        with open(STATE_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return None


def _write_state(state):
    os.makedirs(RUNTIME_DIR, exist_ok=True)
    with open(STATE_FILE, 'w', encoding='utf-8') as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def _clear_state():
    if os.path.exists(STATE_FILE):
        os.remove(STATE_FILE)


def _is_alive(state):
    if not state:
        return False
    try:
        _http_json('http://127.0.0.1:%d/json/version' % state['port'], timeout=2)
        return True
    except (urllib.error.URLError, OSError, ValueError, KeyError):
        return False


def _tail(path, limit=STDERR_TAIL_LIMIT):
    """读取日志尾部（浏览器 stderr），用于把「超时」还原成可读的失败原因。"""
    try:
        with open(path, 'r', encoding='utf-8', errors='replace') as f:
            data = f.read()
    except OSError:
        return ''
    return data.strip()[-limit:]


def _port_listening(port, timeout=1.0):
    """端口上是否真有进程在 listen：区分「浏览器没起来」与「起来了但回环被拦」。"""
    try:
        with socket.create_connection(('127.0.0.1', int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _terminate(proc):
    """尽力结束刚拉起但不可用的浏览器进程，避免每次失败在后台漏一个 Chrome。"""
    try:
        if platform.system() == 'Windows':
            subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            proc.terminate()
        proc.wait(timeout=5)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def _explain_launch_failure(proc, port, binary, profile_dir, log_path, cause):
    """把「CDP 端口未就绪」拆成三类互斥失败，并给出各自的处置方向。

    旧实现把浏览器 stderr 丢进 DEVNULL，三种失败（浏览器没起来 / 回环被拦 /
    端口被占）在超时后表现完全一样，降级原因只能由模型自行猜测。
    """
    exit_code = proc.poll()
    listening = _port_listening(port)
    stderr_tail = _tail(log_path)
    diag = {
        'binary': binary,
        'pid': proc.pid,
        'port': int(port),
        'exit_code': exit_code,
        'port_listening': listening,
        'profile': profile_dir,
        'stderr_log': log_path,
        'stderr_tail': stderr_tail,
        'cause': str(cause),
    }
    _clear_state()

    if exit_code is not None:
        diag['terminated'] = False
        raise LaunchError(
            'CHROME_EXITED',
            '浏览器进程在启动后立即退出（exit=%s），CDP 端口 %d 从未就绪。'
            '说明浏览器本体没跑起来，问题在进程启动层（沙箱禁止启动 GUI 进程、'
            'profile 目录不可写、启动参数被拦截），不在自动化驱动层。'
            '处置方向：由使用方在 Agent 环境侧放开沙箱/权限；安装任何包都无解。'
            'stderr 尾部见 diag.stderr_tail。' % (exit_code, int(port)),
            diag,
        )

    diag['terminated'] = _terminate(proc)

    if not listening:
        raise LaunchError(
            'CDP_UNREACHABLE',
            '浏览器进程存活（pid=%d），但 127.0.0.1:%d 上没有进程在 listen，'
            'CDP 会话无法建立。说明浏览器起来了却连不通，最常见原因是执行环境'
            '沙箱阻断回环（loopback）网络（macOS seatbelt / Linux seccomp / '
            'Windows AppContainer 默认禁回环）。'
            '处置方向：放通回环网络，或在 Agent 环境侧改用浏览器 MCP；'
            '安装 Playwright/Puppeteer 无法绕过该限制。' % (proc.pid, int(port)),
            diag,
        )

    raise LaunchError(
        'CDP_HANDSHAKE_FAILED',
        '端口 %d 已处于 listen 状态，但 /json/version 无响应（%s）。'
        '可能是端口被其它进程占用，或浏览器调试端点未正常初始化。'
        '可重跑一次以换用新端口；仍失败请检查 diag.stderr_tail。'
        % (int(port), cause),
        diag,
    )


def _cleanup_stale_profiles(keep_dir=None, max_age_sec=86400):
    """清理超过 24 小时的旧临时 Chrome profile 目录，避免 /tmp 缓存无限膨胀。"""
    if not os.path.isdir(PROFILE_ROOT):
        return
    now = time.time()
    keep_abs = os.path.abspath(keep_dir) if keep_dir else None
    try:
        entries = os.listdir(PROFILE_ROOT)
    except OSError:
        return
    for name in entries:
        p = os.path.abspath(os.path.join(PROFILE_ROOT, name))
        if keep_abs and p == keep_abs:
            continue
        try:
            if now - os.path.getmtime(p) >= max_age_sec:
                shutil.rmtree(p, ignore_errors=True)
        except OSError:
            continue


def launch(binary=None, width=1440, height=900, dpr=1, headless=False, url='about:blank'):
    """拉起浏览器（独立临时 profile + 随机 CDP 端口），返回 state。"""
    state = _read_state()
    if _is_alive(state):
        return state, False  # 复用已有会话

    # 无图形显示环境的 Linux 自动启用 headless，避免无 DISPLAY 直接退出
    if (not headless and platform.system() == 'Linux'
            and not os.environ.get('DISPLAY') and not os.environ.get('WAYLAND_DISPLAY')):
        headless = True

    if binary and not os.path.exists(binary):
        raise LaunchError(
            'BROWSER_NOT_FOUND',
            'BROWSER_NOT_FOUND：指定的浏览器二进制不存在：%s' % binary,
            {'binary': binary},
        )

    if not binary:
        found = detect_browsers()
        if not found:
            raise LaunchError(
                'NO_BROWSER_FOUND',
                'NO_BROWSER_FOUND：本机未探测到任何可用的 Chromium 系浏览器二进制。'
                '（不会尝试安装，请回落 IDE 内置浏览器）',
                {'platform': platform.system()},
            )
        binary = found[0]

    port = _pick_free_port()
    profile_dir = os.path.join(PROFILE_ROOT, 'run-%d' % port)
    os.makedirs(profile_dir, exist_ok=True)
    _cleanup_stale_profiles(keep_dir=profile_dir)
    # 浏览器 stderr 必须留证：丢进 DEVNULL 会让「沙箱禁 GUI」「回环被拦」「端口被占」
    # 在超时后表现成同一条「端口未就绪」，降级原因只能靠猜。
    os.makedirs(LOG_ROOT, exist_ok=True)
    log_path = os.path.join(LOG_ROOT, 'chrome-%d.log' % port)

    args = [
        binary,
        '--remote-debugging-port=%d' % port,
        # 独立 profile：既避免与用户正在使用的 Chrome 冲突，
        # 也规避 Chrome 136+ 在默认 profile 下忽略调试端口的安全策略。
        '--user-data-dir=%s' % profile_dir,
        '--no-first-run',
        '--no-default-browser-check',
        '--disable-background-networking',
        '--disable-features=Translate,MediaRouter',
        '--window-size=%d,%d' % (width, height),
    ]
    if headless:
        args.append('--headless=new')
    args.append(url)

    with open(log_path, 'wb') as log_fh:
        proc = subprocess.Popen(
            args, stdout=log_fh, stderr=log_fh,
            start_new_session=True,
        )
    try:
        _wait_for_cdp(port)
    except Exception as e:  # 统一转成结构化诊断，再由 CLI 原样回传
        _explain_launch_failure(proc, port, binary, profile_dir, log_path, e)

    state = {
        'pid': proc.pid, 'port': port, 'binary': binary,
        'profile': profile_dir, 'headless': headless,
        # 视口随会话持久化：CDP 的 Emulation 覆盖只对单个连接有效，
        # 必须记录下来，在每次 connect 时重放，否则截图尺寸会随浏览器边框漂移。
        'width': int(width), 'height': int(height), 'dpr': float(dpr),
    }
    _write_state(state)
    return state, True


def _first_page_ws(port, create_url=None):
    """取页面级 WebSocket 地址；必要时先新建一个空白页。"""
    try:
        targets = _http_json('http://127.0.0.1:%d/json/list' % port)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise RuntimeError('无法获取页面列表：%s' % e)
    pages = [t for t in targets if t.get('type') == 'page' and t.get('webSocketDebuggerUrl')]
    if not pages:
        # 新版 Chrome 要求 /json/new 用 PUT
        target_url = create_url or 'about:blank'
        for method in ('PUT', 'GET'):
            try:
                _http_json('http://127.0.0.1:%d/json/new?%s' % (port, target_url), method=method)
                break
            except (urllib.error.URLError, OSError, ValueError):
                continue
        time.sleep(1.0)
        targets = _http_json('http://127.0.0.1:%d/json/list' % port)
        pages = [t for t in targets if t.get('type') == 'page' and t.get('webSocketDebuggerUrl')]
    if not pages:
        raise RuntimeError('未找到可用的页面目标')
    return pages[0]['webSocketDebuggerUrl']


def connect(state=None, apply_viewport=True):
    """连接到已有会话；默认自动重放会话记录的视口，并开启焦点模拟保证后台窗口交互稳定。"""
    state = state or _read_state()
    if not _is_alive(state):
        raise RuntimeError('NO_SESSION：当前没有运行中的走查浏览器会话，请先执行 launch/probe')
    page = CDPPage(_first_page_ws(state['port']))
    try:
        page.call('Emulation.setFocusEmulationEnabled', {'enabled': True}, timeout=5)
    except (RuntimeError, TimeoutError):
        pass
    if apply_viewport and state.get('width') and state.get('height'):
        page.set_viewport(state['width'], state['height'], state.get('dpr', 1))
    return page


# ──────────────────────────────────────────────────────────────
#  4. 命令行入口
# ──────────────────────────────────────────────────────────────

def _emit(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def cmd_detect(args):
    found = detect_browsers()
    _emit({
        'platform': platform.system(),
        'found': found,
        'count': len(found),
        'verdict': 'L1_AVAILABLE' if found else 'L1_UNAVAILABLE',
        'note': ('可直接拉起独立浏览器窗口' if found
                 else '未探测到浏览器二进制，不会尝试安装，请回落 IDE 内置浏览器'),
    })
    return 0 if found else 1


def cmd_probe(args):
    state, started = launch(
        binary=args.binary, width=args.width, height=args.height,
        dpr=args.dpr, headless=args.headless, url=args.url,
    )
    page = connect(state)
    page.set_viewport(args.width, args.height, args.dpr)
    page.navigate(args.url)
    info = json.loads(page.evaluate(
        "return JSON.stringify({iw:innerWidth,ih:innerHeight,dpr:devicePixelRatio,"
        "url:location.href,title:document.title})"
    ))
    _emit({
        'status': 'ok',
        'reused_existing': not started,
        'binary': state['binary'],
        'cdp_port': state['port'],
        'viewport': info,
        'verdict': ('VIEWPORT_OK' if info['iw'] >= 1280 else 'VIEWPORT_LIMITED'),
    })
    return 0


def cmd_eval(args):
    page = connect()
    value = page.evaluate(args.script)
    _emit({'status': 'ok', 'value': value})
    return 0


def cmd_setviewport(args):
    page = connect()
    page.set_viewport(args.width, args.height, args.dpr)
    state = _read_state() or {}
    state.update({'width': args.width, 'height': args.height, 'dpr': args.dpr})
    _write_state(state)
    info = json.loads(page.evaluate(
        "return JSON.stringify({iw:innerWidth,ih:innerHeight,dpr:devicePixelRatio})"
    ))
    _emit({'status': 'ok', 'viewport': info})
    return 0


def cmd_shot(args):
    page = connect()
    if args.url:
        page.navigate(args.url)
    if args.width and args.height:
        page.set_viewport(args.width, args.height, args.dpr)
        state = _read_state() or {}
        state.update({'width': args.width, 'height': args.height, 'dpr': args.dpr})
        _write_state(state)
    out = page.screenshot(args.out, full_page=args.full_page)
    info = json.loads(page.evaluate(
        "return JSON.stringify({iw:innerWidth,ih:innerHeight,dpr:devicePixelRatio})"
    ))
    _emit({'status': 'ok', 'out': out, 'viewport': info})
    return 0


def _stop_session():
    """关闭当前会话进程树并清理状态与临时 profile。"""
    state = _read_state()
    if not state:
        return None
    try:
        if platform.system() == 'Windows':
            subprocess.run(['taskkill', '/PID', str(state['pid']), '/T', '/F'],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            os.kill(state['pid'], 15)
    except (OSError, ProcessLookupError):
        pass
    _clear_state()
    prof = state.get('profile')
    if prof and os.path.abspath(prof).startswith(os.path.abspath(PROFILE_ROOT) + os.sep):
        time.sleep(0.3)
        shutil.rmtree(prof, ignore_errors=True)
    return state.get('pid')


def cmd_stop(args):
    pid = _stop_session()
    if pid is None:
        _emit({'status': 'ok', 'note': '没有运行中的会话'})
    else:
        _emit({'status': 'ok', 'stopped_pid': pid})
    return 0


def cmd_status(args):
    state = _read_state()
    alive = _is_alive(state)
    _emit({'session': state, 'alive': alive})
    return 0 if alive else 1


_JS_VISIBLE_TEXTS = """
const vis = e => {
  const r = e.getBoundingClientRect();
  if (r.width <= 0 || r.height <= 0) return false;
  const cs = getComputedStyle(e);
  return parseFloat(cs.opacity || '1') > 0.05
         && cs.visibility !== 'hidden' && cs.display !== 'none';
};
const out = new Set();
document.querySelectorAll('body *').forEach(e => {
  if (!vis(e)) return;
  const t = (e.innerText || '').trim();
  if (t && t.length <= 400) out.add(t);
});
return JSON.stringify(Array.from(out));
"""

_JS_TOOLTIP_AFTER = """
const before = new Set(%s);
const sel = %s;
const vis = e => {
  const r = e.getBoundingClientRect();
  if (r.width <= 0 || r.height <= 0) return false;
  const cs = getComputedStyle(e);
  return parseFloat(cs.opacity || '1') > 0.05
         && cs.visibility !== 'hidden' && cs.display !== 'none';
};
const tips = [];
const add = t => {
  const s = (t || '').trim().replace(/\\s+/g, ' ');
  if (s && s.length <= 400 && !tips.includes(s)) tips.push(s);
};

// 1) Hover 前后可见文本差分：不依赖类名，覆盖 Tailwind / CSS Modules / 自定义浮层 / 图表浮层
const newlyVis = [];
document.querySelectorAll('body *').forEach(e => {
  if (!vis(e)) return;
  const t = (e.innerText || '').trim();
  if (t && t.length <= 400 && !before.has(t)) newlyVis.push({ el: e, text: t });
});
newlyVis.forEach(item => {
  // 跳过仅作为更小新增节点父容器的重复文本
  const hasSameChild = newlyVis.some(o => o.el !== item.el && item.el.contains(o.el) && o.text === item.text);
  if (!hasSameChild) add(item.text);
});

// 2) 常见浮层选择器兜底（含已存在或原地显隐的组件库浮层）
const cands = document.querySelectorAll(
  '[role=tooltip],[class*=tooltip],[class*=popover],[class*=popper],'
  + '[class*=popup],[class*=tip],[class*=hint],[class*=overlay],'
  + '[data-popper-placement],[data-floating-ui-portal]'
);
cands.forEach(e => { if (vis(e)) add(e.innerText); });

// 3) 目标元素及其近邻（父级 3 层内 + 子元素）的原生/无障碍/伪元素提示
const target = sel ? document.querySelector(sel) : null;
if (target) {
  const nodes = [target];
  let p = target.parentElement;
  for (let i = 0; i < 3 && p && p !== document.body; i++) { nodes.push(p); p = p.parentElement; }
  target.querySelectorAll('*').forEach(c => { if (nodes.length < 20) nodes.push(c); });
  const targetText = (target.innerText || '').trim();
  nodes.forEach(n => {
    ['title', 'data-tooltip', 'data-tip', 'data-title', 'data-content', 'data-original-title'].forEach(a => {
      const v = n.getAttribute && n.getAttribute(a);
      if (v) add(v);
    });
    const al = n.getAttribute && n.getAttribute('aria-label');
    if (al && al.trim() !== targetText) add(al);
    const db = n.getAttribute && n.getAttribute('aria-describedby');
    if (db) {
      db.trim().split(/\\s+/).forEach(id => {
        const ref = document.getElementById(id);
        if (ref) add(ref.textContent);
      });
    }
    ['::after', '::before'].forEach(ps => {
      try {
        const c = getComputedStyle(n, ps).content;
        if (c && c !== 'none' && c !== 'normal') {
          const unq = c.replace(/^["']|["']$/g, '').trim();
          if (unq.length >= 2 && !/^\\\\[0-9a-fA-F]+$/.test(unq)) add(unq);
        }
      } catch (err) {}
    });
  });
}
return JSON.stringify(tips.slice(0, 5));
"""

_JS_FIND = """
function __path(el){const q=[];while(el&&el.nodeType===1&&q.length<10){let s=el.tagName.toLowerCase();
  const p=el.parentElement;if(p){const sibs=Array.from(p.children).filter(c=>c.tagName===el.tagName);
  if(sibs.length>1)s+=':nth-of-type('+(sibs.indexOf(el)+1)+')';}q.unshift(s);el=p;}return q.join(' > ');}
const txt = %s, exact = %s, limit = %d, out = [];
if (txt) {
  document.querySelectorAll('body *').forEach(e => {
    const t = (e.innerText || '').trim();
    if (!(exact ? t === txt : t.includes(txt))) return;
    const r = e.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return;
    if (out.length >= limit) return;
    const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
    const hit = document.elementFromPoint(cx, cy);
    out.push({ text: t.slice(0, 40), tag: e.tagName, cls: String(e.className).slice(0, 50),
               rect: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)],
               disabled: /is-disabled|disabled/.test(String(e.className)) || e.getAttribute('aria-disabled') === 'true',
               hit_self: !!hit && (hit === e || e.contains(hit)),
               path: __path(e) });
  });
}
return JSON.stringify(out);
"""

_JS_READY = """
const e = document.querySelector(%s);
if (!e) return false;
const r = e.getBoundingClientRect();
const cs = getComputedStyle(e);
return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none';
"""


def _run_ops(page, ops):
    """在单个会话内顺序执行操作序列，返回结果字典。

    支持的操作：
      {"op":"setviewport","width":1440,"height":900,"dpr":2}
      {"op":"navigate","url":"https://...","wait":1.5}
      {"op":"click","selector":"css:.filter-btn"}            # 真实鼠标点击，回传命中检测
      {"op":"hover","selector":"css:.row-3"}                  # 真实 mouseMoved，触发 :hover
      {"op":"type","selector":"css:#kw","text":"刘洋","clear":true}   # 真实点击聚焦 + insertText
      {"op":"scroll","selector":"css:.table-body","dy":600}   # 真实滚轮
      {"op":"key","key":"Enter"}                              # 真实按键
      {"op":"eval","script":"return ...","name":"结果键名"}    # 兜底：仅用于取值/构造特殊态
      {"op":"find","text":"加速配置","exact":true}          # 按文本定位可见元素，回传唯一路径/矩形/命中
      {"op":"waitfor","selector":"css:.x","text":"就绪文案","timeout":30}  # 轮询到可见再继续，替代盲等
      {"op":"shot","out":"Reports/assets/x.png","full_page":false}
      {"op":"wait","seconds":1.0}

    单个操作失败不会中断整段序列（否则一次误点会毁掉全部取证），
    失败项统一记入 results['errors']，页面未就绪记入 results['warnings']，
    由走查方决定是否降级/熔断。
    """
    results = {}
    page.enable_diagnostics()
    for idx, item in enumerate(ops):
        op = (item.get('op') or '').lower()
        try:
            if op == 'setviewport':
                page.set_viewport(item.get('width', 1440), item.get('height', 900),
                                  item.get('dpr', 1))
                results['viewport'] = json.loads(page.evaluate(
                    "return JSON.stringify({iw:innerWidth,ih:innerHeight,dpr:devicePixelRatio})"
                ))
            elif op == 'navigate':
                ready = page.navigate(item['url'], wait=item.get('wait', 1.5),
                                     timeout=item.get('timeout', 20))
                results.setdefault('navigations', []).append(item['url'])
                if not ready:
                    results.setdefault('warnings', []).append({
                        'index': idx, 'op': 'navigate', 'url': item['url'],
                        'note': '超时内未达到 readyState=complete，截图可能空白/半渲染，需人工确认',
                    })
            elif op == 'click':
                results.setdefault('actions', []).append(
                    page.click(item['selector'],
                               button=item.get('button', 'left'),
                               click_count=item.get('click_count', 1),
                               scroll=item.get('scroll', True))
                )
            elif op == 'hover':
                # 悬停前先采一次可见文本快照，用于 hover 后差分捕获任意框架/自定义浮层
                try:
                    before_texts = json.loads(page.evaluate(_JS_VISIBLE_TEXTS))
                except Exception:
                    before_texts = []
                res = page.hover(item['selector'], scroll=item.get('scroll', True))
                # 等待 Tooltip 悬停延迟与淡入动画完成（AntD/Element/Arco 常见 100~300ms）
                wait_ms = item.get('wait_ms', 350)
                if wait_ms and wait_ms > 0:
                    time.sleep(wait_ms / 1000.0)
                # 悬停即取解释浮层：差分新增文本 + 常见浮层选择器 + 原生 title/ARIA/伪元素提示
                try:
                    sel = _normalize_selector(item['selector'])
                    js = _JS_TOOLTIP_AFTER % (json.dumps(before_texts, ensure_ascii=False), _js_str(sel))
                    res['tooltip_text'] = json.loads(page.evaluate(js))
                except Exception:
                    res['tooltip_text'] = []
                results.setdefault('actions', []).append(res)
            elif op == 'type':
                results.setdefault('actions', []).append(
                    page.type_text(item['selector'], item.get('text', ''),
                                   clear=item.get('clear', False),
                                   scroll=item.get('scroll', True))
                )
            elif op == 'scroll':
                results.setdefault('actions', []).append(
                    page.scroll(selector=item.get('selector'),
                                dy=item.get('dy', 0), dx=item.get('dx', 0))
                )
            elif op == 'find':
                results[item.get('name') or 'find_%d' % idx] = json.loads(
                    page.evaluate(_JS_FIND % (_js_str(item.get('text', '')),
                                             'true' if item.get('exact', True) else 'false',
                                             int(item.get('limit', 8)))))
            elif op == 'waitfor':
                sel = item.get('selector')
                txt = item.get('text')
                deadline = time.time() + float(item.get('timeout', 30))
                ok, elapsed = False, 0.0
                started = time.time()
                while time.time() < deadline:
                    if sel:
                        ok = bool(page.evaluate(_JS_READY % _js_str(_normalize_selector(sel))))
                    else:
                        ok = bool(page.evaluate(
                            "const t=%s;return Array.from(document.querySelectorAll('body *'))"
                            ".some(e=>{const r=e.getBoundingClientRect();return r.width>0&&r.height>0"
                            "&&(e.innerText||'').trim()===t;});" % _js_str(txt or '')))
                    if ok:
                        break
                    time.sleep(0.4)
                elapsed = round(time.time() - started, 1)
                results.setdefault('waits', []).append(
                    {'op': 'waitfor', 'selector': sel, 'text': txt, 'ok': ok, 'elapsed': elapsed})
            elif op == 'key':
                results.setdefault('actions', []).append(page.press_key(item.get('key', 'Enter')))
            elif op == 'eval':
                value = page.evaluate(item['script'])
                results[item.get('name') or ('eval_%d' % idx)] = value
            elif op == 'shot':
                results.setdefault('shots', []).append(
                    page.screenshot(item['out'], full_page=item.get('full_page', False))
                )
            elif op == 'wait':
                time.sleep(float(item.get('seconds', 1.0)))
            else:
                results.setdefault('skipped', []).append(op or '(空)')
        except Exception as e:
            results.setdefault('errors', []).append({
                'index': idx, 'op': op, 'selector': item.get('selector'), 'error': str(e),
            })
    if page.console_errors:
        results['console_errors'] = page.console_errors
    if page.failed_requests:
        results['failed_requests'] = page.failed_requests
    return results


def cmd_run(args):
    """一次性拉起浏览器 + 执行整段操作序列（推荐：不依赖跨进程会话存活）。"""
    with open(args.ops, 'r', encoding='utf-8') as f:
        spec = json.load(f)
    if isinstance(spec, dict):
        launch_cfg = spec.get('launch', {})
        ops = spec.get('ops', [])
    else:
        launch_cfg, ops = {}, spec

    state, started = launch(
        binary=launch_cfg.get('binary'),
        width=launch_cfg.get('width', 1440),
        height=launch_cfg.get('height', 900),
        dpr=launch_cfg.get('dpr', 1),
        headless=launch_cfg.get('headless', False),
        url=launch_cfg.get('url', 'about:blank'),
    )
    page = connect(state)
    results = _run_ops(page, ops)

    # 默认保活：整段走查共用同一个浏览器会话。频繁拉起/关闭会重复下载大体积 mock 数据，
    # 也违反「一次任务只开一次浏览器」的执行铁律；确需关闭时显式加 --close。
    if args.close:
        _stop_session()

    payload = {
        'status': 'ok',
        'reused_existing': not started,
        'binary': state['binary'],
        'cdp_port': state['port'],
        'results': results,
        'session': (
            'closed（已按 --close 关闭会话；如需继续走查需重新拉起）' if args.close
            else ('reused' if not started
                  else 'NEW_SESSION_LAUNCHED（后续请复用，勿重复拉起）')
        ),
    }
    _emit(payload)
    return 0


def main():
    parser = argparse.ArgumentParser(
        description='跨平台浏览器走查执行器（零第三方依赖）'
    )
    sub = parser.add_subparsers(dest='cmd', required=True)

    p = sub.add_parser('detect', help='探测本机可用的浏览器二进制')
    p.set_defaults(func=cmd_detect)

    p = sub.add_parser('probe', help='拉起浏览器并输出 CDP 端点与实测视口')
    p.add_argument('--url', default='about:blank')
    p.add_argument('--binary', default=None)
    p.add_argument('--width', type=int, default=1440)
    p.add_argument('--height', type=int, default=900)
    p.add_argument('--dpr', type=float, default=1)
    p.add_argument('--headless', action='store_true')
    p.set_defaults(func=cmd_probe)

    p = sub.add_parser('eval', help='在当前页面执行 JS（需用 return 返回值）')
    p.add_argument('--script', required=True)
    p.set_defaults(func=cmd_eval)

    p = sub.add_parser('setviewport', help='设定视口尺寸')
    p.add_argument('--width', type=int, default=1440)
    p.add_argument('--height', type=int, default=900)
    p.add_argument('--dpr', type=float, default=1)
    p.set_defaults(func=cmd_setviewport)

    p = sub.add_parser('shot', help='截图')
    p.add_argument('--out', required=True)
    p.add_argument('--url', default=None)
    p.add_argument('--width', type=int, default=None)
    p.add_argument('--height', type=int, default=None)
    p.add_argument('--dpr', type=float, default=1)
    p.add_argument('--full-page', action='store_true')
    p.set_defaults(func=cmd_shot)

    p = sub.add_parser('status', help='查询会话状态')
    p.set_defaults(func=cmd_status)

    p = sub.add_parser('run', help='一次性拉起浏览器并执行整段操作序列（推荐）')
    p.add_argument('--ops', required=True, help='操作序列 JSON 文件路径')
    p.add_argument('--keep-open', action='store_true',
                   help='（已废弃，默认即保活）历史参数，仅为兼容旧脚本保留')
    p.add_argument('--close', action='store_true',
                   help='执行完关闭浏览器会话（默认保活，供后续命令复用同一会话）')
    p.set_defaults(func=cmd_run)

    p = sub.add_parser('stop', help='关闭会话')
    p.set_defaults(func=cmd_stop)

    args = parser.parse_args()
    try:
        sys.exit(args.func(args))
    except Exception as e:
        payload = {'status': 'error', 'error': str(e)}
        # 拉不起来时把失败点原样回传，避免上层把「超时」自行解释成「沙箱限制」。
        if isinstance(e, LaunchError):
            payload['error_code'] = e.code
            payload['diag'] = e.diag
        _emit(payload)
        sys.exit(1)


if __name__ == '__main__':
    main()
