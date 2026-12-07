"""Extract routing inputs during existing ticket assembly.

纯规则、0 LLM、不读目标仓：只从票面已有的字段里挑出**逐字子串**作检索线索，
绝不编造路径或接口。线索的 ``source`` 记它来自哪个票面字段——同一条中文文案
出现在不同字段（不同业务上下文）时据此保持区分。
"""

from hashlib import sha256
import re

from bugfix_contracts.defect_batch import BatchTicket
from bugfix_contracts.routing import AcceptanceCriterion, SearchHint

MAX_HINTS = 12
"""线索条数上限。高信号短标识排在前，超出时先丢被截断的长字段原文。"""

MAX_HINT_TEXT = 240
"""单条线索长度上限，与契约 ``SearchHint.text`` 的 ``max_length`` 一致。"""

_NUMBERED_ITEM = re.compile(r"^\s*\d+[.)、]\s*(.+)$")

# 逐字子串提取器。全部要求 ASCII 字母开头或带引号，避免把中文标点、分数、
# 时间（10:30）、URL scheme 误当成标识。
_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s，。；、）)]*")
# 至少两段：中文票面里「域名/IP」「A/B」用单段斜杠表示「或」，只有 /a/b 这种
# 多段形式才是真路由。
_ROUTE = re.compile(r"(?<![A-Za-z0-9_:/])/(?:[A-Za-z0-9_-]+/)+[A-Za-z][A-Za-z0-9_-]*")
_CHANNEL = re.compile(
    r"(?<![A-Za-z0-9_:/])[A-Za-z][A-Za-z0-9_-]{1,31}:[A-Za-z][A-Za-z0-9_-]{1,31}(?![A-Za-z0-9_:])"
)
_ERROR_CODE = re.compile(r"\b(?:E\d{2,5}|ERR[-_]?\d{2,5}|CODE[-_]?\d{2,5})\b")
_QUOTED = re.compile(r"“([^”\n]{1,80})”|「([^」\n]{1,80})」|\"([^\"\n]{1,80})\"")
_PLATFORM = re.compile(
    r"(?<![A-Za-z0-9])(?:PC|移动端|手机端|APP|App|H5|Android|iOS|小程序|桌面端|Web)(?![A-Za-z0-9])"
)

_IDENTIFIERS = (_ROUTE, _CHANNEL, _ERROR_CODE, _PLATFORM)

_SOURCE_FIELDS = ("testModule", "title", "steps", "observed", "expected")


def _collapse(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _url_path(match: re.Match[str]) -> str:
    """把 URL 换成它的路径段；无路径时换成空格。"""
    path = match.group(0).split("://", 1)[1]
    slash = path.find("/")
    return path[slash:] if slash >= 0 else " "


def _identifiers(text: str) -> list[str]:
    """逐字挑出票面里的高信号标识，按出现顺序去重。

    URL 的 scheme 与域名先剔除，只留路径段：域名不是路由，留着会产出
    ``/example`` 这类假线索。URL 路径整体记一条——它的末段可能是纯数字，
    交给 ``_ROUTE`` 会被截断成 ``/replay``。
    """
    found: list[str] = []
    for url in _URL.finditer(text):
        path = _url_path(url)
        if path.strip():
            found.append(path)
    for pattern in _IDENTIFIERS:
        for match in pattern.finditer(_URL.sub(_url_path, text)):
            found.append(match.group(0))
    for match in _QUOTED.finditer(text):
        found.append(next(group for group in match.groups() if group is not None))
    return list(dict.fromkeys(found))


def _split_numbered(expected: str) -> list[str] | None:
    """把内联编号项切成多条目标；不是编号列表时返回 ``None``。

    ``distill._section_after`` 已把换行压成空格并吞掉首项编号，多行编号项到
    这里形如「A 2. B」「A2、B」「1. A 2. B」。分隔符前不要求空格——真实票面
    三种形态都出现过。要求至少一个编号标记且切出两项非空，否则宁可整段保留
    （并标 ``compound_expected``）也不猜。
    """
    parts = re.split(r"\d+[.)、]\s*", expected)
    outcomes = [part.strip() for part in parts if part.strip()]
    if len(parts) < 2 or len(outcomes) < 2:
        return None
    return outcomes


def populate_routing_inputs(ticket: BatchTicket) -> BatchTicket:
    """给票面补 ``acceptanceCriteria`` / ``searchHints`` / ``hintReasons``。

    幂等：同一张票重复调用结果相同。

    Args:
        ticket: 已组装的 ``BatchTicket``（字段可能全空）。

    Returns:
        带路由输入的票面副本；原对象不变。
    """
    expected = (ticket.expected or "").strip()
    criteria = []
    reasons = []
    if expected:
        # 先试内联切分：distill 压平后的多行编号项形如「1. A 2. B」，逐行
        # fullmatch 只会拿到首项，把其余内容整段丢掉。
        outcomes = _split_numbered(expected)
        if outcomes is None:
            entries = [
                _NUMBERED_ITEM.fullmatch(line)
                for line in expected.splitlines() if line.strip()
            ]
            outcomes = [entry[1].strip() for entry in entries if entry] if all(entries) else None
        if outcomes is None:
            outcomes = [expected]
            if re.search(r"\n|且|并且", expected):
                reasons.append("compound_expected")
        certainty = "inferred"
        if ticket.inputQuality.expectedRelevance == "conflicting":
            certainty = "conflicting"
        elif ticket.expectQuality == "explicit":
            certainty = "explicit"
        for outcome in dict.fromkeys(outcomes):
            digest = sha256(f"{ticket.defectId}\0{outcome}".encode()).hexdigest()
            criteria.append(AcceptanceCriterion(
                criterionId=digest, expected=outcome, source="expected", certainty=certainty,
            ))
    else:
        reasons.append("missing_expected")

    anchors: list[SearchHint] = []
    identifiers: list[SearchHint] = []
    seen: set[tuple[str, str]] = set()
    for source in _SOURCE_FIELDS:
        raw = getattr(ticket, source) or ""
        text = _collapse(raw)
        if not text:
            continue
        inferred = source == "expected" and ticket.expectQuality != "explicit"
        for found in _identifiers(raw):
            key = (source, found)
            if key not in seen:
                seen.add(key)
                identifiers.append(SearchHint(text=found, source=source, inferred=False))
        anchor_key = (source, text)
        if anchor_key not in seen:
            seen.add(anchor_key)
            anchors.append(SearchHint(
                text=text[:MAX_HINT_TEXT], source=source, inferred=inferred,
            ))

    hints = (identifiers + anchors)[:MAX_HINTS]
    if len(identifiers) + len(anchors) > MAX_HINTS:
        reasons.append("hints_truncated")

    return ticket.model_copy(update={
        "acceptanceCriteria": criteria,
        "searchHints": hints,
        "hintReasons": reasons,
    })
