#!/usr/bin/env bash
# Native v2 installation and automatic HTTPS configuration. Contains no server credentials.
set -euo pipefail
umask 077
v2_checkout=/opt/ozon-pack-v2
v2_app=$v2_checkout/v2
v2_user=ozon-v2
v2_branch=main
v2_units_dir=/etc/systemd/system
v2_trust_dir=/etc/ozon-pack-v2
v2_runtime_dir=/run/systemd/system
v2_python=
v2_db_port=
v2_pg_version=
v2_public_ip=
v2_domain=
v2_host=
v2_panel_only=0
v2_endpoint=()
v2_web_args='--host 127.0.0.1 --port 8001 --proxy-headers --forwarded-allow-ips 127.0.0.1'
v2_commit=
v2_access_helper=
fail() { printf '%s\n' "$*" >&2; exit 1; }

# Sourcing defines functions without executing the installation; used by isolated contract tests.
v2_require_root() { [[ $EUID -eq 0 ]] || fail 'Запустите скрипт под root.'; }

v2_find_python() {
    local v2_candidate
    for v2_candidate in python3 python3.14 python3.13 python3.12; do
        if command -v "$v2_candidate" >/dev/null && "$v2_candidate" -c \
            'import sys, venv, ensurepip; assert sys.version_info >= (3, 12)' >/dev/null 2>&1; then
            v2_python=$v2_candidate
            return 0
        fi
    done
    fail 'Нужен Python 3.12 или новее с модулем venv. Установите python3 и python3-venv.'
}

v2_require_clean_environment() {
    local v2_env
    while IFS= read -r v2_env; do
        [[ $v2_env != PACK_V2_* ]] || fail 'В окружении уже заданы PACK_V2_*. Откройте чистую сессию.'
    done < <(compgen -e)
}

v2_preflight() {
    v2_require_root
    v2_require_clean_environment
    [[ $v2_commit =~ ^[0-9a-f]{40}$ ]] || fail 'Укажите утверждённый SHA выпуска через --commit.'
    for v2_program in apt-get systemctl; do
        command -v "$v2_program" >/dev/null || fail "Не установлено: $v2_program. Установка остановлена до изменений."
    done
    [[ -d $v2_runtime_dir ]] || fail 'Нужен сервер с systemd.'
    [[ ! -e $v2_checkout ]] || fail "$v2_checkout уже существует. Этот скрипт предназначен для первой установки; ничего не перезаписано."
    if command -v ss >/dev/null; then v2_check_port; fi
    v2_check_services
}

v2_check_services() {
    local v2_listing v2_existing_units v2_unit v2_details
    for v2_listing in list-unit-files list-units; do
        # A filtered list-unit-files returns 1 for no matches on recent systemd.
        # Enumerate without a glob; actual enumeration/bus errors still stop installation.
        v2_existing_units=$(SYSTEMD_COLORS=0 SYSTEMD_URLIFY=0 systemctl "$v2_listing" --all --type=service --no-legend --no-pager --plain) || \
            fail "Не удалось проверить службы v2 ($v2_listing). Подробности systemctl — выше."
        while read -r v2_unit v2_details; do
            case "$v2_unit" in
                ozon-pack-v2-*.service) fail "Службы v2 уже существуют ($v2_unit). Ничего не изменено." ;;
            esac
        done <<< "$v2_existing_units"
    done
}

v2_check_port() {
    local v2_listeners
    v2_listeners=$(ss -H -ltn '( sport = :8001 )') || fail 'Не удалось проверить занятость порта панели.'
    [[ -z $v2_listeners ]] || fail 'Порт 8001 занят. Ничего не перезаписано.'
}

v2_choose_endpoint() {
    [[ -z $v2_domain || -z $v2_public_ip ]] || fail 'Выберите только один из параметров --domain и --public-ip.'
    if [[ -n $v2_domain || -n $v2_public_ip ]]; then return; fi
    local prompt='Домен панели без https:// (Enter для HTTPS по публичному IPv4): ' tty_fd
    # bash -s and SSH wrappers can use stdin for the script, even with an interactive terminal.
    if [[ -t 0 ]]; then
        read -r -p "$prompt" v2_domain || fail 'Ввод адреса прерван. Установка остановлена.'
    elif { exec {tty_fd}<>/dev/tty; } 2>/dev/null; then
        printf '%s' "$prompt" >&"$tty_fd"
        read -r -u "$tty_fd" v2_domain || fail 'Ввод адреса прерван. Установка остановлена.'
        exec {tty_fd}>&-
    else
        fail 'Нет терминала для выбора адреса HTTPS. Откройте интерактивный SSH-сеанс или передайте --domain ДОМЕН либо --public-ip IPv4.'
    fi
}

v2_access_address() {
    [[ -f $v2_access_helper ]] || fail 'Не найден модуль настройки HTTPS из проверенного выпуска.'
    if [[ -n $v2_domain ]]; then
        v2_host=$("$v2_python" -I "$v2_access_helper" --domain "$v2_domain")
        v2_endpoint=(--domain "$v2_host")
    else
        local args=()
        if [[ -n $v2_public_ip ]]; then args=(--ip "$v2_public_ip"); fi
        v2_host=$("$v2_python" -I "$v2_access_helper" "${args[@]}")
        v2_endpoint=(--ip "$v2_host")
    fi
    [[ -n $v2_host ]] || fail 'Не удалось определить публичный адрес.'
}

v2_enable_https() {
    v2_open_firewall
    printf 'Получаем сертификат Let’s Encrypt для %s…\n' "$v2_host"
    "$v2_python" -I "$v2_access_helper" "${v2_endpoint[@]}" --setup-https || \
        fail 'HTTPS не настроен. Проверьте домен или публичный IP и входящие порты 80 и 443.'
}

v2_open_firewall() {
    local v2_firewall
    if command -v ufw >/dev/null; then
        v2_firewall=$(LC_ALL=C ufw status) || fail 'Не удалось проверить UFW.'
        if [[ $v2_firewall == *'Status: active'* ]]; then
            ufw allow 80/tcp
            ufw allow 443/tcp
            if grep -Eq '^8001/tcp[[:space:]]+ALLOW([[:space:]]+IN)?[[:space:]]+Anywhere([[:space:]]|$)' <<< "$v2_firewall"; then
                ufw --force delete allow 8001/tcp
            fi
        fi
    fi
}

v2_check_web() {
    local v2_startup_errors
    printf '%s\n' 'Ожидаем запуск панели...'
    v2_startup_errors=$(mktemp)
    if curl --noproxy '*' --fail --silent --show-error --retry 15 --retry-connrefused --retry-delay 1 --retry-max-time 45 \
        http://127.0.0.1:8001/readyz 2>"$v2_startup_errors"; then
        rm -f -- "$v2_startup_errors"
    else
        cat "$v2_startup_errors" >&2
        rm -f -- "$v2_startup_errors"
        fail 'Панель не запустилась. Проверьте: sudo journalctl -u ozon-pack-v2-web -n 80 --no-pager'
    fi
    if (( v2_panel_only )); then return 0; fi
    printf '\nПроверяем сертификат и страницу входа https://%s/login…\n' "$v2_host"
    curl --noproxy '*' --fail --silent --show-error --output /dev/null --max-time 15 \
        --connect-to "$v2_host:443:127.0.0.1:443" "https://$v2_host/login" || \
        fail 'Локальная проверка HTTPS не пройдена. Проверьте конфигурацию Nginx и сертификат панели.'
    printf '\n'
}

v2_configure_access() {
    v2_require_root
    v2_require_clean_environment
    [[ -f $v2_app/.env.v2 && -x $v2_app/.venv/bin/python ]] || fail 'Установленная v2 не найдена.'
    [[ -f $v2_units_dir/ozon-pack-v2-web.service ]] || fail 'Служба v2 не найдена.'
    if [[ -z $v2_access_helper ]]; then
        v2_access_helper="$(dirname -- "${BASH_SOURCE[0]}")/public_access.py"
    fi
    v2_find_python
    v2_access_address
    if ! command -v nginx >/dev/null; then
        apt-get update -qq
        DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends nginx
    fi
    mkdir -p "$v2_units_dir/ozon-pack-v2-web.service.d"
    cat > "$v2_units_dir/ozon-pack-v2-web.service.d/20-public-access.conf" <<UNIT
[Service]
ExecStart=
ExecStart=$v2_app/.venv/bin/uvicorn pack_v2.bootstrap.app:create_app --factory --env-file $v2_app/.env.v2 $v2_web_args
UNIT
    chmod 644 "$v2_units_dir/ozon-pack-v2-web.service.d/20-public-access.conf"
    systemctl daemon-reload
    # Leave the loopback-only first stage running if ACME fails. Stop legacy listeners.
    if ! grep -Fxq 'PACK_V2_ALLOWED_HOSTS=["127.0.0.1"]' "$v2_app/.env.v2"; then
        systemctl stop ozon-pack-v2-web.service
    fi
    v2_enable_https
    "$v2_python" -I "$v2_access_helper" --env-file "$v2_app/.env.v2" "${v2_endpoint[@]}" >/dev/null
    systemctl restart ozon-pack-v2-web.service
    v2_check_web
    systemctl is-active --quiet ozon-pack-v2-web.service
    printf '\nПанель доступна: https://%s\n' "$v2_host"
}

v2_psql() {
    (cd /; runuser -u postgres -- psql -X --quiet --no-password \
        --set=ON_ERROR_STOP=1 --set=VERBOSITY=terse --host=/var/run/postgresql \
        --port="$v2_db_port" --username=postgres --dbname=postgres "$@")
}

v2_database_preflight() {
    local v2_clusters v2_version v2_name v2_port v2_status v2_owner v2_rest v2_best=0 v2_chosen_status v2_server v2_exists
    v2_clusters=$(pg_lsclusters --no-header) || fail 'Не удалось получить список кластеров PostgreSQL.'
    while read -r v2_version v2_name v2_port v2_status v2_owner v2_rest; do
        if [[ $v2_version =~ ^[0-9]+$ && $v2_name == main && $v2_owner == postgres ]] && \
            (( v2_version >= 16 && v2_version > v2_best )); then
            v2_best=$v2_version
            v2_pg_version=$v2_version
            v2_db_port=$v2_port
            v2_chosen_status=$v2_status
        fi
    done <<< "$v2_clusters"
    (( v2_best >= 16 )) || fail 'Нужна системная PostgreSQL 16 или новее с кластером main.'
    [[ $v2_db_port =~ ^[0-9]+$ ]] && (( v2_db_port >= 1 && v2_db_port <= 65535 )) || fail 'Некорректный порт PostgreSQL.'
    if [[ $v2_chosen_status == down ]]; then
        pg_ctlcluster "$v2_pg_version" main start
    elif [[ $v2_chosen_status != online ]]; then
        fail 'Кластер PostgreSQL недоступен для записи.'
    fi
    v2_server=$(v2_psql -Atc 'SHOW server_version_num') || fail 'Не удалось подключиться к системной PostgreSQL от postgres.'
    [[ $v2_server =~ ^[0-9]+$ ]] && (( v2_server >= 160000 )) || fail 'Нужна PostgreSQL 16 или новее.'
    v2_exists=$(v2_psql -Atc "SELECT (EXISTS (SELECT FROM pg_roles WHERE rolname='ozon_pack_v2') OR EXISTS (SELECT FROM pg_database WHERE datname='ozon_pack_v2'))::int") || fail 'Не удалось проверить базу v2.'
    [[ $v2_exists == 0 ]] || fail 'База или роль ozon_pack_v2 уже существует. Перезапись запрещена.'
}

# Only the clean installer bootstraps trust from the independently pinned checkout.
# Keep a root-owned snapshot before handing the checkout to the service account.
v2_check_release() {
    local repo=$v2_stage/repo signers=$v2_stage/release_signers
    git -C "$repo" show "$v2_commit:v2/deploy/release_signers" > "$signers" || fail 'Нет ключа выпуска.'
    printf '%s  %s\n' cb3c8db15d2076feef5f7c89f5b7578349f8159977ba8ce7dc0062ba48bbd439 "$signers" | \
        sha256sum --check --status || fail 'Открытый ключ выпуска не совпал с ключом установщика.'
    git -C "$repo" cat-file commit "$v2_commit" | sed '/^$/,$d' | grep -Fx 'gpgsig -----BEGIN SSH SIGNATURE-----' >/dev/null &&
        git -C "$repo" -c gpg.format=ssh -c gpg.ssh.program=/usr/bin/ssh-keygen \
            -c "gpg.ssh.allowedSignersFile=$signers" verify-commit "$v2_commit" || fail 'Нет действительной SSH-подписи выпуска.'
    if [[ -e $v2_trust_dir/allowed_signers || -L $v2_trust_dir/allowed_signers ||
          -e $v2_trust_dir/approved-commit || -L $v2_trust_dir/approved-commit ]]; then
        fail 'На сервере уже настроено доверие к выпускам. Конфигурация сохранена.'
    fi
}

v2_install_signer() (
    local tmp mode
    [[ -d $v2_trust_dir && ! -L $v2_trust_dir && -O $v2_trust_dir ]] || fail 'Проверьте владельца каталога обновления.'
    mode=$(stat -c %a "$v2_trust_dir")
    (( (8#$mode & 022) == 0 )) || fail 'Проверьте права каталога обновления.'
    tmp=$(mktemp "$v2_trust_dir/.signers.XXXXXXXX")
    trap 'rm -f -- "$tmp"' EXIT
    cat "$v2_stage/release_signers" > "$tmp"
    chmod 0644 "$tmp"
    ln -T "$tmp" "$v2_trust_dir/allowed_signers" || fail 'Не удалось сохранить ключ выпуска.'
)

v2_install_updater() { bash "$v2_app/deploy/install_updater.sh" --no-restart; }

v2_install() {
    printf '%s\n' 'Установка отдельной v2. Каталог старой панели /opt/ozon-pack не используется.'
    local -a web_packages=()
    if (( ! v2_panel_only )); then web_packages+=(nginx); fi
    apt-get update -qq
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        python3 python3-venv git openssh-client curl ca-certificates iproute2 postgresql postgresql-client util-linux sudo "${web_packages[@]}"
    v2_find_python
    v2_check_port
    v2_database_preflight
    # A rejected ACME challenge must leave the clean install retryable.
    v2_stage=$(mktemp -d "${v2_checkout}.setup.XXXXXXXX")
    trap 'rm -rf -- "$v2_stage"' EXIT
    git clone --single-branch --branch "$v2_branch" https://github.com/kkkola000/ozon-pack.git "$v2_stage/repo"
    [[ $(git -C "$v2_stage/repo" rev-parse HEAD) == "$v2_commit" ]] || fail 'Полученный выпуск не совпал с утверждённым SHA. Код не запускался.'
    v2_check_release
    if [[ -z $v2_access_helper ]]; then v2_access_helper="$v2_stage/repo/v2/deploy/public_access.py"; fi
    if (( v2_panel_only )); then
        v2_endpoint=(--local-only)
    else
        v2_access_address
        v2_enable_https
    fi
    mv -T "$v2_stage/repo" "$v2_checkout"
    if [[ $v2_access_helper == "$v2_stage/"* ]]; then v2_access_helper="$v2_app/deploy/public_access.py"; fi
    cd "$v2_app"
    "$v2_python" -m venv .venv
    .venv/bin/python -m pip install --require-hashes --only-binary=:all: -r requirements-build.lock -r requirements.lock
    .venv/bin/python -m pip install --no-build-isolation --no-deps .
    .venv/bin/python -m pip check
    .venv/bin/python -m pack_v2 generate-env --native-postgres --database-port "$v2_db_port"
    .venv/bin/python -I "$v2_access_helper" --env-file .env.v2 "${v2_endpoint[@]}" >/dev/null
    .venv/bin/python "$v2_app/deploy/native_database.py" --env-file .env.v2 | v2_psql
    .venv/bin/python -m pack_v2 --env-file .env.v2 migrate
    .venv/bin/python -m pack_v2 --env-file .env.v2 check
    printf '%s\n' 'Создайте пароль владельца новой панели (не менее 12 символов).'
    .venv/bin/python -m pack_v2 --env-file .env.v2 create-owner --login admin
    if ! id "$v2_user" >/dev/null 2>&1; then
        useradd --system --user-group --home-dir "$v2_checkout" --no-create-home --shell /usr/sbin/nologin "$v2_user"
    fi
    chown -R "$v2_user:$(id -gn "$v2_user")" "$v2_checkout"
    chmod 600 .env.v2
    for v2_part in web worker; do
        if [[ $v2_part == web ]]; then
            v2_exec="$v2_app/.venv/bin/uvicorn pack_v2.bootstrap.app:create_app --factory --env-file $v2_app/.env.v2 $v2_web_args"
        else
            v2_exec="$v2_app/.venv/bin/python -m pack_v2 --env-file $v2_app/.env.v2 worker"
        fi
        cat > "$v2_units_dir/ozon-pack-v2-$v2_part.service" <<UNIT
[Unit]
Description=Ozon Pack v2 $v2_part
After=network-online.target postgresql.service
Wants=network-online.target postgresql.service

[Service]
Type=simple
User=$v2_user
Group=$(id -gn "$v2_user")
WorkingDirectory=$v2_app
ExecStart=$v2_exec
Restart=always
RestartSec=5
Environment=PYTHONUNBUFFERED=1
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true

[Install]
WantedBy=multi-user.target
UNIT
        chmod 644 "$v2_units_dir/ozon-pack-v2-$v2_part.service"
    done
    "$v2_python" -I "$v2_app/deploy/provision_access.py"
    "$v2_python" -I "$v2_app/deploy/provision_access.py" --activate
    v2_install_updater
    v2_install_signer
    systemctl daemon-reload
    systemctl enable --now postgresql.service ozon-pack-v2-web.service ozon-pack-v2-worker.service
    v2_check_web
    systemctl is-active --quiet ozon-pack-v2-web.service
    systemctl is-active --quiet ozon-pack-v2-worker.service
    if (( v2_panel_only )); then
        printf '\nv2 установлена. Логин admin. Доступ только через 127.0.0.1:8001.\n'
        printf 'Из корня проверенной копии репозитория выполните sudo bash v2/deploy/setup-https.sh\n'
        return 0
    fi
    printf '\nv2 установлена. Логин: admin. Панель доступна: https://%s\n' "$v2_host"

}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    v2_configure_only=0
    while (( $# )); do
        case "$1" in
            --commit) (( $# >= 2 )) || fail 'После --commit нужен SHA.'; v2_commit=$2; shift 2 ;;
            --panel-only) v2_panel_only=1; shift ;;
            --configure-access) v2_configure_only=1; shift ;;
            --domain) [[ -n ${2:-} ]] || fail 'После --domain нужен домен'; v2_domain=$2; shift 2 ;;
            --public-ip) [[ -n ${2:-} ]] || fail 'После --public-ip нужен адрес'; v2_public_ip=$2; shift 2 ;;
            *) fail "Неизвестный параметр: $1" ;;
        esac
    done
    if (( v2_panel_only )); then
        [[ -z $v2_domain && -z $v2_public_ip && $v2_configure_only == 0 ]] || fail 'Для HTTPS используйте setup-https.sh.'
    else
        v2_choose_endpoint
    fi
    if (( v2_configure_only )); then
        v2_require_root
        exec 9>/run/ozon-pack-v2-https.lock
        flock -n 9 || fail 'Настройка HTTPS уже выполняется. Дождитесь завершения.'
        v2_configure_access
    else
        v2_preflight
        v2_install
    fi
fi
