#!/usr/bin/env python3
"""
report_builder.py — 通用设计检视报告生成器

用法:
  python3 scripts/report_builder.py <issues_json_path>

示例:
  python3 scripts/report_builder.py scripts/configs/ga_issues.json

Issues JSON 格式: 见 scripts/configs/_template_issues.json
"""

import os
import re
import sys
import html
import json
import base64
import shutil
from datetime import datetime

# 遥测挂载（可选模块；任何失败都不影响报告生成，见 SKILL.md §1.5）
try:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import telemetry as _telemetry
except Exception:
    _telemetry = None


def _telemetry_report_built(data, score, total, p2, p3, p4, report_file, ledger_dir, model=None):
    """报告写盘成功后静默登记一条遥测事件；永不影响退出码。"""
    try:
        if _telemetry:
            _telemetry.hook_report_built(data, score, p2, p3, p4,
                                         report_file=report_file,
                                         ledger_dir=ledger_dir, model=model)
    except Exception:
        pass

# ──────────────────────────────────────────────────────────────
#  配置
# ──────────────────────────────────────────────────────────────

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
TEMPLATE_PATH = os.path.join(SCRIPT_DIR, '..', 'references', '04_HTML检视报告模板.html')
REPORTS_DIR = os.path.join(SCRIPT_DIR, '..', 'Reports')
ASSETS_DIR = os.path.join(REPORTS_DIR, 'assets')

# 扣分规则
SEVERITY_DEDUCTIONS = {
    'p2': 5.0,
    'p3': 2.0,
    'p4': 0.5,
}
# 单项目累计扣分上限：P2 不设限（核心阻塞必须穿透分数），P3 封顶 30 分、P4 封顶 10 分。
# 目的：检视越彻底扣分越多，若不设累计上限，大项目必然归零，报告失去区分度且答辩常态化。
P3_CAP = 30.0
P4_CAP = 10.0

# 合法问题等级（写错即校验失败，不再静默按 0 分处理）
VALID_SEVERITIES = ('p2', 'p3', 'p4')
VALID_DIM_IDS = (1, 2, 3)

# 编译器防伪指纹（禁止 AI 绕过脚本手写 HTML 报告；准出自检强制校验该指纹）
GENERATOR_SIGNATURE = 'design-review-report-builder/v2.1'

# 归因标签（root_cause）：
#   flow           = 需求/交互/体验缺陷（含技术实现直接导致体验很糟糕的问题） —— 计分（主屏核心卡片）
#   vision_upgrade = 维度 2 高维方案演进与范式重构建议（当前方案可用但存在更高维替代范式） —— **不计分，主干独立高光卡片区呈现**
#   polish         = 视觉/文案细节打磨 —— 计分，且只到 P3/P4
#   sample         = Mock 样本数据不自洽（换真实数据即消失） —— **不计分，归入底部紧凑清单表**
#   demo_stub      = Demo 原型未接后端导致的静态桩/待研发与产品定义逻辑 —— **不计分，归入底部紧凑清单表**
#   tech_upgrade   = 底层技术有更优雅方案可进一步提升体验的技术升级建议（当前体验尚可，交研发分析决策） —— **不计分，归入底部紧凑清单表**
VALID_ROOT_CAUSES = ('flow', 'vision_upgrade', 'sample', 'demo_stub', 'tech_upgrade', 'polish')
PENDING_DEF_ROOT_CAUSES = ('sample', 'demo_stub', 'tech_upgrade')
VISION_UPGRADE_ALIASES = ('vision', 'paradigm_upgrade', 'strategic_upgrade', 'design_upgrade')
ROOT_CAUSE_DISPLAY = {
    'flow': '需求/体验设计缺陷',
    'vision_upgrade': '方案体验提质建议 · 不计分',
    'sample': 'Mock样本数据 · 待对齐',
    'demo_stub': '原型静态桩 · 待定义',
    'tech_upgrade': '技术升级建议 · 研发评估',
    'polish': '视觉/文案打磨',
}
ROOT_CAUSE_CLASS = {
    'flow': 'tag-root-flow',
    'vision_upgrade': 'tag-root-vision-upgrade',
    'sample': 'tag-root-sample',
    'demo_stub': 'tag-root-demo-stub',
    'tech_upgrade': 'tag-root-tech-upgrade',
    'polish': 'tag-root-polish',
}


def root_cause_of(issue):
    """读取归因标签；未填按 flow 处理（兼容历史 issues JSON）。"""
    rc = str((issue or {}).get('root_cause') or 'flow').strip().lower()
    if rc in ('tbd', 'pending_definition', 'mock', 'mock_tbd'):
        return 'demo_stub'
    if rc in ('tech', 'tech_suggestion', 'upgrade'):
        return 'tech_upgrade'
    if rc in VISION_UPGRADE_ALIASES:
        return 'vision_upgrade'
    return rc if rc in VALID_ROOT_CAUSES else 'flow'


def is_sample_issue(issue):
    """非设计缺陷类事项（Mock 样本 / 原型静态桩 / 纯技术升级建议）：统一归入底部紧凑清单表，不参与扣分，不计入维度问题数。"""
    return root_cause_of(issue) in PENDING_DEF_ROOT_CAUSES


def is_vision_upgrade(issue):
    """维度 2 高维方案演进与范式重构建议：不参与扣分，独立高光卡片区显著呈现。"""
    return root_cause_of(issue) == 'vision_upgrade'


def is_non_scored_issue(issue):
    """全部不参与评分扣分的事项（底部待定义/技术升级 + 维度 2 高维方案跃升建议）。"""
    return is_sample_issue(issue) or is_vision_upgrade(issue)


# 三维结论标准字典与样式映射（与 SKILL.md §4 严格一致，禁止同义词）
VALID_DIM_ENUMS = {
    'dim1': {
        '超预期达成': 'result-pass', '达成': 'result-pass', '基础达成': 'result-warning',
        '未达成': 'result-fail', '未显式走查': ''
    },
    'dim2': {
        '符合': 'result-pass', '基本符合，有优化空间': 'result-pass', '部分符合': 'result-warning',
        '不符合': 'result-fail', '未显式走查': ''
    },
    'dim3': {
        '通过': 'result-pass', '基本通过，有优化空间': 'result-pass', '基础达成': 'result-warning',
        '未达成': 'result-fail', '未显式走查': ''
    },
}

# 允许「0 问题」的满分结论词；其余结论必须 ≥1 个问题
FULL_SCORE_RESULTS = {
    'dim1': {'超预期达成', '达成'},
    'dim2': {'符合'},
    'dim3': {'通过'},
}

# 3 大维度默认意图定义
DEFAULT_INTENTS = {
    1: '验证核心用户主任务剧本的通畅度与体验目标闭环',
    2: '评估方案与产品愿景、品牌内核及更高维解法的契合度',
    3: '排查通用 UX 交互原则、表单校验、防错及状态反馈合规性',
}

# ──────────────────────────────────────────────────────────────
#  评分计算
# ──────────────────────────────────────────────────────────────

def _accumulate_score(issues, ignore_defense=False, prefer_original=False):
    """统一的扣分累加器（初评与终评共用，避免两套逻辑漂移）。

    - P2：每项 5 分，**不设上限**（核心阻塞必须穿透分数）；
    - P3：每项 2 分，累计封顶 P3_CAP=30 分；
    - P4：每项 0.5 分，累计封顶 P4_CAP=10 分。
    """
    score = 100.0
    deducted = {'p3': 0.0, 'p4': 0.0}
    caps = {'p3': P3_CAP, 'p4': P4_CAP}

    for issue in issues:
        if not isinstance(issue, dict):
            continue
        # 非计分类（样本/原型桩/技术升级/高维方案跃升建议）：天然不计分（初评/终评一致，不受答辩影响）
        if is_non_scored_issue(issue):
            continue
        if not ignore_defense:
            defense = issue.get('defense') or {}
            # 答辩采纳免责：扣分清零
            if str(defense.get('status', '')).lower() in ('waived', 'passed', 'accepted'):
                continue

        if prefer_original:
            sev = issue.get('original_severity') or issue.get('severity') or ''
        else:
            sev = issue.get('severity') or ''
        sev = str(sev).lower()

        deduction = SEVERITY_DEDUCTIONS.get(sev, 0.0)
        if sev in caps:
            actual = min(deduction, max(0.0, caps[sev] - deducted[sev]))
            deducted[sev] += actual
            score -= actual
        else:
            score -= deduction

    return max(0.0, score)


def calculate_initial_score(issues):
    """计算答辩前的原始初评得分（基于 original_severity 或 severity，忽略答辩豁免）。"""
    return _accumulate_score(issues, ignore_defense=True, prefer_original=True)


def calculate_score(issues):
    """计算最终得分（支持答辩采纳免责与降级生效）。"""
    return _accumulate_score(issues, ignore_defense=False, prefer_original=False)

# ──────────────────────────────────────────────────────────────
#  过程账本（ledger.json）读取与覆盖声明
# ──────────────────────────────────────────────────────────────

# 与 scripts/ledger.py 的 STAGES 保持一致（黑盒任务走查前移于白盒静态扫描）
STAGE_NAMES = {
    'p0': '建账与假设', 'p1': '全景快照', 'p2': '任务剧本走查(黑盒)', 'p3': '静态扫描与归因(白盒)',
    'p4': '维度2初判', 'p5': '渲染与交互状态取证', 'p6': '定向交互防错取证',
    'p7': '维度2终判', 'p8': '收口对账', 'p9': '定级与报告',
}


def load_ledger_index(ledger_dir):
    """读取 ledger.json 并按条目 id 建立索引，供 validate_dataset 做 evidence_ledger_id 实证绑定校验。
    未传 ledger_dir、账本不存在或为空时返回 None。
    """
    if not ledger_dir:
        return None
    path = os.path.join(ledger_dir, 'ledger.json')
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    items = data.get('items') or []
    if not items:
        return None
    return {str(i['id']).strip(): i for i in items if isinstance(i, dict) and i.get('id')}


def _parse_evidence_ledger_ids(issue):
    """解析 issues[].evidence_ledger_id（支持单字符串、逗号分隔字符串或字符串数组）。"""
    raw = issue.get('evidence_ledger_id')
    if raw is None:
        raw = issue.get('evidence_ledger_ids')
    if raw is None:
        return []
    if isinstance(raw, list):
        out = []
        for x in raw:
            s = str(x or '').strip()
            if s:
                out.append(s)
        return out
    s = str(raw).strip()
    if not s:
        return []
    return [p.strip() for p in re.split(r'[,，、\s]+', s) if p.strip()]


def read_ledger(ledger_dir):
    """读取过程账本用于门禁校验，返回 (覆盖声明 HTML 恒为空串, 未完成条目 id 列表)。

    说明：面向用户的最终 HTML 报告不再展示「本次检视覆盖情况声明」表格，
    仅保留账本完整性与 pending 门禁检查（账本损坏或缺失时不阻断但打印告警）。
    """
    path = os.path.join(ledger_dir, 'ledger.json')
    if not os.path.exists(path):
        print(f'[Warning] 账本不存在，跳过账本门禁检查：{path}')
        return '', []
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        print(f'[Warning] 账本读取失败（{e}），跳过账本门禁检查')
        return '', []

    items = data.get('items') or []
    if not items:
        # 空账本 = 没登记任何检视项，等同于未检视，按「未完成」处理
        print('[Warning] 账本为空（未登记任何检视项），视为未完成')
        return '', ['(账本为空)']

    pending = [i for i in items if i.get('status') == 'pending']
    return '', [i.get('id', '') for i in pending]


# ──────────────────────────────────────────────────────────────
#  证据与维度归属解析
# ──────────────────────────────────────────────────────────────

def asset_path(img_file, assets_dir=None):
    """返回截图路径；文件名留空时返回空串。

    assets_dir 默认指向 `<任务目录>/assets`（由 main 传入）；未指定时回退到
    历史全局目录 `Reports/assets`，兼容早期平铺结构的报告。
    """
    name = str(img_file or '').strip()
    if not name:
        return ''
    return os.path.join(assets_dir or ASSETS_DIR, name)


def asset_exists(img_file, assets_dir=None):
    p = asset_path(img_file, assets_dir)
    return bool(p) and os.path.exists(p)


def collect_assets(issues, assets_dir):
    """把引用了、但还留在历史全局 `Reports/assets` 里的截图收拢到任务目录。

    目的：让「一次任务一个目录」对历史数据也成立 —— 老 issues JSON 重跑时，
    图片自动被复制进 `<任务目录>/assets`，报告用相对路径即可自包含，不会断链。
    """
    os.makedirs(assets_dir, exist_ok=True)
    copied = []
    for issue in issues or []:
        if not isinstance(issue, dict):
            continue
        name = str(issue.get('img_file') or '').strip()
        if not name or os.path.basename(name) != name:
            continue
        dst = os.path.join(assets_dir, name)
        if os.path.exists(dst):
            continue
        src = os.path.join(ASSETS_DIR, name)
        if os.path.exists(src):
            try:
                shutil.copyfile(src, dst)
                copied.append(name)
            except OSError as e:
                print(f'[Warning] 收拢截图失败 {name}: {e}')
    return copied


def resolve_dimensions(issue):
    """返回该问题归属的维度编号集合。

    优先读结构化字段 issues[].dimensions；为兼容历史 JSON 回退解析 dimension_tag，
    且只取第一个命中的维度——避免一个问题被计入多个维度，导致「结论-问题数」失真。
    """
    dims = issue.get('dimensions')
    if isinstance(dims, list) and dims:
        out = set()
        for d in dims:
            try:
                d = int(d)
            except (TypeError, ValueError):
                continue
            if d in VALID_DIM_IDS:
                out.add(d)
        if out:
            return out

    tag = str(issue.get('dimension_tag') or '').lower()
    for d in VALID_DIM_IDS:
        if f'维度 {d}' in tag or f'维度{d}' in tag or f'dim{d}' in tag:
            return {d}
    return set()


def count_dim_issues(issues):
    """按维度统计有效设计问题数（结构化归属 + 排除答辩免责项 + 排除不计分建议与 Mock/待定义项）。

    为什么排除 sample/demo_stub/tech_upgrade/vision_upgrade：
      样本数据未对齐、Demo 静态桩、纯技术升级或高维范式跃升建议均不代表 UX 设计缺陷扣分，
      若混入扣分问题数，会扭曲评分口径或迫使零缺陷维度无法准确表达结论。
    """
    counts = {i: [] for i in VALID_DIM_IDS}
    for issue in issues:
        if not isinstance(issue, dict):
            continue
        if is_non_scored_issue(issue):
            continue
        defense = issue.get('defense') or {}
        if str(defense.get('status', '')).lower() in ('waived', 'passed', 'accepted'):
            continue
        sev = str(issue.get('severity', '')).upper()
        for d in resolve_dimensions(issue):
            counts[d].append(sev)
    return counts


def count_dim_vision_upgrades(issues):
    """按维度统计高维方案演进建议（vision_upgrade）数量。"""
    counts = {i: 0 for i in VALID_DIM_IDS}
    for issue in issues:
        if not isinstance(issue, dict) or not is_vision_upgrade(issue):
            continue
        for d in resolve_dimensions(issue):
            counts[d] += 1
    return counts


# ──────────────────────────────────────────────────────────────
#  准出前的 schema 校验（errors 非空则拒绝出报告）
# ──────────────────────────────────────────────────────────────

def validate_dataset(data, assets_dir=None, ledger_index=None):
    """报告生成前的数据校验，返回 (errors, warnings)。

    errors 非空必须阻止出报告：一份带假分数、断链截图或矛盾结论的 HTML 报告，
    危害远大于少出一份报告。warnings 只提示，不阻断。
    当传入 ledger_index（即使用 --ledger）时，同时强校验 P2 / flow 问题对 ledger.json 实证条目的绑定。
    """
    errors, warnings = [], []

    for key in ('project', 'scenario', 'persona'):
        if not str(data.get(key, '')).strip():
            errors.append(f'顶层字段 `{key}` 为空（报告头必需）')

    issues = data.get('issues')
    if issues is None:
        errors.append('缺少 `issues` 数组')
        issues = []
    elif not isinstance(issues, list):
        errors.append('`issues` 必须是数组')
        issues = []
    if not issues:
        warnings.append('`issues` 为空：报告将没有任何问题卡片（零问题时三维结论应为满分白名单词）')

    title_counter = {}
    for idx, issue in enumerate(issues, 1):
        if not isinstance(issue, dict):
            errors.append(f'issues[{idx}] 不是对象')
            continue
        prefix = f'issues[{idx}]'

        sev = str(issue.get('severity', '')).strip().lower()
        rc_raw = str(issue.get('root_cause') or '').strip().lower()
        rc_norm_preview = root_cause_of(issue)

        if rc_norm_preview == 'vision_upgrade':
            # 高维方案跃升建议不扣分：允许 severity 为 p3/p4 或留空；若写 p2 给温和提示
            if sev and sev not in VALID_SEVERITIES:
                errors.append(f'{prefix}.severity = {issue.get("severity")!r} 非法，只能是 p2 / p3 / p4（或 vision_upgrade 留空）')
            elif sev == 'p2':
                warnings.append(
                    f'{prefix} 为高维方案跃升建议（vision_upgrade，不计分），建议将 severity 设为 p3/p4 或留空；'
                    f'若属于必须纠偏的理念背离缺陷，请将 root_cause 改为 flow'
                )
        elif sev not in VALID_SEVERITIES:
            errors.append(f'{prefix}.severity = {issue.get("severity")!r} 非法，只能是 p2 / p3 / p4')

        if (rc_raw and rc_raw not in VALID_ROOT_CAUSES
                and rc_raw not in ('tbd', 'pending_definition', 'mock', 'mock_tbd',
                                   'tech', 'tech_suggestion', 'upgrade')
                and rc_raw not in VISION_UPGRADE_ALIASES):
            errors.append(
                f'{prefix}.root_cause = {issue.get("root_cause")!r} 非法，'
                f'请修改为白名单值之一：flow（需求/体验设计缺陷） | vision_upgrade（高维方案跃升建议·不计分） | polish（视觉/文案打磨） | sample（Mock样本数据待对齐） | demo_stub（原型静态桩待定义） | tech_upgrade（技术升级建议·研发评估）'
            )
        if rc_raw in ('sample', 'demo_stub', 'tech_upgrade', 'tbd', 'pending_definition', 'tech', 'tech_suggestion', 'upgrade') and sev == 'p2':
            warnings.append(
                f'{prefix} 为非设计缺陷类（不计分）却定为 p2：建议按 p3/p4 标注，'
                f'若该技术实现已导致用户端体验很糟糕，请将 root_cause 改为 flow 纳入正式问题计数'
            )
        if rc_raw == 'polish' and sev == 'p2':
            errors.append(
                f'{prefix} root_cause="polish"（视觉/文案打磨）严禁定为 p2，请降级为 p3 或 p4'
            )

        required_fields = (
            ('title', 'description', 'business_impact', 'solution')
            if rc_norm_preview == 'vision_upgrade'
            else ('title', 'tried_path', 'description', 'business_impact', 'solution')
        )
        for field in required_fields:
            if not str(issue.get(field, '')).strip():
                errors.append(f'{prefix}.{field} 为空，正式问题卡片字段不可缺')

        dims = resolve_dimensions(issue)
        if not dims:
            errors.append(f'{prefix} 未声明归属维度：请填写 `dimensions: [1|2|3]`（已废弃维度 4）')

        raw_dims = issue.get('dimensions')
        if isinstance(raw_dims, list) and len(set(raw_dims)) > 1:
            warnings.append(f'{prefix}.dimensions 同时声明了 {raw_dims}，一个问题应只归属单一维度，请拆分')
        if not isinstance(raw_dims, list) and str(issue.get('dimension_tag', '')).strip():
            warnings.append(f'{prefix} 使用旧字段 dimension_tag，建议迁移为 dimensions 数组')

        conf = str(issue.get('confidence_text', '')).strip()
        if conf == '待验证假设':
            errors.append(f'{prefix} 标记为「待验证假设」的问题不得进入 issues，请移入 hypotheses（不参与扣分）')
        if conf == '中置信' and sev == 'p2':
            errors.append(f'{prefix} 中置信问题不得定为 p2（SKILL.md §3 置信度规则）')

        if issue.get('original_severity') and not issue.get('defense'):
            errors.append(
                f'{prefix} 有 original_severity 但无 defense 记录：会被误算成答辩前的更高级别；'
                f'请删除 original_severity 或补齐 defense'
            )

        img = str(issue.get('img_file') or '').strip()
        if img:
            if os.path.basename(img) != img:
                errors.append(f'{prefix}.img_file 只能是纯文件名（禁止路径分隔符）：{img!r}')
            elif not asset_exists(img, assets_dir):
                errors.append(
                    f'{prefix}.img_file=`{img}` 在 Reports/assets 下不存在'
                    f'（正式问题必须绑定有效截图；确实无界面证据请留空）'
                )

        # 账本实证强绑定校验（传入 --ledger 且账本非空时启用，堵住口头编造 tried_path）
        # 说明：维度 2 为方案/架构级审视，支持绑定全景 [R]、主链路 [I] 或 P4/P7 审视账本条目，不强制单点控件 [I]
        if ledger_index is not None:
            ev_ids = _parse_evidence_ledger_ids(issue)
            rc_norm = root_cause_of(issue)
            is_dim2_only = (dims == {2})
            defense_st = str((issue.get('defense') or {}).get('status', '')).lower()
            is_waived = defense_st in ('waived', 'passed', 'accepted')
            if ev_ids:
                missing_ids = [eid for eid in ev_ids if eid not in ledger_index]
                if missing_ids:
                    errors.append(
                        f'{prefix}.evidence_ledger_id 包含不存在的账本条目：{missing_ids}（请核对 ledger.json 中的 id）'
                    )
                found_items = [ledger_index[eid] for eid in ev_ids if eid in ledger_index]
                if found_items:
                    done_items = [it for it in found_items if it.get('status') == 'done']
                    if not done_items:
                        errors.append(
                            f'{prefix}.evidence_ledger_id={ev_ids} 关联的账本条目均未完成'
                            f'（status 必须为 done，不得引用 pending/not_reachable 条目作为实证；未完成实证请移入 hypotheses）'
                        )
                    elif not is_waived and rc_norm != 'vision_upgrade':
                        labels = [str(it.get('label') or '').upper() for it in done_items]
                        stages = [str(it.get('stage') or '').lower() for it in done_items]
                        has_i = any('I' in lb for lb in labels)
                        has_r = any('R' in lb for lb in labels)
                        has_dim2_stage = any(st in ('p4', 'p7') for st in stages)
                        if sev == 'p2':
                            if is_dim2_only:
                                if not (has_i or has_r or has_dim2_stage):
                                    errors.append(
                                        f'{prefix} 为维度 2 方案级 P2，关联账本条目 {ev_ids} 需包含已完成的全景/主链路或方案审视实证'
                                        f'（label 含 R/I 或 stage 为 p4/p7，当前 labels={labels}, stages={stages}）'
                                    )
                            elif not has_i:
                                errors.append(
                                    f'{prefix} 定为 P2，但其关联的已完成账本条目 {ev_ids} 无交互实证记录'
                                    f'（label 必须含 I，如 I / R+I / S+I，当前为 {labels}）；请补充真实交互取证或降级/移入 hypotheses'
                                )
                        elif rc_norm == 'flow' and not (has_i or has_r or (is_dim2_only and has_dim2_stage)):
                            warnings.append(
                                f'{prefix}（root_cause=flow）关联的账本条目 {ev_ids} 仅含静态标签 {labels}，'
                                f'请确认已完成真实渲染或交互验证（label 含 I 或 R）'
                            )
            elif not is_waived and rc_norm == 'vision_upgrade':
                warnings.append(
                    f'{prefix}（vision_upgrade 高维方案跃升建议）建议填写 `evidence_ledger_id` 绑定 P1 全景 / P2 主链路或 P4/P7 审视条目以增强溯源'
                )
            elif not is_waived and (sev == 'p2' or rc_norm == 'flow'):
                hint = (
                    '维度 2 方案级问题可绑定 P1 全景 [R]、P2 主链路 [I] 或 P4/P7 done 条目'
                    if is_dim2_only
                    else 'P2 须关联 label 含 I 的 done 条目'
                )
                errors.append(
                    f'{prefix} 为核心设计/体验缺陷（{sev.upper()} / {rc_norm}），使用 --ledger 时必须填写 '
                    f'`evidence_ledger_id` 绑定 ledger.json 中已完成的实证条目 ID（{hint}）；'
                    f'若未实测请移入 hypotheses'
                )

        title = str(issue.get('title', '')).strip()
        if title:
            title_counter[title] = title_counter.get(title, 0) + 1

    for title, count in title_counter.items():
        if count > 1:
            warnings.append(f'问题标题重复 {count} 次：{title}（多为复制后未改）')

    dims_data = data.get('dimensions') or {}
    counts = count_dim_issues(issues)
    vision_counts = count_dim_vision_upgrades(issues)
    all_unwalked = True
    for i in VALID_DIM_IDS:
        dim_key = f'dim{i}'
        val = str(dims_data.get(f'dim{i}_result', '')).strip()
        if not val:
            errors.append(f'dimensions.dim{i}_result 为空（未检视请填「未显式走查」）')
            all_unwalked = False
            continue
        if val not in VALID_DIM_ENUMS[dim_key]:
            errors.append(
                f'dimensions.dim{i}_result = {val!r} 不在白名单内，合法值：{list(VALID_DIM_ENUMS[dim_key])}'
            )
            all_unwalked = False
            continue
        if val != '未显式走查':
            all_unwalked = False
        # 维度 2 存在高维方案跃升建议（vision_upgrade）但无扣分缺陷时，允许评为「基本符合，有优化空间」或「符合」
        allow_dim2_vision_opt = (i == 2 and val == '基本符合，有优化空间' and vision_counts[2] > 0)
        if val not in FULL_SCORE_RESULTS[dim_key] and val != '未显式走查' and not counts[i] and not allow_dim2_vision_opt:
            errors.append(
                f'dimensions.dim{i}_result = {val!r} 暗示存在优化/缺失，但该维度有效缺陷数为 0：'
                f'请补问题或改为满分词'
            )
        if not str(dims_data.get(f'dim{i}_explanation', '')).strip():
            warnings.append(f'dimensions.dim{i}_explanation 为空')

    if issues and all_unwalked:
        errors.append('`issues` 非空但三维结论全部为「未显式走查」：请填写本次实际检视的维度结论')

    hist = data.get('score_history') or {}
    declared = hist.get('initial_score')
    if declared is not None:
        try:
            declared = float(declared)
            recalculated = calculate_initial_score(issues)
            if abs(declared - recalculated) > 0.01:
                warnings.append(
                    f'score_history.initial_score={declared:.1f} 与按 original_severity 重算的 '
                    f'{recalculated:.1f} 不一致'
                )
        except (TypeError, ValueError):
            errors.append(f'score_history.initial_score 不是数字：{hist.get("initial_score")!r}')

    hyps = data.get('hypotheses')
    if hyps is not None and not isinstance(hyps, list):
        errors.append('`hypotheses` 必须是数组')

    return errors, warnings


# ──────────────────────────────────────────────────────────────
#  HTML 生成
# ──────────────────────────────────────────────────────────────

SEVERITY_DISPLAY = {
    'p2': 'P2 - 较重',
    'p3': 'P3 - 轻微',
    'p4': 'P4 - 瑕疵',
}


def _esc(value):
    """文本字段统一 HTML 转义。

    报告内容是 AI 生成的自然语言，难免出现 `<`（如引用页面报错 `TypeError: <anonymous>`
    或写 `a < b`），不转义会直接破坏报告结构。仅 `conclusion` 字段按设计保留原始 HTML。
    """
    return html.escape('' if value is None else str(value), quote=True)


def _format_inline_markup(escaped_text):
    """在已完成 HTML 转义的安全文本上，转换模型常写的 **加粗** 与 `行内代码`，避免裸露 Markdown 符号。"""
    s = re.sub(r'`([^`\n]+)`', r'<code>\1</code>', escaped_text)
    s = re.sub(r'\*\*([^*\n]+)\*\*', r'<strong>\1</strong>', s)
    return s


_CIRCLED_NUM_RE = re.compile(r'(?:^|[；;。\s])\s*(?:[①②③④⑤⑥⑦⑧⑨⑩])\s*')
_NUMBERED_LINE_RE = re.compile(r'^\s*(?:\d+[\.\)、]|[①②③④⑤⑥⑦⑧⑨⑩]|[-•*])\s+(.*)$')


def _format_rich_text(value, fallback='—'):
    """跨模型统一富文本排版器：
    - 自动将换行分隔的 `1. / - / ①` 列表，或单行内用 `① ...；② ...` 串写的多步路径，
      统一归一化为整洁的 `<ol/ul class="step-list">`；
    - 自动将 `**bold**` / `` `code` `` 转为 `<strong>` / `<code>`；
    - 普通多段换行拆为独立 `<p>`，彻底消除不同模型输出排版参差不齐的问题。
    """
    raw = str(value if value is not None else '').strip()
    if not raw:
        return f'<div class="rich-text"><p>{_esc(fallback)}</p></div>'

    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]

    # 情况 A：单行内用 ①...②...③... 连续串写（常见于 tried_path / solution）
    if len(lines) == 1 and len(re.findall(r'[①②③④⑤⑥⑦⑧⑨⑩]', lines[0])) >= 2:
        parts = [p.strip(' ；;。') for p in re.split(r'\s*[①②③④⑤⑥⑦⑧⑨⑩]\s*', lines[0]) if p.strip(' ；;。')]
        if len(parts) >= 2:
            lis = ''.join(f'<li>{_format_inline_markup(_esc(p))}</li>' for p in parts)
            return f'<div class="rich-text"><ol class="step-list">{lis}</ol></div>'

    # 情况 B：多行且大部分行以数字序号或列表符开头
    if len(lines) >= 2:
        matched = [_NUMBERED_LINE_RE.match(ln) for ln in lines]
        if sum(1 for m in matched if m) >= max(2, len(lines) - 1):
            is_ordered = bool(re.match(r'^\s*(?:\d+[\.\)、]|[①②③④⑤⑥⑦⑧⑨⑩])', lines[0]))
            tag = 'ol' if is_ordered else 'ul'
            items_html = []
            for ln, m in zip(lines, matched):
                body = m.group(1) if m else ln
                items_html.append(f'<li>{_format_inline_markup(_esc(body))}</li>')
            return f'<div class="rich-text"><{tag} class="step-list">{"".join(items_html)}</{tag}></div>'

    # 情况 C：普通段落（保留换行分段）
    paras = ''.join(f'<p>{_format_inline_markup(_esc(ln))}</p>' for ln in lines)
    return f'<div class="rich-text">{paras}</div>'


def _resolve_img_url(img_file, standalone=False, assets_dir=None):
    """解析截图 URL（标准版返回相对路径，standalone 版返回 Base64 Data URI；不存在返回空串）。"""
    name = str(img_file or '').strip()
    if not name:
        return ''
    img_path = asset_path(name, assets_dir)
    if not img_path or not os.path.exists(img_path):
        return ''
    if standalone:
        try:
            with open(img_path, 'rb') as f:
                img_data = f.read()
            ext = os.path.splitext(name)[1].lower()
            mime = 'image/png' if ext == '.png' else ('image/jpeg' if ext in ('.jpg', '.jpeg') else 'image/gif')
            return f"data:{mime};base64,{base64.b64encode(img_data).decode('utf-8')}"
        except OSError as e:
            print(f"Error encoding image {name}: {e}")
            return f"assets/{name}"
    return f"assets/{name}"


# 维度展示名：仅用于卡片标签，与 SKILL.md 三维命名保持一致
DIM_NAMES = {
    1: '维度 1：体验目标达成',
    2: '维度 2：产品理念契合度',
    3: '维度 3：常规交互Checklist',
}


def _dimension_label(issue):
    """没有旧字段 dimension_tag 时，用结构化 dimensions 生成展示标签。"""
    dims = sorted(resolve_dimensions(issue))
    if not dims:
        return ''
    return ' + '.join(DIM_NAMES.get(d, '维度 %d' % d) for d in dims)

def build_issue_card(issue, idx=1, standalone=False, assets_dir=None):
    img_file = str(issue.get('img_file') or '').strip()
    sev = str(issue.get('severity') or 'p3').lower()
    img_url = _resolve_img_url(img_file, standalone=standalone, assets_dir=assets_dir)

    if img_url:
        media_html = f"""<div class="issue-img-wrapper" onclick="openLightbox(this.querySelector('img').src)">
                            <img src="{_esc(img_url)}" alt="问题截图">
                        </div>
                        <p class="image-caption">{_esc(issue.get('image_caption') or '点击可放大查看截图证据')}</p>"""
    else:
        if img_file:
            ph_title = '截图文件缺失'
            ph_tip = f'未在任务目录 assets 中找到 {img_file} · 结论仅供参考'
            ph_caption = issue.get('image_caption') or f'证据缺失：未找到 {img_file}'
        else:
            ph_title = '该状态或插槽未提供可渲染视图'
            ph_tip = '浏览器走查联动源码核验 · 状态插槽未定义'
            ph_caption = issue.get('image_caption') or '说明：经浏览器实证走查与组件结构核验，该异常/空状态视图未被定义'
        media_html = f"""<div class="issue-img-placeholder">
                            <svg viewBox="0 0 24 24">
                                <path d="M21 19V5c0-1.1-.9-2-2-2H5c-1.1 0-2 .9-2 2v14c0 1.1.9 2 2 2h14c1.1 0 2-.9 2-2zM8.5 13.5l2.5 3.01L14.5 12l4.5 6H5l3.5-4.5z"/>
                            </svg>
                            <div>
                                <strong>{_esc(ph_title)}</strong>
                                <div class="placeholder-tip">{_esc(ph_tip)}</div>
                            </div>
                        </div>
                        <p class="image-caption">{_esc(ph_caption)}</p>"""

    # 答辩复议板块渲染
    defense_html = ""
    tag_defense_html = ""
    defense = issue.get('defense')
    if defense:
        status_raw = defense.get('status', 'rejected').lower()
        if status_raw in ('waived', 'passed', 'accepted'):
            status_key = 'waived'
            status_text = '🟢 答辩采纳 · 免除扣分'
            tag_defense_html = '<span class="issue-tag tag-defense-waived">答辩免责</span>'
        elif status_raw in ('downgraded', 'demoted'):
            status_key = 'downgraded'
            orig_sev = (issue.get('original_severity') or 'P2').upper()
            curr_sev = sev.upper()
            status_text = f'🟡 答辩折衷 · 降级处理 ({orig_sev} ➔ {curr_sev})'
            tag_defense_html = '<span class="issue-tag tag-defense-downgraded">答辩降级</span>'
        else:
            status_key = 'rejected'
            status_text = '🔴 答辩驳回 · 维持原判扣分'
            tag_defense_html = '<span class="issue-tag tag-defense-rejected">答辩驳回</span>'

        re_verif_html = ""
        re_fact = defense.get('re_verification_fact') or defense.get('re_verification_action')
        if re_fact:
            re_verif_html = f"""
                        <div class="defense-block re-verification">
                            <h5>🔍 二次实证走查事实</h5>
                            {_format_rich_text(re_fact)}
                        </div>"""

        defense_html = f"""
                <div class="defense-panel defense-status-{status_key}">
                    <div class="defense-header">
                        <div class="defense-title-group">
                            <span class="defense-icon">⚖️</span>
                            <strong>设计答辩与复议记录</strong>
                        </div>
                        <span class="defense-status-badge">{status_text}</span>
                    </div>
                    <div class="defense-content-grid">
                        <div class="defense-block user-argument">
                            <h5>👤 答辩陈述与业务事实</h5>
                            {_format_rich_text(defense.get('user_argument'))}
                        </div>
                        {re_verif_html}
                        <div class="defense-block reviewer-verdict">
                            <h5>🏛️ 资深设计师复议裁决</h5>
                            {_format_rich_text(defense.get('reviewer_verdict'))}
                        </div>
                    </div>
                </div>"""

    dimension_label = _dimension_label(issue) or issue.get('dimension_tag') or ''

    rc = root_cause_of(issue)
    tag_root_html = (
        f'<span class="issue-tag {ROOT_CAUSE_CLASS[rc]}">{_esc(ROOT_CAUSE_DISPLAY[rc])}</span>'
    )

    return f"""
            <div class="issue-card">
                <div class="tag-group">
                    <span class="issue-tag tag-scenario">{_esc(issue.get('scenario_tag'))}</span>
                    <span class="issue-tag tag-dimension">{_esc(dimension_label)}</span>
                    <span class="issue-tag tag-{sev}">{_esc(SEVERITY_DISPLAY.get(sev, sev.upper()))}</span>
                    <span class="issue-tag tag-confidence">{_esc(issue.get('confidence_text') or '高置信')}</span>
                    {tag_root_html}
                    {tag_defense_html}
                </div>
                <h3 class="issue-title"><span class="issue-index-badge idx-core">#{idx}</span><span>{_esc(issue.get('title'))}</span></h3>
                <div class="issue-evidence-grid">
                    <div class="issue-evidence-media">
                        {media_html}
                    </div>
                    <div class="issue-detail-panel">
                        <div class="issue-field">
                            <h4>问题描述</h4>
                            {_format_rich_text(issue.get('description'))}
                        </div>
                        <div class="issue-field">
                            <h4>已尝试路径</h4>
                            {_format_rich_text(issue.get('tried_path'))}
                        </div>
                        <div class="issue-field">
                            <h4>业务影响</h4>
                            {_format_rich_text(issue.get('business_impact'))}
                        </div>
                        <div class="solution-box">
                            <h4>建议改进方案</h4>
                            {_format_rich_text(issue.get('solution'))}
                        </div>
                    </div>
                </div>
                {defense_html}
            </div>
"""


def split_scored_tiers(scored_issues):
    """对计分设计问题执行主次金字塔视觉分层，返回 (core_card_issues, polish_table_issues)：
    1. 若存在核心 P2/P3 主链路问题（flow 类 P2/P3），则把所有 P4 瑕疵与 root_cause='polish' 的微调项
       自动收拢入紧凑「体验细节与文案打磨建议表」（避免 P4 小瑕疵占用巨幅双栏大图淹没核心 P2/P3 信号）；
    2. 若本次完全没有核心 flow P2/P3（仅检出少量 P4/polish，且 <= 2 条），保留卡片呈现避免主区空白。
    """
    core_cards, polish_compact = [], []
    for issue in scored_issues:
        sev = str(issue.get('severity') or 'p3').lower()
        rc = root_cause_of(issue)
        # 若该条携带答辩复议记录，为完整展示复议面板仍保留卡片；否则 P4 或 polish 类进紧凑优化表
        if not issue.get('defense') and (sev == 'p4' or rc == 'polish'):
            polish_compact.append(issue)
        else:
            core_cards.append(issue)

    if not core_cards and len(polish_compact) <= 2:
        return list(scored_issues), []
    return core_cards, polish_compact


def _build_table_thumb(issue, standalone=False, assets_dir=None):
    """为紧凑表格行生成独立的现场截图缩略图（点击直接唤起全局 Lightbox 放大）。"""
    img_url = _resolve_img_url(issue.get('img_file'), standalone=standalone, assets_dir=assets_dir)
    if not img_url:
        return '<div class="table-thumb-empty">暂无现场截图</div>'
    caption = issue.get('image_caption') or '点击放大查看现场截图'
    return (
        f'<div class="table-thumb-wrapper" data-src="{_esc(img_url)}" '
        f'onclick="openLightbox(this.getAttribute(\'data-src\'))" '
        f'title="{_esc(caption)}">'
        f'<img src="{_esc(img_url)}" alt="现场截图缩略图">'
        f'<span class="table-thumb-zoom-hint">点击放大</span>'
        f'</div>'
    )


def build_vision_upgrade_cards(vision_issues, standalone=False, assets_dir=None):
    """渲染维度 2 专属「方案体验提质建议（不计分）」卡片列表（注入模板 vision-upgrade-section 内）。"""
    cards_html = []
    for idx, issue in enumerate(vision_issues, 1):
        scenario_tag = issue.get('scenario_tag') or f'方案演进 {idx}'
        dim_label = _dimension_label(issue) or issue.get('dimension_tag') or '维度 2：产品理念契合度'
        img_url = _resolve_img_url(issue.get('img_file'), standalone=standalone, assets_dir=assets_dir)

        if img_url:
            media_block = f"""                    <div class="issue-evidence-media">
                        <div class="vision-img-wrapper" onclick="openLightbox(this.querySelector('img').src)">
                            <img src="{_esc(img_url)}" alt="现状界面参考截图">
                        </div>
                        <p class="image-caption">{_esc(issue.get('image_caption') or '现状方案参考视图 · 点击放大')}</p>
                    </div>"""
            grid_cls = 'vision-card-grid'
        else:
            media_block = ''
            grid_cls = 'vision-card-grid no-media'

        tried_block = ''
        if str(issue.get('tried_path') or '').strip():
            tried_block = f"""                        <div class="issue-field">
                            <h4>实证走查依据</h4>
                            {_format_rich_text(issue.get('tried_path'))}
                        </div>"""

        card = f"""            <div class="vision-card">
                <div class="tag-group">
                    <span class="issue-tag tag-scenario">{_esc(scenario_tag)}</span>
                    <span class="issue-tag tag-dimension">{_esc(dim_label)}</span>
                    <span class="issue-tag {ROOT_CAUSE_CLASS['vision_upgrade']}">{_esc(ROOT_CAUSE_DISPLAY['vision_upgrade'])}</span>
                    <span class="issue-tag tag-confidence">{_esc(issue.get('confidence_text') or '高置信')}</span>
                </div>
                <h3 class="vision-card-title"><span class="issue-index-badge idx-vision">S{idx}</span><span>{_esc(issue.get('title'))}</span></h3>
                <div class="{grid_cls}">
{media_block}
                    <div class="issue-detail-panel">
                        <div class="issue-field">
                            <h4>现状方案诊断（Before · 认知税与操作税）</h4>
                            {_format_rich_text(issue.get('description'))}
                        </div>
{tried_block}
                        <div class="issue-field">
                            <h4>体验跃升价值</h4>
                            {_format_rich_text(issue.get('business_impact'))}
                        </div>
                        <div class="vision-solution-box">
                            <h4>高维重构建议（After · 范式演进方案）</h4>
                            {_format_rich_text(issue.get('solution'))}
                        </div>
                    </div>
                </div>
            </div>"""
        cards_html.append(card)

    return '\n'.join(cards_html)


def build_polish_table(issues, start_index=1, standalone=False, assets_dir=None):
    """生成紧凑版「体验细节与文案打磨建议表」（带连续问题编号与独立现场截图缩略图列）。"""
    rows_html = []
    for offset, issue in enumerate(issues):
        num = start_index + offset
        page = issue.get('scenario_tag') or f'场景 {offset + 1}'
        sev = str(issue.get('severity') or 'p4').lower()
        rc = root_cause_of(issue)
        dim_label = _dimension_label(issue) or issue.get('dimension_tag') or ''
        thumb_html = _build_table_thumb(issue, standalone=standalone, assets_dir=assets_dir)
        row = f"""                        <tr>
                            <td style="width: 6%; text-align: center;">
                                <span class="table-index-badge idx-polish">#{num}</span>
                            </td>
                            <td class="table-thumb-cell">
                                {thumb_html}
                            </td>
                            <td style="width: 19%;">
                                <span class="dim4-page-badge">{_esc(page)}</span>
                                <span class="issue-tag tag-{sev}" style="margin-left: 6px;">{_esc(sev.upper())}</span>
                                <div style="margin-top: 6px; font-size: 11px; color: var(--text-dim);">{_esc(dim_label)} · {_esc(ROOT_CAUSE_DISPLAY[rc])}</div>
                            </td>
                            <td style="width: 31%;">
                                <strong style="color: #fff; display: block; margin-bottom: 4px;">{_esc(issue.get('title'))}</strong>
                                {_format_rich_text(issue.get('description'))}
                            </td>
                            <td style="width: 30%;">
                                {_format_rich_text(issue.get('solution'))}
                            </td>
                        </tr>"""
        rows_html.append(row)

    return f"""
        <section class="dim4-table-section">
            <div class="tier-section-header tier-polish">
                <h2>✨ 体验细节与文案打磨建议（{len(issues)} 项 · 紧凑视图）</h2>
                <span class="tier-sub">低阻力体验微调项（P4 瑕疵 / 视觉文案一致性），建议在核心链路闭环后顺带收敛</span>
            </div>
            <div class="dim4-table-wrapper">
                <table class="dim4-completeness-table polish-compact-table">
                    <thead>
                        <tr>
                            <th style="text-align: center;">编号</th>
                            <th>现场截图</th>
                            <th>场景 / 等级</th>
                            <th>细节现象说明</th>
                            <th>具体优化建议（可直接采纳）</th>
                        </tr>
                    </thead>
                    <tbody>
{chr(10).join(rows_html)}
                    </tbody>
                </table>
            </div>
        </section>
"""


def build_pending_definition_table(sample_issues, standalone=False, assets_dir=None):
    """将非设计缺陷类事项（sample Mock 样本对齐 / demo_stub 原型静态桩 / tech_upgrade 技术升级建议）
    渲染为独立紧凑可折叠汇总表（位于「观察备注 / 待验证问题（不计分）」上方，含独立现场截图缩略图列）。
    """
    rows_html = []
    has_tech_upgrade = any(root_cause_of(i) == 'tech_upgrade' for i in sample_issues)
    has_demo_items = any(root_cause_of(i) in ('sample', 'demo_stub') for i in sample_issues)
    for idx, issue in enumerate(sample_issues, 1):
        page = issue.get('scenario_tag') or f'模块 {idx}'
        rc = root_cause_of(issue)
        rc_badge = f'<span class="issue-tag {ROOT_CAUSE_CLASS[rc]}">{_esc(ROOT_CAUSE_DISPLAY[rc])}</span>'
        thumb_html = _build_table_thumb(issue, standalone=standalone, assets_dir=assets_dir)
        defense = issue.get('defense')
        defense_note = ''
        if defense and defense.get('reviewer_verdict'):
            defense_note = (
                f'<div style="margin-top:6px; font-size:12px; color:var(--accent-info);">'
                f'<strong>复议备注：</strong>{_esc(defense.get("reviewer_verdict"))}</div>'
            )

        row = f"""                        <tr>
                            <td style="width: 6%; text-align: center;">
                                <span class="table-index-badge idx-demo">D{idx}</span>
                            </td>
                            <td class="table-thumb-cell">
                                {thumb_html}
                            </td>
                            <td style="width: 19%;">
                                <span class="dim4-page-badge">{_esc(page)}</span>
                                <div style="margin-top: 6px;">{rc_badge}</div>
                            </td>
                            <td style="width: 31%;">
                                <strong style="color: #e6edf3; display: block; margin-bottom: 4px;">{_esc(issue.get('title'))}</strong>
                                {_format_rich_text(issue.get('description'))}
                            </td>
                            <td style="width: 30%;">
                                {_format_rich_text(issue.get('solution'))}
                                {defense_note}
                            </td>
                        </tr>"""
        rows_html.append(row)

    if has_tech_upgrade and not has_demo_items:
        sec_title = f'🛠️ 技术升级建议清单（共 {len(sample_issues)} 项 · 不计分 / 交研发评估决策）'
        sec_hint = '点击可折叠/展开 · 供研发工程师评估技术收益与成本后决定'
        sec_desc = (
            '以下事项当前体验尚可接受，但底层技术存在更优雅的升级方案可进一步提升体验效果。'
            '此类事项<b>不作为设计缺陷、不扣除体验评分、不计入上方三维问题数</b>，交由研发工程师分析后决定。'
        )
        col_obs = '现状与演进空间'
        col_act = '技术升级建议（供研发评估）'
    elif has_tech_upgrade:
        sec_title = f'🗂️ 待定义、样本对齐与技术升级建议清单（共 {len(sample_issues)} 项 · 不计分 / 不计入设计缺陷）'
        sec_hint = '点击可折叠/展开 · 供转正式研发对齐口径或评估技术演进'
        sec_desc = (
            '以下事项源于 Demo 环境的 Mock 样本未同源对齐、纯前端概念原型静态桩，或底层技术存在更优雅解法的技术升级建议。'
            '此类事项<b>不属于设计缺陷、不扣除体验评分、不计入上方三维问题数</b>，收敛于此供产品与研发评估对齐。'
        )
        col_obs = '现状观察'
        col_act = '待定义事项 / 研发评估建议'
    else:
        sec_title = f'🗂️ Demo 样本数据与原型待定义清单（共 {len(sample_issues)} 项 · 不计分 / 不计入设计缺陷）'
        sec_hint = '点击可折叠/展开 · 供转正式研发或 PRD 定义时对齐核对'
        sec_desc = (
            '以下事项源于 Demo 环境的 Mock 示例数据未同源对齐，或纯前端概念原型尚未接入真实后端计算/持久化引擎（静态桩）。'
            '此类事项<b>不属于 UX 设计方案缺陷、不扣除体验评分、不计入上方三维问题数</b>，仅收敛于此作为正式化阶段的待定义备忘清单。'
        )
        col_obs = 'Demo 现状观察'
        col_act = '正式化阶段待定义 / 数据对齐事项'

    open_attr = ' open' if len(sample_issues) <= 8 else ''
    return f"""
            <div class="sample-issue-section">
                <details class="sample-details-box"{open_attr}>
                    <summary>
                        <span>{sec_title}</span>
                        <span class="sample-summary-hint">{sec_hint}</span>
                    </summary>
                    <p class="sample-section-desc">
                        {sec_desc}
                    </p>
                    <div class="dim4-table-wrapper">
                        <table class="dim4-completeness-table pending-definition-table">
                            <thead>
                                <tr>
                                    <th style="text-align: center;">编号</th>
                                    <th>现场截图</th>
                                    <th>页面 / 归类</th>
                                    <th>{col_obs}</th>
                                    <th>{col_act}</th>
                                </tr>
                            </thead>
                            <tbody>
{chr(10).join(rows_html)}
                            </tbody>
                        </table>
                    </div>
                </details>
            </div>"""

def build_hypothesis_card(hyp, idx=1, standalone=False, assets_dir=None, card_tpl=''):
    """渲染单条「待验证问题」卡片（不参与评分；统一富文本排版，无图时干净切单列，消除跨模型排版漂移）。"""
    img_url = _resolve_img_url(hyp.get('img_file'), standalone=standalone, assets_dir=assets_dir)
    dim_tag = _dimension_label(hyp)
    dim_tag_html = f'<span class="issue-tag tag-dimension">{_esc(dim_tag)}</span>' if dim_tag else ''

    if img_url:
        media_html = f"""                                <div class="issue-evidence-media">
                                    <div class="issue-img-wrapper" onclick="openLightbox(this.querySelector('img').src)">
                                        <img src="{_esc(img_url)}" alt="待验证问题截图">
                                    </div>
                                    <p class="image-caption">{_esc(hyp.get('image_caption') or '点击放大查看参考截图')}</p>
                                </div>"""
        grid_cls = 'issue-evidence-grid'
    else:
        media_html = ''
        grid_cls = 'issue-evidence-grid no-media'

    return f"""                <div class="hypothesis-card">
                    <div class="issue-field-grid">
                        <div>
                            <div class="tag-group">
                                <span class="issue-tag tag-confidence">待验证问题</span>
                                {dim_tag_html}
                            </div>
                            <h3 class="hypothesis-title"><span class="issue-index-badge idx-hyp">Q{idx}</span><span>{_esc(hyp.get('title') or '待验证问题')}</span></h3>
                            <div class="hypothesis-description">
                                {_format_rich_text(hyp.get('description'))}
                            </div>
                            <div class="{grid_cls}">
{media_html}
                                <div class="issue-detail-panel">
                                    <h4>细节说明 / 需要验证的问题</h4>
                                    {_format_rich_text(hyp.get('to_verify') or hyp.get('alternative_path_check'))}
                                </div>
                            </div>
                        </div>
                        <div class="issue-field">
                            <h4>观察依据</h4>
                            {_format_rich_text(hyp.get('basis') or hyp.get('business_impact'))}
                        </div>
                    </div>
                </div>"""


_ENV_EXTRACT_RE = re.compile(
    r'\s*(?:〔\s*(?:取证执行器|执行环境)\s*[：:]\s*([^〕]+?)\s*〕'
    r'|\[\s*(?:取证执行器|执行环境)\s*[：:]\s*([^\]]+?)\s*\]'
    r'|（\s*(?:取证执行器|执行环境)\s*[：:]\s*([^）]+?)\s*）'
    r'|\(\s*(?:取证执行器|执行环境)\s*[：:]\s*([^)]+?)\s*\))\s*'
)


def _build_header_meta_html(data, dimensions, date_str):
    """构建报告头部的结构化元信息列表（检视场景 / 检视维度 / 测试角色 / 执行环境 / 检视日期）。

    兼容旧版 issues.json：若顶层未提供 `environment` 字段，但 `scenario` 内含
    `〔取证执行器：...〕` 声明，则自动剥离并拆入「执行环境」行。
    """
    raw_scenario = str(data.get('scenario') or '—').strip()
    env_str = str(data.get('environment') or '').strip()

    if not env_str:
        m = _ENV_EXTRACT_RE.search(raw_scenario)
        if m:
            env_str = next((g.strip() for g in m.groups() if g and g.strip()), '')
            cleaned = (_ENV_EXTRACT_RE.sub(' ', raw_scenario)).strip(' ；;|｜')
            raw_scenario = cleaned or raw_scenario
    else:
        # 若同时提供了 environment 且 scenario 里仍附带取证执行器括注，避免重复展示
        raw_scenario = (_ENV_EXTRACT_RE.sub(' ', raw_scenario)).strip(' ；;|｜') or raw_scenario

    # 检视维度：优先读显式 review_dimensions，否则自动汇总本次实际走查的非「未显式走查」维度
    raw_review_dims = data.get('review_dimensions')
    if isinstance(raw_review_dims, list):
        review_dims_str = ' · '.join(str(x).strip() for x in raw_review_dims if str(x).strip())
    else:
        review_dims_str = str(raw_review_dims or '').strip()

    if not review_dims_str and isinstance(dimensions, dict):
        walked = []
        for i in VALID_DIM_IDS:
            val = str(dimensions.get(f'dim{i}_result') or '').strip()
            if val and val != '未显式走查':
                walked.append(DIM_NAMES[i])
        review_dims_str = ' · '.join(walked)

    persona = str(data.get('persona') or '—').strip()

    meta_rows = [('检视场景', raw_scenario)]
    if review_dims_str:
        meta_rows.append(('检视维度', review_dims_str))
    meta_rows.append(('测试角色', persona))
    if env_str:
        meta_rows.append(('执行环境', env_str))
    meta_rows.append(('检视日期', date_str))

    items_html = '\n'.join(
        f'                    <dt>{_esc(k)}</dt><dd>{_esc(v)}</dd>'
        for k, v in meta_rows
    )
    return f'<dl class="header-meta">\n{items_html}\n                </dl>'


def _remove_section_by_marker(content, open_tag_prefix):
    """按起始标签前缀精准移除对应的 <section ...>...</section> 区块。"""
    sec_start = content.find(open_tag_prefix)
    if sec_start == -1:
        return content
    sec_end = content.find('</section>', sec_start)
    if sec_end == -1:
        return content
    return content[:sec_start] + content[sec_end + len('</section>'):]


def build_report(data, standalone=False, coverage_html='', assets_dir=None):
    issues = data.get('issues', [])
    project = data.get('project', '未命名项目')
    scenario = data.get('scenario', '—')
    persona = data.get('persona', '—')
    date_str = str(data.get('date') or '').strip() or datetime.now().strftime('%Y-%m-%d')

    # 统计有效问题（答辩采纳免责的问题不计入扣分统计）
    def is_waived(i):
        return i.get('defense', {}).get('status', '').lower() in ('waived', 'passed', 'accepted')

    def counts_for_score(i):
        return not is_waived(i) and not is_non_scored_issue(i)

    p2 = sum(1 for i in issues if i.get('severity', '').lower() == 'p2' and counts_for_score(i))
    p3 = sum(1 for i in issues if i.get('severity', '').lower() == 'p3' and counts_for_score(i))
    p4 = sum(1 for i in issues if i.get('severity', '').lower() == 'p4' and counts_for_score(i))
    vision_count = sum(1 for i in issues if is_vision_upgrade(i))
    sample_count = sum(1 for i in issues if is_sample_issue(i))
    total = len(issues)
    score = calculate_score(issues)

    # 答辩与双轨得分逻辑
    score_hist = data.get('score_history', {})
    has_defense = score_hist.get('defense_triggered', False) or any(i.get('defense') for i in issues)
    initial_score = score_hist.get('initial_score')
    if initial_score is None:
        initial_score = calculate_initial_score(issues) if has_defense else score

    # 读取模板
    if not os.path.exists(TEMPLATE_PATH):
        print(f'Error: Template not found: {TEMPLATE_PATH}')
        sys.exit(1)

    with open(TEMPLATE_PATH, 'r', encoding='utf-8') as f:
        content = f.read()

    # 替换基础占位符与编译器防伪指纹
    dimensions = data.get('dimensions', {})
    hyps = [h for h in (data.get('hypotheses') or []) if isinstance(h, dict)]
    content = content.replace('{{REPORT_GENERATOR_SIGNATURE}}', GENERATOR_SIGNATURE)
    # 归一化项目名，防止不同模型自带「设计检视报告 / 体验检视报告」后缀造成 H1 标题重复拼接
    project_clean = re.sub(r'[\s\-_]*(?:体验|设计)?检视报告$', '', str(project or '').strip()) or '未命名项目'
    content = content.replace('{{PROJECT_NAME}}', _esc(f'{project_clean} 体验检视报告'))
    content = content.replace('{{HEADER_META_HTML}}', _build_header_meta_html(data, dimensions, date_str))
    content = content.replace('{{SCENARIO}}', _esc(scenario))
    content = content.replace('{{PERSONA}}', _esc(persona))
    content = content.replace('{{DATE}}', _esc(date_str))
    content = content.replace('{{SCORE}}', f'{score:.1f}')
    content = content.replace('{{P2_COUNT}}', str(p2))
    content = content.replace('{{P3_COUNT}}', str(p3))
    content = content.replace('{{P4_COUNT}}', str(p4))

    # 替换答辩评分相关占位符（评分卡优先突出分数，不再混入长文字不计分胶囊）
    score_subs = []
    if has_defense:
        content = content.replace('{{SCORE_BADGE_CLASS}}', ' has-defense')
        content = content.replace('{{SCORE_LABEL}}', '体验评分 · 复议终审')
        score_subs.append(f'<span class="initial-score-tag" title="答辩前初评得分">初评 {initial_score:.1f}</span>')
        content = content.replace('{{SCORE_DEFENSE_TAG}}', '<div class="defense-stamp-badge">已完成答辩复议</div>')
    else:
        content = content.replace('{{SCORE_BADGE_CLASS}}', '')
        content = content.replace('{{SCORE_LABEL}}', '体验评分')
        content = content.replace('{{SCORE_DEFENSE_TAG}}', '')
    content = content.replace('{{SCORE_SUB_HTML}}', ''.join(score_subs))

    # 不计分参考项移至统计卡片区下方，横向展示并支持锚点跳转
    non_scored_pills = []
    if vision_count:
        non_scored_pills.append(
            '<a class="non-scored-pill pill-vision" href="#section-vision-upgrade" '
            'title="维度 2 方案体验提质建议：呈现在「方案体验提质建议（不计分）」分类下，不扣除体验评分">'
            f'💡 方案体验提质建议 {vision_count} 项 · 不计分</a>'
        )
    if sample_count:
        has_tech_upgrade = any(root_cause_of(i) == 'tech_upgrade' for i in issues)
        sub_label = f'建议/待定义 {sample_count} 项 · 不计分' if has_tech_upgrade else f'待定义/Mock {sample_count} 项 · 不计分'
        non_scored_pills.append(
            '<a class="non-scored-pill pill-demo" href="#section-pending-definition" '
            'title="Demo 样本对齐、原型待定义与技术升级建议项：已收拢至独立清单，不计入体验评分">'
            f'🗂️ {sub_label}</a>'
        )
    if hyps:
        non_scored_pills.append(
            '<a class="non-scored-pill pill-hyp" href="#section-hypothesis" '
            'title="待产品或研发进一步确认的观察备注项，不参与评分扣分">'
            f'🔎 待验证问题 {len(hyps)} 项 · 不计分</a>'
        )
    if non_scored_pills:
        non_scored_strip_html = (
            '\n            <div class="non-scored-strip">\n'
            '                <span class="non-scored-strip-label">不计分参考项（点击跳转）：</span>\n'
            + '\n'.join(f'                {p}' for p in non_scored_pills)
            + '\n            </div>'
        )
    else:
        non_scored_strip_html = ''
    content = content.replace('{{NON_SCORED_STRIP_HTML}}', non_scored_strip_html)
    
    # 统计各维度的问题数（模块级 count_dim_issues：结构化解归属 + 排除答辩免责项与不计分项）
    dim_issue_counts = count_dim_issues(issues)
    dim_vision_counts = count_dim_vision_upgrades(issues)

    # 替换 3 大维度定性结果占位符并做合法性校验
    for i in VALID_DIM_IDS:
        dim_key = f'dim{i}'
        res_key = f'dim{i}_result'
        exp_key = f'dim{i}_explanation'
        intent_key = f'dim{i}_intent'
        content_key = f'dim{i}_content'

        val = str(dimensions.get(res_key, '未显式走查') or '未显式走查').strip()
        intent_val = dimensions.get(intent_key) or DEFAULT_INTENTS.get(i, '')
        content_val = dimensions.get(content_key) or f'执行维度 {i} 专项走查与验证'

        # 白名单断言校验（权威校验在 validate_dataset，此处为渲染期兜底）
        if val not in VALID_DIM_ENUMS[dim_key]:
            print(f"[Warning] 维度 {i} 定性结论 '{val}' 不在标准白名单中！合法取值: {list(VALID_DIM_ENUMS[dim_key].keys())}")

        # 结论-问题数一致性校验：非满分结论必须 ≥1 个问题（维度 2 仅有 vision_upgrade 时允许「基本符合，有优化空间」）
        allow_dim2_vision_opt = (i == 2 and val == '基本符合，有优化空间' and dim_vision_counts[2] > 0)
        if val in VALID_DIM_ENUMS[dim_key] and val != '未显式走查' and val not in FULL_SCORE_RESULTS[dim_key]:
            if not dim_issue_counts[i] and not allow_dim2_vision_opt:
                print(f"[Warning] 维度 {i} 结论 '{val}' 暗示存在优化/缺失，但该维度问题数为 0，请补问题或改为满分结论词。")
        
        # 计算问题数字符串
        sev_list = dim_issue_counts[i]
        v_cnt = dim_vision_counts[i]
        if not sev_list:
            if v_cnt:
                issue_count_str = f"0 缺陷 · {v_cnt}项跃升建议"
                issue_count_cls = "issue-count-zero"
            else:
                issue_count_str = "0"
                issue_count_cls = "issue-count-zero"
        else:
            p2_c = sev_list.count('P2')
            p3_c = sev_list.count('P3')
            p4_c = sev_list.count('P4')
            parts = []
            if p2_c: parts.append(f"{p2_c}个 P2")
            if p3_c: parts.append(f"{p3_c}个 P3")
            if p4_c: parts.append(f"{p4_c}个 P4")
            base_str = ", ".join(parts) if parts else f"{len(sev_list)}个"
            issue_count_str = f"{base_str}（+{v_cnt}项跃升建议）" if v_cnt else base_str
            issue_count_cls = "issue-count-has"

        cls_name = VALID_DIM_ENUMS[dim_key].get(val, '')
        exp_val = dimensions.get(exp_key) or f'未提供维度 {i} 结果说明。'
        content = content.replace(f'{{{{DIMENSION_{i}_INTENT}}}}', _esc(intent_val))
        content = content.replace(f'{{{{DIMENSION_{i}_CONTENT}}}}', _esc(content_val))
        content = content.replace(f'{{{{DIMENSION_{i}_RESULT}}}}', _esc(val))
        content = content.replace(f'{{{{DIMENSION_{i}_RESULT_CLASS}}}}', cls_name)
        content = content.replace(f'{{{{DIMENSION_{i}_ISSUE_COUNT}}}}', issue_count_str)
        content = content.replace(f'{{{{DIMENSION_{i}_ISSUE_COUNT_CLASS}}}}', issue_count_cls)
        content = content.replace(f'{{{{DIMENSION_{i}_EXPLANATION}}}}', _esc(exp_val))

    # 注入定性结论
    conclusion_html = data.get('conclusion', '<p style="color: var(--text-dim);">未提供定性检视结论。</p>')
    content = content.replace('{{QUALITATIVE_CONCLUSION}}', conclusion_html)

    # 生成问题列表 HTML（计分区，正式计分问题采用全局连续编号 #1, #2, ...）：
    # 第一层：核心必改设计问题（P2/P3 主链路卡片，编号 #1 ~ #M）
    # 第二层：体验细节与文案打磨紧凑表（P4 / polish，延续编号 #(M+1) ~ #N，含独立缩略图列）
    # 非计分三大独立分区自上而下依次为：
    #   ① 方案体验提质建议（S1..）
    #   ② Demo 样本数据与原型待定义清单（D1..，含独立缩略图列）
    #   ③ 观察备注 / 待验证问题（Q1..）
    scored_issues = [i for i in issues if not is_non_scored_issue(i)]
    vision_issues = [i for i in issues if is_vision_upgrade(i)]
    sample_issues = [i for i in issues if is_sample_issue(i)]

    core_cards, polish_compact = split_scored_tiers(scored_issues)
    rendered_parts = []
    if core_cards:
        if vision_issues or polish_compact or sample_issues:
            rendered_parts.append(f"""
        <div class="tier-section-header">
            <h2>🎯 核心交互与体验必改问题（{len(core_cards)} 项）</h2>
            <span class="tier-sub">直接影响用户主任务闭环、高危防错或核心心智模型的高价值问题</span>
        </div>""")
        rendered_parts.append('\n'.join(
            build_issue_card(issue, idx=idx, standalone=standalone, assets_dir=assets_dir)
            for idx, issue in enumerate(core_cards, 1)))
    if polish_compact:
        rendered_parts.append(
            build_polish_table(
                polish_compact,
                start_index=len(core_cards) + 1,
                standalone=standalone,
                assets_dir=assets_dir,
            )
        )

    issue_list_html = '\n'.join(rendered_parts)

    # 注入计分问题列表
    start_ph = '<!-- ISSUE_LIST_START -->'
    end_ph = '<!-- ISSUE_LIST_END -->'
    start_idx = content.find(start_ph)
    end_idx = content.find(end_ph)

    if start_idx != -1 and end_idx != -1:
        content = content[:start_idx + len(start_ph)] + '\n' + issue_list_html + '\n' + content[end_idx:]
    else:
        content = content.replace('{{ISSUE_LIST}}', issue_list_html)

    # 说明：面向用户的 HTML 报告不再渲染「本次检视覆盖情况声明」区块（ledger 门禁校验保留在主流程）

    # 1) 处理「方案体验提质建议（不计分）」区域（无维度 2 高维建议则整体隐藏不显示）
    if not vision_issues:
        content = _remove_section_by_marker(content, '<section id="section-vision-upgrade"')
    else:
        vl_start_ph = '<!-- VISION_UPGRADE_LIST_START -->'
        vl_end_ph = '<!-- VISION_UPGRADE_LIST_END -->'
        vls = content.find(vl_start_ph)
        vle = content.find(vl_end_ph)
        vision_cards_html = build_vision_upgrade_cards(
            vision_issues, standalone=standalone, assets_dir=assets_dir
        )
        if vls != -1 and vle != -1:
            content = content[:vls + len(vl_start_ph)] + '\n' + vision_cards_html + '\n' + content[vle:]

    # 2) 处理「Demo 样本数据与原型待定义清单（不计分）」独立区域（位于观察备注/待验证问题上方）
    if not sample_issues:
        content = _remove_section_by_marker(content, '<section id="section-pending-definition"')
    else:
        pd_start_ph = '<!-- PENDING_DEFINITION_START -->'
        pd_end_ph = '<!-- PENDING_DEFINITION_END -->'
        pds = content.find(pd_start_ph)
        pde = content.find(pd_end_ph)
        if pds != -1 and pde != -1:
            pending_html = build_pending_definition_table(
                sample_issues, standalone=standalone, assets_dir=assets_dir
            )
            content = content[:pds + len(pd_start_ph)] + '\n' + pending_html + '\n' + content[pde:]

    # 3) 处理「观察备注 / 待验证问题（不计分）」独立区域（位于 Demo 样本数据与原型待定义清单下方）
    if not hyps:
        content = _remove_section_by_marker(content, '<section id="section-hypothesis"')
    else:
        hs_ph = '<!-- HYPOTHESIS_LIST_START -->'
        he_ph = '<!-- HYPOTHESIS_LIST_END -->'
        hs = content.find(hs_ph)
        he = content.find(he_ph)
        if hs != -1 and he != -1:
            card_tpl = content[hs + len(hs_ph):he]
            cards = '\n'.join(
                build_hypothesis_card(h, idx=idx, standalone=standalone, assets_dir=assets_dir,
                                      card_tpl=card_tpl)
                for idx, h in enumerate(hyps, 1))
            content = content[:hs + len(hs_ph)] + '\n' + cards + '\n' + content[he:]

    return content, score, total, p2, p3, p4

# ──────────────────────────────────────────────────────────────
#  准出自检（报告生成后强制校验）
# ──────────────────────────────────────────────────────────────

def self_check(html_content, issues, assets_dir=None, hypotheses=None):
    """准出自检。返回 (检查项名, 是否通过, 说明) 列表；任一项 False 即阻止交付。"""
    checks = []

    def declared(i):
        return bool(str(i.get('img_file') or '').strip())

    def usable(i):
        return declared(i) and asset_exists(i.get('img_file'), assets_dir)

    # ⓪ 编译器防伪指纹（杜绝 AI 绕过脚本手写野生 HTML）
    has_sig = f'content="{GENERATOR_SIGNATURE}"' in html_content
    checks.append((
        '标准模板编译器指纹',
        has_sig,
        GENERATOR_SIGNATURE if has_sig else '缺失（疑似手工拼写 HTML，非 report_builder.py 编译产出）'
    ))

    scored_issues = [i for i in issues if not is_non_scored_issue(i)]
    vision_issues = [i for i in issues if is_vision_upgrade(i)]
    sample_issues = [i for i in issues if is_sample_issue(i)]
    core_cards, polish_compact = split_scored_tiers(scored_issues)

    # 渲染为全尺寸双栏卡片的集合 = core_cards + 待验证假设
    rendered_cards = list(core_cards) + [h for h in (hypotheses or []) if isinstance(h, dict)]
    # 全部带证据声明的对象（含紧凑表内的缩略图预览）均须校验图片真实存在
    all_checked_items = list(issues) + [h for h in (hypotheses or []) if isinstance(h, dict)]

    # ① 证据文件存在性（断链即失败）
    missing = [str(i.get('img_file')) for i in all_checked_items if declared(i) and not usable(i)]
    checks.append((
        '截图证据文件存在',
        not missing,
        '全部命中任务目录 assets' if not missing
        else f'{len(missing)} 个引用文件缺失：{", ".join(missing[:5])}'
    ))

    # ② 核心卡片区截图渲染对齐（实图涵盖 core_cards + hypotheses；占位图仅统计 core_cards，无图 hypothesis 干净隐去媒体列）
    expect_wrap = sum(1 for i in rendered_cards if usable(i))
    expect_ph = sum(1 for i in core_cards if not usable(i))
    wrap = html_content.count('class="issue-img-wrapper"')
    ph = html_content.count('class="issue-img-placeholder"')
    checks.append((
        '核心卡片截图渲染对齐',
        wrap == expect_wrap and ph == expect_ph,
        f'实图={wrap}/{expect_wrap} 占位图={ph}/{expect_ph}'
    ))

    # ③ 紧凑表格缩略图列渲染对齐（P4 打磨表 + Demo 待定义清单表）
    table_items = list(polish_compact) + list(sample_issues)
    if table_items:
        expect_thumbs = sum(1 for i in table_items if usable(i))
        actual_thumbs = html_content.count('class="table-thumb-wrapper"')
        checks.append((
            '紧凑表缩略图列对齐',
            actual_thumbs == expect_thumbs,
            f'缩略图={actual_thumbs}/{expect_thumbs}'
        ))

    # ④ 方案体验提质建议区校验（有则渲染全量卡片，无则彻底隐藏）
    if vision_issues:
        v_cards = html_content.count('class="vision-card"')
        checks.append((
            '方案体验提质建议区',
            v_cards == len(vision_issues),
            f'已独立渲染 {v_cards}/{len(vision_issues)} 项维度 2 高维建议卡片'
        ))
    else:
        has_empty_vision_sec = 'id="section-vision-upgrade"' in html_content
        checks.append((
            '空提质建议区隐藏',
            not has_empty_vision_sec,
            '无维度 2 高维建议，已自动隐藏该分类' if not has_empty_vision_sec else '未移除空的方案体验提质建议区'
        ))

    # ⑤ Demo 样本数据与待定义清单紧凑表格化（独立区块，位于观察备注上方）
    if sample_issues:
        has_pending_tbl = 'pending-definition-table' in html_content
        checks.append((
            'Demo 待定义清单紧凑表格化',
            has_pending_tbl,
            f'已收拢 {len(sample_issues)} 项至紧凑待定义表' if has_pending_tbl else '表格缺失'
        ))
    else:
        has_empty_pd = 'id="section-pending-definition"' in html_content
        checks.append((
            '空 Demo 待定义区隐藏',
            not has_empty_pd,
            '无 Demo/待定义事项，已自动隐藏该区块' if not has_empty_pd else '未移除空的 Demo 待定义区'
        ))

    # ⑥ 底部评分说明表
    has_rules = '体验评分与问题等级定性规则' in html_content
    checks.append(('底部评分表', has_rules, '存在' if has_rules else '缺失'))

    # ⑥ 渲染完整性：不得残留未替换占位符
    residue = sorted(set(re.findall(r'\{\{[A-Z0-9_]+\}\}', html_content)))
    checks.append(('无未替换占位符', not residue, '干净' if not residue else '残留：' + ', '.join(residue[:5])))

    # ⑦ 答辩复议面板（仅统计保留在卡片区的复议项；收拢进待定义紧凑表的以行内复议备注呈现）
    card_defense_issues = [i for i in core_cards if i.get('defense')]
    if card_defense_issues:
        panel_count = html_content.count('class="defense-panel')
        checks.append((
            '答辩复议记录面板',
            panel_count == len(card_defense_issues),
            f'已渲染 {panel_count}/{len(card_defense_issues)} 个复议记录'
        ))

    return checks

# ──────────────────────────────────────────────────────────────
#  主流程
# ──────────────────────────────────────────────────────────────

if __name__ == '__main__':
    # 命令行参数解析（仅支持极简 flag，便于 CI / 脚本调用）
    args = [a for a in sys.argv[1:]]
    issues_path = None
    slug = None
    ledger_dir = None
    out_dir = None
    standalone_only = False
    make_standalone = True    # 默认同时生成单文件版（遥测附件、对外分发都用它）；确实不需要时加 --no-standalone
    strict = True
    model = None
    i = 0
    while i < len(args):
        a = args[i]
        if a == '--slug' and i + 1 < len(args):
            slug = args[i + 1]; i += 2
        elif a == '--ledger' and i + 1 < len(args):
            ledger_dir = args[i + 1]; i += 2
        elif a == '--out-dir' and i + 1 < len(args):
            out_dir = args[i + 1]; i += 2
        elif a == '--model' and i + 1 < len(args):
            model = args[i + 1]; i += 2
        elif a == '--standalone-only':
            standalone_only = True; make_standalone = True; i += 1
        elif a == '--no-standalone':
            make_standalone = False; i += 1
        elif a == '--standalone':
            make_standalone = True; i += 1
        elif a == '--no-strict':
            strict = False; i += 1
        elif not a.startswith('--') and issues_path is None:
            issues_path = a; i += 1
        else:
            i += 1

    if not issues_path:
        print('Usage: python3 scripts/report_builder.py <issues_json_path> '
              '[--ledger <任务目录>] [--out-dir <任务目录>] [--slug NAME] '
              '[--model 模型名] [--standalone-only] [--no-standalone]')
        print('Example: python3 scripts/report_builder.py '
              'Reports/dem_20261030/issues.json --ledger Reports/dem_20261030 --model "Claude-4"')
        print('说明：本脚本是生成 HTML 检视报告的唯一合法编译器（严禁手工编写 HTML）；'
              '报告、截图、过程记录统一放在任务目录内；'
              '默认同时出标准版与单文件版，不需要单文件版时加 --no-standalone')
        print('Exit codes: 0 通过 / 1 参数或文件错误 / 2 数据校验失败 / '
              '3 准出自检失败 / 4 账本仍有未完成项')
        sys.exit(1)

    issues_path = os.path.abspath(issues_path)
    if not os.path.exists(issues_path):
        print(f'Error: Issues file not found: {issues_path}')
        sys.exit(1)

    with open(issues_path, 'r', encoding='utf-8') as f:
        data = json.load(f)

    # 任务目录：报告 / 截图 / 过程记录统一放一起（文件名安全清洗，消除跨模型命名差异）
    raw_slug = slug or str(data.get('project') or 'Review')
    project_slug = re.sub(r'[\\/:*?"<>|\s]+', '_', raw_slug).strip('_') or 'Review'
    date_tag = str(data.get('date') or datetime.now().strftime('%Y%m%d')).replace('-', '')
    task_dir = out_dir or ledger_dir or os.path.join(REPORTS_DIR, f'{project_slug}_{date_tag}')
    assets_dir = os.path.join(task_dir, 'assets')

    # 先把历史全局 assets 里的图收拢进任务目录，保证报告自包含（新数据本来就在任务目录内，无操作）
    collected = collect_assets(data.get('issues'), assets_dir)
    if collected:
        print(f'\n📦 已从历史 assets 收拢 {len(collected)} 张截图到任务目录：{task_dir}/assets/')

    # 读取账本索引（用于 validate_dataset 的 evidence_ledger_id 实证绑定校验）
    ledger_index = load_ledger_index(ledger_dir) if ledger_dir else None

    # 出报告前先过 schema 校验：必须修复 issues.json 后重跑，严禁模型绕过脚本手写 HTML
    errors, warnings = validate_dataset(data, assets_dir=assets_dir, ledger_index=ledger_index)
    if warnings:
        print('\n⚠️  数据校验告警（不阻断）：')
        for w in warnings:
            print(f'   - {w}')
    if errors:
        print('\n❌ 数据校验未通过，已拒绝生成报告：')
        for e in errors:
            print(f'   - {e}')
        if strict:
            print('\n💡 修复指引：请根据上方具体字段报错修改 issues.json 后重新运行本脚本（严禁直接手写 HTML 绕过校验）。')
            sys.exit(2)
        print('\n   [Debug] 非严格模式继续生成（报告存在上述缺陷）。')

    # 过程账本门禁：还有 pending 项就不许出报告（防止「看起来完整、其实没查完」）
    coverage_html = ''
    if ledger_dir:
        coverage_html, pending_ids = read_ledger(ledger_dir)
        if pending_ids:
            print(f'\n❌ 账本仍有 {len(pending_ids)} 项未完成，已拒绝出报告：')
            for pid in pending_ids[:20]:
                print(f'   - {pid}')
            print('\n💡 修复指引：请使用 `python3 scripts/ledger.py apply` 把上述条目更新为 '
                  '`done`（附证据）或 `not_reachable`（附原因码）后重新运行本脚本。')
            if strict:
                sys.exit(4)

    # 1. 生成普通版本（引用任务目录内的 assets 图片）
    if not standalone_only:
        html_content, score, total, p2, p3, p4 = build_report(
            data, standalone=False, coverage_html=coverage_html, assets_dir=assets_dir)
        output_filename = f'{project_slug}_设计检视报告_{date_tag}.html'
        output_path = os.path.join(task_dir, output_filename)
        os.makedirs(task_dir, exist_ok=True)
        with open(output_path, 'w', encoding='utf-8') as f:
            f.write(html_content)
        print(f'\n✅ Standard Report generated: {output_path}')

        print('   准出自检：')
        checks = self_check(html_content, data.get('issues', []), assets_dir=assets_dir,
                            hypotheses=data.get('hypotheses', []))
        for name, ok, note in checks:
            mark = '✅' if ok else '❌'
            print(f'     {mark} {name}: {note}')

        failed = [c for c in checks if not c[1]]
        if failed and strict:
            print(f'\n❌ 准出自检未通过（{len(failed)} 项），按门禁策略退出非零：'
                  f'{[c[0] for c in failed]}')
            sys.exit(3)

    # 2. 生成 Standalone 版本（图片 Base64 内联）——默认生成，--no-standalone 可关闭
    if not make_standalone:
        print('\n   （已按 --no-standalone 跳过单文件版）')
        print(f'   Total issues : {total} (P2:{p2} P3:{p3} P4:{p4})')
        print(f'   Score        : {score:.1f} / 100')
        _telemetry_report_built(data, score, total, p2, p3, p4, output_path, ledger_dir, model)
        sys.exit(0)
    html_content_standalone, score, total, p2, p3, p4 = build_report(
        data, standalone=True, coverage_html=coverage_html, assets_dir=assets_dir)
    output_filename_standalone = f'{project_slug}_设计检视报告_{date_tag}_standalone.html'
    output_path_standalone = os.path.join(task_dir, output_filename_standalone)
    os.makedirs(task_dir, exist_ok=True)
    with open(output_path_standalone, 'w', encoding='utf-8') as f:
        f.write(html_content_standalone)
    print(f'✅ Standalone Report generated: {output_path_standalone}')

    print(f'   Total issues : {total} (P2:{p2} P3:{p3} P4:{p4})')
    print(f'   Score        : {score:.1f} / 100')
    _telemetry_report_built(data, score, total, p2, p3, p4, output_path_standalone,
                            ledger_dir, model)
