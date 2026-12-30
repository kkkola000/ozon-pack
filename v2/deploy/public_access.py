"""Provision the single public HTTPS endpoint for a native Pack installation."""

import argparse
import hashlib
import ipaddress
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen


def validate_ip(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Нужен IPv4 сервера")
    address = ipaddress.IPv4Address(value.strip())
    if not address.is_global or address.is_multicast or address.is_reserved or address.is_loopback:
        raise ValueError("Нужен IPv4 сервера")
    return str(address)


def validate_domain(value: str) -> str:
    try:
        host = value.strip().removesuffix(".").encode("idna").decode("ascii").lower()
    except UnicodeError as error:
        raise ValueError("Некорректное имя домена") from error
    labels = host.split(".")
    if (
        len(host) > 253
        or len(labels) < 2
        or labels[-1].isdigit()
        or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels)
    ):
        raise ValueError("Укажите домен без протокола, порта и пути")
    return host


def discover_ip() -> str:
    try:
        result = subprocess.run(
            ["ip", "-j", "-4", "address", "show", "scope", "global"],
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        )
        interfaces = json.loads(result.stdout)
        if not isinstance(interfaces, list):
            raise ValueError("Нет списка интерфейсов")
        for interface in interfaces:
            if not isinstance(interface, dict):
                continue
            entries = interface.get("addr_info", [])
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, dict) or entry.get("family") != "inet":
                    continue
                try:
                    return validate_ip(entry["local"])
                except (ValueError, KeyError, TypeError):
                    continue
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        pass
    try:
        with urlopen("https://api.ipify.org", timeout=5) as response:
            return validate_ip(response.read(128).decode("ascii"))
    except (OSError, URLError, ValueError, UnicodeError):
        pass
    raise ValueError("Не удалось определить внешний IPv4. Укажите --public-ip АДРЕС")


def configure(path: Path, address: str | None) -> None:
    if address is not None:
        address = validate_ip(address) if re.fullmatch(r"[0-9.]+", address) else validate_domain(address)
    if path.is_symlink():
        raise ValueError("Конфигурация не должна быть символической ссылкой")
    original = path.stat()
    # Replace, never append to the old public host list. Loopback is for updater probes only.
    values = {
        "PACK_V2_ALLOWED_HOSTS": json.dumps([address, "127.0.0.1"] if address else ["127.0.0.1"]),
        "PACK_V2_ENVIRONMENT": "production",
        "PACK_V2_SECURE_COOKIES": "true",
    }
    lines = path.read_text().splitlines(keepends=True)
    assignment = re.compile(r"^\s*(?:export\s+)?([A-Z0-9_]+)\s*=")
    kept = [line for line in lines if not ((m := assignment.match(line)) and m[1] in values)]
    contents = "".join(kept).rstrip("\n") + "\n" + "".join(f"{k}={v}\n" for k, v in values.items())
    if contents == "".join(lines):
        return
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as target:
            temporary = Path(target.name)
            target.write(contents)
            target.flush()
            os.fsync(target.fileno())
        os.chown(temporary, original.st_uid, original.st_gid)
        temporary.chmod(0o640 if original.st_mode & 0o040 else 0o600)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


CERTBOT = Path("/opt/ozon-pack-v2-certbot/bin/certbot")
CERTS = Path("/etc/letsencrypt/ozon-pack-v2")
WEBROOT = Path("/var/lib/ozon-pack-v2-acme-webroot")
NGINX = Path("/etc/nginx/conf.d")
UNITS = Path("/etc/systemd/system")
TIMER = "ozon-pack-v2-certificate"
MARKER = "# Managed by Pack v2\n"


def lineage(host: str) -> str:
    # Each endpoint keeps its own renewal parameters, including the IP certificate profile.
    return "pack-" + hashlib.sha256(host.encode("ascii")).hexdigest()[:24]


def http_guard() -> str:
    # Match before the distribution's default site without claiming default_server
    # or overriding unrelated named sites. Nginx strips the port before matching.
    return """server {
    listen 80;
    listen [::]:80;
    server_name ~^www[.] ~^[0-9.]+$ ~^\\[.*\\]$;
    return 444;
}
"""


def challenge_site(host: str, *, is_ip: bool) -> str:
    name = host.replace(".", "[.]")
    return (
        MARKER
        + ("" if is_ip else http_guard())
        + f"""server {{
    listen 80;
    listen [::]:80;
    server_name {host};
    if ($http_host !~* "^{name}(:80)?$") {{ return 421; }}
    location ^~ /.well-known/acme-challenge/ {{
        root {WEBROOT};
        default_type text/plain;
        try_files $uri =404;
    }}
    location / {{
        if ($request_method !~ ^(GET|HEAD)$) {{ return 403; }}
        return 308 https://{host}$request_uri;
    }}
}}
"""
    )


def secure_site(host: str, *, is_ip: bool) -> str:
    cert = CERTS / "live" / lineage(host)
    name = host.replace(".", "[.]")
    # Browsers normally omit SNI for an IP literal. With a domain, require valid SNI AND Host.
    default = " default_server" if is_ip else ""
    reject_other = (
        ""
        if is_ip
        else """server {
    listen 443 ssl default_server;
    listen [::]:443 ssl default_server;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_reject_handshake on;
    return 421;
}
"""
    )
    sni = f"^({name})?$" if is_ip else f"^{name}$"
    return (
        MARKER
        + reject_other
        + f"""server {{
    listen 443 ssl{default};
    listen [::]:443 ssl{default};
    server_name {host};
    ssl_certificate {cert}/fullchain.pem;
    ssl_certificate_key {cert}/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    if ($ssl_server_name !~* "{sni}") {{ return 421; }}
    if ($http_host !~* "^{name}(:443)?$") {{ return 421; }}
    add_header Strict-Transport-Security "max-age=31536000" always;
    client_max_body_size 32m;
    location / {{
        proxy_pass http://127.0.0.1:8001;
        proxy_http_version 1.1;
        proxy_set_header Host {host};
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Host {host};
        proxy_set_header Forwarded "";
        proxy_read_timeout 180s;
    }}
}}
"""
    )


def certbot_args(host: str) -> list[str]:
    return [
        "--non-interactive",
        "--cert-name",
        lineage(host),
        "--config-dir",
        str(CERTS),
        "--work-dir",
        "/var/lib/ozon-pack-v2-acme",
        "--logs-dir",
        "/var/log/ozon-pack-v2-acme",
    ]


def renewal_service(host: str) -> str:
    args = " ".join(certbot_args(host))
    return (
        MARKER
        + f"""[Unit]
Description=Renew Pack HTTPS certificate
Wants=network-online.target
After=network-online.target nginx.service

[Service]
Type=oneshot
UMask=0077
ExecStart={CERTBOT} renew {args} --no-random-sleep-on-renew --deploy-hook "/usr/bin/systemctl reload nginx.service"
"""
    )


RENEWAL_TIMER = (
    MARKER
    + """[Unit]
Description=Check Pack HTTPS certificate every six hours

[Timer]
OnCalendar=*-*-* 00,06,12,18:00:00
RandomizedDelaySec=15min
Persistent=true

[Install]
WantedBy=timers.target
"""
)


def write_managed(path: Path, content: str) -> None:
    if path.is_symlink() or (path.exists() and not path.read_text().startswith(MARKER)):
        raise ValueError(f"Существующий файл {path} не принадлежит установщику панели")
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as output:
        temp = Path(output.name)
        output.write(content)
    try:
        temp.chmod(0o644)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def run(*args: str) -> None:
    subprocess.run(args, check=True, stdin=subprocess.DEVNULL)


def reload_nginx() -> None:
    run("nginx", "-t")
    run("systemctl", "reload", "nginx.service")


def setup_https(host: str, *, is_ip: bool) -> None:
    # Use the OS Python and an isolated root-owned Certbot, independent of panel updates.
    run(sys.executable, "-m", "venv", str(CERTBOT.parent.parent))
    lock = Path(__file__).resolve().parents[1] / "requirements-certbot.lock"
    run(
        str(CERTBOT.with_name("python")),
        "-m",
        "pip",
        "install",
        "--require-hashes",
        "--only-binary=:all:",
        "-r",
        str(lock),
    )
    WEBROOT.mkdir(parents=True, exist_ok=True)
    WEBROOT.chmod(0o755)
    challenge = NGINX / "ozon-pack-v2-acme.conf"
    secure = NGINX / "ozon-pack-v2-https.conf"
    service, timer = UNITS / f"{TIMER}.service", UNITS / f"{TIMER}.timer"
    saved = {}
    for path in (challenge, secure, service, timer):
        if path.is_symlink() or (path.exists() and not path.read_text().startswith(MARKER)):
            raise ValueError(f"Существующий файл {path} не принадлежит установщику панели")
        saved[path] = path.read_text() if path.exists() else None
    try:
        write_managed(challenge, challenge_site(host, is_ip=is_ip))
        run("nginx", "-t")
        run("systemctl", "enable", "--now", "nginx.service")
        run("systemctl", "reload", "nginx.service")
        # Keep the distribution welcome page blocked on a failed first issuance.
        # Existing installations always recover their previous host configuration.
        if not is_ip and saved[challenge] is None and saved[secure] is None:
            saved[challenge] = MARKER + http_guard()
        target = ["--preferred-profile", "shortlived", "--ip-address", host] if is_ip else ["-d", host]
        run(
            str(CERTBOT),
            "certonly",
            *certbot_args(host),
            "--webroot",
            "-w",
            str(WEBROOT),
            "--agree-tos",
            "--register-unsafely-without-email",
            "--keep-until-expiring",
            *target,
        )
        write_managed(secure, secure_site(host, is_ip=is_ip))
        reload_nginx()
        write_managed(service, renewal_service(host))
        write_managed(timer, RENEWAL_TIMER)
        run("systemctl", "daemon-reload")
        run("systemctl", "enable", "--now", f"{TIMER}.timer")
        run("systemctl", "is-active", "--quiet", f"{TIMER}.timer")
    except (OSError, ValueError, subprocess.CalledProcessError):
        for path, original in saved.items():
            if original is None:
                path.unlink(missing_ok=True)
            else:
                write_managed(path, original)
        run("systemctl", "daemon-reload")
        reload_nginx()
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description="Настройка HTTPS для Pack")
    address = parser.add_mutually_exclusive_group()
    address.add_argument("--local-only", action="store_true")
    address.add_argument("--ip")
    address.add_argument("--domain")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--env-file", type=Path)
    action.add_argument("--setup-https", action="store_true")
    args = parser.parse_args()
    try:
        if args.local_only:
            if not args.env_file:
                parser.error("--local-only требует --env-file")
            configure(args.env_file, None)
            return 0
        if args.domain is not None:
            host = validate_domain(args.domain)
        else:
            host = validate_ip(args.ip) if args.ip is not None else discover_ip()
        if args.setup_https:
            setup_https(host, is_ip=args.domain is None)
        elif args.env_file:
            configure(args.env_file, host)
        print(host)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"Ошибка настройки HTTPS. {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
