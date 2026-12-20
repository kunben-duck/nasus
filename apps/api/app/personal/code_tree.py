"""Bounded source snapshots. Never follow links or import a project's modules."""
from __future__ import annotations

import ast
import hashlib
import os
import posixpath
import re
import stat
from collections import Counter
from pathlib import Path, PurePosixPath

from pathspec import GitIgnoreSpec

from .storage import Conflict

PARSER = 2
LIMIT = 512 * 1024
TYPES = set("py js jsx ts tsx vue mjs cjs java kt cs go rb php rs swift c cpp h sql html css scss dart scala".split())
EXCLUDED = set("node_modules dist build target vendor coverage out credentials secrets keys __pycache__ venv env "
               "settings.py config.py local.py secrets.py credentials.py".split())
SECRET = re.compile(
    r"(?i)-----BEGIN [^\n]*PRIVATE KEY|(?:api[_-]?key|secret|password|authorization|access[_-]?token|"
    r"private[_-]?key|client[_-]?secret)[\"']?\s*[:=]\s*[\"'][^\"'\n]{3,}|"
    r"(?<!\w)(?:sk-|ghp_|AKIA|github_pat_)[a-zA-Z0-9_-]{12,}|bearer\s+[a-z0-9._-]{12,}|"
    r"://[^/\s:@]+:[^/\s@]+@"
)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def link(path):
    return path.is_symlink() or path.is_junction()


def root_path(value):
    path = Path(value).expanduser()
    if not path.is_absolute() or ".." in path.parts or not path.is_dir() or link(path):
        raise Conflict("请指定可访问的本机代码目录，不支持符号链接。")
    path = path.resolve(strict=True)
    if path == path.parent or path == Path.home() or str(path).startswith(("\\\\", "//")):
        raise Conflict("请选择具体项目，不要选择磁盘根目录、用户主目录或网络共享。")
    return path


def file_bytes(path, limit=LIMIT):
    with path.open("rb") as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise Conflict("文件在扫描时发生变化，或忽略规则文件过大。")
    return data


def read_directory(root):
    # macOS may expose the same parent as /var and /private/var.
    root = root_path(str(root))
    files, skipped = {}, Counter()

    def visit(directory):
        if link(directory) or not directory.resolve(strict=True).is_relative_to(root):
            raise Conflict("扫描期间目录发生变化。")
        for entry in directory.iterdir():
            name = entry.name
            info = entry.lstat()
            if link(entry) or name.lower() in EXCLUDED or (name.startswith(".") and name != ".gitignore"):
                skipped["忽略目录、隐藏项或链接"] += 1
                continue
            if stat.S_ISDIR(info.st_mode):
                if (entry / ".git").exists():
                    skipped["嵌套仓库"] += 1
                    continue
                visit(entry)
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                if name == ".gitignore" or entry.suffix[1:].lower() in TYPES:
                    files[entry.relative_to(root).as_posix()] = (entry, info)
                else:
                    skipped["非源码"] += 1
            else:
                skipped["特殊文件或硬链接"] += 1
            if len(files) > 30000:
                raise Conflict("候选文件超过 30000 个，请缩小目录范围。")

    visit(root)

    def read(key):
        path, before = files[key]
        if link(path) or not path.resolve(strict=True).is_relative_to(root):
            raise Conflict("文件已移出授权目录。")
        if before.st_size > LIMIT and path.name != ".gitignore":
            return None
        data = file_bytes(path)
        after = path.lstat()
        if not os.path.samestat(before, after) or before.st_mtime_ns != after.st_mtime_ns or link(path):
            raise Conflict("扫描时文件发生变化，请重新扫描。")
        return data

    return files, read, skipped


def allowed(path):
    parts = path.split("/")
    return ("\\" not in path and all(p and not p.startswith(".") and p.lower() not in EXCLUDED for p in parts)
            and PurePosixPath(path).suffix[1:].lower() in TYPES
            and not re.search(r"(?i)(?:^|[._/-])(?:secrets?|credentials?|private[_-]?key|config)(?:[._/-]|$)", path))


def rules(names, read, exclude):
    ruleset = {}
    for name in names:
        if PurePosixPath(name).name == ".gitignore":
            data = read(name)
            if data is None:
                raise Conflict("忽略规则文件过大。")
            ruleset[posixpath.dirname(name)] = GitIgnoreSpec.from_lines(data.decode("utf-8-sig").splitlines())
    custom = GitIgnoreSpec.from_lines(exclude.splitlines())

    def ignored(name):
        if not allowed(name) or custom.match_file(name):
            return True
        parts = name.split("/")
        for i in range(len(parts)):
            spec = ruleset.get("/".join(parts[:i]))
            if spec and spec.match_file("/".join(parts[i:])):
                return True
        return False
    return ignored


def collect(names, read, exclude, skipped, *, additional=None):
    ignored = rules(names, read, exclude)
    contents = {}
    size = 0
    for name in sorted(names):
        if ignored(name) or (additional and additional(name)):
            skipped["路径或排除规则"] += 1
            continue
        data = read(name)
        if data is None or len(data) > LIMIT or b"\0" in data:
            skipped["大文件或二进制"] += 1
            continue
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            skipped["非 UTF-8"] += 1
            continue
        if SECRET.search(text):
            skipped["可能包含敏感信息"] += 1
            continue
        size += len(data)
        if size > 48 * 1024 * 1024 or len(contents) >= 10000:
            raise Conflict("超出个人版单目录限制（10000 个文件、48 MB），请调整排除范围。")
        contents[name] = text
    return contents


def scan(root, exclude):
    files, read, skipped = read_directory(root)
    result = collect(files, read, exclude, skipped)
    return result, skipped, rules(files, read, exclude)


def parse(path, text):
    ext = PurePosixPath(path).suffix.lower()
    symbols, imports, routes, calls = [], [], [], []
    status = "仅文本"
    if ext == ".py":
        try:
            tree = ast.parse(text)
        except (ValueError, SyntaxError, RecursionError):
            return {"symbols": [], "imports": [], "routes": [], "calls": [], "status": "语法未解析"}
        status = "Python AST"
        for node in ast.walk(tree):
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                symbols.append([node.name, node.lineno, node.end_lineno])
                for dec in node.decorator_list:
                    if isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute) and dec.args:
                        if dec.func.attr in ("get", "put", "post", "delete", "patch", "route"):
                            arg = dec.args[0]
                            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                                routes.append([dec.func.attr.upper() + " " + arg.value, dec.lineno])
                            else:
                                status = "Python · 动态路由未解析"
            elif isinstance(node, ast.ImportFrom):
                prefix = "." * node.level + (node.module or "")
                for alias in node.names:
                    imports.append([prefix, node.lineno, alias.name, alias.asname or alias.name])
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    imports.append([alias.name, node.lineno, "", alias.asname or alias.name])
            elif isinstance(node, ast.Call):
                if isinstance(node.func, (ast.Name, ast.Attribute)):
                    calls.append([ast.unparse(node.func)[:120], node.lineno])
    elif ext in (".vue", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"):
        status = "脚本静态提取 · 模板与动态引用未解析"
        script = ext != ".vue"
        for line, raw in enumerate(text.splitlines(), 1):
            if "<script" in raw:
                script = True
            if script and not raw.strip().startswith(("//", "*", "/*")):
                for m in re.finditer(r"""(?:\bfrom\s*|\bimport\s*(?:\(\s*)?|\brequire\(\s*)["']([^"']+)["']""", raw):
                    imports.append([m[1], line, "", ""])
                for m in re.finditer(r"\b(?:function|class|const|let|var)\s+([\w$]+)", raw):
                    symbols.append([m[1], line, line])
                for m in re.finditer(r"""\bpath:\s*['"]([^'"]+)['"]""", raw):
                    routes.append([m[1], line])
            if "</script>" in raw:
                script = False
    if len(symbols) + len(imports) + len(calls) > 5000:
        status = "提取数量已截断"
    return {"symbols": symbols[:1500], "imports": imports[:1500], "routes": routes[:300],
            "calls": calls[:2000], "status": status}


def graph(metadata):
    """File dependency edges point to the dependency, not the importer."""
    edges, unresolved = [], []
    for path, info in metadata.items():
        directory = posixpath.dirname(path)
        calls = {name: n for name, n in info["calls"]}
        for name, line, symbol, alias in info["imports"]:
            if path.endswith(".py"):
                dots = len(name) - len(name.lstrip("."))
                prefix = posixpath.join(directory, "../" * (dots - 1)) if dots else ""
                stem = posixpath.normpath(posixpath.join(prefix, name[dots:].replace(".", "/")))
                variants = [posixpath.join(stem, symbol), stem] if symbol else [stem]
                paths = [posixpath.normpath(v + suffix) for v in variants for suffix in (".py", "/__init__.py")]
            else:
                stem = posixpath.normpath(posixpath.join(directory, name)) if name.startswith(".") else name
                if stem.startswith("@/"):
                    stem = "src/" + stem[2:]
                paths = [stem] + [stem + suffix for ext in (".ts", ".js", ".tsx", ".jsx", ".vue")
                                  for suffix in (ext, "/index" + ext)]
            target = next((p for p in paths if p in metadata), None)
            # Python projects commonly configure an extra source root. Only
            # use it when unambiguous, and keep the inferred edge distinct.
            inferred = False
            if not target and path.endswith(".py") and not dots:
                matches = {base + "/" + p for base in ("apps", "src") for p in paths
                           if base + "/" + p in metadata}
                if len(matches) == 1:
                    target = matches.pop()
                    inferred = True
            if not target:
                unresolved.append([path, line, name])
            elif target != path:
                called = next((n for expr, n in calls.items() if alias and
                               (expr == alias or expr.startswith(alias + "."))), None)
                kind = "导入并调用" if called else "静态导入"
                edges.append({"from": path, "to": target, "line": line, "symbol": symbol,
                              "call": called, "kind": kind + ("（推断源码根）" if inferred else "")})
    return edges, unresolved
