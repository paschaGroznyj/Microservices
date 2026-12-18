"""
agent_sandbox/ws_diff.py — теневые git-снимки workspace для карточки «Изменённые файлы».

Пользовательские репозитории не трогаем: служебные git-dir лежат в
.ws_meta/shadow/<name>.git, а work-tree указывает на корень области или на
вложенный репозиторий первого уровня (repo/.git). Для вложенных репо
objects/info/alternates смотрит в их .git/objects, поэтому файлы из истории
не копируются второй раз.

Снимок = `git add -A && git write-tree` (без коммитов и user.name).
По request_id храним base (первый снимок запроса) и prev (последний снимок):
  diff(base → cur) — итог ответа для карточки,
  diff(prev → cur) — что изменил последний тул (для FlowMap / live),
  diff(open[call_id] → cur) — шаг: что изменил конкретный вызов тула (снимки
      phase="pre"/"post" с call_id). Пара деревьев шага хранится в steps[call_id],
      по ней /diff/step отдаёт patch шага. Деревья без ref-ов держатся, потому что
      в теневых git-dir gc.auto=0 (как и base/prev).

state.json:
  {"requests": {rid: {"chat_id", "message_id", "at", "updated",
                      "base": {prefix: tree}, "prev": {prefix: tree},
                      "cloned": [prefix], "files": int, "add": int, "del": int,
                      "open": {call_id: {"t": {prefix: tree}, "at", "par"}},
                      "steps": {call_id: {"a": {..}, "b": {..}, "n", "add", "del",
                                          "at0", "at", "approx"}}}}}
Хранится последних KEEP_REQUESTS запросов, данные живут, пока жив workspace.

Объём: venv любого имени (pyvenv.cfg), site-/dist-packages, медиа > 1 МБ и файлы > 5 МБ
в снимок не попадают; уже попавшие снимаются с индекса. Фоновый compact() держит деревья
из state.json через refs/ws-keep/* и делает repack + prune, остальное удаляется.
"""

from __future__ import annotations

import fcntl
import fnmatch
import json
import logging
import os
import re
import subprocess
import time
import uuid

log = logging.getLogger("sandbox.ws_diff")

SHADOW_REL = os.path.join(".ws_meta", "shadow")
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"

BIG_FILE_BYTES = 5 * 1024 * 1024      # крупнее — в снимок не берём
MEDIA_FILE_BYTES = 1024 * 1024        # картинки/видео/аудио/архивы крупнее — тоже не берём
SNAP_MAX_BYTES = 128 * 1024 * 1024    # бюджет файлов одного репо в снимке: сверх него
                                      # исключаем сначала медиа, потом самые крупные
PATCH_FILE_MAX = 64 * 1024             # patch одного файла
PATCH_TOTAL_MAX = 256 * 1024           # patch всего ответа
MAX_FILES = 200                        # файлов в ответе
MAX_PATCH_FILES = 60                   # файлов, для которых считаем patch
KEEP_REQUESTS = 40
MAX_STEPS = 200                        # шагов (вызовов с изменениями) на запрос
MAX_OPEN = 50                          # незакрытых pre-снимков (тул упал без post)
STEP_LIST = 20                         # путей в сводке шага (tool_end)
GIT_TIMEOUT = 60
COMPACT_TIMEOUT = 1800                 # repack большого теневого git
COMPACT_LOOSE_BYTES = 64 * 1024 * 1024  # сжимаем, когда loose-объектов больше
COMPACT_MAX_PACKS = 20
KEEP_REF_PREFIX = "refs/ws-keep/"      # деревья из state.json: держат объекты при prune

# Бинарные форматы, которые не дают дельт: для них порог MEDIA_FILE_BYTES.
MEDIA_EXT = {
    "png", "jpg", "jpeg", "webp", "gif", "bmp", "tif", "tiff", "ico", "avif", "heic", "psd",
    "mp4", "webm", "mov", "mkv", "avi", "m4v", "mp3", "wav", "ogg", "oga", "opus", "m4a", "flac",
    "zip", "gz", "tgz", "bz2", "xz", "zst", "7z", "rar", "tar", "whl", "jar",
    "pdf", "pptx", "docx", "xlsx", "dump", "sqlite", "db", "parquet", "npy", "npz", "pt", "pth",
    "onnx", "safetensors", "bin", "ckpt", "so", "dylib", "dll", "exe",
}
# Каталоги пакетов: не берём, как бы ни назывался venv (.venv_agent, .venv-as, .home/.local).
ENV_DIR_NAMES = {"site-packages", "dist-packages"}

# Папки, которые не обходим и не берём в снимок (по имени, на любой глубине).
SKIP_DIRS = {
    ".git", ".ws_meta", "node_modules", ".venv", "venv", ".venvt", "__pycache__",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", ".cache", ".tasks", ".next",
}
# Служебные файлы в корне области.
ROOT_SERVICE_FILES = {".ws_hold", ".last_active", ".created_at", ".ws_secrets"}
STATIC_EXCLUDE = [
    "/.ws_meta/", "/.ws_hold", "/.last_active", "/.created_at", "/.tasks/",
    "/.ws_secrets", "/.ws_secrets.*",  # секреты области: в теневой git не попадают никогда
    "/output/.scripts/",
    "node_modules/", ".venv/", "venv/", ".venvt/", "__pycache__/", "*.pyc",
    ".mypy_cache/", ".pytest_cache/", ".ruff_cache/", ".cache/", ".next/",
    "site-packages/", "dist-packages/",
    ".ws_meta/", ".git/",              # и на любой глубине: копия области не должна попасть в снимок
]
# Секреты: в снимок попадают (иначе не видно, что файл тронут), но patch не отдаём.
SECRET_GLOBS = [
    ".env", ".env.*", "*.env", "*.pem", "*.key", "*.p12", "*.pfx", "*.keystore",
    "id_rsa*", "id_ed25519*", "id_ecdsa*", ".netrc", ".pgpass", ".npmrc", ".pypirc",
    "credentials*.json", "secrets.*", "*secret*.json", "*.kdbx",
]
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


# ── git ────────────────────────────────────────────────────────────

def _git(git_dir: str, work_tree: str | None, *args: str, check: bool = True,
         timeout: int | None = None, stdin: str | None = None) -> str:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", "/tmp"),
        "GIT_DIR": git_dir,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "LC_ALL": "C",
    }
    if work_tree:
        env["GIT_WORK_TREE"] = work_tree
    p = subprocess.run(
        ["git", "-c", "core.quotepath=false", "-c", "safe.directory=*", *args],
        env=env, cwd=work_tree or git_dir,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout or GIT_TIMEOUT,
        input=stdin.encode("utf-8", "surrogateescape") if stdin is not None else None,
    )
    if check and p.returncode != 0:
        raise RuntimeError(f"git {' '.join(args[:2])}: {p.stderr.decode('utf-8', 'replace').strip()[:300]}")
    return p.stdout.decode("utf-8", "surrogateescape")


def _shadow_dir(ws_path: str) -> str:
    return os.path.join(ws_path, SHADOW_REL)


def _state_path(ws_path: str) -> str:
    return os.path.join(_shadow_dir(ws_path), "state.json")


def _gitdir_name(prefix: str) -> str:
    return "root.git" if not prefix else (_SAFE_NAME.sub("_", prefix) or "repo") + ".git"


def _init_gitdir(git_dir: str, alt_objects: str | None) -> None:
    if not os.path.isfile(os.path.join(git_dir, "HEAD")):
        os.makedirs(git_dir, exist_ok=True)
        subprocess.run(["git", "init", "-q", "--bare", git_dir], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=GIT_TIMEOUT)
        for k, v in (("core.bare", "false"), ("core.autocrlf", "false"),
                     ("core.filemode", "false"), ("gc.auto", "0"),
                     ("core.bigFileThreshold", "1m")):
            _git(git_dir, None, "config", k, v)
    alt_file = os.path.join(git_dir, "objects", "info", "alternates")
    if alt_objects and os.path.isdir(alt_objects):
        cur = open(alt_file, encoding="utf-8").read().strip() if os.path.exists(alt_file) else ""
        if cur != alt_objects:
            os.makedirs(os.path.dirname(alt_file), exist_ok=True)
            with open(alt_file, "w", encoding="utf-8") as f:
                f.write(alt_objects + "\n")


def _repo_objects(repo_dir: str) -> str | None:
    """objects/ пользовательского репо (поддержка .git-файла у worktree/submodule)."""
    dot = os.path.join(repo_dir, ".git")
    if os.path.isdir(dot):
        return os.path.join(dot, "objects")
    if os.path.isfile(dot):
        try:
            line = open(dot, encoding="utf-8").read().strip()
            if line.startswith("gitdir:"):
                gd = line.split(":", 1)[1].strip()
                gd = gd if os.path.isabs(gd) else os.path.normpath(os.path.join(repo_dir, gd))
                common = os.path.join(gd, "commondir")
                if os.path.isfile(common):
                    gd = os.path.normpath(os.path.join(gd, open(common).read().strip()))
                return os.path.join(gd, "objects")
        except OSError:
            return None
    return None


def _repos(ws_path: str) -> list[dict]:
    """Корень + вложенные репозитории первого уровня (dir/.git)."""
    out = [{"prefix": "", "work_tree": ws_path, "alt": _repo_objects(ws_path)}]
    try:
        entries = sorted(os.listdir(ws_path))
    except OSError:
        entries = []
    for name in entries:
        sub = os.path.join(ws_path, name)
        if name in SKIP_DIRS or name.startswith(".ws_") or os.path.islink(sub) or not os.path.isdir(sub):
            continue
        if os.path.exists(os.path.join(sub, ".git")):
            out.append({"prefix": name, "work_tree": sub, "alt": _repo_objects(sub)})
    for r in out:
        r["git_dir"] = os.path.join(_shadow_dir(ws_path), _gitdir_name(r["prefix"]))
    return out


def _is_media(rel: str) -> bool:
    return rel.rsplit(".", 1)[-1].lower() in MEDIA_EXT if "." in rel.rsplit("/", 1)[-1] else False


def _excluded(work_tree: str, skip_top: set[str]) -> tuple[list[str], list[str]]:
    """Что не берём в снимок: (каталоги, файлы).

    Каталоги: виртуальные окружения любого имени (есть pyvenv.cfg) и site-/dist-packages.
    Файлы: крупнее BIG_FILE_BYTES, медиа крупнее MEDIA_FILE_BYTES и, если остальное не
    влезает в SNAP_MAX_BYTES, сначала медиа, потом самые крупные из оставшихся."""
    env_dirs: list[str] = []
    big: list[tuple[int, str]] = []
    rest: list[tuple[int, bool, str]] = []
    for root, dirs, files in os.walk(work_tree):
        rel_root = os.path.relpath(root, work_tree)
        if rel_root == ".":
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS and d not in skip_top]
        else:
            if "pyvenv.cfg" in files:
                env_dirs.append(rel_root.replace(os.sep, "/"))
                dirs[:] = []
                continue
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        keep = []
        for d in dirs:
            if d in ENV_DIR_NAMES:
                env_dirs.append(os.path.relpath(os.path.join(root, d), work_tree).replace(os.sep, "/"))
            else:
                keep.append(d)
        dirs[:] = keep
        for fn in files:
            fp = os.path.join(root, fn)
            try:
                if os.path.islink(fp):
                    continue
                size = os.path.getsize(fp)
            except OSError:
                continue
            rel = os.path.relpath(fp, work_tree).replace(os.sep, "/")
            media = _is_media(rel)
            if size > BIG_FILE_BYTES or (media and size > MEDIA_FILE_BYTES):
                big.append((size, rel))
            else:
                rest.append((size, media, rel))
    total = sum(sz for sz, _, _ in rest)
    if total > SNAP_MAX_BYTES:
        rest.sort(key=lambda t: (t[1], t[0]), reverse=True)     # медиа первыми, крупные раньше
        i = 0
        while total > SNAP_MAX_BYTES and i < len(rest):
            total -= rest[i][0]
            i += 1
        big += [(sz, rel) for sz, _, rel in rest[:i]]
    big.sort(reverse=True)
    env_dirs.sort()
    return env_dirs, [rel for _, rel in big]


def _big_files(work_tree: str, skip_top: set[str]) -> list[str]:
    """Совместимость: только файлы из _excluded."""
    return _excluded(work_tree, skip_top)[1]


def _glob_escape(path: str) -> str:
    return re.sub(r"([\[\]*?!#\\ ])", r"\\\1", path)


def _write_exclude(git_dir: str, nested: list[str], big: list[str],
                   env_dirs: list[str] | None = None) -> None:
    lines = ["# ws_diff: служебное и тяжёлое", *STATIC_EXCLUDE]
    lines += ["# вложенные репозитории (свой теневой индекс)"] + [f"/{_glob_escape(n)}/" for n in nested]
    lines += ["# виртуальные окружения (pyvenv.cfg)"] + [f"/{_glob_escape(d)}/" for d in (env_dirs or [])[:500]]
    lines += [f"# файлы > {BIG_FILE_BYTES // (1024 * 1024)} МБ, медиа > {MEDIA_FILE_BYTES // 1024} КБ"
              f" и сверх бюджета {SNAP_MAX_BYTES // (1024 * 1024)} МБ"]
    lines += ["/" + _glob_escape(b) for b in big[:2000]]
    path = os.path.join(git_dir, "info", "exclude")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    text = "\n".join(lines) + "\n"
    try:
        if open(path, encoding="utf-8").read() == text:
            return
    except OSError:
        pass
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def _clean_git_garbage(git_dir: str) -> int:
    """Убирает следы прерванного git (таймаут, OOM, рестарт): index.lock и
    недописанные tmp_pack_*/tmp_idx_*/tmp_obj_*. Без этого index.lock блокирует
    все следующие снимки, а tmp_pack с крупными файлами остаётся на диске.
    Вызывать только под _Lock: другой git в этом git-dir тогда не работает."""
    paths = [os.path.join(git_dir, "index.lock")]
    objects = os.path.join(git_dir, "objects")
    for d in [os.path.join(objects, "pack"), objects]:
        try:
            paths += [os.path.join(d, n) for n in os.listdir(d) if n.startswith("tmp_")]
        except OSError:
            pass
    try:
        for sub in os.listdir(objects):
            if len(sub) == 2:
                sd = os.path.join(objects, sub)
                paths += [os.path.join(sd, n) for n in os.listdir(sd) if n.startswith("tmp_obj_")]
    except OSError:
        pass
    freed = 0
    for fp in paths:
        try:
            sz = os.path.getsize(fp)
            os.remove(fp)
            freed += sz
            log.warning("[ws_diff] removed stale %s (%d bytes)", fp, sz)
        except FileNotFoundError:
            pass
        except OSError as e:
            log.warning("[ws_diff] cannot remove %s: %s", fp, e)
    return freed


# ── состояние и блокировка ─────────────────────────────────────────

class _Lock:
    def __init__(self, ws_path: str):
        os.makedirs(_shadow_dir(ws_path), exist_ok=True)
        self.path = os.path.join(_shadow_dir(ws_path), ".lock")

    def __enter__(self):
        self.f = open(self.path, "a+")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        try:
            fcntl.flock(self.f, fcntl.LOCK_UN)
        finally:
            self.f.close()


def _load_state(ws_path: str) -> dict:
    try:
        with open(_state_path(ws_path), encoding="utf-8") as f:
            st = json.load(f)
        if isinstance(st, dict) and isinstance(st.get("requests"), dict):
            return st
    except (OSError, ValueError):
        pass
    return {"requests": {}}


def _save_state(ws_path: str, st: dict) -> None:
    reqs = st.get("requests") or {}
    if len(reqs) > KEEP_REQUESTS:
        keep = sorted(reqs.items(), key=lambda kv: kv[1].get("updated") or 0)[-KEEP_REQUESTS:]
        st["requests"] = dict(keep)
    path = _state_path(ws_path)
    tmp = f"{path}.tmp{uuid.uuid4().hex[:6]}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False)
    os.replace(tmp, path)


# ── публичное API ──────────────────────────────────────────────────

def init_workspace(ws_path: str) -> None:
    """Вызывается из /workspace/create: теневой git корня + пустой стартовый снимок."""
    with _Lock(ws_path):
        r = _repos(ws_path)[0]
        _init_gitdir(r["git_dir"], r["alt"])
        _write_exclude(r["git_dir"], [], [])
        st = _load_state(ws_path)
        st.setdefault("created", time.time())
        _save_state(ws_path, st)


def _snapshot(ws_path: str) -> dict[str, str]:
    repos = _repos(ws_path)
    nested = [r["prefix"] for r in repos if r["prefix"]]
    trees: dict[str, str] = {}
    for r in repos:
        _init_gitdir(r["git_dir"], r["alt"])
        skip_top = set(nested) if not r["prefix"] else set()
        if not r["prefix"]:
            skip_top |= ROOT_SERVICE_FILES
        _clean_git_garbage(r["git_dir"])
        env_dirs, big = _excluded(r["work_tree"], skip_top)
        _write_exclude(r["git_dir"], nested if not r["prefix"] else [], big, env_dirs)
        try:
            _untrack_ignored(r["git_dir"], r["work_tree"])
            _git(r["git_dir"], r["work_tree"], "add", "-A", "--ignore-errors", ".", check=False)
            trees[r["prefix"]] = _git(r["git_dir"], r["work_tree"], "write-tree").strip() or EMPTY_TREE
        except subprocess.TimeoutExpired:
            _clean_git_garbage(r["git_dir"])
            raise RuntimeError(f"snapshot {r['prefix'] or '/'}: git timeout {GIT_TIMEOUT}s") from None
    return trees


def _untrack_ignored(git_dir: str, work_tree: str) -> int:
    """Снимает с индекса файлы, которые уже попали в снимок, а теперь исключены
    (вырос размер, новый venv, правило поменялось). Иначе `add -A` продолжает
    обновлять их и копит версии. Рабочие файлы не трогает (--cached)."""
    out = _git(git_dir, work_tree, "ls-files", "-z", "-c", "-i", "--exclude-standard", check=False)
    paths = [p for p in out.split("\0") if p]
    if paths:
        # -f: в теневом git нет HEAD, без него rm отказывается снимать «staged» файл
        _git(git_dir, work_tree, "rm", "-q", "-r", "-f", "--cached", "--ignore-unmatch",
             "--pathspec-from-file=-", "--pathspec-file-nul", check=False, stdin="\0".join(paths))
    return len(paths)


def _clone_base(ws_path: str, prefix: str) -> tuple[str, bool]:
    """База для репо, появившегося во время запроса: дерево HEAD клона (иначе «+3000 файлов»)."""
    sub = os.path.join(ws_path, prefix)
    gd = os.path.join(_shadow_dir(ws_path), _gitdir_name(prefix))
    try:
        user_git = os.path.join(sub, ".git")
        if os.path.isdir(user_git):
            env_dir = user_git
        else:
            objs = _repo_objects(sub)
            env_dir = os.path.dirname(objs) if objs else None
        if env_dir:
            tree = _git(env_dir, sub, "rev-parse", "--verify", "-q", "HEAD^{tree}", check=False).strip()
            # дерево клона доступно теневому git через alternates
            if tree and subprocess.run(["git", "--git-dir", gd, "cat-file", "-e", tree],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
                return tree, True
    except Exception as e:  # noqa: BLE001
        log.debug("[ws_diff] clone base %s: %s", prefix, e)
    return EMPTY_TREE, False


def snap(ws_path: str, request_id: str, chat_id: str | None = None,
         message_id: str | None = None, call_id: str | None = None,
         phase: str | None = None) -> dict:
    """Снимок после (или до) тула. Первый снимок запроса становится base.

    call_id + phase="pre" — запоминаем дерево перед вызовом; call_id + phase="post" —
    step = diff(дерево перед этим вызовом → cur), шаг сохраняется в steps[call_id].
    Без call_id step = diff(prev → cur), как раньше."""
    if not request_id:
        raise ValueError("request_id обязателен")
    if phase not in (None, "pre", "post"):
        raise ValueError("phase: pre | post")
    with _Lock(ws_path):
        cur = _snapshot(ws_path)
        st = _load_state(ws_path)
        req = st["requests"].get(request_id)
        now = time.time()
        if req is None:
            req = {"chat_id": str(chat_id) if chat_id is not None else None, "message_id": None,
                   "at": now, "base": dict(cur), "prev": dict(cur), "cloned": []}
            st["requests"][request_id] = req
        if chat_id is not None and not req.get("chat_id"):
            req["chat_id"] = str(chat_id)
        if message_id:
            req["message_id"] = str(message_id)
        prev = dict(req.get("prev") or {})
        for prefix in cur:
            if prefix not in req["base"]:
                tree, cloned = _clone_base(ws_path, prefix)
                req["base"][prefix] = tree
                prev.setdefault(prefix, tree)
                if cloned and prefix not in req["cloned"]:
                    req["cloned"].append(prefix)
        if call_id and phase == "pre":
            opened = req.setdefault("open", {})
            opened[call_id] = {"t": dict(cur), "at": now, "par": bool(opened)}
            if len(opened) > MAX_OPEN:
                for old in sorted(opened, key=lambda k: opened[k].get("at") or 0)[:len(opened) - MAX_OPEN]:
                    opened.pop(old, None)
            step = _numstat(ws_path, prev, cur)
        elif call_id and phase == "post":
            step = _close_step(ws_path, req, call_id, prev, cur, now)
        else:
            step = _numstat(ws_path, prev, cur)
        req["prev"] = dict(cur)
        req["updated"] = now
        full = diff_trees(ws_path, req["base"], cur, cloned=req.get("cloned") or [])
        req["files"], req["add"], req["del"] = full["files_count"], full["add"], full["del"]
        _save_state(ws_path, st)
    full["request_id"] = request_id
    full["chat_id"] = req.get("chat_id")
    full["message_id"] = req.get("message_id")
    full["base_at"] = req.get("at")
    full["updated"] = now
    full["step"] = step
    return full


def _close_step(ws_path: str, req: dict, call_id: str, prev: dict, cur: dict, now: float) -> dict:
    """post-снимок вызова: diff от его pre-дерева. Пересечение по времени с другим
    вызовом в этой же области → approx (чужие изменения могли попасть в окно)."""
    opened = req.setdefault("open", {})
    o = opened.pop(call_id, None)
    a = dict(o["t"]) if o else dict(prev)
    for prefix in cur:                       # репо появилось во время вызова → его base
        a.setdefault(prefix, req["base"].get(prefix, EMPTY_TREE))
    at0 = o.get("at") if o else req.get("updated") or now
    steps = req.setdefault("steps", {})
    approx = bool(o and o.get("par")) or bool(opened) or any(
        (s.get("at") or 0) > at0 for k, s in steps.items() if k != call_id)
    step = _numstat(ws_path, a, cur)
    step["approx"] = approx
    step["call_id"] = call_id
    if step["files_count"]:
        steps[call_id] = {"a": a, "b": dict(cur), "n": step["files_count"], "add": step["add"],
                          "del": step["del"], "at0": at0, "at": now, "approx": approx}
        if len(steps) > MAX_STEPS:
            for old in sorted(steps, key=lambda k: steps[k].get("at") or 0)[:len(steps) - MAX_STEPS]:
                steps.pop(old, None)
    return step


def get_step_diff(ws_path: str, request_id: str, call_id: str,
                  chat_id: str | None = None) -> dict | None:
    """Полный diff одного вызова (patch по клику на шаг). chat_id — сверка владельца запроса."""
    st = _load_state(ws_path)
    req = st["requests"].get(request_id)
    if not req:
        return None
    if chat_id is not None and str(req.get("chat_id")) != str(chat_id):
        return None
    s = (req.get("steps") or {}).get(call_id)
    if not s:
        return None
    full = diff_trees(ws_path, s.get("a") or {}, s.get("b") or {})
    full.update({"request_id": request_id, "call_id": call_id, "chat_id": req.get("chat_id"),
                 "approx": bool(s.get("approx")), "base_at": s.get("at0"), "updated": s.get("at")})
    return full


def step_blob(ws_path: str, request_id: str, call_id: str, path: str) -> tuple[str, bytes] | None:
    """Версия файла после шага call_id из теневого снимка: (sha блоба, байты).

    Превью и скачивание в карточке шага иначе читают живой файл, и все шаги
    показывают последнюю версию. None: шага нет, файл удалён в этом шаге или не
    попал в снимок (медиа > MEDIA_FILE_BYTES, файл > BIG_FILE_BYTES)."""
    st = _load_state(ws_path)
    req = st["requests"].get(request_id)
    s = req and (req.get("steps") or {}).get(call_id)
    if not s:
        return None
    trees = s.get("b") or {}
    path = path.strip("/")
    prefix = max((p for p in trees if p and path.startswith(p + "/")), key=len, default="")
    tree = trees.get(prefix)
    rel = path[len(prefix) + 1:] if prefix else path
    gd = os.path.join(_shadow_dir(ws_path), _gitdir_name(prefix))
    if not tree or not rel or not os.path.isdir(gd):
        return None
    out = _git(gd, None, "ls-tree", "-z", tree, "--", rel, check=False)
    # <mode> SP <type> SP <sha> TAB <path> NUL; точное совпадение пути, только blob
    for rec in out.split("\0"):
        meta, _, p = rec.partition("\t")
        parts = meta.split()
        if p == rel and len(parts) == 3 and parts[1] == "blob":
            sha = parts[2]
            r = subprocess.run(["git", "--git-dir", gd, "cat-file", "blob", sha],
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=GIT_TIMEOUT)
            return (sha, r.stdout) if r.returncode == 0 else None
    return None


def get_request_diff(ws_path: str, request_id: str) -> dict | None:
    st = _load_state(ws_path)
    req = st["requests"].get(request_id)
    if not req:
        return None
    full = diff_trees(ws_path, req.get("base") or {}, req.get("prev") or {}, cloned=req.get("cloned") or [])
    full.update({"request_id": request_id, "chat_id": req.get("chat_id"),
                 "message_id": req.get("message_id"), "base_at": req.get("at"),
                 "updated": req.get("updated")})
    return full


def attach_message(ws_path: str, request_id: str, message_id: str) -> bool:
    with _Lock(ws_path):
        st = _load_state(ws_path)
        req = st["requests"].get(request_id)
        if not req:
            return False
        req["message_id"] = str(message_id)
        _save_state(ws_path, st)
    return True


def requests_for_chat(ws_path: str, chat_id: str) -> list[tuple[str, dict]]:
    """(request_id, meta) этого чата с непустым diff."""
    st = _load_state(ws_path)
    out = []
    for rid, req in st["requests"].items():
        if str(req.get("chat_id")) == str(chat_id) and (req.get("files") or 0) > 0:
            out.append((rid, req))
    return out


def has_request(ws_path: str, request_id: str) -> bool:
    return request_id in _load_state(ws_path)["requests"]


# ── diff ───────────────────────────────────────────────────────────

def _is_secret(path: str) -> bool:
    base = path.rsplit("/", 1)[-1].lower()
    return any(fnmatch.fnmatch(base, g) for g in SECRET_GLOBS)


def _parse_raw(out: str) -> list[dict]:
    """`diff-tree -r -M -z --raw --numstat`: сначала raw-записи, затем numstat."""
    parts = out.split("\0")
    items: list[dict] = []
    i = 0
    while i < len(parts) and parts[i].startswith(":"):
        meta = parts[i].split()
        status = meta[4] if len(meta) > 4 else "M"
        letter = status[0]
        if letter in ("R", "C"):
            old, new = parts[i + 1], parts[i + 2]
            i += 3
        else:
            old = new = parts[i + 1]
            i += 2
        items.append({"status": letter, "old_path": old, "path": new,
                      "old_mode": meta[0][1:], "new_mode": meta[1],
                      "old_blob": meta[2], "new_blob": meta[3]})
    k = 0
    while i < len(parts) and k < len(items):
        rec = parts[i]
        if not rec:
            i += 1
            continue
        cols = rec.split("\t")
        add, dele = (cols + ["", ""])[:2]
        if len(cols) >= 3 and cols[2] == "":   # rename: путь в следующих двух полях
            i += 3
        else:
            i += 1
        it = items[k]
        it["binary"] = add == "-"
        it["add"] = 0 if add == "-" else int(add or 0)
        it["del"] = 0 if dele == "-" else int(dele or 0)
        k += 1
    return items


def _diff_items(git_dir: str, a: str, b: str) -> list[dict]:
    if a == b:
        return []
    out = _git(git_dir, None, "diff-tree", "-r", "-M", "-z", "--raw", "--numstat", a, b)
    return _parse_raw(out)


def _numstat(ws_path: str, prev: dict, cur: dict) -> dict:
    files = add = dele = 0
    paths: list[str] = []
    items: list[dict] = []
    for prefix, tree in cur.items():
        gd = os.path.join(_shadow_dir(ws_path), _gitdir_name(prefix))
        base = prev.get(prefix, EMPTY_TREE)
        for it in _diff_items(gd, base, tree):
            files += 1
            add += it["add"]
            dele += it["del"]
            if len(paths) < STEP_LIST:
                path = (prefix + "/" if prefix else "") + _disp(it["path"])
                paths.append(path)
                items.append({"p": path, "s": it["status"], "a": it["add"], "d": it["del"],
                              "b": 1 if it["binary"] else 0})
    return {"files_count": files, "add": add, "del": dele, "paths": paths, "list": items}


def _blob_size(git_dir: str, blob: str) -> int | None:
    if not blob or set(blob) == {"0"}:
        return None
    try:
        return int(_git(git_dir, None, "cat-file", "-s", blob).strip())
    except Exception:  # noqa: BLE001
        return None


def _patch(git_dir: str, a: str, b: str, it: dict) -> tuple[str, bool]:
    paths = [it["path"]] if it["old_path"] == it["path"] else [it["old_path"], it["path"]]
    out = _git(git_dir, None, "diff-tree", "-p", "-M", "--no-color", "--no-ext-diff", "-U3",
               a, b, "--", *paths, check=False)
    at = out.find("\n@@")
    raw = out[at + 1:].encode("utf-8", "surrogateescape") if at >= 0 else b""
    cut = len(raw) > PATCH_FILE_MAX
    if cut:
        raw = raw[:PATCH_FILE_MAX]
        raw = raw[: raw.rfind(b"\n") + 1]
    return _patch_text(raw), cut


def _patch_text(raw: bytes) -> str:
    """Patch для JSON: построчно UTF-8, иначе cp1251, иначе U+FFFD.

    _git декодирует вывод через surrogateescape (байты не теряются), но
    lone surrogates не кодируются в UTF-8 и роняют JSON-ответ /diff/snap.
    Построчно, потому что файл может быть смешанным, а заголовки hunk — ASCII.
    """
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    out = []
    for line in raw.splitlines(keepends=True):
        try:
            out.append(line.decode("utf-8"))
        except UnicodeDecodeError:
            try:
                out.append(line.decode("cp1251"))
            except UnicodeDecodeError:
                out.append(line.decode("utf-8", "replace"))
    return "".join(out)


def _disp(name: str) -> str:
    """Имя файла из вывода git для JSON/state.json: без lone surrogates.

    Для git-команд по-прежнему используется исходное имя (it["path"]).
    """
    try:
        name.encode("utf-8")
        return name
    except UnicodeEncodeError:
        return _patch_text(name.encode("utf-8", "surrogateescape"))


def diff_trees(ws_path: str, base: dict, cur: dict, cloned: list | None = None) -> dict:
    files: list[dict] = []
    total_add = total_del = 0
    for prefix in sorted(set(base) | set(cur), key=lambda p: (p != "", p)):
        gd = os.path.join(_shadow_dir(ws_path), _gitdir_name(prefix))
        a, b = base.get(prefix, EMPTY_TREE), cur.get(prefix, EMPTY_TREE)
        if a == b or not os.path.isdir(gd):
            continue
        for it in _diff_items(gd, a, b):
            pre = prefix + "/" if prefix else ""
            rec = {
                "path": pre + _disp(it["path"]),
                "old_path": pre + _disp(it["old_path"]) if it["old_path"] != it["path"] else None,
                "status": it["status"],
                "add": it["add"], "del": it["del"],
                "binary": it["binary"],
                "secret": _is_secret(it["path"]),
                "_gd": gd, "_a": a, "_b": b, "_it": it,
            }
            total_add += it["add"]
            total_del += it["del"]
            files.append(rec)
    files_count = len(files)
    files = files[:MAX_FILES]
    budget = PATCH_TOTAL_MAX
    for n, rec in enumerate(files):
        gd, a, b, it = rec.pop("_gd"), rec.pop("_a"), rec.pop("_b"), rec.pop("_it")
        if rec["binary"]:
            rec["size_before"] = _blob_size(gd, it["old_blob"])
            rec["size_after"] = _blob_size(gd, it["new_blob"])
            continue
        if rec["secret"]:
            continue
        if n >= MAX_PATCH_FILES or budget <= 0:
            rec["patch"] = None
            rec["patch_omitted"] = True
            continue
        body, cut = _patch(gd, a, b, it)
        if len(body) > budget:
            body = body[:budget]
            body = body[: body.rfind("\n") + 1]
            cut = True
        budget -= len(body)
        rec["patch"] = body
        if cut:
            rec["patch_truncated"] = True
    return {"files": files, "files_count": files_count, "add": total_add, "del": total_del,
            "truncated": files_count > len(files), "cloned": list(cloned or [])}


# ── сжатие теневых git-dir ─────────────────────────────────────────
#
# gc.auto=0, поэтому каждая версия каждого файла остаётся loose-объектом навсегда,
# даже когда запрос, который на неё ссылался, вытеснен из state.json (KEEP_REQUESTS).
# compact(): деревья из state.json → refs/ws-keep/*, repack -a -d -l (дельты, без копий
# объектов из alternates пользовательских репо), prune --expire=now. Всё под _Lock:
# снимок в это время ждёт, зато prune не увидит дерево, на которое ещё нет ref.

def _state_trees(st: dict) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}

    def add(m: dict | None) -> None:
        for prefix, tree in (m or {}).items():
            if tree and tree != EMPTY_TREE:
                out.setdefault(prefix, set()).add(tree)

    for req in (st.get("requests") or {}).values():
        add(req.get("base"))
        add(req.get("prev"))
        for o in (req.get("open") or {}).values():
            add(o.get("t"))
        for s in (req.get("steps") or {}).values():
            add(s.get("a"))
            add(s.get("b"))
    return out


def _count_objects(git_dir: str) -> dict:
    out = _git(git_dir, None, "count-objects", "-v", check=False)
    d = {}
    for line in out.splitlines():
        k, _, v = line.partition(":")
        try:
            d[k.strip()] = int(v.strip())
        except ValueError:
            pass
    # size / size-pack в КиБ
    return {"loose": d.get("count", 0), "loose_bytes": d.get("size", 0) * 1024,
            "packs": d.get("packs", 0), "pack_bytes": d.get("size-pack", 0) * 1024}


def _needs_compact(c: dict) -> bool:
    return c["loose_bytes"] > COMPACT_LOOSE_BYTES or c["packs"] > COMPACT_MAX_PACKS


def _set_keep_refs(git_dir: str, trees: set[str]) -> None:
    old = _git(git_dir, None, "for-each-ref", "--format=%(refname)", KEEP_REF_PREFIX, check=False).split()
    cmds = [f"delete {r}" for r in old if r[len(KEEP_REF_PREFIX):] not in trees]
    have = {r[len(KEEP_REF_PREFIX):] for r in old}
    for t in sorted(trees - have):
        if subprocess.run(["git", "--git-dir", git_dir, "cat-file", "-e", t],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            cmds.append(f"create {KEEP_REF_PREFIX}{t} {t}")
    if cmds:
        _git(git_dir, None, "update-ref", "--stdin", stdin="\n".join(cmds) + "\n")


def compact(ws_path: str, force: bool = False) -> dict:
    """Сжимает теневые git-dir области. Возвращает {gitdir: {before, after}}."""
    shadow = _shadow_dir(ws_path)
    if not os.path.isdir(shadow):
        return {}
    res: dict[str, dict] = {}
    with _Lock(ws_path):
        trees = _state_trees(_load_state(ws_path))
        by_name = {_gitdir_name(p): t for p, t in trees.items()}
        for name in sorted(os.listdir(shadow)):
            gd = os.path.join(shadow, name)
            if not name.endswith(".git") or not os.path.isfile(os.path.join(gd, "HEAD")):
                continue
            before = _count_objects(gd)
            if not force and not _needs_compact(before):
                continue
            t0 = time.time()
            try:
                _clean_git_garbage(gd)
                _set_keep_refs(gd, by_name.get(name, set()))
                _git(gd, None, "repack", "-a", "-d", "-l", "-q", timeout=COMPACT_TIMEOUT)
                _git(gd, None, "prune", "--expire=now", timeout=COMPACT_TIMEOUT)
            except subprocess.TimeoutExpired:
                _clean_git_garbage(gd)
                log.warning("[ws_diff] compact %s: timeout %ss", gd, COMPACT_TIMEOUT)
                continue
            except Exception as e:  # noqa: BLE001
                log.warning("[ws_diff] compact %s: %s", gd, e)
                continue
            after = _count_objects(gd)
            res[name] = {"before": before, "after": after, "sec": round(time.time() - t0, 1)}
            log.info("[ws_diff] compact %s/%s: %.1f→%.1f МБ за %.1f с", os.path.basename(ws_path), name,
                     (before["loose_bytes"] + before["pack_bytes"]) / 2**20,
                     (after["loose_bytes"] + after["pack_bytes"]) / 2**20, res[name]["sec"])
    return res
