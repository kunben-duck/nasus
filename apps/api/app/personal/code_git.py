"""Read local objects and the index; never fetch, check out or run Git hooks."""
from __future__ import annotations

import re
import stat
from collections import Counter
from pathlib import Path

from dulwich.graph import find_merge_base
from dulwich.object_store import iter_tree_contents
from dulwich.objects import Blob, Commit
from dulwich.repo import Repo

from .code_tree import LIMIT, collect, link, sha
from .storage import Conflict, encode


def identity(root):
    metadata = root / ".git"
    if link(metadata):
        raise Conflict("不支持链接的 Git 元数据目录。")
    if not metadata.exists():
        return "directory"
    with Repo(root) as repo:
        directory = Path(repo.controldir()).resolve()
        stat_ = directory.stat()
        return f"{directory}:{stat_.st_dev}:{stat_.st_ino}"


def refs(root):
    if not (root / ".git").exists():
        return []
    with Repo(root) as repo:
        result = []
        for ref in [b"HEAD", *sorted(set(repo.refs.keys()) - {b"HEAD"})]:
            if ref == b"HEAD" or ref.startswith((b"refs/heads/", b"refs/remotes/")):
                try:
                    result.append({"ref": ref.decode(), "sha": repo.refs[ref].decode()})
                except (KeyError, UnicodeDecodeError):
                    continue
        return result[:500]


def resolve(repo, value):
    raw = value.encode()
    if value != "HEAD" and not value.startswith(("refs/heads/", "refs/remotes/")):
        if not re.fullmatch("[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", value):
            raise Conflict("请选择当前仓库分支或输入完整提交 SHA。")
        oid = raw.lower()
    elif raw in repo.refs.keys() or raw == b"HEAD":
        oid = repo.refs[raw]
    else:
        raise Conflict("本地分支不存在。")
    if not isinstance(repo[oid], Commit):
        raise Conflict("所选对象不是提交。")
    return oid


def read_git(repo, oid, exclude, current_rules):
    files, skipped = {}, Counter()
    if oid:
        records = iter_tree_contents(repo.object_store, repo[oid].tree)
    else:
        index = repo.open_index()
        if index.has_conflicts():
            raise Conflict("暂存区存在未合并冲突，请先处理。")
        records = ((path, entry.mode, entry.sha) for path, entry in index.items())
    for raw, mode, blob in records:
        if not stat.S_ISREG(mode):
            skipped["Git 链接或子模块"] += 1
            continue
        files[raw.decode()] = blob
        if len(files) > 100000:
            raise Conflict("Git 树过大，请选择更小的仓库。")

    def read(name):
        obj = repo[files[name]]
        if not isinstance(obj, Blob):
            raise Conflict("无法读取 Git 文件。")
        return obj.data if obj.raw_length() <= LIMIT else None

    return collect(files, read, exclude, skipped, additional=current_rules), skipped


def workspace_layers(before, index, work):
    def changed(a, b):
        return sorted(path for path in a.keys() | b.keys() if a.get(path) != b.get(path))

    return {"staged": changed(before, index),
            "unstaged": [p for p in changed(index, work) if p in index],
            "untracked": sorted(work.keys() - index.keys())}


def compare_git(root, options, exclude, work, current_rules):
    try:
        with Repo(root) as repo:
            workspace = options.mode == "workspace"
            base = resolve(repo, "HEAD" if workspace else options.base)
            target = None if workspace else resolve(repo, options.target)
            start = base
            if options.mode == "branch" and options.strategy == "merge-base":
                bases = find_merge_base(repo, [base, target])
                if len(bases) != 1:
                    raise Conflict("没有唯一最佳共同祖先，请检查本地历史或明确选择直接比较。")
                start = bases[0]
            before, skipped = read_git(repo, start, exclude, current_rules)
            other, skipped_other = read_git(repo, target, exclude, current_rules)
            meta = {"base": base.decode(), "start": start.decode(),
                    "end": target.decode() if target else "工作目录",
                    "skipped": dict(skipped + skipped_other)}
            if workspace:
                meta["layers"] = workspace_layers(before, other, work)
                meta["index"] = sha(encode(sorted((k, sha(v.encode())) for k, v in other.items())).encode())
                return before, work, meta, other
            return before, other, meta, None
    except Conflict:
        raise
    except Exception as exc:
        raise Conflict("无法读取本地分支、提交或共同祖先。请核对仓库、完整 SHA 和本地历史。") from exc
