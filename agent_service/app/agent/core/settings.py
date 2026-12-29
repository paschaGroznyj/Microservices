TOOLS_SETTINGS: dict[str, list[str]] = {
    "internet": [
        "parse_web_page",
        "search_internet",
    ],
    "content": [
        "execute_python_code",
        "edit_and_run",
        "search_code_library",
        "save_to_code_library",
        "send_file_to_user",
        "generate_image",
        "transcribe_media",
        "submit_task",
        "check_task_status",
        "cancel_task",
    ],
    "sessions": [
        # "session_point",
        "work_with_agent_journal",
    ],
    # Admin-only paid media generation via RouterAPI (routerai.ru).
    "media_gen": [
        "check_router_balance",
        "generate_heygen_video",
        # Veo 3.1 (fast/lite) пока выключен: раскомментировать, чтобы включить.
        # "generate_veo_video",
        "check_video_status",
        "generate_omni_video",
        "check_omni_video_status",
        "generate_audio",
        "generate_music",
    ],
    # Только для Telegram / MAX: добавляется автоматически по источнику запроса
    # (is_telegram / is_max), вручную в вебе не включается.
    "messengers": [
        "manage_trigger",
    ],
    # Desktop devices via Device Bridge (раздел «Плагины»): owner = request user.
    "plugins": [
        "list_devices",
        "run_on_device",
        "send_file_to_device",
        "get_file_from_device",
        "capture_screenshot",
        "control_pointer",
    ],
    "admin": [
        "get_db_schema",
        "execute_sql_query",
        "edit_sandbox_file", 
        "list_tree",
        "read_file",
        "write_sandbox_file",
        "grep_search",
        "find_files",
        "send_push_notification",
        # "push_message_to_telegram",
        # "work_with_email",
        "execute_shell_commands",
    ],
}

ADMIN_ONLY_CATEGORIES = {"admin"}
MESSENGER_ONLY_CATEGORIES = {"messengers"}

# Универсальные тулы — доступны всегда, независимо от выбранных категорий
# (не фильтруются по selected_tools). Пополняем сюда тулы, которые должны
# быть в наборе агента по умолчанию: базовые способности вроде анализа
# изображений, которые не привязаны к конкретному режиму работы.
UNIVERSAL_TOOLS: set[str] = {
    "analyze_image",
    "manage_skills",
    "create_workspace",
    "list_workspace_files",
    "download_workspace_file",
    "upload_to_workspace",
    "read_workspace_file",
    "edit_workspace_file",
    "send_file_to_user",
    "delete_workspace",
    "cleanup_workspaces",
    "send_email",
    # бесплатно и только в пределах своего чата: вернуть уже отданный файл из OBS
    "fetch_from_obs",
}

# Короткие описания инструментов (1 строка на тул) для ФОНОВОГО СУПЕРВИЗОРА.
# Супервизору передаётся каталог ТОЛЬКО тех тулов, что реально доступны
# агенту в текущем запросе (selected_tools + UNIVERSAL_TOOLS + рантайм-тулзы),
# чтобы он понимал, ЧТО умеет агент, и не засорять контекст выключенными.
# pm_research НАМЕРЕННО не описан — категория будет убрана.
TOOL_DESCRIPTIONS: dict[str, str] = {
    # --- plugins ---
    "list_devices": "Список десктоп-устройств пользователя (Device Bridge): id, ОС, online и capabilities; текущие локальные права и scopes не раскрываются.",
    "run_on_device": "Shell/ping/notify на ПК: локальный commands_scope workspace (default)/all; all — от имени пользователя, не повышение прав и не абсолютная песочница; cwd по умолчанию workspace. При 126 не обходить скриптом, для файловой задачи пробовать разрешённые файловые тулы; не искать FULL в старом клиенте.",
    "send_file_to_device": "Отправляет файл до 10 МиБ из generated_files/workspace или image_key на ПК; независимый files_scope=all допускает абсолютный путь вне workspace без расширения команд.",
    "get_file_from_device": "Скачивает файл до 10 МиБ с ПК; независимый files_scope=all допускает абсолютный путь вне workspace без расширения команд; затем send_file_to_user/analyze_image.",
    "capture_screenshot": "Снимок экрана устройства до 10 МиБ; только по запросу пользователя, отдельное разрешение «Снимки экрана» и разрешение ОС; независимо от scopes команд/файлов и указателя.",
    "control_pointer": "Двигает курсор, кликает и прокручивает на ПК пользователя (Windows, отдельное разрешение «Мышь и клавиатура», независимо от снимков и scopes команд/файлов); координаты как на capture_screenshot.",
    # --- internet ---
    "parse_web_page": "Парсит содержимое веб-страницы по URL и возвращает её текст.",
    "search_internet": "Ищет информацию в интернете и возвращает список релевантных ссылок/сниппетов.",
    # --- content ---
    "execute_python_code": "Запускает Python-код в песочнице (расчёты, обработка данных, генерация файлов).",
    "edit_and_run": "Правит и перезапускает ранее выполненный Python-код в песочнице.",
    "search_code_library": "Ищет готовые сниппеты/решения в библиотеке кода.",
    "save_to_code_library": "Сохраняет полезный фрагмент кода в библиотеку для переиспользования.",
    "presentation_design_skill": "Генерирует дизайн/структуру презентации.",
    "html_design_skill": "Генерирует HTML-вёрстку/дизайн страницы.",
    "generate_image": "Генерирует изображение по текстовому описанию.",
    "transcribe_media": "Дословно расшифровывает аудио и видео с таймкодами и спикерами (gemini-3.1-pro), сохраняет .txt/.srt/.json.",
    # --- media_gen (RouterAPI, личный ключ юзера из vault.user_secrets; env-ключ только админу) ---
    "generate_heygen_video": "Генерирует короткое видео HeyGen по промпту (heygen-video-1, со звуком; первый кадр, референсы: картинки, видео, аудио) или говорящий аватар по фото лица (avatar-iv, TTS или lip-sync к аудио). RouterAPI, личный ключ, платно.",
    "generate_veo_video": "Генерирует видео Google Veo 3.1 (fast или lite): первый и последний кадр, референсы (только fast, до 3), звук по умолчанию, 4/6/8 с. RouterAPI, личный ключ, платно.",
    "generate_omni_video": "Генерирует видео через Gemini Omni 1.2 Flash: принимает картинки и видео как референсы (URL, media_id из чата, пути воркспейса /tmp/exec/workspaces/… без скачивания, файлы /app/generated_files и вложения), поддерживает первый/последний кадр, продление через previous_job_id. Звук по умолчанию. Если хоть один кадр или референс не найден, видео в кадре или неверный формат, сразу возвращает ошибку без оплаты. RouterAPI, платно.",
    "check_omni_video_status": "Проверяет статус задачи generate_omni_video и скачивает готовый ролик. Без повторной оплаты.",
    "check_router_balance": "Бесплатно проверяет баланс аккаунта RouterAI по личному ключу пользователя (общий env-ключ только админу). Возвращает credits, не лимит ключа; валюту API не указывает.",
    "check_video_status": "Проверяет статус уже запущенной генерации видео и забирает готовый ролик без повторной оплаты.",
    "fetch_from_obs": "Выгружает ранее отданный/сгенерированный файл из OBS (по ключу, URL или пути) в generated_files или workspace, без регенерации.",
    "generate_audio": "Синтезирует речь из текста (TTS, RouterAPI, личный ключ, платно).",
    "generate_music": "Генерирует инструментальную/фоновую музыку (mp3) по описанию (Lyria, RouterAPI, личный ключ, платно).",
    # --- sessions ---
    "session_point": "Фиксирует точку сессии (начало/конец диалога) и делает саммари.",
    "work_with_agent_journal": "Ведёт бортовой журнал памяти внутри чата (запомнить/обновить/архив факты).",
    # --- skills ---
    "manage_skills": "Управляет библиотекой скиллов (создать/список/лайк/экспорт/правка).",
    # --- admin ---
    "get_db_schema": "Показывает схему таблиц базы знаний для составления SQL.",
    "execute_sql_query": "Выполняет SQL-запрос к БД (SELECT/INSERT/UPDATE).",
    "edit_sandbox_file": "Точечно правит файл в /sandbox через find&replace.",
    "list_tree": "Показывает дерево директорий и файлов проекта.",
    "read_file": "Читает содержимое файла проекта (/app, /sandbox).",
    "write_sandbox_file": "Записывает файл в /sandbox (черновик-зона).",
    "grep_search": "Ищет текст внутри файлов проекта (grep -rn).",
    "find_files": "Ищет файлы по маске имени (find -iname).",
    "work_with_email": "Работа с почтовым ящиком (чтение inbox, папки, счётчики).",
    "execute_shell_commands": "Выполняет системные команды в песочнице (git/docker/curl без shell).",
    # --- universal (доступны всегда) ---
    "analyze_image": "Анализирует изображение и отвечает на вопрос о нём (OCR, описание, данные с графика).",
    "create_workspace": "Создаёт persistent workspace на фабрике и сразу открывает его в веб-редакторе /editor (возвращает editor_url).",
    "list_workspace_files": "Показывает список файлов в workspace фабрики.",
    "download_workspace_file": "Скачивает файл из workspace в generated_files (для вложений email и transcribe_media; send_file_to_user и analyze_image берут пути workspace сами).",
    "upload_to_workspace": "Заливает файлы/сгенерированные картинки в workspace фабрики.",
    "read_workspace_file": "Читает текстовый файл внутри workspace фабрики.",
    "edit_workspace_file": "Точечно правит файл внутри workspace фабрики (find&replace).",
    "send_file_to_user": "Отправляет пользователю один или список существующих файлов из песочницы/generated_files за один вызов.",
    "delete_workspace": "Удаляет workspace и все файлы в нём.",
    "cleanup_workspaces": "Очищает просроченные workspace (при лимите).",
    "submit_task": "Ставит долгую задачу на асинхронное исполнение в песочнице (не блокирует).",
    "check_task_status": "Проверяет статус асинхронных задач в песочнице.",
    "cancel_task": "Отменяет фоновую задачу песочницы по просьбе пользователя.",
    "send_email": "Отправляет письмо (текст + вложения до 20МБ) от имени агента.",
    "send_push_notification": "Админ: браузерный push одному пользователю по user_id или всем (рассылка всем — dry-run, затем confirm).",
    "manage_trigger": "Ставит/снимает собственные Telegram-триггеры (recurring/once) по МСК — агент сам планирует отложенные само-запуски.",
    # --- рантайм-тулзы (аппендятся внутри цикла) ---
    "request_more_steps": "Запрашивает дополнительные шаги в текущем цикле, когда задача почти готова.",
    "call_subagent": "Делегирует подзадачу специализированному субагенту (изолированный LLM-цикл).",
}
