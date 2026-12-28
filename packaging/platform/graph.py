"""Nexas OS 平台入口：zip 根级 ``graph.py``。

## 两种入参形态

用户输入（``state["input"]``）可以是**参数文件的路径**，也可以**直接是 JSON**。
判定顺序：先试内联 JSON，不成立再当路径。

    input（写法一）: '{"defect_batch": "E:/work/batch.json", "work_dir": "E:/repos/x"}'

    input（写法二）: "E:/work/task-params.json"
                        ↓ 读取
    {
      "defect_batch": "E:/work/defect-batch.json",   ← 也可以是相对路径
      "work_dir":     "E:/repos/transport",
      "product_line": "PJ14PD20260423284",
      "cartography_profile": "device_web"
    }
                        ↓ run_three_agent_workflow()
    analysis-report
                        ↓ 投影
    {summary, result, ok}   + 产物复制到 outputs/ 并 persist

## 为什么内联 JSON 是安全的

Nexas 会把平台自己的说明文字（安全策略、文件传递说明，两千多字符）追加到用户
输入后面。按路径找文件天然免疫这些后缀；内联 JSON 则靠**括号配对截取**：从第一
个 ``{`` 起数到深度归零为止，追加的文字根本进不了 ``json.loads``。

内联 JSON 没有文件目录，相对路径按 cwd（= 业务项目根）解析。

## 参数文件字段

===================  ==========  ==========================================
字段                 必需        说明
===================  ==========  ==========================================
defect_batch         是          Agent-1 产物 JSON 的路径
work_dir             否          业务代码根；缺省用 runner 的 cwd。electron_node
                                  可传多个指定 Git 仓路径数组
cartography_profile  否          强烈建议给；缺省 unknown 会明显降质
fix_branch           否          本次调查和修复的基线分支，仅首跑指定
supplement_before_analysis 否    首跑先生成缺陷补充表并等待继续
ticket_ids           否          可选票号数组，留空时首跑全部，续跑按新反馈选择
apply_fix            否          默认关（只出方案不改码）
artifact_dir         否          产物目录；缺省 <work_dir>/.bugfix-runs/<时间戳>
trace_mode           否          off / summary / detailed
===================  ==========  ==========================================

所有路径字段都支持相对路径——相对于**参数文件所在目录**解析（内联 JSON 则按 cwd）。

`cartography_profile` 为 `electron_node` 时，`work_dir` 可以是 Git 仓库路径数组；
平台以这些仓库的公共目录为工作区根，只处理列出的仓。项目规范由 Claude SDK 按目录和配置加载，
平台保留仓库入口路径和 Trellis 索引，不递归注入规范正文。

## 为什么不需要 input_schema.json

客户端可以用 ``{"input_field": "xxx"}`` 把用户输入映射到某个 state 字段，但值仍然
是字符串。我们只需要一个字符串（路径或 JSON 文本），默认的 ``input`` 就够用。

## 关于出图

本文件只有一个 ``run_workflow`` 节点。Nexas 的 AST 解析器会把这张**外层包装图**
画出来；真正的 Agent-2→3 五节点编排在 ``bugfix_platform/workflow/langgraph_app.py``
里，AST 静态扫描跟不过去。这是已知取舍：先保证能跑出结果。

不要在这里加 ``from __future__ import annotations``——Nexas 的 runner 没把模块注册
进 ``sys.modules``，``get_type_hints()`` 解析不了字符串注解，``TypedDict`` 定义会
直接炸 ``NameError``。
"""

import json
import os
import re
import shutil
import site
import subprocess
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NotRequired, Optional, TypedDict

# claude_agent_sdk 的运行时依赖（jsonschema / mcp / pywin32 ...）解包在包内的
# _vendor/ 里，这里直接加进模块搜索路径，不需要 pip 安装。
#
# 为什么不走 requirements.txt：Nexas 用一条 `pip install --no-deps` 装整份清单，
# 按包名装要访问内网源，任一请求读超时整条命令就失败，且失败只记日志、不重试；
# 按包内 wheel 路径装则因为 Nexas 执行 pip 时不设工作目录而找不到文件。
#
# 必须用 addsitedir 而不是直接改 sys.path：pywin32 靠 _vendor/pywin32.pth 把
# pywin32_system32 加进搜索路径，pywintypes 的 dll 在那里。
site.addsitedir(str(Path(__file__).resolve().parent / "_vendor"))

from langgraph.graph import END, START, StateGraph  # noqa: E402

# 平台不会替我们读 zip 里的 .env；不在这里调，那个文件就是摆设。
# load_env_file 幂等，且已存在的真实环境变量优先——平台「模型管理」注入的
# 值不会被仓里的 .env 覆盖。
from bugfix_contracts.env import load_env_file

load_env_file()
# 包内自带的固定配置（如随包下发的 Langfuse 日志同步配置）也读一下；真实环境变量优先。
_baked_env = Path(__file__).with_name(".env")
if _baked_env.is_file():
    load_env_file(_baked_env)

# SDK 的 Python 代码随包分发（0.5 MB），但那个 356 MB 的 claude.exe 不带 ——
# Nexas 自己就有一份。这里找到它并塞进 PATH，SDK 的 _find_cli() 才解析得到。
# 找不到也不报错：后续 SDK 调用会自己给出清晰的 ImportError/解析失败信息。
from bugfix_platform.sdk.claude_cli import ensure_claude_cli_on_path  # noqa: E402
from bugfix_platform.sdk.trace import trace_output  # noqa: E402
from bugfix_platform.workflow.persist import render_analysis_markdown  # noqa: E402

ensure_claude_cli_on_path()

# 客户端从 outputs 里挑这两个字段展示。summary 进任务卡片，result 进结果面板。
SUMMARY_MAX = 200
RESULT_MAX = 20000

# 参数文件里允许出现的键。未知字段报错。
_PATH_KEYS = ("defect_batch", "work_dir", "artifact_dir", "feedback_file")
_COMMON_KEYS = {
    "action", "artifact_dir", "trace_mode", "agent3_max_turns",
    "apply_fix", "repair_skill", "project_integrations",
}
_RUN_KEYS = _COMMON_KEYS | frozenset(
    {
        "defect_batch",
        "work_dir",
        "product_line",
        "posture",
        "cartography_profile",
        "fix_branch",
        "supplement_before_analysis",
        "supplement_id",
        "ticket_ids",
    }
)
# ``work_dir`` 对 resume 也有效：不给 artifact_dir 时靠它定位 .bugfix-runs/LATEST。
_RESUME_KEYS = _COMMON_KEYS | {
    "defect_id", "defect_ids", "feedback_file", "feedback", "revision_id", "work_dir",
}


class NexasState(TypedDict):
    """外层包装图的 state。

    ``input`` 必须声明——LangGraph 会丢弃未声明的键，不声明的话节点里根本
    看不到用户输入。
    """

    input: NotRequired[str]
    summary: NotRequired[str]
    result: NotRequired[str]
    ok: NotRequired[bool]
    error: NotRequired[str]


# ---------------------------------------------------------------------------
# 输入解析：从用户输入里取参数文件路径
# ---------------------------------------------------------------------------


def _user_paths(text: str) -> list[str]:
    """从用户输入里摘出候选路径，按出现顺序。

    Nexas 会在用户输入后面追加平台说明（含大量中文和反斜杠），所以不能整体
    当路径用。做法是逐行找"像路径"的片段：

    - 去掉首尾引号/空白
    - 必须含路径分隔符或盘符
    - 不含换行
    """
    found: list[str] = []
    for raw in (text or "").splitlines():
        line = raw.strip().strip('"').strip("'").strip("`").strip()
        if not line or len(line) > 400:
            continue
        # 盘符开头 / POSIX 绝对路径 / 含分隔符的相对路径
        if re.match(r"^[A-Za-z]:[\\/]", line) or line.startswith(("/", "\\")):
            found.append(line)
        elif ("\\" in line or "/" in line) and " " not in line:
            found.append(line)
    return found


def _candidates(text: str) -> list[Path]:
    """把候选路径展开成绝对路径列表（相对 cwd 解析）。"""
    out: list[Path] = []
    for raw in _user_paths(text):
        p = Path(raw).expanduser()
        out.append(p if p.is_absolute() else (Path.cwd() / p))
    return out


def _find_params_file(text: str) -> Path:
    """定位参数文件。

    依次尝试：输入里的每个候选路径 → 若指向目录则找其中的 params.json /
    task-params.json / input.json。找到一个存在的就返回。
    """
    tried: list[str] = []
    for cand in _candidates(text):
        tried.append(str(cand))
        if cand.is_file():
            return cand
        if cand.is_dir():
            for name in ("params.json", "task-params.json", "input.json", "args.json"):
                nested = cand / name
                if nested.is_file():
                    return nested
            tried.extend(str(cand / n) for n in ("params.json", "task-params.json", "input.json"))

    detail = "\n".join(f"  · {t}" for t in tried) or "  （输入里没有找到任何路径）"
    raise ValueError(
        "没有找到参数文件。用户输入应当是一个 JSON 文件的路径，例如：\n"
        "  E:/work/task-params.json\n"
        f"尝试过：\n{detail}\n"
        f"当前工作目录：{Path.cwd()}"
    )


def _parse_params_text(text: str, origin: str) -> dict[str, Any]:
    """解析参数 JSON 文本。支持带 BOM、单行注释（``//``）的宽松 JSON。"""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as err:
        # 允许 // 开头整行注释，方便人手工维护这个文件
        stripped = "\n".join(
            ln for ln in text.splitlines() if not ln.lstrip().startswith("//")
        )
        try:
            data = json.loads(stripped)
        except json.JSONDecodeError:
            raise ValueError(
                f"参数不是合法 JSON：{origin}（第 {err.lineno} 行第 {err.colno} 列）"
            ) from err

    if not isinstance(data, dict):
        raise ValueError(f"参数顶层必须是 JSON 对象：{origin}")
    return data


def _load_params(path: Path) -> dict[str, Any]:
    """读参数文件。支持带 BOM、单行注释（``//``）的宽松 JSON。"""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as err:
        raise ValueError(f"读取参数文件失败：{path}：{err}") from err
    return _parse_params_text(text, str(path))


def _inline_json(text: str) -> Optional[tuple[dict[str, Any], str]]:
    """用户输入本身就是参数 JSON 时，直接取用，不用再落一个文件。

    Nexas 会在用户输入后面追加平台说明（含中文和反斜杠），所以只认**开头就是
    JSON 对象**的输入：从第一个 ``{`` 到与之配对的 ``}`` 截断，剩余内容（平台
    追加的说明）忽略。找不到平衡的结尾就返回 ``None``，退回路径模式。
    """
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_string = False
    escape = False
    for pos in range(start, len(text)):
        ch = text[pos]
        if escape:
            escape = False
            continue
        if ch == "\\":
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                chunk = text[start : pos + 1]
                try:
                    return _parse_params_text(chunk, "用户输入里的 JSON"), _INLINE_ORIGIN
                except ValueError:
                    return None
    return None


# 内联 JSON 没有参数文件目录，相对路径按 cwd（= 业务项目根）解析。
_INLINE_ORIGIN = "<inline-json>"


def _resolve_paths(params: dict[str, Any], base: Path) -> dict[str, Any]:
    """把参数文件里的相对路径按参数文件所在目录解析成绝对路径。"""
    out = dict(params)
    if isinstance(out.get("work_dir"), (list, tuple)):
        resolved_items = []
        for item in out["work_dir"]:
            if not isinstance(item, str) or not item.strip():
                resolved_items.append(item)
                continue
            p = Path(item.strip()).expanduser()
            if not p.is_absolute():
                p = base / p
            resolved_items.append(str(p.resolve()))
        out["work_dir"] = resolved_items
    for key in _PATH_KEYS:
        if key == "work_dir":
            continue
        raw = out.get(key)
        if not isinstance(raw, str) or not raw.strip():
            continue
        p = Path(raw.strip()).expanduser()
        if not p.is_absolute():
            p = base / p
        out[key] = str(p.resolve())
    if isinstance(raw := out.get("repair_skill"), str) and raw.strip():
        from bugfix_platform.sdk.skill_inject import load_repair_skill

        skill = load_repair_skill(raw, base=base)
        out["repair_skill"] = str(skill.skill_md) if skill.skill_md else skill.name
    return out


def _default_work_dir() -> str:
    """缺省工作区：runner 被 spawn 时的 cwd。

    Nexas 用 ``t.cwd || e.workspace`` 作为 spawn 的 cwd（业务项目根），并把同一个值
    写进 state.workspacePath。所以进程的 cwd 就是我们想要的业务代码根。
    """
    return str(Path.cwd())


# 默认产物根。持续保留同一个位置，续跑才能找回首轮产物。
_RUNS_DIRNAME = ".bugfix-runs"
_LATEST_POINTER = "LATEST"
_ARTIFACT_STAMP_FMT = "%Y%m%dT%H%M%SZ"


def _work_dir_root(params: dict[str, Any]) -> str:
    raw = params.get("work_dir")
    if isinstance(raw, (list, tuple)):
        from bugfix_platform.workspace import normalize_work_dir

        return str(normalize_work_dir(
            raw, params.get("cartography_profile"), enforce_profile=False,
        ).root)
    return str(raw or _default_work_dir())


def _workspace_for_params(params: dict[str, Any]):
    if not params.get("work_dir"):
        return None
    from bugfix_platform.workspace import normalize_work_dir

    try:
        return normalize_work_dir(
            params.get("work_dir"), params.get("cartography_profile"),
            enforce_profile=False,
        )
    except (ValueError, OSError):
        return None


def _runs_root(work_dir: str | Path) -> Path:
    return Path(work_dir) / _RUNS_DIRNAME


def _read_latest_pointer(work_dir: str | Path) -> Optional[Path]:
    """读 ``<work_dir>/.bugfix-runs/LATEST``，返回它指向的产物目录。"""
    pointer = _runs_root(work_dir) / _LATEST_POINTER
    try:
        raw = pointer.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not raw:
        return None
    target = Path(raw)
    if not target.is_absolute():
        target = _runs_root(work_dir) / target
    return target if target.is_dir() else None


def _write_latest_pointer(work_dir: str | Path, artifact_dir: Path) -> None:
    """把本次产物目录记到 ``LATEST``，下次 resume 不必再让用户填路径。"""
    root = _runs_root(work_dir)
    try:
        root.mkdir(parents=True, exist_ok=True)
        target = root / _LATEST_POINTER
        tmp = target.with_suffix(".tmp")
        tmp.write_text(str(artifact_dir), encoding="utf-8")
        tmp.replace(target)
    except OSError:
        pass  # 指针只是便利，写不了不影响本次产物


def _resolve_artifact_dir(params: dict[str, Any], *, for_resume: bool) -> Path:
    """确定产物目录。

    - 显式给了 ``artifact_dir`` → 用它（人想固定或指向旧批次时）
    - ``run`` 没给 → ``<work_dir>/.bugfix-runs/<时间戳>``，每次新目录，历史不覆盖
    - ``resume`` 没给 → 读 ``LATEST``；没有就报错，让用户知道要先跑首轮
    """
    raw = params.get("artifact_dir")
    if isinstance(raw, str) and raw.strip():
        return Path(raw.strip())

    work_dir = _work_dir_root(params)

    if for_resume:
        latest = _read_latest_pointer(work_dir)
        if latest is None:
            raise ValueError(
                "没有找到首轮产物目录。请在「产物目录」里填首轮的路径，"
                f"或先跑一次 run 模式（产物默认在 {_runs_root(work_dir)}）"
            )
        return latest

    stamp = datetime.now(timezone.utc).strftime(_ARTIFACT_STAMP_FMT)
    target = _runs_root(work_dir) / f"{stamp}-{os.getpid():x}"
    # 同秒重复调用时加后缀，避免覆盖
    if target.exists():
        suffix = 1
        while (candidate := target.with_name(f"{target.name}-{suffix}")).exists():
            suffix += 1
        target = candidate
    return target


def _validate(params: dict[str, Any]) -> None:
    """启动前把明显缺的东西一次性报清楚，别让下游报一堆无关的校验错。"""
    problems: list[str] = []

    action = params.get("action", "run")
    if action not in ("run", "resume"):
        raise ValueError("action 必须是 run 或 resume")

    for key in _PATH_KEYS:
        if key == "work_dir":
            continue
        if key in params and (not isinstance(params[key], str) or not params[key].strip()):
            problems.append(f"{key} 必须是非空路径")
    wd = params.get("work_dir")
    if isinstance(wd, (list, tuple)):
        if action == "run" and params.get("cartography_profile") != "electron_node":
            problems.append("work_dir 数组仅在 cartography_profile=electron_node 时可用")
        else:
            from bugfix_platform.workspace import normalize_work_dir

            try:
                normalize_work_dir(
                    wd, params.get("cartography_profile"),
                    enforce_profile=(action == "run"),
                )
            except (ValueError, OSError) as err:
                problems.append(str(err))
    elif wd is not None and (not isinstance(wd, str) or not wd.strip()):
        problems.append("work_dir 必须是非空路径或路径数组")
    if "fix_branch" in params and (not isinstance(params["fix_branch"], str) or not params["fix_branch"].strip()):
        problems.append("fix_branch 必须是非空分支名")
    # artifact_dir 可省略：run 走 <work_dir>/.bugfix-runs/<时间戳>，resume 读 LATEST。
    # 只有显式给了才校验它存在。
    if isinstance(raw_root := params.get("artifact_dir"), str) and raw_root.strip():
        if action == "resume" and not Path(raw_root.strip()).is_dir():
            problems.append(f"resume 的 artifact_dir 不是目录：{raw_root.strip()}")
    from bugfix_platform.workflow.gates import ticket_selection

    ids = ticket_selection(params.pop("ticket_ids", None))
    if action == "resume":
        existing = ticket_selection(params.pop("defect_ids", None), "defect_ids")
        if existing and ids:
            problems.append("ticket_ids 与 defect_ids 不能同时使用")
        if existing or ids:
            params["defect_ids"] = existing or ids
        if "defect_id" in params:
            if not isinstance(params["defect_id"], str) or not params["defect_id"].strip():
                problems.append("resume 的 defect_id 必须是非空字符串（省略则按新反馈选择）")
            else:
                params["defect_id"] = params["defect_id"].strip()
        if "defect_ids" in params:
            if "defect_id" in params:
                problems.append("defect_id 与 defect_ids 不能同时使用")
        if "revision_id" in params:
            if not isinstance(params["revision_id"], str) or not params["revision_id"].strip():
                problems.append("resume 的 revision_id 必须是非空字符串")
        feedback = params.get("feedback_file")
        workbook = isinstance(feedback, str) and Path(feedback).suffix.lower() in {".xlsx", ".xlsm"}
        if workbook:
            mixed = [
                key for key in ("defect_id", "defect_ids", "feedback", "revision_id")
                if key in params
            ]
            if mixed:
                problems.append("批量反馈工作簿不能与显式选票或单票反馈同时使用")
            if not params.get("work_dir"):
                problems.append("反馈续跑需要提供首次运行时的工作目录")
        elif {"feedback", "feedback_file", "revision_id"} & params.keys() and (
            "defect_id" not in params or "defect_ids" in params
        ):
            problems.append("feedback / feedback_file / revision_id 只允许与单个 defect_id 一起使用")
        if isinstance(feedback, str) and not Path(feedback).is_file():
            problems.append(f"feedback_file 指向的文件不存在：{feedback}")
        inline = params.get("feedback")
        if "feedback" in params and not isinstance(inline, dict):
            problems.append("feedback 必须是 JSON 对象（内联反馈）")
        if inline is not None and ("feedback_file" in params or "revision_id" in params):
            problems.append("feedback 不能与 feedback_file / revision_id 同时使用")
        if "feedback_file" in params and "revision_id" in params:
            problems.append("feedback_file 与 revision_id 不能同时使用")
    else:
        if ids:
            params["ticket_ids"] = ids
        db = params.get("defect_batch")
        if "supplement_id" in params and (
            params.get("supplement_before_analysis") is not True
            or not isinstance(params["supplement_id"], str)
            or not re.fullmatch(r"[0-9a-f]{32}", params["supplement_id"])
        ):
            problems.append("继续需要原补充批次的 supplement_id 和补充开关")
        if not isinstance(db, str) or not db or ("supplement_id" not in params and not Path(db).is_file()):
            problems.append("defect_batch 必须指向已有的 defect-batch JSON")
        if isinstance(wd, str) and not Path(wd).is_dir():
            problems.append(f"work_dir 不是目录：{wd}")

    # Legacy SDK settings are harmless. Reject offline requests before any paid call.
    allowed = _RESUME_KEYS if action == "resume" else _RUN_KEYS
    modes = {"analyze_mode"} if action == "resume" else {"cartography_mode", "analyze_mode"}
    for key in modes.intersection(params):
        if params[key] != "sdk":
            problems.append(f"{key} 已停用，平台固定使用 SDK，请删除该字段")
    unknown = set(params) - allowed - modes
    if unknown:
        problems.append(f"参数文件里有无法识别的字段（拼错了？）：{sorted(unknown)}")
    if "trace_mode" in params and params["trace_mode"] not in ("off", "summary", "detailed"):
        problems.append("trace_mode 必须是 off、summary 或 detailed")
    for key in ("project_integrations", "apply_fix", "supplement_before_analysis"):
        if key in params and not isinstance(params[key], bool):
            problems.append(f"{key} 必须是布尔值")
    if "agent3_max_turns" in params:
        turns = params["agent3_max_turns"]
        if type(turns) is not int or turns < 2:
            problems.append("agent3_max_turns 必须是大于等于 2 的整数")

    if problems:
        raise ValueError("\n".join(f"  · {p}" for p in problems))
    if path := params.get("repair_skill"):
        from bugfix_platform.sdk.credentials import has_credentials
        from bugfix_platform.sdk.skill_inject import load_repair_skill

        load_repair_skill(path)
        if not has_credentials():
            raise ValueError("repair_skill 需要 Agent3 SDK 模型凭据")


# ---------------------------------------------------------------------------
# 前置检查：工作区不干净就在第一个模型调用之前退出
# ---------------------------------------------------------------------------


def _preflight_source(params: dict[str, Any]) -> Path | None:
    """前置检查要看的源目录。

    run 用 ``work_dir``；resume 没给 ``work_dir`` 时回落到产物报告里的 ``workDir``。
    解析不出来就返回 None——前置检查不该制造新的失败方式，交给下游自己报。
    """
    raw = params.get("work_dir")
    if isinstance(raw, (list, tuple)):
        workspace = _workspace_for_params(params)
        return workspace.root if workspace and workspace.root.is_dir() else None
    if isinstance(raw, str) and raw.strip():
        path = Path(raw.strip())
        return path if path.is_dir() else None
    if params.get("action") == "resume":
        try:
            root = _resolve_artifact_dir(params, for_resume=True)
            report = json.loads((root / "analysis-report.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        work_dir = report.get("workDir") if isinstance(report, dict) else None
        if isinstance(work_dir, str) and work_dir.strip():
            path = Path(work_dir.strip())
            return path if path.is_dir() else None
        return None
    path = Path(_default_work_dir())
    return path if path.is_dir() else None


def _tracked_changes(repo: Path) -> list[str]:
    """``git status --porcelain`` 里的 tracked 改动路径（未跟踪文件不算）。"""
    from bugfix_platform.agents.analyst.batch_worktree import _git

    try:
        status = _git(repo, "status", "--porcelain", "--untracked-files=no",
                      "--ignore-submodules=all")
    except RuntimeError:
        return []
    return [line[3:].strip() or line.strip() for line in status.splitlines() if line.strip()]


def _collect_workspace_problems(repo: Path, relative: Path, source: Path,
                                problems: list[str], depth: int = 0) -> None:
    """按交付闸门（``batch_worktree.register``）的同一套规则收集问题。"""
    from bugfix_platform.agents.analyst.batch_worktree import _git, _gitlinks, _repo_root

    if depth > 8:  # gitlink 不会成环，只防病态输入
        return
    dirty = _tracked_changes(repo)
    if dirty:
        shown = ", ".join(dirty[:5]) + (f" 等 {len(dirty)} 项" if len(dirty) > 5 else "")
        problems.append(f"{relative.as_posix()} 有未提交改动：{shown}")
    try:
        head = _git(repo, "rev-parse", "HEAD").strip()
    except RuntimeError:
        return
    for child, commit in _gitlinks(repo, head).items():
        child_repo = repo / child
        child_relative = relative / child
        if not child_repo.resolve().is_relative_to(source.resolve()) or not _repo_root(child_repo):
            problems.append(f"{child_relative.as_posix()} 子模块未初始化：git submodule update --init")
            continue
        try:
            checked_out = _git(child_repo, "rev-parse", "HEAD").strip()
        except RuntimeError:
            checked_out = ""
        if checked_out and checked_out != commit:
            # 交付闸门按父仓 gitlink 开 worktree，Agent-2/3 读的却是源仓工作树。
            # 两者不一致时，分析过的文件在 worktree 里可能不存在，整轮模型开销会白花。
            problems.append(
                f"{child_relative.as_posix()} 子模块检出的提交 {checked_out[:12]} 与父仓记录的 "
                f"{commit[:12]} 不一致：先 git submodule update 或提交指针"
            )
        _collect_workspace_problems(child_repo, child_relative, source, problems, depth + 1)


def _preflight_dependencies(params: dict[str, Any]) -> list[str]:
    """检查工具不可用的问题清单；空列表 = 可以跑。

    项目检查靠仓内的 ``node_modules``。工具找不到时，建图试跑和交付检查都会以
    「受阻」收场，整轮 Agent-2/Agent-3 的模型开销会白花（led 两个仓实测如此）。
    这里按命令发现的同一套规则取出候选命令，展开 ``npm run`` 后的首词工具，
    再用 ``tool_available`` 判一次——只拦「确实跑不起来」的命令，不凭 node_modules
    是否存在下结论。
    """
    if not params.get("apply_fix"):
        return []
    source = _preflight_source(params)
    if source is None:
        return []
    from bugfix_platform.agents.cartographer.detect import NoGitRepoError, discover_repo_roots
    from bugfix_platform.agents.cartographer.verify import (
        detect_verify_commands, expand_scripts, tool_available,
    )

    workspace = _workspace_for_params(params)
    try:
        roots = discover_repo_roots(source, selected=workspace.repo_paths if workspace else None)
    except NoGitRepoError:
        return []
    micro = params.get("cartography_profile") == "micro_frontend"
    commands = detect_verify_commands(source, [source / root.path for root in roots],
                                      micro_frontend=micro)
    problems: list[str] = []
    seen: set[tuple[str, str, str]] = set()
    for command in commands:
        repo = source if command.repoPath in {"", "."} else source / command.repoPath
        cwd = repo / command.cwd
        if not cwd.is_dir():
            continue
        expanded = expand_scripts(command.command, cwd)
        parts = expanded.split()
        if not parts:
            continue
        tool = parts[0].strip('"')
        if tool in {"npm", "pnpm", "yarn", "bun"} or tool_available(tool, cwd, repo_root=repo):
            continue
        key = (command.repoPath, command.cwd, tool)
        if key in seen:
            continue
        seen.add(key)
        where = (Path(command.repoPath) / command.cwd).as_posix()
        problems.append(
            f"{where} 的检查命令 `{command.command}` 缺少工具 {tool}：先在该目录安装依赖"
            "（否则改码后的这项检查会以受阻收场）"
        )
    return problems


def _preflight_workspace(params: dict[str, Any]) -> list[str]:
    """脏工作区的问题清单；空列表 = 可以跑。

    只在**授权改码**（``apply_fix``）时检查：不开 batch worktree 的纯分析不会被
    交付闸门拦住，前置检查也不该比闸门更严。

    Agent-3 的 batch worktree 闸门（``batch_worktree.py``）到交付阶段才检查工作区，
    脏工作区会把整轮 Agent-2/Agent-3 的模型开销白花掉：transport 2026-12-14 跑了
    29 分钟、约 $11.27，3 票全部 plan_only，其中 1 票模型已经 ``patch_ready``。
    这里在第一个 SDK 调用之前用同一套规则查一遍，脏就直接失败。

    只看 tracked 改动：``.bugfix-runs/``、``defect-batch.json`` 这些未跟踪产物是
    正常运行产物，不能因此把自己拦下来。
    """
    if not params.get("apply_fix"):
        return []
    source = _preflight_source(params)
    if source is None:
        return []
    from bugfix_platform.agents.cartographer.detect import NoGitRepoError, discover_repo_roots

    workspace = _workspace_for_params(params)
    try:
        roots = discover_repo_roots(source, selected=workspace.repo_paths if workspace else None)
    except NoGitRepoError:
        return []  # 没有 git 仓：Agent-2 自己会报，别在这里换一种失败方式
    problems: list[str] = []
    for root in roots:
        relative = Path(root.path)
        repo = source if relative == Path(".") else source / relative
        _collect_workspace_problems(repo, relative, source, problems)
    return problems


# ---------------------------------------------------------------------------
# 节点
# ---------------------------------------------------------------------------


def run_workflow(state: NexasState) -> dict[str, Any]:
    """读取参数文件，首跑或续跑后返回 Nexas 展示字段。"""
    body = state.get("input") or ""

    try:
        inline = _inline_json(body)
        if inline is not None:
            params, params_origin = inline
            params = _resolve_paths(params, Path.cwd())
        else:
            params_path = _find_params_file(body)
            params = _resolve_paths(_load_params(params_path), params_path.parent)
            params_origin = str(params_path)
    except Exception as err:  # noqa: BLE001
        return _failure(f"入参解析失败：{err}")

    try:
        _validate(params)
    except Exception as err:  # noqa: BLE001
        return _failure(f"参数校验失败（{params_origin}）：\n{err}")

    if params.get("supplement_before_analysis"):
        from bugfix_platform.sdk.fix import apply_fix_from_env

        # Bind the effective authorization even when the caller relies on the environment.
        params["apply_fix"] = apply_fix_from_env(params.get("apply_fix"))
    if params.get("supplement_before_analysis") and not params.get("supplement_id"):
        from bugfix_platform.workflow.supplement import prepare_supplement

        try:
            token, book = prepare_supplement(Path(_work_dir_root(params)).resolve(), params)
            _publish_files([(book, book.name)])
            summary = f"待补充批次 {token}\n请打开本地文件，填写后保存并关闭：\n{book}"
            return {"ok": True, "summary": summary, "result": summary}
        except Exception as err:
            return _failure(f"生成缺陷补充表失败：{err}")

    try:
        problems = _preflight_workspace(params)
    except Exception as err:  # noqa: BLE001 — 检查自身出错要看得见，不能静默放行
        return _failure(f"前置检查失败：{err}")
    if problems:
        detail = "\n".join(f"  · {p}" for p in problems)
        return _failure(
            "工作区不干净，已中止（未调用任何模型）",
            f"{detail}\n\n处理方式：git commit 或 git stash 这些改动后重跑；"
            "未跟踪文件不影响，无需处理。",
        )

    try:
        missing = _preflight_dependencies(params)
    except Exception as err:  # noqa: BLE001
        return _failure(f"前置检查失败：{err}")
    if missing:
        detail = "\n".join(f"  · {p}" for p in missing)
        return _failure(
            "检查环境不完整，已中止（未调用任何模型）",
            f"{detail}\n\n处理方式：在对应目录安装依赖后重跑；"
            "不授权改码（apply_fix）的运行不做这项检查。",
        )

    try:
        with trace_output(params.get("trace_mode"), nexas=True) as display:
            result = _execute(params)
    except Exception as err:  # noqa: BLE001 — 任何异常都要变成可读结果，不能崩在图里
        detail = f"{type(err).__name__}: {err}\n{traceback.format_exc(limit=5)}"
        return _failure(f"编排执行失败：{err}", detail)

    _publish_outputs(result)

    return _project(result, detailed=display.mode == "detailed", resumed_ticket=params.get("defect_id"))


def _materialize_feedback(params: dict[str, Any], root: Path) -> Optional[Path]:
    """把内联 ``feedback`` 对象落成临时文件，供 ``resume_defect`` 读取。

    Dify 的代码节点跑在 Linux 沙箱里、碰不到业务盘，所以反馈只能以 JSON 对象
    的形式随参数传进来，再由这里落到产物目录下的受控位置。``feedback_file``
    仍然优先——它给了调用方自己管理文件的机会。
    """
    raw = params.get("feedback")
    if raw is None:
        path = params.get("feedback_file")
        return Path(path) if path else None
    if not isinstance(raw, dict):
        raise ValueError("feedback 必须是 JSON 对象")

    # 缺 defectId 时用 params 里的补上：代码节点通常只回传人工填的那几项
    payload = dict(raw)
    payload.setdefault("defectId", params.get("defect_id"))
    payload.setdefault(
        "feedbackId",
        f"{params.get('defect_id') or 'feedback'}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')}",
    )

    # 落进产物目录：既随产物留档，也不污染业务仓
    target_dir = root / "feedback"
    target_dir.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", str(payload["defectId"] or "defect"))
    target = target_dir / f"{safe}-{payload['feedbackId']}.json"
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def _execute(params: dict[str, Any]):
    from bugfix_platform.workflow import run_three_agent_workflow

    shared = {
        "repair_skill_path": params.get("repair_skill"),
        "project_integrations": params.get("project_integrations", True),
    }
    if "agent3_max_turns" in params:
        shared["agent3_max_turns"] = params["agent3_max_turns"]
    if params.get("action") == "resume":
        from bugfix_platform.agents.analyst.feedback_workbook import (
            is_feedback_workbook, read_feedback_workbook,
        )
        from bugfix_platform.workflow.batch_runs import BatchLocateError, locate_batch_run
        from bugfix_platform.workflow.resume import (
            ResumeRound, resume_defect, resume_defects, resume_feedback_workbook,
        )
        from bugfix_platform.workflow.run import ThreeAgentWorkflowResult, WorkflowArtifacts

        rounds: list[ResumeRound] = []
        options = {
            **shared,
            "execute": True,
            "apply_fix": params.get("apply_fix", False),
            "on_round": rounds.append,
        }
        feedback_path = params.get("feedback_file")
        if isinstance(feedback_path, str) and is_feedback_workbook(feedback_path):
            parsed = read_feedback_workbook(feedback_path)
            try:
                root = locate_batch_run(_work_dir_root(params), parsed.batch_id)
            except BatchLocateError as err:
                raise ValueError(str(err)) from err
            explicit = params.get("artifact_dir")
            if isinstance(explicit, str) and explicit.strip() and Path(explicit.strip()).resolve() != root.resolve():
                raise ValueError("显式产物目录与反馈表批次不一致，已停止导入以免串票")
            workbook_result = resume_feedback_workbook(root, Path(feedback_path), **options)
            round_result = workbook_result.round or (rounds[0] if rounds else None)
            if round_result is None:
                round_result = ResumeRound(skipped=list(workbook_result.skipped))
            ok = bool(round_result.succeeded) or not (round_result.failed or workbook_result.row_errors)
            return ThreeAgentWorkflowResult(
                ok=ok, stage="done", artifact_dir=str(root),
                artifacts=WorkflowArtifacts(
                    analysis_report=workbook_result.report,
                    resume_round=round_result,
                    resume_note=workbook_result.message,
                ),
                error=None if ok else "没有反馈处理成功，请查看明细",
            )

        root = _resolve_artifact_dir(params, for_resume=True)
        single = params.get("defect_id")
        if single is not None:
            report = resume_defect(
                root, single, params.get("revision_id"),
                feedback_file=_materialize_feedback(params, root),
                **options,
            )
        else:
            # 批量：扫全部已填表单，没填的票保留上一轮结果。
            report = resume_defects(root, params.get("defect_ids"), **options)
        round_result = rounds[0] if rounds else None
        ok = round_result is None or bool(round_result.succeeded) or not round_result.failed
        return ThreeAgentWorkflowResult(
            ok=ok, stage="done", artifact_dir=str(root),
            artifacts=WorkflowArtifacts(analysis_report=report, resume_round=round_result),
        )

    work_dir = _work_dir_root(params)
    if params.get("supplement_id"):
        from bugfix_platform.workflow.supplement import consume_supplement

        root, batch = consume_supplement(Path(work_dir).resolve(), params)
    else:
        root = _resolve_artifact_dir(params, for_resume=False)
        batch = params["defect_batch"]
    result = run_three_agent_workflow(
        work_dir=params.get("work_dir") or _default_work_dir(),
        product_line=params.get("product_line"),
        defect_batch=batch,
        posture=params.get("posture"),
        apply_fix=params.get("apply_fix"),
        cartography_profile=params.get("cartography_profile"),
        fix_branch=params.get("fix_branch"),
        ticket_ids=params.get("ticket_ids"),
        artifact_dir=str(root),
        **shared,
    )
    # 失败或未落盘的首跑不能替换可续跑的批次。
    if result.ok and result.artifact_dir and (completed_root := Path(result.artifact_dir)).is_dir():
        _write_latest_pointer(work_dir, completed_root)
    return result


def _nexas_shim() -> tuple[Path, Optional[str]] | None:
    """定位 Nexas 的 ``nexas-file.sh`` 及其数据目录。

    Nexas 只在**有文件传递上下文的任务**里注入 ``NEXAS_TEMP_OUTPUT_DIR``
    （= ``<数据目录>/outputs``）。没有这个变量说明是本地直跑，不需要发布。
    """
    raw = (os.environ.get("NEXAS_TEMP_OUTPUT_DIR") or "").strip()
    if not raw:
        return None
    outputs = Path(raw)
    data_dir = outputs.parent
    shim = data_dir / "nexas-file.sh"
    return (shim, str(data_dir)) if shim.is_file() else None


def _publish_sources(root: Path) -> list[tuple[Path, str]]:
    """优先发布带批次和轮次的用户文件，旧产物名仍可作为回退。"""
    from bugfix_platform.agents.analyst.feedback_workbook import (
        load_run_identity, user_report_name, user_workbook_name,
    )

    identity = load_run_identity(root)
    batch_id = str(identity.get("batchId") or "")
    round_no = int(identity.get("round") or 0)
    chosen: list[tuple[Path, str]] = []
    report = root / user_report_name(batch_id, round_no) if batch_id and round_no else None
    workbook = root / user_workbook_name(batch_id, round_no) if batch_id and round_no else None
    if report is not None and report.is_file():
        chosen.append((report, report.name))
    elif (root / "analysis-report.md").is_file():
        chosen.append((root / "analysis-report.md", "analysis-report.md"))
    if workbook is not None and workbook.is_file():
        chosen.append((workbook, workbook.name))
    elif (root / "defect-feedback.xlsx").is_file():
        chosen.append((root / "defect-feedback.xlsx", "defect-feedback.xlsx"))
    return chosen


def _publish_outputs(result: Any) -> None:
    """把产物登记到 Nexas 的 ``output_files``，失败不影响主流程。

    两条通道对应两种用途：

    - **写进 ``outputs/``** —— 任务结束自动进传递清单，给下游 Dify 节点用
    - **``nexas-file persist``** —— 进成果物列表且可下载（留档给人看）

    报告同时走两条：下游要读，人也要下载。
    """
    artifact_dir = getattr(result, "artifact_dir", None)
    if not artifact_dir:
        return
    root = Path(artifact_dir)
    if not root.is_dir():
        return
    _publish_files(_publish_sources(root))


def _publish_files(sources: list[tuple[Path, str]]) -> None:
    located = _nexas_shim()
    if located is None:
        return
    shim, data_dir = located

    outputs = Path(data_dir) / "outputs"
    published: list[str] = []
    for source, name in sources:
        try:
            outputs.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, outputs / name)
            published.append(name)
        except OSError:
            continue

    for name in published:
        _persist_with_shim(shim, Path(data_dir) / "outputs" / name)


def _persist_bash() -> Optional[str]:
    if os.name != "nt":
        return shutil.which("bash")

    # 系统目录里的 bash.exe 是 WSL 启动器，无法直接用宿主的 Windows 路径执行 shim。
    git_roots = [
        Path(root) / "Git"
        for key in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)")
        if (root := os.environ.get(key))
    ]
    if local_app_data := os.environ.get("LOCALAPPDATA"):
        git_roots.append(Path(local_app_data) / "Programs" / "Git")
    if git := shutil.which("git.exe"):
        git_roots.append(Path(git).resolve().parent.parent)
    for git_root in git_roots:
        bash = git_root / "bin" / "bash.exe"
        if bash.is_file():
            return str(bash)

    bash = shutil.which("bash")
    if bash and Path(bash).parent.name.lower() not in {"system32", "sysnative", "syswow64", "windowsapps"}:
        return bash
    return None


def _persist_with_shim(shim: Path, target: Path) -> Optional[str]:
    """调 ``nexas-file persist``；返回 file_ref，失败返回 None。

    shim 是 bash 脚本（靠 ``/dev/tcp`` 回传主进程），所以必须交给 bash 跑。
    Windows 上不能用 ``nexas-file.cmd`` —— cmd.exe 按 GBK 解析参数，中文路径会毁。
    """
    bash = _persist_bash()
    if bash is None:
        return None
    try:
        done = subprocess.run(
            [bash, shim.as_posix(), "persist", target.as_posix()],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    try:
        payload = json.loads((done.stdout or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None
    return (payload.get("result") or {}).get("fileRef")


def _project(result: Any, *, detailed: bool = False, resumed_ticket: str | None = None) -> dict[str, Any]:
    """把 ``ThreeAgentWorkflowResult`` 投影成客户端会读的字段。"""
    ok = bool(getattr(result, "ok", False))
    stage = getattr(result, "stage", "?")
    error = getattr(result, "error", None)
    artifacts = getattr(result, "artifacts", None)
    report = getattr(artifacts, "analysis_report", None) if artifacts else None
    knowledge = getattr(artifacts, "code_knowledge", None) if artifacts else None
    batch = getattr(artifacts, "defect_batch", None) if artifacts else None
    resume_round = getattr(artifacts, "resume_round", None) if artifacts else None
    resume_note = getattr(artifacts, "resume_note", None) if artifacts else None

    lines: list[str] = []
    status = "成功" if ok else "失败"
    if ok and resume_round and resume_round.failed:
        status = "部分成功"
    lines.append(f"状态：{status}（stage={stage}）")
    if error:
        lines.append(f"原因：{error}")
    if resumed_ticket:
        lines.append(f"Agent3 续跑票号：{resumed_ticket}")
    if resume_note:
        lines.append(resume_note)
    if resume_round is not None:
        lines.append(
            f"本轮处理 {len(resume_round.succeeded)} 票，"
            f"跳过 {len(resume_round.skipped)} 票，"
            f"失败 {len(resume_round.failed)} 票。"
        )
        lines.append(f"本轮成功：{', '.join(resume_round.succeeded) or '无'}")
        lines.append(f"本轮未选中：{', '.join(resume_round.skipped) or '无'}")
        if resume_round.failed:
            lines.append("本轮失败：")
            lines.extend(f"  - {defect_id}: {reason}" for defect_id, reason in resume_round.failed.items())
        if resume_round.review:
            lines.append("表单待人工复核：")
            lines.extend(f"  - {defect_id}: {reason}" for defect_id, reason in resume_round.review.items())
        lines.append("请下载本轮缺陷修复报告和缺陷反馈表。在黄色列填写反馈或补充图片，保存后可选择反馈续跑。")
        if report is not None:
            lines.append(f"全批次共 {len(report.tickets)} 张票。")
    elif report is not None:
        lines.append("请下载缺陷修复报告和缺陷反馈表。只需在反馈表黄色列填写需要补充的内容。")
    if batch is not None:
        lines.append(f"缺陷批次：{len(getattr(batch, 'tickets', []) or [])} 张票")
    if knowledge is not None:
        lines.append(f"仓型：{getattr(knowledge, 'cartographyProfile', '?')}")
    artifact_dir = getattr(result, "artifact_dir", None)
    if artifact_dir:
        lines.append(f"产物目录：{artifact_dir}")
        if detailed:
            lines.append(f"会话记录：{Path(artifact_dir) / 'logs'}")

    text = "\n".join(lines)
    if report is not None:
        available = max(0, RESULT_MAX - len(text) - 2)
        text += "\n\n" + render_analysis_markdown(
            report, root=Path(artifact_dir) if artifact_dir else None, limit=available,
        )
    head = lines[0]
    if resume_round is not None:
        head += (f" 本轮处理 {len(resume_round.succeeded)} 票，跳过 {len(resume_round.skipped)} 票，"
                 f"失败 {len(resume_round.failed)} 票。")
        if resume_note:
            head += " ".join(resume_note.split())
    elif report is not None:
        from bugfix_platform.agents.analyst.report import resume_failure_reason
        failed = sum(
            resume_failure_reason(t.outcome, t.deliveryError, t.blockers.detail if t.blockers else None) is not None
            for t in report.tickets
        )
        skipped = max(0, len(batch.tickets) - len(report.tickets)) if batch else 0
        head += f" 本轮处理 {len(report.tickets) - failed} 票，跳过 {skipped} 票，失败 {failed} 票。"
    if report is not None:
        head += f" 全批次报告共 {len(report.tickets)} 票。请在反馈表黄色列填写文字或补充图片后续跑。"
    if error:
        head = f"{head} — {error}"

    return {
        "summary": head[:SUMMARY_MAX],
        "result": text[:RESULT_MAX],
        "ok": ok,
    }


def _failure(message: str, detail: str = "") -> dict[str, Any]:
    """失败也要写 summary/result——否则客户端只能看到一个空白任务。"""
    text = message if not detail else f"{message}\n\n{detail[:RESULT_MAX]}"
    return {
        "summary": message[:SUMMARY_MAX],
        "result": text[:RESULT_MAX],
        "ok": False,
    }


# ---------------------------------------------------------------------------
# 图
# ---------------------------------------------------------------------------


def _compile():
    """构造并编译外层包装图。"""
    g = StateGraph(NexasState)
    g.add_node("run_workflow", run_workflow)
    g.add_edge(START, "run_workflow")
    g.add_edge("run_workflow", END)
    return g.compile()


def build_graph():
    """返回已编译的外层包装图。

    必须返回**同一个**编译产物：``langgraph_runner.py`` 会在拿到图之后从
    ``.builder`` 重新 compile 注入 checkpointer，对象不唯一会导致行为和图定义
    脱节。所以这里复用模块级 ``graph``，不每次新建。
    """
    return graph


# 模块级 graph：Nexas 的 load_graph() 先找 build_graph()，没有才用这个。
# 两个都给，平台和本地脚本都能用。
graph = _compile()


def main() -> int:
    """本地/兜底入口：``python graph.py <参数文件路径>``。"""
    import sys

    body = sys.argv[1] if len(sys.argv) > 1 else ""
    out = graph.invoke({"input": body})
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
