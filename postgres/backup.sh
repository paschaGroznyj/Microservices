#!/usr/bin/env bash
# Полный бэкап базы Postgres из docker compose: все схемы (public, vault, snow...),
# роли и гранты, сиквенсы, расширения.
#
# ЗАПУСК (из корня репозитория, сервисы можно не останавливать):
#     postgres/backup.sh                  # бэкап в ./backups/<db>_<дата>_<время>/
#     postgres/backup.sh --verify         # + восстановить в одноразовый контейнер и сверить
#     postgres/backup.sh --verify --keep 7
#
# ЧТО ПОЛУЧАЕТСЯ в каталоге бэкапа (каталог 700, файлы 600):
#     db.dump      pg_dump -Fc всей базы
#     globals.sql  pg_dumpall --globals-only: роли с хешами паролей, их членство. СЕКРЕТ
#     counts.tsv   точное число строк в каждой таблице на момент снимка
#     catalog.tsv  число таблиц/индексов/ограничений/триггеров/функций по схемам
#     seqs.tsv     значения сиквенсов на момент снимка
#     orphans.tsv  строки, нарушающие FK в самой базе (пусто, если всё чисто)
#     manifest.txt версии, размер, снимок, итог проверки
#     RESTORE.txt  как восстановить
#     restore_errors.txt  только если при --verify pg_restore выдал ошибки
#     SHA256SUMS   контрольные суммы
#
# СОГЛАСОВАННОСТЬ: счётчики строк и pg_dump берутся из одного снимка
# (pg_export_snapshot + pg_dump --snapshot), поэтому записи во время бэкапа
# не дают расхождений. pg_dump держит ACCESS SHARE на таблицах: DML работает,
# DDL (ALTER/DROP, перезапуск postgres с apply-schema) ждёт конца бэкапа.
#
# --verify поднимает отдельный контейнер из того же образа без сети и без
# apply-schema, восстанавливает globals.sql и db.dump, сверяет counts.tsv,
# catalog.tsv и сиквенсы, затем удаляет контейнер. Боевую базу не трогает.
#
# ПЕРЕМЕННЫЕ: BACKUP_DIR (./backups), PG_SERVICE (postgres),
#     PG_EXEC (команда входа в контейнер, по умолчанию "docker compose exec -T postgres").
# КОДЫ ВЫХОДА: 0 успех, 1 ошибка бэкапа, 2 бэкап снят, но проверка не сошлась.
#
# CRON (каждую ночь в 03:30, храним 7 штук):
#     30 3 * * * cd /path/to/Microservices && postgres/backup.sh --verify --keep 7 >> backups/backup.log 2>&1

set -Eeuo pipefail
umask 077

OUT_DIR=${BACKUP_DIR:-./backups}
SERVICE=${PG_SERVICE:-postgres}
PG_EXEC=${PG_EXEC:-"docker compose exec -T $SERVICE"}
DB=""
VERIFY=0
KEEP=0
IMAGE=""
SKIP_SPACE=0

usage() { sed -n '2,37p' "$0" | sed 's/^# \{0,1\}//'; }

while [[ $# -gt 0 ]]; do
    case "$1" in
        --out) OUT_DIR=$2; shift 2 ;;
        --db) DB=$2; shift 2 ;;
        --verify) VERIFY=1; shift ;;
        --keep) KEEP=$2; shift 2 ;;
        --image) IMAGE=$2; shift 2 ;;
        --no-space-check) SKIP_SPACE=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Неизвестный аргумент: $1 (см. --help)" >&2; exit 1 ;;
    esac
done
[[ "$KEEP" =~ ^[0-9]+$ ]] || { echo "--keep: нужно число" >&2; exit 1; }

log() { printf '[%s] %s\n' "$(date '+%F %T')" "$*" >&2; }
die() { log "ОШИБКА: $*"; exit "${2:-1}"; }

read -r -a PGX <<< "$PG_EXEC"

# Пользователь и база берутся из окружения контейнера postgres (POSTGRES_USER/POSTGRES_DB).
ENV_LINE=$("${PGX[@]}" sh -c 'printf "%s|%s" "${POSTGRES_USER:-postgres}" "${POSTGRES_DB:-${POSTGRES_USER:-postgres}}"') \
    || die "не удалось выполнить команду в контейнере: $PG_EXEC"
PGU=${ENV_LINE%%|*}
[[ -n "$DB" ]] || DB=${ENV_LINE#*|}

q() { "${PGX[@]}" psql -X -q -At -v ON_ERROR_STOP=1 -U "$PGU" -d "$DB" "$@"; }

# Запросы для сверки. Одни и те же выполняются на источнике (в снимке) и на копии.
SQL_COUNTS="SELECT n.nspname||'.'||c.relname,
  (xpath('/row/n/text()', query_to_xml(format('SELECT count(*) AS n FROM ONLY %I.%I', n.nspname, c.relname), false, true, '')))[1]::text
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind = 'r' AND n.nspname NOT IN ('pg_catalog','information_schema')
  AND n.nspname !~ '^pg_(toast|temp)' ORDER BY 1;"
SQL_CATALOG="SELECT s.nspname, k.kind, k.n FROM pg_namespace s CROSS JOIN LATERAL (
    SELECT 'tables', count(*) FROM pg_class WHERE relnamespace = s.oid AND relkind IN ('r','p')
    UNION ALL SELECT 'views', count(*) FROM pg_class WHERE relnamespace = s.oid AND relkind IN ('v','m')
    UNION ALL SELECT 'indexes', count(*) FROM pg_class WHERE relnamespace = s.oid AND relkind IN ('i','I')
    UNION ALL SELECT 'sequences', count(*) FROM pg_class WHERE relnamespace = s.oid AND relkind = 'S'
    UNION ALL SELECT 'constraint_'||contype::text, count(*) FROM pg_constraint WHERE connamespace = s.oid GROUP BY contype
    UNION ALL SELECT 'triggers', count(*) FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid WHERE c.relnamespace = s.oid AND NOT t.tgisinternal
    UNION ALL SELECT 'functions', count(*) FROM pg_proc WHERE pronamespace = s.oid
    UNION ALL SELECT 'policies', count(*) FROM pg_policy p JOIN pg_class c ON c.oid = p.polrelid WHERE c.relnamespace = s.oid
  ) k(kind, n)
WHERE s.nspname NOT IN ('pg_catalog','information_schema') AND s.nspname !~ '^pg_(toast|temp)'
UNION ALL SELECT 'extension', extname||' '||extversion, 1 FROM pg_extension
ORDER BY 1, 2;"
# Строки, нарушающие FK (бывают после session_replication_role=replica или
# ручных правок). pg_dump их выгрузит, а pg_restore не сможет наложить FK.
SQL_ORPHANS="SELECT c.conrelid::regclass::text, c.conname, cnt.n FROM pg_constraint c
CROSS JOIN LATERAL (SELECT (xpath('/row/n/text()', query_to_xml(format(
    'SELECT count(*) AS n FROM ONLY %s ch WHERE %s AND NOT EXISTS (SELECT 1 FROM %s p WHERE %s)',
    c.conrelid::regclass,
    (SELECT string_agg(format('ch.%I IS NOT NULL', a.attname), ' AND ')
       FROM unnest(c.conkey) k JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k),
    c.confrelid::regclass,
    (SELECT string_agg(format('p.%I IS NOT DISTINCT FROM ch.%I', fa.attname, a.attname), ' AND ')
       FROM unnest(c.conkey, c.confkey) u(k, fk)
       JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = u.k
       JOIN pg_attribute fa ON fa.attrelid = c.confrelid AND fa.attnum = u.fk)
  ), false, true, '')))[1]::text::bigint AS n) cnt
WHERE c.contype = 'f' AND cnt.n > 0 ORDER BY 1, 2;"
SQL_SEQS="SELECT schemaname||'.'||sequencename, coalesce(last_value, 0) FROM pg_sequences ORDER BY 1;"

# ---------- предварительные проверки ----------
log "база $DB, пользователь $PGU, команда: $PG_EXEC"
[[ "$(q -c "SELECT rolsuper FROM pg_roles WHERE rolname = current_user")" == t ]] \
    || die "нужен суперпользователь: без него pg_dump не прочитает схему vault и чужие таблицы"
SERVER_VER=$(q -c "SHOW server_version")
DUMP_VER=$("${PGX[@]}" pg_dump --version)
DB_BYTES=$(q -c "SELECT pg_database_size(current_database())")
log "сервер $SERVER_VER, $DUMP_VER, размер базы $((DB_BYTES / 1048576)) МБ"

mkdir -p "$OUT_DIR"
OUT_DIR=$(cd "$OUT_DIR" && pwd)
AVAIL_KB=$(df -Pk "$OUT_DIR" | awk 'NR==2 {print $4}')
if (( SKIP_SPACE == 0 && AVAIL_KB * 1024 < DB_BYTES )); then
    die "в $OUT_DIR свободно $((AVAIL_KB / 1024)) МБ, база занимает $((DB_BYTES / 1048576)) МБ. Освободите место или --no-space-check"
fi

NAME="${DB}_$(date +%Y%m%d_%H%M%S)"
TMP="$OUT_DIR/.partial-$NAME"
FINAL="$OUT_DIR/$NAME"
[[ ! -e "$FINAL" && ! -e "$TMP" ]] || die "$FINAL уже существует"
mkdir -m 700 "$TMP"

DONE=0
VCONT=""
SNAP_PID=""
cleanup() {
    local rc=$?
    if [[ -n "$SNAP_PID" ]]; then kill "$SNAP_PID" 2>/dev/null || true; fi
    if [[ -n "$VCONT" ]]; then docker rm -f "$VCONT" >/dev/null 2>&1 || true; fi
    if (( DONE == 0 )) && [[ -d "$TMP" ]]; then
        rm -rf -- "$TMP"
        log "незавершённый бэкап удалён: $TMP"
    fi
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

# ---------- снимок ----------
# Держим открытую транзакцию REPEATABLE READ: из неё берём счётчики, её снимок отдаём pg_dump.
coproc SNAP { "${PGX[@]}" psql -X -q -At -v ON_ERROR_STOP=1 -U "$PGU" -d "$DB" 2>&1; }
SNAP_IN=${SNAP[1]}
SNAP_OUT=${SNAP[0]}
snap_send() { printf '%s\n' "$1" >&"$SNAP_IN"; }
snap_read_until_end() {
    local line
    while IFS= read -r -t 600 line <&"$SNAP_OUT"; do
        [[ "$line" == __END__ ]] && return 0
        [[ "$line" == *ERROR:* ]] && die "в транзакции снимка: $line"
        printf '%s\n' "$line"
    done
    die "сеанс снимка оборвался или не ответил за 600 с"
}
snap_send "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;"
snap_send "SELECT pg_export_snapshot();"
snap_send "\\echo __END__"
SNAPSHOT=$(snap_read_until_end)
[[ "$SNAPSHOT" =~ ^[0-9A-F]+-[0-9A-F]+-[0-9]+$ ]] || die "неожиданный ответ pg_export_snapshot: $SNAPSHOT"
log "снимок $SNAPSHOT"

snap_send "$SQL_COUNTS"; snap_send "\\echo __END__"
snap_read_until_end > "$TMP/counts.tsv"
snap_send "$SQL_CATALOG"; snap_send "\\echo __END__"
snap_read_until_end > "$TMP/catalog.tsv"
# Сиквенсы вне транзакций: читаем до pg_dump, у копии значение должно быть не меньше.
snap_send "$SQL_SEQS"; snap_send "\\echo __END__"
snap_read_until_end > "$TMP/seqs.tsv"
snap_send "$SQL_ORPHANS"; snap_send "\\echo __END__"
snap_read_until_end > "$TMP/orphans.tsv"
if [[ -s "$TMP/orphans.tsv" ]]; then
    log "ВНИМАНИЕ: в самой базе есть строки, нарушающие FK. Дамп их сохранит, но при восстановлении эти FK не наложатся:"
    sed 's/^/    /' "$TMP/orphans.tsv" >&2
fi
TABLES=$(wc -l < "$TMP/counts.tsv")
ROWS=$(awk -F'|' '{s += $2} END {printf "%d", s}' "$TMP/counts.tsv")
(( TABLES > 0 )) || die "в базе $DB не нашлось ни одной таблицы"
log "в снимке $TABLES таблиц, $ROWS строк"

# ---------- выгрузка ----------
T0=$(date +%s)
log "pg_dumpall --globals-only"
"${PGX[@]}" pg_dumpall -U "$PGU" --globals-only > "$TMP/globals.sql"
grep -q "CREATE ROLE" "$TMP/globals.sql" || die "в globals.sql нет ни одной роли"

log "pg_dump -Fc (это займёт время)"
"${PGX[@]}" pg_dump -U "$PGU" -d "$DB" -Fc -Z 6 --snapshot="$SNAPSHOT" > "$TMP/db.dump" \
    || die "pg_dump завершился с ошибкой"
snap_send "COMMIT;"; snap_send "\\q"
wait "$SNAP_PID" 2>/dev/null || true
SNAP_PID=""
DUMP_BYTES=$(stat -c %s "$TMP/db.dump")
log "db.dump $((DUMP_BYTES / 1048576)) МБ за $(( $(date +%s) - T0 )) с"

# Оглавление читается, блоков данных столько же, сколько таблиц.
TOC=$("${PGX[@]}" pg_restore -l < "$TMP/db.dump") || die "pg_restore -l не читает db.dump"
TOC_DATA=$(grep -c " TABLE DATA " <<< "$TOC" || true)
(( TOC_DATA == TABLES )) || die "в оглавлении $TOC_DATA блоков TABLE DATA, а таблиц $TABLES"
log "оглавление дампа: $(wc -l <<< "$TOC") строк, TABLE DATA $TOC_DATA из $TABLES"
# Оглавление лежит в начале файла, обрезанный дамп его проходит. Читаем и распаковываем
# все блоки данных целиком (в /dev/null, без сервера): ловит обрыв и битое сжатие.
"${PGX[@]}" pg_restore -f /dev/null < "$TMP/db.dump" || die "db.dump не читается целиком (обрезан или повреждён)"
log "db.dump прочитан целиком"

# ---------- проверка восстановлением ----------
# Бэкап к этому моменту уже снят. Любая неудача проверки его не удаляет:
# каталог сохраняется, в manifest.txt пишется причина, код выхода 2.
problems=()
vq() { docker exec "$VCONT" psql -X -q -At -v ON_ERROR_STOP=1 -U postgres -d "$DB" -c "$1"; }
verify_restore() {
    if [[ -z "$IMAGE" ]]; then
        local cid
        cid=$(docker compose ps -q "$SERVICE" 2>/dev/null || true)
        [[ -n "$cid" ]] && IMAGE=$(docker inspect -f '{{.Config.Image}}' "$cid")
        [[ -n "$IMAGE" ]] || { problems+=("не определил образ postgres, укажите --image"); return 1; }
    fi
    VCONT="pg-backup-verify-$$"
    log "проверка: одноразовый контейнер $VCONT из $IMAGE, без сети"
    # Свой entrypoint и пустой initdb.d: apply-schema не должна создавать схему до восстановления.
    docker run -d --rm --name "$VCONT" --network none \
        --entrypoint docker-entrypoint.sh --tmpfs /docker-entrypoint-initdb.d \
        -e POSTGRES_PASSWORD="verify-$RANDOM$RANDOM" -e POSTGRES_USER=postgres \
        "$IMAGE" postgres >/dev/null || { problems+=("не запустился контейнер проверки"); return 1; }
    local _
    for _ in $(seq 1 120); do
        # Временный сервер initdb слушает только сокет, -h 127.0.0.1 ждёт настоящего.
        docker exec "$VCONT" pg_isready -q -h 127.0.0.1 -U postgres 2>/dev/null && break
        sleep 1
    done
    docker exec "$VCONT" pg_isready -q -h 127.0.0.1 -U postgres \
        || { problems+=("контейнер проверки не поднялся за 120 с"); return 1; }
    docker cp "$TMP/db.dump" "$VCONT:/tmp/db.dump" >/dev/null \
        && docker cp "$TMP/globals.sql" "$VCONT:/tmp/globals.sql" >/dev/null \
        || { problems+=("docker cp в контейнер проверки не удался (место?)"); return 1; }

    # Суперпользователь копии уже есть, его "already exists" ожидаемо.
    local gerr rerr t1
    gerr=$(docker exec "$VCONT" psql -X -q -U postgres -d postgres -f /tmp/globals.sql 2>&1 >/dev/null \
        | grep "ERROR" | grep -v 'role "postgres" already exists' || true)
    [[ -z "$gerr" ]] || problems+=("globals.sql: $gerr")
    docker exec "$VCONT" createdb -U postgres -T template0 "$DB" || { problems+=("createdb в копии не удался"); return 1; }
    t1=$(date +%s)
    # Без --exit-on-error: восстанавливаем всё, что можно, и собираем ошибки.
    # Типичная ошибка: FK не накладывается, потому что в базе есть строки-сироты.
    rerr=$(docker exec "$VCONT" pg_restore -U postgres -d "$DB" /tmp/db.dump 2>&1) || true
    log "восстановлено за $(( $(date +%s) - t1 )) с"
    if grep -q "error:" <<< "$rerr"; then
        [[ -s "$TMP/orphans.tsv" ]] && problems+=("в ИСХОДНОЙ базе есть нарушения FK (orphans.tsv), ошибки FK ниже ожидаемы: дамп верен, чинить данные в базе")
        problems+=("pg_restore: $(grep -c 'error:' <<< "$rerr") ошибок, первые: $(grep -A1 'ERROR:' <<< "$rerr" | head -6 | tr '\n' ' ')")
        printf '%s\n' "$rerr" > "$TMP/restore_errors.txt"
    fi

    vq "$SQL_COUNTS" > "$TMP/.v_counts" && vq "$SQL_CATALOG" > "$TMP/.v_catalog" && vq "$SQL_SEQS" > "$TMP/.v_seqs" \
        || { problems+=("не удалось прочитать восстановленную копию"); return 1; }
    if ! diff -q "$TMP/counts.tsv" "$TMP/.v_counts" >/dev/null; then
        problems+=("строки: $(diff "$TMP/counts.tsv" "$TMP/.v_counts" | grep '^[<>]' | head -10 | tr '\n' ' ')")
    fi
    if ! diff -q "$TMP/catalog.tsv" "$TMP/.v_catalog" >/dev/null; then
        problems+=("объекты: $(diff "$TMP/catalog.tsv" "$TMP/.v_catalog" | grep '^[<>]' | head -10 | tr '\n' ' ')")
    fi
    # У копии должны быть все сиквенсы, значение не меньше снятого до pg_dump.
    local seq_bad
    seq_bad=$(awk -F'|' 'NR == FNR {src[$1] = $2; next} {dst[$1] = $2}
        END {for (k in src) if (!(k in dst) || dst[k] + 0 < src[k] + 0) print k " " src[k] " -> " (k in dst ? dst[k] : "нет")}' \
        "$TMP/seqs.tsv" "$TMP/.v_seqs")
    [[ -z "$seq_bad" ]] || problems+=("сиквенсы: $seq_bad")
}

VERIFY_RESULT="не проводилась (запуск без --verify)"
VERIFY_FAILED=0
if (( VERIFY )); then
    verify_restore || true
    rm -f "$TMP/.v_counts" "$TMP/.v_catalog" "$TMP/.v_seqs"
    if [[ -n "$VCONT" ]]; then docker rm -f "$VCONT" >/dev/null 2>&1 || true; VCONT=""; fi
    if (( ${#problems[@]} )); then
        VERIFY_FAILED=1
        VERIFY_RESULT="НЕ СОШЛАСЬ: ${problems[*]}"
        log "проверка НЕ сошлась, бэкап сохранён, подробности в manifest.txt:"
        printf '    %s\n' "${problems[@]}" >&2
    else
        VERIFY_RESULT="ок: $TABLES таблиц и $ROWS строк совпали, объекты схемы совпали, сиквенсы не меньше исходных ($IMAGE)"
        log "проверка: $VERIFY_RESULT"
    fi
fi

# ---------- манифест и завершение ----------
cat > "$TMP/manifest.txt" <<EOF
backup:     $NAME
created:    $(date '+%F %T %z')
host:       $(hostname)
database:   $DB (суперпользователь $PGU)
server:     PostgreSQL $SERVER_VER
pg_dump:    $DUMP_VER
db size:    $DB_BYTES байт
dump size:  $DUMP_BYTES байт
snapshot:   $SNAPSHOT
tables:     $TABLES
rows:       $ROWS
fk orphans: $(awk -F'|' '{s += $3} END {printf "%d", s}' "$TMP/orphans.tsv") строк в $(grep -c . "$TMP/orphans.tsv" || true) FK
extensions: $(grep '^extension|' "$TMP/catalog.tsv" | cut -d'|' -f2 | paste -sd, -)
verify:     $VERIFY_RESULT
EOF
cat > "$TMP/RESTORE.txt" <<EOF
Восстановление бэкапа $NAME

Сначала проверить файлы:  cd $NAME && sha256sum -c SHA256SUMS

А. Вся база (новый сервер или после аварии). Остановить все сервисы, кроме postgres.
   apply-schema создаёт схему при старте postgres, поэтому базу пересоздаём из дампа целиком:
     docker compose cp globals.sql postgres:/tmp/globals.sql
     docker compose cp db.dump postgres:/tmp/db.dump
     docker compose exec postgres sh -c 'psql -U "\$POSTGRES_USER" -d postgres -f /tmp/globals.sql'
         (ошибки "role ... already exists" для уже созданных ролей ожидаемы)
     docker compose exec postgres sh -c 'dropdb -U "\$POSTGRES_USER" --force $DB && createdb -U "\$POSTGRES_USER" -T template0 $DB'
     docker compose exec postgres sh -c 'pg_restore -U "\$POSTGRES_USER" -d $DB --exit-on-error /tmp/db.dump'
     docker compose exec postgres rm /tmp/db.dump /tmp/globals.sql
   dropdb удаляет текущую базу. Если она живая, сначала снять с неё свежий бэкап.

Б. Одна таблица во временную базу рядом с боевой (ничего не перезаписывает):
     docker compose cp db.dump postgres:/tmp/db.dump
     docker compose exec postgres sh -c 'createdb -U "\$POSTGRES_USER" -T template0 restore_tmp'
     docker compose exec postgres sh -c 'pg_restore -U "\$POSTGRES_USER" -d restore_tmp --no-owner -n СХЕМА -t ТАБЛИЦА /tmp/db.dump'
     затем перенести нужные строки и удалить restore_tmp

Сервисы поднимать с теми же SECRET_KEY и FERNET_KEY, что были на момент бэкапа,
иначе не прочитаются сессии и ключи в vault.user_secrets.
EOF

( cd "$TMP" && sha256sum db.dump globals.sql counts.tsv catalog.tsv seqs.tsv orphans.tsv > SHA256SUMS )
chmod 600 "$TMP"/*
mv "$TMP" "$FINAL"
DONE=1
log "готово: $FINAL"

# ---------- ротация ----------
# Удаляем только каталоги этого скрипта для этой же базы (имя по шаблону и есть manifest.txt).
if (( KEEP > 0 )); then
    mapfile -t old < <(find "$OUT_DIR" -mindepth 1 -maxdepth 1 -type d -regextype posix-extended \
        -regex ".*/${DB}_[0-9]{8}_[0-9]{6}" -exec test -f '{}/manifest.txt' ';' -print | sort | head -n "-$KEEP")
    for d in "${old[@]}"; do
        rm -rf -- "$d"
        log "ротация: удалён $d"
    done
fi

(( VERIFY_FAILED == 0 )) || exit 2
