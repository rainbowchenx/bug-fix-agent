"""冻结/校验真实业务仓与平台侧的实验基线。

设计文档 §5.1 与实施计划批次 A 要求：改码前固定版本、模型、SDK、仓库与子模块
SHA、工作区指纹、权限、检查能力、选票、环境和预算，否则"改完才发现旧数据无法
比较"。只读模式下 ``attempt.py`` 从 ``inputs.batch.heads()`` 取 ``baselineShas``，
没有批次 worktree 时该字段为 ``None``，平台自己不会记录基线，因此这份清单必须
由外部承担。

用法::

    python evals/frozen_baseline.py record --repos-root E:/.../bug-fix-demo-project \\
        --out docs/baseline-runs/frozen-baseline.json
    python evals/frozen_baseline.py verify --file docs/baseline-runs/frozen-baseline.json

``record`` 只读取现状，不改动任何仓。``verify`` 逐项比对，不一致即以非零码退出
并打印差异，供 CI 与人工复核共用。

口径（写入清单的 ``policy``，改口径必须改清单并重新冻结）：

- 业务仓以**父仓记录的 gitlink** 为准。CI 按父仓指针拉子模块，所以记录值就是
  缺陷提出时被测构建实际使用的代码；父仓提交取每类**最早一张缺陷提出之前的
  最后一次提交**。
- 子模块以 detached 状态停在记录值。允许在记录值之上追加**只读工具产物**类
  提交（当前只有 ``chore(codegraph)``），业务代码差异必须为零。
- ``.codegraph/`` 索引保留；回退后索引对应旧源码，需重建才能复用。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path
from typing import Any

DEFAULT_REPOS_ROOT = Path("E:/working_code_webfront/bug-fix-demo-project")

# 三类仓的业务代码基线：父仓提交 + 缺陷窗口 + 唯一允许的只读工具提交。
# 缺陷窗口取自 `_baseline_runs/<name>-defect-batch.json` 的 `createdAt`（本地
# 留存，不进版本库），此处固化使校验器不依赖未提交数据。
BUSINESS_BASELINES: dict[str, dict[str, Any]] = {
    "hct": {
        "profile": "micro_frontend",
        "path": "hct/hct",
        "branch": "dev-v7.0.0",
        "baseCommit": "d625ad418",
        "defectWindow": {"earliest": "2026-09-16T11:22:32+08:00",
                         "latest": "2026-09-18T11:53:53+08:00"},
        "tickets": 10,
        "allowedExtraCommits": ["chore(codegraph): 更新 .codegraph/.gitignore 为通配忽略模板"],
    },
    "transport": {
        "profile": "device_web",
        "path": "transport",
        "branch": "master",
        "baseCommit": "92ed6fc0c",
        "defectWindow": {"earliest": "2026-10-29T18:45:23+08:00",
                         "latest": "2026-10-30T17:32:12+08:00"},
        "tickets": 10,
        "allowedExtraCommits": [],
    },
    "led": {
        "profile": "electron_node",
        "path": "led",
        # 容器目录不是 git 仓，两个顶层仓各自独立记录。
        "branch": None,
        "baseCommit": None,
        "defectWindow": {"earliest": "2026-05-11T15:17:25+08:00",
                         "latest": "2026-06-05T16:24:17+08:00"},
        "tickets": 40,
        "allowedExtraCommits": [],
        "repos": ["calibrationtool", "calibration-subsystem"],
        "repoBranch": "state-2026-04-30",
        "repoCommits": {"calibrationtool": "ab8dddbfd",
                        "calibration-subsystem": "bd103d619"},
    },
}

PLATFORM_MODEL_ENV = (
    "ANTHROPIC_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
    "CLAUDE_CODE_SUBAGENT_MODEL",
)

# 冻结期间允许的工作区残留：只读索引与运行产物，不含业务源码。
IGNORED_UNTRACKED = ("?? .codegraph/",)

# 基线之上允许出现的非业务改动前缀（只读工具产物）。
TOOL_ONLY_PREFIXES = (".codegraph/",)

# 模型名可能只配在 Claude Code 的 settings 里，不进 shell 环境。
CLAUDE_SETTINGS = Path.home() / ".claude" / "settings.json"

# 用户 2026-12-07 的决定：冻结在 DeepSeek。归档的上一轮基线用 MiniMax，
# 换模型后 legacy 对照不成立，必须在 DeepSeek 下重跑才能比较。
MODEL_DECISION = {
    "chosen": "EB-DeepSeek-Flash",
    "decidedAt": "2026-12-07",
    "decidedBy": "user",
    "supersedes": "EB-Minimax-M4（2026-12-07 上一轮归档基线）",
    "consequence": "旧对照作废；三类各 1 票在与冻结一致的缺陷时代代码上重跑",
}


def _run(cwd: Path, *args: str) -> str:
    """执行 git 并返回 stdout；失败时抛出带命令的异常，避免静默给出空值。"""
    result = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed in {cwd}: {result.stderr.strip()}")
    # 只去尾部换行：``status --porcelain`` 的行首空格是语义（" M" = 工作区改）。
    return result.stdout.replace("\r\n", "\n").rstrip()


def _gitlinks(repo: Path, rev: str = "HEAD") -> dict[str, str]:
    """``rev`` 里记录的 gitlink（子模块指针）。"""
    links: dict[str, str] = {}
    for line in _run(repo, "ls-tree", "-r", rev).splitlines():
        meta, path = line.split("\t", 1)
        _mode, otype, sha = meta.split()
        if otype == "commit":
            links[path] = sha
    return links


def _checked_out(repo: Path, path: str) -> str | None:
    """子模块目录实际检出的提交；目录不存在返回 ``None``。"""
    target = repo / path
    if not target.is_dir():
        return None
    if not (target / ".git").exists():
        return None
    return _run(target, "rev-parse", "HEAD")


def _commit_time(repo: Path, rev: str) -> str | None:
    try:
        return _run(repo, "log", "-1", "--pretty=%ad", "--date=iso-strict", rev)
    except RuntimeError:
        return None


def _dirty(repo: Path) -> list[str]:
    """工作区脏项；``.codegraph/`` 是只读索引，不计入。"""
    return [line for line in _run(repo, "status", "--porcelain").splitlines()
            if not any(line.startswith(prefix) for prefix in IGNORED_UNTRACKED)]


def _business_entry(root: Path, name: str, spec: dict[str, Any]) -> dict[str, Any]:
    repo = root / spec["path"]
    entry: dict[str, Any] = {
        "name": name,
        "profile": spec["profile"],
        "path": repo.as_posix(),
        "branch": spec["branch"],
        "baseCommit": spec["baseCommit"],
        "defectWindow": spec["defectWindow"],
        "tickets": spec["tickets"],
        "allowedExtraCommits": spec["allowedExtraCommits"],
    }
    if spec["baseCommit"] is None:
        # 容器目录不是 git 仓：每个顶层仓各自记录，不做父仓级比对。
        entry["repos"] = []
        for sub in spec["repos"]:
            sub_repo = repo / sub
            head = _run(sub_repo, "rev-parse", "HEAD")
            want = spec["repoCommits"][sub]
            entry["repos"].append({
                "name": sub,
                "path": sub_repo.as_posix(),
                "branch": spec["repoBranch"],
                "baseCommit": want,
                "head": head,
                "headTime": _commit_time(sub_repo, head),
                "matchesBase": head.startswith(want) or want.startswith(head),
                "worktreeDirty": _dirty(sub_repo),
            })
        return entry

    head = _run(repo, "rev-parse", "HEAD")
    changed = _run(repo, "diff", "--name-only", spec["baseCommit"], head).splitlines()
    entry.update({
        "head": head,
        "headBranch": _run(repo, "branch", "--show-current") or "(detached)",
        "headTime": _commit_time(repo, head),
        "baseTime": _commit_time(repo, spec["baseCommit"]),
        # 基线之上只允许工具产物提交，业务代码差异必须为空。
        "businessDiffVsBase": changed,
        "nonToolDiffVsBase": [p for p in changed if not p.startswith(TOOL_ONLY_PREFIXES)],
        "commitsAboveBase": [
            line.split(" ", 1)[1] if " " in line else line
            for line in _run(
                repo, "log", "--pretty=%h %s", f"{spec['baseCommit']}..{head}").splitlines()
        ],
        "submodules": [
            {"path": path, "gitlink": sha,
             "checkedOut": _checked_out(repo, path),
             "codeDate": _commit_time(repo / path, sha) if _checked_out(repo, path) else None}
            for path, sha in sorted(_gitlinks(repo).items())
        ],
        "worktreeDirty": _dirty(repo),
    })
    return entry


def _model_env() -> dict[str, Any]:
    """读模型相关环境变量，环境缺时回落 Claude Code settings。

    SDK 走 ``os.environ``；实测 ``ANTHROPIC_MODEL`` 常只写在 settings.json 的
    ``env`` 里，本进程取不到。逐项记录来源，避免若干年后分不清冻结的是哪一层值。
    """
    local = _claude_settings_env()
    values: dict[str, Any] = {}
    for name in PLATFORM_MODEL_ENV:
        if os.environ.get(name):
            values[name] = {"value": os.environ[name], "source": "process-env"}
        elif local.get(name):
            values[name] = {"value": local[name], "source": str(CLAUDE_SETTINGS)}
        else:
            values[name] = {"value": None, "source": "unset"}
    return values


def _claude_settings_env() -> dict[str, str]:
    try:
        payload = json.loads(CLAUDE_SETTINGS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    env = payload.get("env")
    return {str(k): str(v) for k, v in env.items()} if isinstance(env, dict) else {}


def _archived_model(platform: Path) -> str | None:
    """已归档基线实际用的模型；从归档包里的报告读取，不靠记忆。"""
    archive = platform / "docs" / "baseline-runs" / "20261207-01-sdk-baseline.zip"
    if not archive.is_file():
        return None
    import zipfile

    found: set[str] = set()
    with zipfile.ZipFile(archive) as bundle:
        for name in bundle.namelist():
            if not name.endswith("/analysis-report.json"):
                continue
            payload = json.loads(bundle.read(name).decode("utf-8"))
            model_id = (payload.get("runtimeProfile") or {}).get("modelId")
            if model_id:
                found.add(model_id)
    return ", ".join(sorted(found)) or None


def _platform_entry(platform: Path) -> dict[str, Any]:
    try:
        sdk = version("claude-agent-sdk")
    except Exception:  # noqa: BLE001 - 记录缺失即可，不阻断冻结
        sdk = "unavailable"

    legacy = platform / "bugfix-runs-2026-11-17-交付包.zip"
    return {
        "head": _run(platform, "rev-parse", "HEAD"),
        "branch": _run(platform, "branch", "--show-current"),
        "worktreeDirty": _dirty(platform),
        "model": _model_env(),
        "modelDecision": MODEL_DECISION,
        "modelUsedByArchivedBaseline": {
            "value": _archived_model(platform),
            "evidence": "docs/baseline-runs/20261207-01-sdk-baseline.zip 内各仓 "
                        "analysis-report.json 的 runtimeProfile.modelId",
            "note": "2026-12-07 已跑的 SDK 基线用 MiniMax；当前配置若已换成别的模型，"
                    "legacy 对照不再成立，必须重跑基线才能比较",
        },
        "sdk": {"claude-agent-sdk": sdk},
        "python": sys.version.split()[0],
        "budgets": {"effectiveAnalyzeMaxTurns": 24, "needsInfoMaxTurns": 8,
                    "source": "TicketTurnBudget 默认值，未用 CLI/环境覆盖"},
        "permissions": {"apply_fix": False, "mode": "只读，不改业务仓"},
        "legacyArtifact": {
            "path": legacy.name,
            "sha256": hashlib.sha256(legacy.read_bytes()).hexdigest() if legacy.is_file() else None,
            "note": "2026-11-17 交付包，供旧产物读回与逐票复算",
        },
    }


def record(repos_root: Path, platform: Path, out: Path) -> dict[str, Any]:
    manifest: dict[str, Any] = {
        "frozenAt": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "policy": {
            "businessRepos": "以父仓记录的 gitlink 为准（CI 按记录值拉子模块，"
                             "记录值即缺陷提出时被测构建使用的代码）",
            "baseCommitChoice": "父仓取每类最早一张缺陷提出之前的最后一次提交",
            "submodules": "detached 停在记录值；禁止 git submodule update 漂移",
            "codegraph": "保留 .codegraph/ 索引；回退后索引对应旧源码，需重建",
            "modelSwap": "换模型必须重新冻结并重跑基线，legacy 对照随之失效",
            "readonlyBaselineShas": "只读模式平台不填 baselineShas（无批次 worktree），"
                                    "基线记录由本清单承担",
        },
        "reposRoot": repos_root.as_posix(),
        "business": {name: _business_entry(repos_root, name, spec)
                     for name, spec in BUSINESS_BASELINES.items()},
        "platform": _platform_entry(platform),
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(manifest, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return manifest


def compare(manifest: dict[str, Any], repos_root: Path) -> list[str]:
    """把清单与磁盘现状逐项比对，返回人类可读的差异列表。"""
    problems: list[str] = []

    for name, saved in manifest["business"].items():
        if saved.get("releasedAt"):
            # 已放回给用户使用的仓：不再冻结、不再校验，但记录保留可追溯。
            continue
        # 清单记绝对路径；换机器时用 --repos-root 覆盖。
        repo = (repos_root / Path(saved["path"]).relative_to(manifest["reposRoot"])
                if repos_root and str(repos_root) != manifest["reposRoot"]
                else Path(saved["path"]))
        if saved.get("repos"):
            for sub in saved["repos"]:
                sub_repo = repo / sub["name"]
                if not (sub_repo / ".git").exists():
                    problems.append(f"{name}/{sub['name']}: 仓库缺失 {sub_repo}")
                    continue
                head = _run(sub_repo, "rev-parse", "HEAD")
                if head != sub["head"]:
                    problems.append(
                        f"{name}/{sub['name']}: HEAD {head[:9]} != 冻结值 {sub['head'][:9]}")
                dirty = _dirty(sub_repo)
                if dirty:
                    problems.append(f"{name}/{sub['name']}: 工作区不干净 {dirty[:3]}")
            continue

        if not (repo / ".git").exists():
            problems.append(f"{name}: 仓库缺失 {repo}")
            continue
        head = _run(repo, "rev-parse", "HEAD")
        if head != saved["head"]:
            problems.append(f"{name}: HEAD {head[:9]} != 冻结值 {saved['head'][:9]}")
        for line in _run(repo, "diff", "--name-only", saved["baseCommit"], head).splitlines():
            if line not in saved.get("businessDiffVsBase", []):
                problems.append(f"{name}: 基线之上出现未登记的代码改动 {line}")
        for line in saved.get("nonToolDiffVsBase") or []:
            problems.append(f"{name}: 基线之上仍有业务代码改动 {line}")
        for sub in saved["submodules"]:
            got = _checked_out(repo, sub["path"])
            if got is None:
                problems.append(f"{name}/{sub['path']}: 子模块未检出")
            elif got != sub["gitlink"]:
                problems.append(
                    f"{name}/{sub['path']}: 检出 {got[:9]} != 记录 {sub['gitlink'][:9]}")
        # 冻结的业务仓必须干净：未提交的业务改动无法用 commit 复现。
        dirty = _dirty(repo)
        if dirty:
            problems.append(f"{name}: 工作区不干净 {dirty[:3]}")

    return problems


def verify(manifest_path: Path, repos_root: Path | None = None) -> int:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    root = repos_root or Path(manifest["reposRoot"])
    problems = compare(manifest, root)
    if problems:
        print(f"冻结基线校验失败：{len(problems)} 项不一致", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    frozen = {n: v for n, v in manifest["business"].items() if not v.get("releasedAt")}
    units = sum(len(v.get("submodules") or v.get("repos") or []) for v in frozen.values())
    print(f"冻结基线校验通过：{len(frozen)} 类业务仓、{units} 个仓库/子模块"
          f"停在冻结值，工作区干净")
    for name, entry in manifest["business"].items():
        if entry.get("releasedAt"):
            print(f"  已放出：{name}（{entry['releasedAt']}；不再冻结，需重新冻结才能再比基线）")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="冻结/校验实验基线")
    parser.add_argument("action", choices=("record", "verify", "release"))
    parser.add_argument("--repos-root", type=Path, default=DEFAULT_REPOS_ROOT)
    parser.add_argument("--platform", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--out", type=Path,
                        default=Path(__file__).resolve().parents[1]
                        / "docs" / "baseline-runs" / "frozen-baseline.json")
    parser.add_argument("--file", type=Path, default=None)
    parser.add_argument("--repo", default=None, help="release: 要放出的业务仓名（如 transport）")
    parser.add_argument("--note", default="", help="release: 放出原因")
    args = parser.parse_args(argv)

    if args.action == "release":
        if not args.repo:
            parser.error("release 需要 --repo")
        manifest = json.loads(args.out.read_text(encoding="utf-8"))
        entry = manifest["business"].get(args.repo)
        if entry is None:
            parser.error(f"清单里没有 {args.repo}；可选：{', '.join(manifest['business'])}")
        entry["releasedAt"] = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
        entry["releasedHead"] = entry.get("head") or ""
        if args.note:
            entry["releasedNote"] = args.note
        args.out.write_text(json.dumps(manifest, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"已放出 {args.repo}：不再冻结、不再校验（HEAD 记录为 {entry['releasedHead'][:9]}）")
        return 0

    if args.action == "record":
        manifest = record(args.repos_root, args.platform, args.out)
        print(f"已写入 {args.out}")
        for name, entry in manifest["business"].items():
            head = entry.get("head") or ", ".join(
                f"{r['name']}={r['head'][:9]}" for r in entry.get("repos", []))
            units = len(entry.get("submodules") or entry.get("repos") or [])
            print(f"  {name:10s} {entry['profile']:15s} {head[:9]:10s} 子模块/仓 {units}")
            if entry.get("worktreeDirty") or any(r.get("worktreeDirty")
                                                 for r in entry.get("repos") or []):
                print(f"    ! {name} 工作区不干净，verify 会拒绝放行", file=sys.stderr)
        return 0

    target = args.file or args.out
    if not target.is_file():
        print(f"缺少冻结清单 {target}，先执行 record", file=sys.stderr)
        return 2
    return verify(target, args.repos_root)


if __name__ == "__main__":
    raise SystemExit(main())
