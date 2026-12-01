#!/usr/bin/env bash
# Проверка UID-изоляции воркспейсов agent_sandbox с хоста через docker exec.
# Только чтение, кроме пробной записи: файл .acl_probe_<pid> создаётся и сразу удаляется.
#
#   ./check_ws_access.sh                 # авто: по 1 воркспейсу на каждого владельца (до SAMPLE)
#   ./check_ws_access.sh ws1 ws2 ...     # конкретные воркспейсы
#   C=<container> SAMPLE=5 ./check_ws_access.sh
#
# Код выхода: 0 — все проверки прошли, 1 — есть нарушения, 2 — не удалось запустить.

set -u
C="${C:-$(docker compose ps -q agent_sandbox 2>/dev/null)}"
C="${C:-agent_sandbox}"
W="${W:-/tmp/exec/workspaces}"
SAMPLE="${SAMPLE:-8}"
LEGACY_UID="${LEGACY_UID:-1500}"
ANON_UID="${ANON_UID:-60000}"
NOBODY_UID=65534

fails=0; passes=0
red()   { printf '\033[31m%s\033[0m\n' "$*"; }
green() { printf '\033[32m%s\033[0m\n' "$*"; }
as()    { local u="$1"; shift; docker exec -u "$u:$u" "$C" "$@" >/dev/null 2>&1; }
root()  { docker exec -u 0 "$C" "$@"; }

check() {  # check <allow|deny> <описание> <uid> <команда...>
  local want="$1" desc="$2" u="$3" got; shift 3
  if as "$u" "$@"; then got=allow; else got=deny; fi
  if [ "$got" = "$want" ]; then
    passes=$((passes+1)); printf '  ok    %-5s uid %-6s %s\n' "$got" "$u" "$desc"
  else
    fails=$((fails+1)); red "$(printf '  FAIL  %-5s uid %-6s %s (ожидалось %s)' "$got" "$u" "$desc" "$want")"
  fi
}

docker inspect "$C" >/dev/null 2>&1 || { red "контейнер $C не найден, задай C=..."; exit 2; }
echo "контейнер: $C"

echo; echo "== 1. Корневые папки (ожидается 0:0 711)"
for d in /tmp/exec "$W"; do
  s="$(root stat -c '%u:%g %a' "$d")"
  if [ "$s" = "0:0 711" ]; then passes=$((passes+1)); echo "  ok    $s $d"
  else fails=$((fails+1)); red "  FAIL  $s $d"; fi
done

echo; echo "== 2. Папки воркспейсов (ожидается mode 700, uid не $LEGACY_UID)"
INV="$(root sh -c "cd '$W' && for d in */; do stat -c '%u %a %n' \"\${d%/}\"; done")"
bad="$(echo "$INV" | awk -v L="$LEGACY_UID" '$1==L || $2!="700"')"
if [ -n "$bad" ]; then
  echo "$bad" | sed 's/^/  FAIL  /'; fails=$((fails+$(echo "$bad" | wc -l)))
else
  passes=$((passes+1)); echo "  ok    все $(echo "$INV" | wc -l) папок"
fi
echo "  по uid:"
echo "$INV" | awk '{print $1}' | sort | uniq -c | sort -rn | awk '{printf "    uid %-6s %s папок\n",$2,$1}'
anon="$(echo "$INV" | awk -v A="$ANON_UID" '$1==A{print $3}' | tr '\n' ' ')"
[ -n "$anon" ] && echo "  без владельца (uid $ANON_UID): $anon"

if [ $# -gt 0 ]; then
  TARGETS="$(for w in "$@"; do echo "$INV" | awk -v w="$w" '$3==w'; done)"
else
  TARGETS="$(echo "$INV" | awk -v A="$ANON_UID" '$1!=A && !seen[$1]++' | head -n "$SAMPLE")"
  [ -n "$anon" ] && TARGETS="$TARGETS
$(echo "$INV" | awk -v A="$ANON_UID" '$1==A' | head -1)"
fi
[ -z "$TARGETS" ] && { red "нет воркспейсов для проверки"; exit 2; }
OWNERS="$(echo "$INV" | awk -v A="$ANON_UID" '$1!=A{print $1}' | sort -u)"
FIRST_OWNER="$(echo "$OWNERS" | head -1)"

echo; echo "== 3. Матрица: владелец разрешён; чужой, $LEGACY_UID, $ANON_UID, $NOBODY_UID запрещены"
while read -r owner mode ws; do
  [ -z "${ws:-}" ] && continue
  p="$W/$ws"
  f="$(root sh -c "find '$p' \\( -path '$p/.ws_meta' -o -path '$p/.ws_secrets*' \\) -prune -o -type f -size -1024k -print 2>/dev/null | head -1")"
  other="$(echo "$OWNERS" | grep -vx "$owner" | head -1)"
  echo "-- $ws (uid $owner)${f:+, файл ${f#$p/}}"

  if [ "$owner" != "$ANON_UID" ]; then
    check allow "ls своей папки"      "$owner" ls "$p"
    [ -n "$f" ] && check allow "чтение своего файла" "$owner" cat "$f"
    check allow "запись в свою папку" "$owner" sh -c "touch '$p/.acl_probe_$$' && rm -f '$p/.acl_probe_$$'"
  fi
  for u in $other $LEGACY_UID $ANON_UID $NOBODY_UID; do
    [ "$u" = "$owner" ] && continue
    check deny "ls чужой папки"       "$u" ls "$p"
    [ -n "$f" ] && check deny "чтение чужого файла" "$u" cat "$f"
    check deny "запись в чужую папку" "$u" touch "$p/.acl_probe_$$"
  done
  root rm -f "$p/.acl_probe_$$" 2>/dev/null

  foreign="$(root sh -c "find '$p' \\( -path '$p/.ws_meta' -o -path '$p/.ws_secrets*' \\) -prune -o ! -uid $owner -print 2>/dev/null | head -5")"
  [ -n "$foreign" ] && { echo "  warn  файлы не владельца (первые 5):"; echo "$foreign" | sed 's/^/          /'; }

  # Секреты области: root:root 0600, код владельца читает их только через env
  if root test -e "$p/.ws_secrets"; then
    sm="$(root stat -c '%u:%g %a' "$p/.ws_secrets")"
    if [ "$sm" = "0:0 600" ]; then passes=$((passes+1)); echo "  ok    .ws_secrets $sm"
    else fails=$((fails+1)); red "  FAIL  .ws_secrets $sm (ожидается 0:0 600)"; fi
    for u in $owner $other $LEGACY_UID; do check deny "чтение .ws_secrets" "$u" cat "$p/.ws_secrets"; done
  fi
done <<< "$TARGETS"

echo; echo "== 4. Общие проверки"
check deny "листинг $W"             "$FIRST_OWNER" ls "$W"
check deny "листинг $W"             "$LEGACY_UID"  ls "$W"
check deny "чтение /proc/1/environ" "$FIRST_OWNER" cat /proc/1/environ

echo; echo "итого: ok $passes, FAIL $fails"
if [ "$fails" -eq 0 ]; then green "изоляция в порядке"; exit 0; else red "есть нарушения"; exit 1; fi
