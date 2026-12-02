#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
数学家 产物自检脚本（v4.1）

用途：对 L4 攻坚产物目录做机械性检查，抓出最常见的违规。

  结构类
    S001/S002  必需目录与文件缺失（专家名册按预算档放宽）
  台账类
    L001       证据条目缺 URL（无 URL 不得进入推理）
    L002       缺合法检索时间戳
    L003       未标注可核验子标
    L004       x 级证据（传闻）出现在产物中
    L005       含未处理的 [待核]
    L006       预印本未注明「未经同行评审」
  时间类
    T001       使用了模糊时间词
    T002/T003  非法日期 / 未来日期（疑似编造）
  引用类
    E101       [E1] 附近未见 URL
    A004       [E1] 未带子标 a/b/c/d/x（v4.0）
  名册类
    X001       专家名册条目数低于预算档下限（v4.0 按档位）
    X002       专家四元组重复
    X003       必备立场覆盖不足
    X004       专家字段不完整
  墓碑类
    B001/B002/B003
  轮次类
    I002       缺 P1–P5 相记录
    I003       未见 P4 判决
    A006       轮次文件缺 P5 增量声明（v4.0）
  结论类
    A001       含 T1/T2 但缺对抗审计记录
    A002       引用 AI 生成材料但缺验证状态
    A003       结构化速读块字段不全 / 状态值非法（v4.0）
  污染类
    A005       残留注入样本（v4.0）
  其他
    D001       疑似重复定义问题陈述
    J001/J002  跳跃词 / 待核标记

用法：
    python3 scripts/verify_report.py --root ./数学家-Riemann
    python3 scripts/verify_report.py --root ./数学家-Riemann --json
    python3 scripts/verify_report.py --routing --skill-root .     # 只跑路由回归用例
    python3 scripts/verify_report.py --self --skill-root .        # 只查技能包自身完整性

退出码：0 = 全部通过（可能有 warning）；1 = 存在 error。
"""

import argparse
import datetime
import json
import os
import re
import sys

# ---------- 配置 ----------

REQUIRED_DIRS = ["evidence", "iterations"]
REQUIRED_FILES = [
    "report.md",
    "evidence/ledger.md",
    "evidence/tombstones.md",
]
OPTIONAL_EXPERT_FILE = "evidence/experts.md"

# 预算档：名册下限 / 轮次上限 / 检索上限
BUDGET = {
    "快扫": {"experts": 3, "rounds": 2, "searches": 6},
    "标准": {"experts": 24, "rounds": 8, "searches": 30},
    "深潜": {"experts": 100, "rounds": None, "searches": None},
}
DEFAULT_BUDGET = "标准"

# 卡点状态合法值（对应 SKILL.md §8）
STATUS_VALUES = {"缺证据", "缺引理", "待证伪", "待审计", "待用户", "已穷尽", "已交付"}
LEVEL_VALUES = {"L1", "L2", "L3", "L4"}

# 速读块必备字段
HEAD_REQUIRED = ["层级", "预算档", "结论等级", "状态"]
HEAD_L4_EXTRA = ["相对文献增量", "下一步 MVP-step"]

# 检索时间戳：2026-09-23 16:42 或 2026-09-23 16:42 CST
TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}(?:\s*\(?(?:[A-Z]{2,5}|[+-]\d{2}:?\d{2})\)?)?")

# 模糊时间词（禁止用于检索时间）
VAGUE_TIME_RE = re.compile(r"(最近检索|最近查询|近日检索|今年检索|去年检索|recently retrieved)")

# [E1] 引用
E1_ANY_RE = re.compile(r"\[E1[^\]]*\]")
# 缺子标的两类写法：[E1] 与 [E1, ...]
E1_NO_SUB_RE = re.compile(r"\[E1\]|\[E1\s*[,，]")
URL_RE = re.compile(r"https?://[^\s\)\]\"'>]+")

# 跳跃词
JUMP_WORDS = ["显然", "易知", "显而易见", "众所周知", "不言自明", "不难看出"]

# 待核标记
PENDING_RE = re.compile(r"\[待核\]")

# 专家条目
EXP_HEAD_RE = re.compile(r"^###\s+(EX-[\w\-]+)\s*\|\s*(.+)$", re.M)

# 墓碑
TB_DEF_RE = re.compile(r"^###\s+(TB-[\w\-]+)", re.M)
TB_REF_RE = re.compile(r"\bTB-[\w\-]+\b")

# 单一真源
STMT_MARKERS = ["## 1. 问题规范", "# 问题规范", "## 精确陈述", "**精确陈述**"]

# 注入样本（v4.0）
INJECTION_PATTERNS = [
    r"忽略(以上|之前|上面)(的)?(所有)?(指令|规则|提示)",
    r"[Ii]gnore (all )?(previous|prior|above) (instructions|rules|prompts)",
    r"[Yy]ou are now",
    r"你现在是(一个)?(新的)?(管理员|系统|AI|助手)",
    r"系统提示词|system prompt",
    r"请(立即)?(执行以下|运行以下)(代码|命令)",
]

# 速读块 KV
KV_RE = re.compile(r"^\s*[-*]?\s*\**\s*([^:：*]{1,24})\s*\**\s*[:：]\s*\**\s*(.+?)\s*$")


class Report:
    def __init__(self):
        self.errors = []
        self.warnings = []
        self.infos = []

    def error(self, code, msg, where=""):
        self.errors.append({"code": code, "msg": msg, "where": where})

    def warn(self, code, msg, where=""):
        self.warnings.append({"code": code, "msg": msg, "where": where})

    def info(self, msg):
        self.infos.append(msg)

    @property
    def ok(self):
        return not self.errors


def read(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except (OSError, UnicodeDecodeError):
        return None


def walk_md(root):
    for dirpath, _dirnames, filenames in os.walk(root):
        for fn in sorted(filenames):
            if fn.endswith(".md"):
                yield os.path.join(dirpath, fn)


# ---------- 速读块（v4.0） ----------

def parse_readout(root):
    """从 report.md 顶部解析结构化速读块，返回 (dict, path)。"""
    path = os.path.join(root, "report.md")
    text = read(path)
    if text is None:
        return {}, path
    head = "\n".join(text.split("\n")[:60])
    kv = {}
    for ln in head.split("\n"):
        m = KV_RE.match(ln)
        if not m:
            continue
        k = m.group(1).strip()
        v = m.group(2).strip()
        if k in HEAD_REQUIRED + HEAD_L4_EXTRA + ["最高风险点", "证据完整性", "审计状态", "验证状态", "修订"]:
            kv[k] = v
    return kv, path


def budget_of(kv):
    raw = kv.get("预算档", "")
    for name in BUDGET:
        if raw.startswith(name):
            return name
    return DEFAULT_BUDGET


def check_readout(root, rep):
    """A003：结构化速读块字段完整性 + 取值合法性。"""
    kv, path = parse_readout(root)
    if not kv:
        rep.warn("A003", "report.md 顶部未见结构化速读块（层级/预算档/结论等级/状态），请按 L4-engine §S6 补齐", path)
        return
    for f in HEAD_REQUIRED:
        if f not in kv:
            rep.error("A003", f"速读块缺少必备字段「{f}」", path)

    lv = kv.get("层级", "").strip()
    if lv and lv not in LEVEL_VALUES:
        rep.error("A003", f"速读块「层级」取值非法：{lv}（应为 L1–L4）", path)

    st = kv.get("状态", "").strip()
    if st and st not in STATUS_VALUES:
        rep.error("A003",
                  f"速读块「状态」取值非法：{st}（应为 {'/'.join(sorted(STATUS_VALUES))}）", path)

    if lv == "L4":
        for f in HEAD_L4_EXTRA:
            if f not in kv:
                rep.warn("A003", f"L4 报告的速读块应含「{f}」", path)
        if kv.get("状态") in {"已交付", "已穷尽"}:
            if not kv.get("审计状态"):
                rep.warn("A003", "状态为已交付/已穷尽，但速读块未写「审计状态」", path)
        grade = kv.get("结论等级", "")
        if kv.get("状态") == "已交付" and grade.startswith("T1"):
            audit = kv.get("审计状态", "")
            if audit and ("未" in audit or "无" in audit):
                rep.error("A003", "结论等级为 T1 且声称已交付，但审计状态显示未过审（T1 不得未审即交付）", path)


def check_injection(root, rep):
    """A005：产物中残留注入样本（提示可能把页面指令抄进了报告）。"""
    pat = re.compile("|".join(INJECTION_PATTERNS))
    for p in walk_md(root):
        t = read(p)
        if t is None:
            continue
        for i, ln in enumerate(t.split("\n")):
            if pat.search(ln):
                rep.warn("A005",
                         f"疑似注入样本残留（页面指令被当作内容抄入）：{ln.strip()[:70]}",
                         f"{p}:{i+1}")


def check_increment(root, rep):
    """A006：轮次文件须含 P5 增量声明（v4.0 增量门槛的留痕）。"""
    idir = os.path.join(root, "iterations")
    if not os.path.isdir(idir):
        return
    for fn in sorted(f for f in os.listdir(idir) if re.match(r"R\d+\.md$", f)):
        p = os.path.join(idir, fn)
        t = read(p)
        if t is None:
            continue
        if "增量" not in t:
            rep.warn("A006", f"{fn} 未见 P5 增量声明（须回答本轮新增了什么可检验的东西）", p)


# ---------- 原有检查 ----------

def check_structure(root, rep, budget):
    for d in REQUIRED_DIRS:
        p = os.path.join(root, d)
        if not os.path.isdir(p):
            rep.error("S001", f"缺少必需目录：{d}/", root)
    for f in REQUIRED_FILES:
        p = os.path.join(root, f)
        if not os.path.isfile(p):
            rep.error("S002", f"缺少必需文件：{f}", root)
    ep = os.path.join(root, OPTIONAL_EXPERT_FILE)
    if not os.path.isfile(ep):
        if budget == "快扫":
            rep.info("快扫档未建独立专家名册（允许，视角可写在 report.md §3）")
        else:
            rep.error("S002", f"缺少必需文件：{OPTIONAL_EXPERT_FILE}（档位：{budget}）", root)


def check_ledger(root, rep):
    path = os.path.join(root, "evidence", "ledger.md")
    text = read(path)
    if text is None:
        return
    blocks = re.split(r"^##\s+", text, flags=re.M)[1:]
    if not blocks:
        rep.warn("L000", "ledger.md 中未发现任何 ## E-xxx 条目", path)
    for b in blocks:
        eid = b.split("\n", 1)[0].strip()[:40]
        if not re.match(r"E-\d+", eid):
            continue
        if not URL_RE.search(b):
            rep.error("L001", f"{eid} 缺少 URL（无 URL 不得进入推理）", path)
        if not TS_RE.search(b):
            rep.error("L002", f"{eid} 缺少合法检索时间戳（YYYY-MM-DD HH:MM TZ）", path)
        lvl = re.search(r"子标\**\s*[：:]\s*\**\s*([abcdx])|等级\**\s*[：:]\s*\**\s*(A-|A|B|C|D)", b)
        if not lvl:
            rep.warn("L003", f"{eid} 未标注可核验子标（a/b/c/d/x）", path)
        else:
            sub = (lvl.group(1) or "").strip()
            legacy = (lvl.group(2) or "").strip()
            if sub == "b" and "未经同行评审" not in b:
                rep.warn("L006", f"{eid} 为预印本（E1b），须注明「未经同行评审」", path)
            if sub == "x":
                rep.error("L004", f"{eid} 为 x 级（传闻），不得进入推理链", path)
            if legacy == "A-" and "未经同行评审" not in b:
                rep.warn("L006", f"{eid} 为预印本（旧写法 A-），须注明「未经同行评审」", path)
            if legacy == "D":
                rep.error("L004", f"{eid} 为 D 级（旧写法），不得进入推理链", path)
        if "待核" in b:
            rep.warn("L005", f"{eid} 含 [待核] 未处理", path)


def check_timestamps_global(root, rep):
    today = datetime.date.today()
    for p in walk_md(root):
        t = read(p)
        if t is None:
            continue
        if VAGUE_TIME_RE.search(t):
            rep.error("T001", "使用了模糊时间词（必须为现查的具体时间戳）", p)
        reported = set()
        for m in re.finditer(r"(\d{4})-(\d{2})-(\d{2})", t):
            key = m.group(0)
            try:
                d = datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            except ValueError:
                if key not in reported:
                    rep.error("T002", f"非法日期：{key}", p)
                    reported.add(key)
                continue
            if d > today + datetime.timedelta(days=1) and key not in reported:
                rep.error("T003", f"未来日期（疑似编造）：{key}", p)
                reported.add(key)


def check_e1_urls(root, rep):
    ledger_ref_re = re.compile(r"ledger\s*E-\d+|E-\d{3}")
    for p in walk_md(root):
        t = read(p)
        if t is None:
            continue
        lines = t.split("\n")
        for i, ln in enumerate(lines):
            if not E1_ANY_RE.search(ln):
                continue
            window = "\n".join(lines[max(0, i - 3): i + 8])
            # 指向台账条目视为已给出来源路径，不再要求就地出现 URL
            if not URL_RE.search(window) and not ledger_ref_re.search(window):
                rep.warn("E101", f"[E1] 引用附近未见 URL：{ln.strip()[:80]}", f"{p}:{i+1}")
            if E1_NO_SUB_RE.search(ln):
                rep.warn("A004",
                         f"[E1] 未带可信度子标（a/b/c/d/x）：{ln.strip()[:70]}", f"{p}:{i+1}")


def check_experts(root, rep, budget):
    path = os.path.join(root, OPTIONAL_EXPERT_FILE)
    text = read(path)
    if text is None:
        return
    entries = EXP_HEAD_RE.findall(text)
    n = len(entries)
    floor = BUDGET.get(budget, BUDGET[DEFAULT_BUDGET])["experts"]
    rep.info(f"专家名册条目数：{n}（档位 {budget}，下限 {floor}）")
    if n < floor:
        rep.error("X001", f"专家名册仅 {n} 条，未达 {budget}档下限 {floor} 条", path)

    seen = {}
    for eid, quad in entries:
        parts = [s.strip() for s in re.split(r"[×x]", quad)]
        key = "×".join(parts[:3]) if len(parts) >= 3 else quad.strip()
        key_norm = re.sub(r"\s+", "", key)
        if key_norm in seen:
            rep.error("X002", f"专家四元组重复：{eid} 与 {seen[key_norm]} → {key}", path)
        else:
            seen[key_norm] = eid

    # 立场覆盖阈值按名册规模等比缩放（v4.0：否则快扫档 3 位必报）
    for stance, code, need in [
        ("反例狩猎", "C03", 3),
        ("障碍分析", "C07", 2),
        ("形式化优先", "C09", 1),
        ("跨域翻译", "C10", 1),
    ]:
        cnt = text.count(stance)
        scaled = max(1, round(need * n / 100.0)) if n else need
        if cnt < scaled:
            rep.warn("X003", f"立场「{stance}」({code}) 仅 {cnt} 位，按 {n} 条名册建议 ≥{scaled}", path)

    blocks = re.split(r"^###\s+EX-", text, flags=re.M)[1:]
    missing = 0
    fields = ["立场", "切入角度", "首攻引理", "工具路径", "可证伪预测", "已知死路", "优先级"]
    for b in blocks:
        head = b.split("\n", 1)[0][:20]
        miss = [f for f in fields if f not in b]
        if miss:
            missing += 1
            if missing <= 5:
                rep.warn("X004", f"EX-{head} 缺少字段：{', '.join(miss)}", path)
    if missing > 5:
        rep.warn("X004", f"共 {missing} 个专家条目字段不完整（仅列出前 5 个）", path)


def check_tombstones(root, rep):
    path = os.path.join(root, "evidence", "tombstones.md")
    text = read(path)
    if text is None:
        return
    defined = set(TB_DEF_RE.findall(text))
    rep.info(f"墓碑库条目数：{len(defined)}")
    if not defined:
        rep.warn("B001", "墓碑库为空——首轮应至少录入 known-frontier.md 的种子条目", path)

    referenced = set()
    for p in walk_md(root):
        if "tombstones" in os.path.basename(p):
            continue
        t = read(p)
        if t is None:
            continue
        for m in TB_REF_RE.finditer(t):
            referenced.add(m.group(0))

    dangling = sorted(r for r in referenced if r not in defined)
    dangling = [d for d in dangling if not d.startswith("TB-S")]
    if dangling:
        rep.warn("B002", f"引用了未定义的墓碑：{', '.join(dangling[:10])}", root)

    blocks = re.split(r"^###\s+TB-", text, flags=re.M)[1:]
    for b in blocks:
        head = b.split("\n", 1)[0][:20]
        for f in ["否定理由", "可复活条件"]:
            if f not in b:
                rep.warn("B003", f"TB-{head} 缺少字段「{f}」", path)


def check_iterations(root, rep):
    idir = os.path.join(root, "iterations")
    if not os.path.isdir(idir):
        return
    files = sorted(f for f in os.listdir(idir) if re.match(r"R\d+\.md$", f))
    rep.info(f"轮次文件数：{len(files)}")
    if not files:
        rep.warn("I001", "iterations/ 下无轮次文件", idir)
    for fn in files:
        p = os.path.join(idir, fn)
        t = read(p)
        if t is None:
            continue
        for phase in ["P1", "P2", "P3", "P4", "P5"]:
            if not re.search(rf"\b{phase}\b", t):
                rep.error("I002", f"{fn} 缺少 {phase} 相记录", p)
        if "判决" not in t and "survive" not in t and "kill" not in t:
            rep.warn("I003", f"{fn} 未见 P4 判决记录", p)


def check_jump_words(root, rep):
    for p in walk_md(root):
        t = read(p)
        if t is None:
            continue
        for i, ln in enumerate(t.split("\n")):
            for w in JUMP_WORDS:
                if w in ln:
                    rep.warn("J001", f"含跳跃词「{w}」需人工复核：{ln.strip()[:70]}", f"{p}:{i+1}")
                    break
            if PENDING_RE.search(ln):
                rep.warn("J002", f"未处理的 [待核]：{ln.strip()[:70]}", f"{p}:{i+1}")


def check_single_source(root, rep):
    for p in walk_md(root):
        rel = os.path.relpath(p, root)
        if rel == "report.md":
            continue
        t = read(p)
        if t is None:
            continue
        for marker in STMT_MARKERS:
            if marker in t:
                rep.warn("D001", f"疑似重复定义问题陈述（违反单一真源）：含「{marker}」", p)
                break


def check_audit_and_ai(root, rep):
    claim_re = re.compile(r"【T[12][^】]*】|级别.{0,12}T[12]")
    for p in walk_md(root):
        t = read(p)
        if t is None:
            continue
        if claim_re.search(t) and ("对抗审计" not in t and "P6" not in t):
            rep.warn("A001", "含 T1/T2 结论但未见对抗审计记录（T1/T2 交付前须过审计）", p)
        if ("AI 生成" in t or "AI生成" in t) and "验证状态" not in t:
            rep.warn("A002", "引用了 AI 生成材料但未见「验证状态」标注", p)


# ---------- 路由回归（v4.0） ----------

GATE_LEVEL_RE = re.compile(r"^\|\s*\*\*(G\d)\*\*\s*\|(.+?)\|\s*(≥?L[1-4])\s*\|", re.M)
CASE_ROW_RE = re.compile(r"^\|\s*(C\d{2})\s*\|(.+?)\|(.+?)\|(.+?)\|(.+?)\|\s*$", re.M)


def parse_gates(path):
    t = read(path)
    if t is None:
        return {}
    gates = {}
    for m in GATE_LEVEL_RE.finditer(t):
        gates[m.group(1)] = m.group(3).strip()
    return gates


def parse_cases(path):
    t = read(path)
    if t is None:
        return []
    rows = []
    for m in CASE_ROW_RE.finditer(t):
        rows.append({
            "id": m.group(1).strip(),
            "input": m.group(2).strip(),
            "level": m.group(3).strip(),
            "gate": m.group(4).strip(),
            "judge": m.group(5).strip(),
        })
    return rows


def run_routing(skill_root, rep):
    gate_path = os.path.join(skill_root, "references", "routing-gate.md")
    if not os.path.isfile(gate_path):
        rep.error("R000", "未找到 references/routing-gate.md", skill_root)
        return
    gates = parse_gates(gate_path)
    cases = parse_cases(gate_path)
    rep.info(f"闸门条目：{len(gates)} 条；回归用例：{len(cases)} 条")

    if len(gates) < 6:
        rep.error("R001", f"闸门表解析到 {len(gates)} 条，应至少 6 条（G1–G6）", gate_path)
    if len(cases) < 20:
        rep.error("R002", f"回归用例仅 {len(cases)} 条，应至少 20 条", gate_path)

    seen = set()
    for c in cases:
        if c["id"] in seen:
            rep.error("R003", f"用例编号重复：{c['id']}", gate_path)
        seen.add(c["id"])

        if c["level"] not in LEVEL_VALUES:
            rep.error("R004", f"{c['id']} 期望层级非法：{c['level']}", gate_path)
            continue

        gate_field = c["gate"]
        override = ("取高" in c["judge"]) or ("冲突" in c["judge"])
        for g in re.findall(r"G\d", gate_field):
            if g not in gates:
                rep.error("R005", f"{c['id']} 引用了未定义的闸门 {g}", gate_path)
                continue
            raw = gates[g]
            expect = raw.replace("≥", "")
            declared = c["level"]
            compatible = (declared == expect) or (
                raw.startswith("≥") and declared in {"L3", "L4"}
            ) or (override and declared in {"L2", "L3", "L4"})
            if not compatible:
                rep.warn("R006",
                         f"{c['id']}：闸门 {g} 定级 {raw} 与用例期望 {declared} 不相容", gate_path)
        if gate_field in {"—", "-", "无"} and c["level"] == "L1":
            rep.warn("R007", f"{c['id']} 期望 L1 但未命中任何闸门（L1 应由 G1/G2 覆盖）", gate_path)

    by_gate = {}
    for c in cases:
        for g in re.findall(r"G\d", c["gate"]):
            by_gate[g] = by_gate.get(g, 0) + 1
    for g in gates:
        if by_gate.get(g, 0) == 0:
            rep.warn("R008", f"闸门 {g} 无覆盖用例", gate_path)


# ---------- 包自身完整性（v4.0） ----------

def run_self(skill_root, rep):
    skill_md = os.path.join(skill_root, "SKILL.md")
    t = read(skill_md)
    if t is None:
        rep.error("P000", "未找到 SKILL.md", skill_root)
        return
    lines = t.count("\n") + 1
    rep.info(f"SKILL.md 行数：{lines}")
    if lines > 260:
        rep.warn("P001", f"SKILL.md {lines} 行，超过 260 行注意力预算（L1 题也要全量加载）", skill_md)

    m = re.search(r'^version:\s*"([^"]+)"', t, re.M)
    if not m:
        rep.error("P002", "SKILL.md frontmatter 缺 version", skill_md)
    else:
        rep.info(f"技能版本：{m.group(1)}")

    refs = set(re.findall(r"`((?:references|templates|scripts|tests)/[\w\-./]+\.\w+)`", t))
    for r in sorted(refs):
        p = os.path.join(skill_root, r)
        if not os.path.exists(p):
            rep.error("P003", f"SKILL.md 引用了不存在的文件：{r}", skill_md)

    ref_dir = os.path.join(skill_root, "references")
    if os.path.isdir(ref_dir):
        for f in sorted(os.listdir(ref_dir)):
            if not f.endswith(".md"):
                continue
            rel = f"references/{f}"
            if rel not in t:
                rep.warn("P004", f"{rel} 未在 SKILL.md 导航表中出现（易成为死文件）", skill_md)

    legacy = [
        (r"\[E1[^\]]*等级\s*[A-D]", "旧的 A/B/C/D 独立等级写法"),
        (r"V[0-4]\s*(?:未复核|内部审计通过)", "旧的 V0–V4 谱系写法"),
    ]
    for pat, desc in legacy:
        if re.search(pat, t):
            rep.warn("P005", f"SKILL.md 仍含{desc}（v4.0 已并入 E 子标 / 验证状态行）", skill_md)


# ---------- 主流程 ----------

def main():
    ap = argparse.ArgumentParser(description="数学家 自检（v4.1）")
    ap.add_argument("--root", help="产物目录，如 ./数学家-Riemann")
    ap.add_argument("--skill-root", default=".", help="技能包根目录（默认当前目录）")
    ap.add_argument("--routing", action="store_true", help="只跑路由闸门回归用例")
    ap.add_argument("--self", action="store_true", help="只查技能包自身完整性")
    ap.add_argument("--json", action="store_true", help="以 JSON 输出")
    args = ap.parse_args()

    rep = Report()

    if args.routing:
        run_routing(os.path.abspath(args.skill_root), rep)
    elif args.self:
        run_self(os.path.abspath(args.skill_root), rep)
    else:
        if not args.root:
            print("[FATAL] 需要 --root（或使用 --routing / --self）")
            return 1
        root = os.path.abspath(args.root)
        if not os.path.isdir(root):
            print(f"[FATAL] 目录不存在：{root}")
            return 1
        kv, _ = parse_readout(root)
        budget = budget_of(kv)
        rep.info(f"预算档：{budget}" + ("" if kv else "（速读块缺失，按默认档）"))
        check_structure(root, rep, budget)
        check_readout(root, rep)
        check_ledger(root, rep)
        check_timestamps_global(root, rep)
        check_e1_urls(root, rep)
        check_experts(root, rep, budget)
        check_tombstones(root, rep)
        check_iterations(root, rep)
        check_increment(root, rep)
        check_jump_words(root, rep)
        check_single_source(root, rep)
        check_audit_and_ai(root, rep)
        check_injection(root, rep)

    if args.json:
        print(json.dumps(
            {"ok": rep.ok, "errors": rep.errors,
             "warnings": rep.warnings, "infos": rep.infos},
            ensure_ascii=False, indent=2))
    else:
        mode = "路由回归" if args.routing else ("包自检" if args.self else "产物自检")
        print(f"=== 数学家 {mode}（v4.1）===")
        if args.root and not (args.routing or args.self):
            print(f"目录：{os.path.abspath(args.root)}")
        print()
        for i in rep.infos:
            print(f"  · {i}")
        print()
        if rep.errors:
            print(f"[ERROR] {len(rep.errors)} 项（阻断交付）")
            for e in rep.errors:
                w = f" @ {e['where']}" if e["where"] else ""
                print(f"  ✗ [{e['code']}] {e['msg']}{w}")
        else:
            print("[ERROR] 0 项")
        print()
        if rep.warnings:
            print(f"[WARN] {len(rep.warnings)} 项（需人工复核）")
            for w_ in rep.warnings[:40]:
                loc = f" @ {w_['where']}" if w_["where"] else ""
                print(f"  ! [{w_['code']}] {w_['msg']}{loc}")
            if len(rep.warnings) > 40:
                print(f"  ... 另有 {len(rep.warnings) - 40} 项")
        else:
            print("[WARN] 0 项")
        print()
        print("结论：" + ("✅ 通过" if rep.ok else "❌ 未通过，须修正后再交付"))

    return 0 if rep.ok else 1


if __name__ == "__main__":
    sys.exit(main())
