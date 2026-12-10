"""Git 提交信息归一：模型只提供内容，格式与票号由程序决定。

修缺陷的会话里，模型对 ``commitMessage`` 的自由发挥不稳定：实测同一批 4 个
提交出现四种排版（票号在标题括号里、在正文单独一行、接在标题末尾无括号），
其中一票还把 ``BGCM2026091602514`` 写成了 ``BGCM2026092514``。

所以这里不校验"模型写对了没有"，而是**重写**：保留模型给的技术描述，
统一成 ``fix(<scope>): <subject> (<defectId>)``，票号一律用程序手里的真值。
"""

from __future__ import annotations

import re

# 缺陷单号识别**宁可宽松**：漏掉一个，末尾就会出现两个票号。
# 不能靠 ``\b``——中文紧邻（「关联BGCM...的回归」）没有词边界。
# 先抓「像编号的整段 token」，再由回调按「含字母 + 数字总数 ≥ 8」判定，
# 这样 ``BGCM-20260916-02416`` 这种分段写法也能整段抹掉。
_TICKET_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:[-_][A-Za-z0-9]+)*[-_]?")
_MIN_TICKET_DIGITS = 8
_CONVENTIONAL = re.compile(
    r"^(feat|fix|chore|refactor|perf|test|docs|build|ci|style)(\([^)]*\))?:\s*",
    re.I,
)
_EMPTY_BRACKETS = re.compile(r"\s*[\(（]\s*[\)）]\s*$")
# 标题总长上限（含末尾票号）。Git 和多数评审平台的列表都会被更长的标题挤掉。
TITLE_MAX = 100


def _strip_ticket_ids(text: str, defect_id: str = "") -> str:
    """抹掉票号，并把因此产生的双空格/首尾空格收拢。

    两步，都刻意放宽：

    1. 先按本票精确形态去重（含 ``(D1)`` 这种短票号，正则覆盖不到）；
       这一步永远安全，因为只知道「这一票」的编号。
    2. 再用宽松正则抹掉其他像票号的串。宁可多抹——抹掉的内容只是重复信息，
       而漏抹会在标题末尾留下两个编号，更容易误导人。
    """
    if defect_id:
        # 只删「单独出现」的票号，不能碰单词内部：短票号如 ``D2`` 会命中
        # ``apply`` 里的 ``p`` 之后那一位，直接 replace 会把词啃掉。
        bare = re.compile(rf"(?<![A-Za-z0-9]){re.escape(defect_id)}(?![A-Za-z0-9])", re.I)
        for pattern in (f"({defect_id})", f"（{defect_id}）", f"[{defect_id}]", f"【{defect_id}】"):
            text = text.replace(pattern, " ")
        text = bare.sub(" ", text)

    def _drop(match: re.Match[str]) -> str:
        token = match.group(0)
        # 必须含字母且数字不少于 8 位，避免把 ``fix`` ``20260916`` 这类抹掉
        if not re.search(r"[A-Za-z]", token):
            return token
        if sum(ch.isdigit() for ch in token) < _MIN_TICKET_DIGITS:
            return token
        return ""

    return re.sub(r"[ \t]{2,}", " ", _TICKET_TOKEN.sub(_drop, text)).strip()


def _tidy(text: str) -> str:
    # 标题是单行场景：先压平所有空白，再修标点前的空格和空括号
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"\s+([,，。;；:：])", r"\1", text)
    text = _EMPTY_BRACKETS.sub("", text.strip())
    # 只去掉首尾的破折号/连字符/空白；冒号属于 ``fix:`` 这类前缀，不能 strip
    return text.strip(" -—\t")


def _truncate(text: str, max_len: int) -> str:
    """按字符截断单行长文本，留一个省略号。"""
    if len(text) <= max_len:
        return text
    return text[: max(0, max_len - 1)].rstrip() + "…"


def normalize_commit_message(raw: str | None, defect_id: str) -> str:
    """把模型给的提交信息整理成固定格式。

    - 标题统一为 ``<type>(<scope>): <subject> (<defectId>)``
    - 模型若没写 conventional 前缀，补 ``fix:``
    - 标题/正文里出现的任何票号都会被抹掉，只保留末尾程序写入的那个
    - 正文只保留非空行；只剩票号的行直接丢弃
    """
    # 用空行切分：第一段是标题（可能被模型折成几行），其余是正文。
    body_lines: list[str] = []
    subject = ""
    if raw:
        blocks = re.split(r"\n\s*\n", raw.strip())
        head_lines = [ln.strip() for ln in blocks[0].splitlines() if ln.strip()]
        subject = " ".join(head_lines)
        for block in blocks[1:]:
            body_lines.extend(ln.strip() for ln in block.splitlines() if ln.strip())

    # 先拆前缀再抹票号：模型会把票号当 scope（``fix(MF1):``），先抹的话前缀
    # 变成 ``fix :`` 失配，又被补一个 ``fix:``。
    prefix = _CONVENTIONAL.match(subject)
    if prefix:
        scope = _strip_ticket_ids((prefix.group(2) or "")[1:-1], defect_id)
        head = f"{prefix.group(1)}({scope}): " if scope else f"{prefix.group(1)}: "
        subject = head + _strip_ticket_ids(subject[prefix.end():], defect_id)
    else:
        subject = _strip_ticket_ids(subject, defect_id)
        subject = f"fix: {subject}" if subject else "fix: repair defect"
    subject = _tidy(subject)
    if not subject:
        subject = "fix: repair defect"
    # 标题里可能只剩前缀（如 ``fix:``），补个占位避免空标题
    if re.fullmatch(r"[a-z]+(\([^)]*\))?:", subject):
        subject += " repair defect"

    body: list[str] = []
    for line in body_lines:
        cleaned = _tidy(_strip_ticket_ids(line, defect_id))
        if cleaned:
            body.append(cleaned)

    # 先留足票号与空格的位，再截标题，保证末尾票号永远完整可见
    suffix = f" ({defect_id})"
    subject = _truncate(subject, TITLE_MAX - len(suffix))
    headline = f"{subject}{suffix}"
    return "\n\n".join(part for part in (headline, "\n".join(body)) if part)
