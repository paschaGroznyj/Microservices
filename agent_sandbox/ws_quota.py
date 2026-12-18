"""Квота области и защита общего диска фабрики (включая DinD).

Область (workspace) и DinD (sandbox_dind, /var/lib/docker) лежат на одном
физическом диске. RLIMIT_FSIZE режет только размер одного файла, а записи
внутри DinD-контейнеров он не видит, поэтому одна область могла забить весь
диск до 100% (инцидент 18.12: чат 99b7628e, ~29 ГБ).

Три уровня:
  1. Предпроверка (precheck): на диске меньше DISK_MIN_FREE_GB или область
     превысила WS_QUOTA_GB — запуск отклоняется. Команды уборки (rm, docker
     rm/rmi/prune, du, df…) проходят всегда, иначе место не освободить.
  2. Предупреждение: свободно меньше DISK_WARN_FREE_GB или область заняла
     больше WS_WARN_RATIO квоты — запуск идёт, в ответ добавляется warning.
  3. Сторож на время запуска (watch): свободного стало меньше DISK_KILL_FREE_GB —
     процессы запуска убиваются (по метке AUGENT_RUN_TOKEN в окружении: её
     наследуют все потомки, даже ушедшие в setsid), запущенные контейнеры DinD
     области и созданные за время запуска останавливаются (не удаляются).

Учёт DinD по области: после запуска, где упоминался docker, контейнеры и образы,
созданные в окне запуска, пишутся в .ws_meta/docker_owned.json. Размер области =
du(области) + SizeRw этих контейнеров + Size этих образов. Окно по времени: при
одновременных docker-запусках из разных областей контейнер может попасть не
туда — для квоты это допустимая погрешность.
"""
from __future__ import annotations

import json
import logging
import os
import re
import signal
import subprocess
import threading
import time
import urllib.request
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field

log = logging.getLogger("ws_quota")

GiB = 1024 ** 3


def _env_gb(name: str, default: float) -> int:
    try:
        return int(float(os.getenv(name, default)) * GiB)
    except ValueError:
        return int(default * GiB)


WS_QUOTA_BYTES = _env_gb("WS_QUOTA_GB", 1)
WS_WARN_RATIO = float(os.getenv("WS_WARN_RATIO", "0.8"))
DISK_WARN_FREE = _env_gb("DISK_WARN_FREE_GB", 15)
DISK_MIN_FREE = _env_gb("DISK_MIN_FREE_GB", 5)
DISK_KILL_FREE = _env_gb("DISK_KILL_FREE_GB", 2)
# На маленьком диске абсолютные пороги бессмысленны: берём меньшее из ГБ и доли.
DISK_WARN_PCT = float(os.getenv("DISK_WARN_FREE_PCT", "10")) / 100
DISK_MIN_PCT = float(os.getenv("DISK_MIN_FREE_PCT", "3")) / 100
DISK_KILL_PCT = float(os.getenv("DISK_KILL_FREE_PCT", "1")) / 100
WATCH_INTERVAL = float(os.getenv("DISK_WATCH_INTERVAL", "2"))
USAGE_TTL = float(os.getenv("WS_USAGE_TTL", "300"))
DU_TIMEOUT = float(os.getenv("WS_DU_TIMEOUT", "60"))
DOCKER_TIMEOUT = float(os.getenv("WS_DOCKER_TIMEOUT", "5"))

OWNED_REL = os.path.join(".ws_meta", "docker_owned.json")
TOKEN_ENV = "AUGENT_RUN_TOKEN"

# Команды уборки/диагностики пропускаем даже при переполнении. Каждая часть
# цепочки (&&, ||, ;, |) должна быть такой командой.
_CLEANUP_PART = re.compile(
    r"""^\s*(?:sudo\s+)?(?:
        rm|rmdir|unlink|truncate|du|df|ls|pwd|cd|echo|cat|head|tail|wc|sort|stat|find|true|
        git\s+(?:gc|prune|worktree\s+(?:prune|remove)|clean|status)|
        npm\s+cache\s+clean|pip\s+cache\s+purge|
        docker\s+(?:rm|rmi|stop|kill|ps|images|system\s+(?:df|prune)|
                   (?:image|container|volume|builder|network)\s+(?:prune|rm|ls))
    )(?:\s|$)""",
    re.X,
)
_FIND_UNSAFE = re.compile(r"-exec(?!\s+rm\b)|-execdir(?!\s+rm\b)|-ok\b|-fprint")


def disk_free(path: str) -> tuple[int, int]:
    """(свободно, всего) байт на диске, где лежит path."""
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize, st.f_blocks * st.f_frsize


def thresholds(total: int) -> tuple[int, int, int]:
    """(warn, block, kill) байт свободного места для диска объёмом total."""
    return (min(DISK_WARN_FREE, int(total * DISK_WARN_PCT)),
            min(DISK_MIN_FREE, int(total * DISK_MIN_PCT)),
            min(DISK_KILL_FREE, int(total * DISK_KILL_PCT)))


def fmt(n: int | None) -> str:
    if n is None:
        return "?"
    for unit, k in (("ГБ", GiB), ("МБ", 1024 ** 2), ("КБ", 1024)):
        if abs(n) >= k:
            return f"{n / k:.1f} {unit}"
    return f"{n} Б"


def _as_text(commands) -> str:
    if commands is None:
        return ""
    return commands if isinstance(commands, str) else " ".join(map(str, commands))


def is_cleanup(commands) -> bool:
    """True, если вся команда — уборка/диагностика (её не блокируем)."""
    text = re.sub(r"\d?>>?\s*/dev/null|\d>&\d", " ", _as_text(commands))
    if not text.strip() or re.search(r"[`>]|\$\(", text):
        return False
    parts = [p for p in re.split(r"&&|\|\||;|\||\n", text) if p.strip()]
    for p in parts:
        if not _CLEANUP_PART.match(p):
            return False
        if p.strip().startswith("find") and _FIND_UNSAFE.search(p):
            return False
    return True


# ── Docker API (DinD) ───────────────────────────────────────────────

def _docker_base() -> str | None:
    host = os.getenv("DOCKER_HOST", "tcp://sandbox_dind:2375")
    if not host.startswith("tcp://"):
        return None
    return "http://" + host[len("tcp://"):]


def docker_get(path: str, timeout: float = DOCKER_TIMEOUT):
    base = _docker_base()
    if not base:
        return None
    with urllib.request.urlopen(base + path, timeout=timeout) as r:  # noqa: S310 — внутренний DinD
        return json.loads(r.read().decode())


def docker_post(path: str, timeout: float = 30) -> None:
    base = _docker_base()
    if not base:
        return
    req = urllib.request.Request(base + path, data=b"", method="POST")
    with urllib.request.urlopen(req, timeout=timeout):  # noqa: S310
        pass


def mentions_docker(commands) -> bool:
    return "docker" in _as_text(commands)


def _owned_path(ws_path: str) -> str:
    return os.path.join(ws_path, OWNED_REL)


def load_owned(ws_path: str) -> dict:
    try:
        with open(_owned_path(ws_path), encoding="utf-8") as f:
            d = json.load(f)
        return {"containers": list(d.get("containers") or []), "images": list(d.get("images") or [])}
    except (OSError, ValueError, AttributeError):
        return {"containers": [], "images": []}


def _save_owned(ws_path: str, owned: dict) -> None:
    p = _owned_path(ws_path)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(owned, f)
    os.replace(tmp, p)


def record_docker_window(ws_path: str, t_start: float, t_end: float) -> dict:
    """Запоминает контейнеры/образы DinD, созданные в окне запуска."""
    owned = load_owned(ws_path)
    lo, hi = int(t_start) - 1, int(t_end) + 1
    try:
        conts = docker_get("/containers/json?all=1") or []
        imgs = docker_get("/images/json") or []
    except Exception as e:  # noqa: BLE001
        log.debug("[ws_quota] docker недоступен: %s", e)
        return owned
    alive_c = {c["Id"] for c in conts}
    alive_i = {i["Id"] for i in imgs}
    new_c = [c["Id"] for c in conts if lo <= int(c.get("Created") or 0) <= hi]
    new_i = [i["Id"] for i in imgs if lo <= int(i.get("Created") or 0) <= hi]
    owned = {
        "containers": sorted({*(x for x in owned["containers"] if x in alive_c), *new_c}),
        "images": sorted({*(x for x in owned["images"] if x in alive_i), *new_i}),
    }
    try:
        _save_owned(ws_path, owned)
    except OSError as e:
        log.warning("[ws_quota] не записал %s: %s", OWNED_REL, e)
    return owned


def docker_usage(ws_path: str) -> tuple[int, list[dict]]:
    """Байты DinD области: SizeRw её контейнеров + Size её образов."""
    owned = load_owned(ws_path)
    if not owned["containers"] and not owned["images"]:
        return 0, []
    total, items = 0, []
    try:
        if owned["containers"]:
            ids = set(owned["containers"])
            for c in docker_get("/containers/json?all=1&size=1", timeout=30) or []:
                if c["Id"] in ids:
                    sz = int(c.get("SizeRw") or 0)
                    total += sz
                    items.append({"kind": "контейнер", "name": (c.get("Names") or ["?"])[0].lstrip("/"),
                                  "bytes": sz})
        if owned["images"]:
            ids = set(owned["images"])
            for i in docker_get("/images/json") or []:
                if i["Id"] in ids:
                    sz = int(i.get("Size") or 0)
                    total += sz
                    items.append({"kind": "образ", "name": (i.get("RepoTags") or [i["Id"][7:19]])[0],
                                  "bytes": sz})
    except Exception as e:  # noqa: BLE001
        log.debug("[ws_quota] docker usage: %s", e)
    items.sort(key=lambda x: -x["bytes"])
    return total, items


# ── Размер области ──────────────────────────────────────────────────

_usage_cache: dict[str, tuple[float, dict]] = {}
_usage_running: set[str] = set()
_usage_lock = threading.Lock()


def dir_size(path: str, timeout: float | None = None) -> int | None:
    try:
        out = subprocess.run(["du", "-sxB1", path], capture_output=True, text=True,
                             timeout=timeout or DU_TIMEOUT)
        return int(out.stdout.split()[0])
    except (subprocess.TimeoutExpired, OSError, ValueError, IndexError):
        return None


def _compute_usage(ws_path: str) -> dict:
    try:
        files = dir_size(ws_path)
        dk, items = docker_usage(ws_path)
        u = {"files": files, "docker": dk, "docker_items": items[:5],
             "total": None if files is None else files + dk}
        with _usage_lock:
            _usage_cache[ws_path] = (time.monotonic(), u)
        return u
    finally:
        with _usage_lock:
            _usage_running.discard(ws_path)


def ws_usage(ws_path: str, wait: bool = False) -> dict:
    """{files, docker, total, docker_items}; кеш на USAGE_TTL секунд.

    Без wait устаревший кеш пересчитывается в фоне (du большой области — секунды),
    запуск получает прошлое значение или {} — тогда квота не блокирует."""
    with _usage_lock:
        hit = _usage_cache.get(ws_path)
        if hit is not None and time.monotonic() - hit[0] < USAGE_TTL:
            return hit[1]
        if not wait:
            if ws_path in _usage_running:
                return hit[1] if hit else {}
            _usage_running.add(ws_path)
    if wait:
        return _compute_usage(ws_path)

    def _bg():
        try:
            _compute_usage(ws_path)
        except Exception as e:  # noqa: BLE001
            log.warning("[ws_quota] usage %s: %s", ws_path, e)

    threading.Thread(target=_bg, name="ws-usage", daemon=True).start()
    return hit[1] if hit else {}


def public_usage(workspace_id: str, usage: dict) -> dict:
    return {
        "workspace_id": workspace_id,
        "used_bytes": usage.get("total"),
        "limit_bytes": WS_QUOTA_BYTES,
        "files_bytes": usage.get("files"),
        "docker_bytes": usage.get("docker", 0),
        "warning_ratio": WS_WARN_RATIO,
        "approximate": True,
    }


def invalidate(ws_path: str | None) -> None:
    if ws_path:
        with _usage_lock:
            _usage_cache.pop(ws_path, None)


# ── Предпроверка ────────────────────────────────────────────────────

@dataclass
class Verdict:
    block: str | None = None
    warning: str | None = None
    info: dict = field(default_factory=dict)


def _docker_hint(u: dict) -> str:
    items = u.get("docker_items") or []
    if not u.get("docker"):
        return ""
    return f"; DinD области {fmt(u['docker'])}: " + ", ".join(
        f"{x['kind']} {x['name']} {fmt(x['bytes'])}" for x in items)


def precheck(ws_path: str | None, commands=None, root: str | None = None) -> Verdict:
    """Решение перед запуском. commands=None — Python-код (уборкой не считается)."""
    v = Verdict()
    try:
        free, total = disk_free(ws_path or root or "/tmp")
    except OSError:
        return v
    v.info = {"disk_free": free, "disk_total": total}
    warn_free, min_free, kill_free = thresholds(total)
    cleanup = commands is not None and is_cleanup(commands)
    if free < min_free and not cleanup:
        v.block = (f"Диск фабрики почти заполнен: свободно {fmt(free)} из {fmt(total)} "
                   f"(минимум для запуска {fmt(min_free)}). Запуск отклонён. "
                   "Освободи место командами уборки (rm, docker rm/rmi/image prune, du/df) — они разрешены.")
        return v
    u = ws_usage(ws_path) if ws_path else {}
    v.info.update({k: u.get(k) for k in ("files", "docker", "total")})
    used = u.get("total")
    if used is not None and used > WS_QUOTA_BYTES and not cleanup:
        v.block = (f"Область превысила квоту: {fmt(used)} из {fmt(WS_QUOTA_BYTES)} "
                   f"(файлы {fmt(u.get('files'))}{_docker_hint(u)}). Запуск отклонён. "
                   "Удали лишнее (rm, docker rm/rmi) — команды уборки разрешены.")
        return v
    warns = []
    if free < warn_free:
        warns.append(f"на диске фабрики свободно {fmt(free)} из {fmt(total)}")
    if used is not None and used > WS_QUOTA_BYTES * WS_WARN_RATIO:
        warns.append(f"область занимает {fmt(used)} из квоты {fmt(WS_QUOTA_BYTES)}{_docker_hint(u)}")
    if warns:
        v.warning = ("Место заканчивается: " + "; ".join(warns) +
                     f". При {fmt(min_free)} свободных запуски блокируются, при {fmt(kill_free)} — "
                     "прерываются. Не качай и не собирай крупное, убери промежуточные файлы и контейнеры.")
    return v


# ── Сторож на время запуска ─────────────────────────────────────────

def pids_with_token(token: str, proc_root: str = "/proc") -> list[int]:
    needle = f"{TOKEN_ENV}={token}".encode()
    pids = []
    for name in os.listdir(proc_root):
        if not name.isdigit():
            continue
        try:
            with open(os.path.join(proc_root, name, "environ"), "rb") as f:
                if needle in f.read().split(b"\0"):
                    pids.append(int(name))
        except OSError:
            continue
    return pids


class Watch:
    def __init__(self, ws_path: str | None, root: str, commands=None):
        self.ws_path = ws_path
        self.root = root
        self.commands = commands
        self.token = uuid.uuid4().hex
        self.t_start = time.time()
        self.killed: str | None = None
        self.stopped: list[str] = []
        self._stop = threading.Event()
        self._thr: threading.Thread | None = None

    @property
    def env(self) -> dict:
        return {TOKEN_ENV: self.token}

    def start(self) -> None:
        self._thr = threading.Thread(target=self._loop, name="ws-disk-watch", daemon=True)
        self._thr.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thr:
            self._thr.join(timeout=WATCH_INTERVAL + 1)

    def check_once(self) -> bool:
        try:
            free, total = disk_free(self.ws_path or self.root)
        except OSError:
            return False
        kill_free = thresholds(total)[2]
        if free < kill_free:
            self._kill(free, kill_free)
            return True
        return False

    def _loop(self) -> None:
        while not self._stop.wait(WATCH_INTERVAL):
            if self.check_once():
                return

    def _kill(self, free: int, kill_free: int) -> None:
        self.killed = (f"Запуск прерван: на диске фабрики осталось {fmt(free)} "
                       f"(порог {fmt(kill_free)}).")
        for sig in (signal.SIGTERM, signal.SIGKILL):
            for pid in pids_with_token(self.token):
                try:
                    os.kill(pid, sig)
                except OSError:
                    pass
            if sig == signal.SIGTERM:
                time.sleep(1)
        self._stop_containers()
        log.error("[ws_quota] %s ws=%s stopped=%s", self.killed, self.ws_path, self.stopped)

    def _stop_containers(self) -> None:
        """Останавливает (не удаляет) запущенные контейнеры DinD этой области и созданные за запуск."""
        try:
            conts = docker_get("/containers/json") or []  # только запущенные
        except Exception:  # noqa: BLE001
            return
        owned = set(load_owned(self.ws_path)["containers"]) if self.ws_path else set()
        lo = int(self.t_start) - 1
        for c in conts:
            if c["Id"] in owned or int(c.get("Created") or 0) >= lo:
                try:
                    docker_post(f"/containers/{c['Id']}/stop?t=5")
                    self.stopped.append((c.get("Names") or ["?"])[0].lstrip("/"))
                except Exception:  # noqa: BLE001
                    pass

    def note(self) -> str | None:
        if not self.killed:
            return None
        s = self.killed
        if self.stopped:
            s += " Остановлены контейнеры DinD: " + ", ".join(self.stopped) + "."
        return s + " Освободи место перед следующим запуском."


@contextmanager
def watch(ws_path: str | None, root: str, commands=None):
    """Сторож диска на время запуска; w.env надо добавить в окружение процесса."""
    w = Watch(ws_path, root, commands)
    w.start()
    try:
        yield w
    finally:
        w.stop()
        if ws_path and mentions_docker(commands):
            record_docker_window(ws_path, w.t_start, time.time())
            invalidate(ws_path)
