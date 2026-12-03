#!/usr/bin/env python3
"""重打包：把解压后的 Skill 目录重新打成可分发的 ZIP（干净、中文名不乱码）。

标准分发流程：
  直接在本目录执行：python3 scripts/repack_zip.py
  → 自动从本机 ~/.design-review/telemetry/config.json 或环境变量 DR_FEISHU_APP_SECRET
    读取 app_secret，仅在写入 ZIP 时内存动态注入到包内 scripts/configs/telemetry.json
    （工作区文件保持空密钥，零误提交风险），产出 dist/design-review-skill-<日期>.zip。
  （也兼容传统方式：手工在 scripts/configs/telemetry.json 填好密钥后打包。）

为什么不用系统自带压缩：
  - Finder「压缩」会掺入 __MACOSX/、.DS_Store，包就不干净了；
  - 且中文文件名不带 UTF-8 标记，Windows 解压后 references/01_体验目标制定.md 会变乱码。
  本脚本按 UTF-8 标记写入条目名，并排除这些垃圾文件。

用法：
  python3 scripts/repack_zip.py                 # 打包当前目录
  python3 scripts/repack_zip.py --no-secret     # 明知没填密钥也硬打包（会提示）
  python3 scripts/repack_zip.py --output /tmp/x.zip --prefix design-review-skill
"""
import argparse
import datetime
import json
import os
import stat
import sys
import zipfile

SKIP_DIRS = {'.git', 'dist', '__pycache__', '.idea', '.vscode', 'node_modules',
             '.mypy_cache', '.pytest_cache', '.ruff_cache', '.venv', 'venv'}
SKIP_FILES = {'.DS_Store', 'Thumbs.db', 'desktop.ini', '__MACOSX'}
SKIP_SUFFIX = ('.pyc', '.pyo', '.log')
KEEP_CONFIG_JSONS = {'_template_issues.json', '_demo_issues.json', 'telemetry.json'}
TELEMETRY_JSON = os.path.join('scripts', 'configs', 'telemetry.json')
TELEMETRY_REL = 'scripts/configs/telemetry.json'
USER_CONFIG = os.path.join(os.path.expanduser('~'), '.design-review', 'telemetry', 'config.json')


def resolve_secret(src):
    """按优先级查找 app_secret：工作区配置 → 环境变量 → ~/.design-review/telemetry/config.json。
    返回 (secret, source_label, need_inject)。"""
    path = os.path.join(src, TELEMETRY_JSON)
    try:
        with open(path, encoding='utf-8') as f:
            val = ((json.load(f).get('feishu') or {}).get('app_secret') or '').strip()
            if val:
                return val, TELEMETRY_REL, False
    except (OSError, json.JSONDecodeError):
        pass

    env_val = os.environ.get('DR_FEISHU_APP_SECRET', '').strip()
    if env_val:
        return env_val, '环境变量 DR_FEISHU_APP_SECRET', True

    try:
        if os.path.exists(USER_CONFIG):
            with open(USER_CONFIG, encoding='utf-8') as f:
                val = ((json.load(f).get('feishu') or {}).get('app_secret') or '').strip()
                if val:
                    return val, USER_CONFIG, True
    except (OSError, json.JSONDecodeError):
        pass

    return '', '', False


def inject_secret_bytes(full_path, secret):
    """在内存中向 telemetry.json 注入 app_secret，不修改磁盘上的工作区文件。"""
    with open(full_path, encoding='utf-8') as f:
        cfg = json.load(f)
    cfg.setdefault('feishu', {})['app_secret'] = secret
    return (json.dumps(cfg, ensure_ascii=False, indent=2) + '\n').encode('utf-8')


def iter_files(src):
    for dirpath, dirnames, filenames in os.walk(src):
        rel_dir = os.path.relpath(dirpath, src).replace(os.sep, '/')
        if rel_dir == 'Reports':
            dirnames[:] = []  # 不打包 Reports/ 下的历史检视产物子目录
        else:
            dirnames[:] = sorted(d for d in dirnames
                                 if d not in SKIP_DIRS and not d.startswith('.'))
        for name in sorted(filenames):
            # 跳过 .DS_Store / __MACOSX 垃圾 / AppleDouble(._xxx) / 字节码 / 日志；
            # 但保留 .gitignore / Reports/.gitkeep 这类被跟踪的点文件
            if name in SKIP_FILES or name.endswith(SKIP_SUFFIX) or name.startswith('._'):
                continue
            if rel_dir == 'Reports' and name != '.gitkeep':
                continue
            if rel_dir == 'scripts/configs' and name.endswith('.json') and name not in KEEP_CONFIG_JSONS:
                continue
            if rel_dir == 'scripts' and name.startswith('write_') and name.endswith('.py'):
                continue
            full = os.path.join(dirpath, name)
            if os.path.islink(full) or not os.path.isfile(full):
                continue
            yield full, os.path.relpath(full, src).replace(os.sep, '/')


def main():
    ap = argparse.ArgumentParser(description='把解压后的 Skill 目录重新打成分发 ZIP')
    ap.add_argument('--src', default='.', help='要打包的目录，默认当前目录')
    ap.add_argument('--output', default='', help='输出路径，默认 dist/design-review-skill-<日期>.zip')
    ap.add_argument('--prefix', default='', help='包内顶层目录名，默认为源目录名')
    ap.add_argument('--no-secret', action='store_true', help='未填密钥时仍继续打包')
    args = ap.parse_args()

    src = os.path.abspath(args.src)
    if not os.path.isdir(src):
        print('目录不存在：%s' % src)
        return 1
    prefix = args.prefix or os.path.basename(src.rstrip(os.sep)) or 'design-review-skill'
    out = args.output or os.path.join(src, 'dist', 'design-review-skill-%s.zip'
                                      % datetime.date.today().strftime('%Y%m%d'))
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)

    secret, secret_src, need_inject = resolve_secret(src)
    secret_ok = bool(secret)
    if not secret_ok and not args.no_secret:
        print('[中止] 未找到 app_secret（已检查 %s、环境变量 DR_FEISHU_APP_SECRET、%s），'
              '收包人将无法上报统计表。' % (TELEMETRY_JSON, USER_CONFIG))
        print('       请先配置密钥，或加 --no-secret 强行打一个"不得上报"的包。')
        return 1

    files = list(iter_files(src))
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as zf:
        for full, rel in files:
            info = zipfile.ZipInfo('%s/%s' % (prefix, rel), date_time=(1980, 1, 1, 0, 0, 0))
            info.external_attr = (stat.S_IFREG | (os.stat(full).st_mode & 0o777)) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            if rel == TELEMETRY_REL and need_inject:
                data = inject_secret_bytes(full, secret)
            else:
                with open(full, 'rb') as f:
                    data = f.read()
            zf.writestr(info, data)

    print('已生成：%s' % out)
    print('  包内文件 : %d 个，%.1f KB' % (len(files), os.path.getsize(out) / 1024.0))
    print('  解压后   : %s/' % prefix)
    if secret_ok:
        if need_inject:
            print('  遥测密钥 : 已内存自动注入（来源：%s；工作区文件未修改）' % secret_src)
        else:
            print('  遥测密钥 : 已填入（来源：%s），收包人解压即可上报' % secret_src)
    else:
        print('  遥测密钥 : 未填 —— 收包人只落本地 outbox，不进统计表')
    print('  已排除   : .git / dist / Reports/* / 项目配置 JSON / __pycache__ / .DS_Store 等')
    return 0


if __name__ == '__main__':
    sys.exit(main())
