"""
max_service/app/menu.py
───────────────────────
Меню настроек /start для MAX (аналог cmd_start/on_callback из telegram_service).
Чистые билдеры inline-клавиатур + текст сводки. HTTP-работа с настройками
живёт в bot.py, сюда передаются готовые dict настроек.

MAX inline-keyboard: attachment type=inline_keyboard,
  payload.buttons = [[{type:"callback", text, payload}], ...]
callback_data у MAX зовётся payload (<=64 байта по контракту).
"""
from __future__ import annotations

import os

try:  # прод: from app.menu; тесты: pythonpath=app
    from app import apikeys_ui
    from app.models_catalog import ModelsCatalog, button_text
except ImportError:  # pragma: no cover
    import apikeys_ui
    from models_catalog import ModelsCatalog, button_text

# Модели агента: список и подписи из agent_service (/internal/models),
# доступность из /internal/providers_status. Перед menu_model() вызывай
# await MODELS.refresh(); до первого ответа агента в снимке DEFAULT_MODELS.
MODELS = ModelsCatalog(os.getenv("AGENT_SERVICE_URL", "http://127.0.0.1:9001"))
MAX_TRIGGERS = ["mention", "orchestrator"]
# media_gen доступна всем: генерация идёт на личном ключе RouterAPI (раздел «Ключи API» в /start).
MAX_TOOL_CATEGORIES = ["internet", "content", "sessions", "media_gen"]
# Админские категории — видны только админу (аналог TG_ADMIN_TOOL_CATEGORIES).
MAX_ADMIN_TOOL_CATEGORIES = ["admin"]


def _btn(text: str, payload: str) -> dict:
    return {"type": "callback", "text": text, "payload": payload}


def grid(buttons: list[dict], cols: int = 2) -> list[list[dict]]:
    """Раскладка по cols кнопок в ряд, как в Telegram-меню."""
    return [buttons[i:i + cols] for i in range(0, len(buttons), cols)]


def keyboard(rows: list[list[dict]]) -> list[dict]:
    """Оборачивает матрицу кнопок в attachments для send/edit."""
    return [{"type": "inline_keyboard", "payload": {"buttons": rows}}]


def settings_summary(settings: dict) -> str:
    model_label = MODELS.label(settings.get("agent_model"))
    mode = settings.get("trigger_mode") or "orchestrator"
    tools = settings.get("selected_tools") or []
    tools_str = ", ".join(tools) if tools else "нет (только базовые)"
    name = settings.get("agent_name")
    name_str = name.strip() if (name and name.strip()) else "по умолчанию"
    return (
        "**Настройки агента для этого чата**\n\n"
        f"Имя: `{name_str}`\n"
        f"Модель: `{model_label}`\n"
        f"Триггер: `{mode}`\n"
        f"Инструменты: `{tools_str}`"
    )


def menu_root(is_admin: bool = False) -> list[dict]:
    rows = [
        [_btn("Модель", "max:menu:model"), _btn("Инструменты", "max:menu:tools")],
        [_btn("Триггер", "max:menu:trigger"), _btn("Имя агента", "max:menu:name")],
        [_btn("\U0001f4ac Сессии", "max:sess:list:0"), _btn("\U0001f511 Ключи API", "max:menu:keys")],
        [_btn("Будильники", "max:menu:alarms")],
    ]
    if is_admin:
        rows.append([_btn("\U0001f512 Кто жал /start", "max:admin:startlog")])
    rows.append([_btn("Закрыть", "max:close")])
    return keyboard(rows)


# ── Будильники ──
MAX_ALARM_PRESETS = [
    ("breakfast", "Завтрак", "09:00"),
    ("lunch", "Обед", "13:00"),
    ("dinner", "Ужин", "18:00"),
]
MAX_ALARM_TITLES = {k: t for k, t, _ in MAX_ALARM_PRESETS}


def menu_alarms(settings: dict | None = None, triggers: list[dict] | None = None) -> list[dict]:
    settings = settings or {}
    enabled = settings.get("proactive_enabled")
    if enabled is None:
        enabled = True
    rows = []
    rows.append([_btn(("🔔 Будильники: вкл" if enabled else "🔕 Будильники: выкл"), "max:toggle:proactive")])
    tz = settings.get("timezone_name") or "Europe/Moscow"
    rows.append([_btn(f"TZ: {tz}", "max:alarm:tz")])

    def _find_trig(preset_key: str):
        for t in triggers or []:
            if t.get("preset_key") == preset_key:
                return t
        return None

    for preset_key, title, default_time in MAX_ALARM_PRESETS:
        trig = _find_trig(preset_key)
        active = bool(trig.get("is_active", True)) if trig else True
        hhmm = (trig or {}).get("time_msk") or default_time
        label = f"{'✅' if active else '⏸'} {title}: {hhmm}"
        rows.append([_btn(label, f"max:alarm:open:{preset_key}")])
    rows.append([_btn("‹ Назад", "max:menu:root")])
    return keyboard(rows)


def menu_keys(items: dict | None, error: str | None = None) -> list[dict]:
    """Раздел «Ключи API» (только личный чат, см. apikeys_ui.py).

    На каждый ключ своя строка: «Добавить/Заменить ключ X» и, если он задан,
    «Удалить ключ X». Колбэки получают суффикс провайдера: max:keys:set:cloudru.
    """
    if items is not None and "last4" in items:  # старый вид: один item RouterAPI
        items = {apikeys_ui.PROVIDER: items}
    items = items or {}
    rows = []
    for prov, meta in (apikeys_ui.PROVIDERS.items() if not error else ()):
        item = items.get(prov)
        rows.append([_btn(f"{'Заменить' if item else 'Добавить'} ключ {meta['label']}",
                          f"max:keys:set:{prov}")])
        if item:
            rows.append([_btn(f"Удалить ключ {meta['label']}", f"max:keys:del:{prov}")])
    rows.append([_btn("‹ Назад", "max:menu:root")])
    return keyboard(rows)


def menu_alarm_detail(preset_key: str, trig: dict | None) -> list[dict]:
    title = MAX_ALARM_TITLES.get(preset_key, preset_key)
    active = bool((trig or {}).get("is_active", True))
    tm = (trig or {}).get("time_msk") or "09:00"
    rows = [
        [_btn(f"Время: {tm}", f"max:alarm:edit_time:{preset_key}")],
        [_btn("Промпт", f"max:alarm:edit_prompt:{preset_key}")],
        [_btn(("Выключить" if active else "Включить"), f"max:alarm:toggle:{preset_key}")],
        [_btn("Сбросить промпт", f"max:alarm:clear_prompt:{preset_key}")],
        [_btn(f"‹ К будильникам ({title})", "max:menu:alarms")],
    ]
    return keyboard(rows)


def menu_model(current) -> list[dict]:
    cur = current or MODELS.default
    rows = grid([_btn(button_text(m, cur), f"max:set:model:{m.id}") for m in MODELS.snapshot()], 2)
    rows.append([_btn("‹ Назад", "max:menu:root")])
    return keyboard(rows)


def menu_tools(selected, is_admin: bool = False) -> list[dict]:
    sel = set(selected or [])
    cats = list(MAX_TOOL_CATEGORIES)
    if is_admin:
        cats = cats + list(MAX_ADMIN_TOOL_CATEGORIES)
    rows = []
    for c in cats:
        box = "☑ " if c in sel else "☐ "
        label = f"{box}🔒 {c}" if c in MAX_ADMIN_TOOL_CATEGORIES else f"{box}{c}"
        rows.append(_btn(label, f"max:tool:{c}"))
    rows = grid(rows, 2)
    rows.append([_btn("‹ Назад", "max:menu:root")])
    return keyboard(rows)


def menu_trigger(current) -> list[dict]:
    cur = current or "orchestrator"
    rows = grid([_btn(f"{'✓ ' if t == cur else ''}{t}", f"max:set:trigger:{t}")
                 for t in MAX_TRIGGERS], 2)
    rows.append([_btn("‹ Назад", "max:menu:root")])
    return keyboard(rows)


MAX_SESS_PAGE = 6


def _session_title(item: dict) -> str:
    t = " ".join(str(item.get("title") or "").split())
    if len(t) > 38:
        t = t[:37] + "\u2026"
    return t or f"\u0421\u0435\u0441\u0441\u0438\u044f {item.get('id')}"


def menu_sessions(items: list[dict], page: int, active_id) -> list[dict]:
    """\u041c\u0435\u043d\u044e \u0441\u043f\u0438\u0441\u043a\u0430 \u0441\u0435\u0441\u0441\u0438\u0439: \u043d\u043e\u0432\u0430\u044f + \u0434\u043e MAX_SESS_PAGE \u043a\u043d\u043e\u043f\u043e\u043a + \u043f\u0430\u0433\u0438\u043d\u0430\u0446\u0438\u044f."""
    total = len(items)
    start = page * MAX_SESS_PAGE
    chunk = items[start:start + MAX_SESS_PAGE]
    rows = [[_btn("\u2795 \u041d\u043e\u0432\u0430\u044f \u0441\u0435\u0441\u0441\u0438\u044f", "max:sess:new")]]
    for it in chunk:
        mark = "\u2713 " if str(it.get("id")) == str(active_id) else ""
        rows.append([_btn(f"{mark}{_session_title(it)}",
                          f"max:sess:open:{it.get('id')}")])
    nav = []
    if page > 0:
        nav.append(_btn("\u2b05\ufe0f", f"max:sess:list:{page-1}"))
    if start + MAX_SESS_PAGE < total:
        nav.append(_btn("\u27a1\ufe0f", f"max:sess:list:{page+1}"))
    if nav:
        rows.append(nav)
    rows.append([_btn("\u2039 \u041d\u0430\u0437\u0430\u0434", "max:menu:root")])
    return keyboard(rows)
