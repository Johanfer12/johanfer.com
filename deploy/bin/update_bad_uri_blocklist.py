#!/usr/bin/env python3
"""Actualiza /etc/nginx/bad_uri_map.conf con rutas 404 repetidas desde varias IPs.

Instalar en /usr/local/bin/update_bad_uri_blocklist.py (chmod 0755).
Solo acepta URIs con caracteres seguros para la sintaxis de nginx, escribe vía
temporal atómico dentro de /etc/nginx/, valida con `nginx -t` (con rollback si
falla) y solo invoca fail2ban cuando hay cambios nuevos.
"""
import ipaddress
import os
import re
import subprocess
import tempfile
from pathlib import Path

LOG_PATH = Path('/var/log/nginx/access.log')
MAP_PATH = Path('/etc/nginx/bad_uri_map.conf')
MIN_UNIQUE_IPS = 2
MAX_ENTRIES = 800
EXCLUDE_PATHS = {
    '/',
    '/favicon.ico',
    '/robots.txt',
    '/sitemap.xml',
    '/manifest.webmanifest',
    '/sw.js',
    '/offline/',
}

# Lista blanca estricta: impide inyectar ';', '{', '}', comillas o espacios en nginx.
SAFE_URI_RE = re.compile(r'^/[A-Za-z0-9/._~%-]{1,219}$')
LINE_RE = re.compile(
    r'^(?P<ip>\S+)\s+\S+\s+\S+\s+\[[^\]]+\]\s+"(?:GET|POST|HEAD)\s+(?P<uri>\S+)\s+[^"]+"\s+(?P<status>\d{3})\s+'
)


def _valid_ip(value):
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


def load_candidates():
    uri_ips = {}
    if not LOG_PATH.exists():
        return uri_ips
    with LOG_PATH.open('r', encoding='utf-8', errors='ignore') as fh:
        for line in fh:
            m = LINE_RE.match(line)
            if not m or m.group('status') != '404':
                continue
            ip = m.group('ip').strip()
            if not _valid_ip(ip):
                continue
            uri = m.group('uri').split('?', 1)[0].strip()
            uri = re.sub(r'/+', '/', uri)
            if uri in EXCLUDE_PATHS or not SAFE_URI_RE.fullmatch(uri):
                continue
            uri_ips.setdefault(uri, set()).add(ip)
    return {uri: ips for uri, ips in uri_ips.items() if len(ips) >= MIN_UNIQUE_IPS}


def build_map(uri_ips):
    ranked = sorted(uri_ips.items(), key=lambda x: (-len(x[1]), x[0]))[:MAX_ENTRIES]
    lines = [
        '# Auto-generated blocked URI map entries.',
        '# Format: ~^/path$ 1;',
    ]
    for uri, _ips in ranked:
        lines.append(f'~^{re.escape(uri)}$ 1;')
    return '\n'.join(lines) + '\n', ranked


def _atomic_write(path, content):
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode='w',
            encoding='utf-8',
            dir=str(path.parent),
            prefix='.bad_uri_map.',
            suffix='.tmp',
            delete=False,
        ) as fh:
            tmp_path = fh.name
            fh.write(content)
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, str(path))
        tmp_path = None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def write_and_validate(content):
    previous = MAP_PATH.read_text(encoding='utf-8', errors='ignore') if MAP_PATH.exists() else None
    if previous == content:
        return False
    _atomic_write(MAP_PATH, content)
    check = subprocess.run(['nginx', '-t'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if check.returncode != 0:
        if previous is not None:
            _atomic_write(MAP_PATH, previous)
        else:
            MAP_PATH.unlink(missing_ok=True)
        raise SystemExit(check.returncode)
    return True


def ban_ips(ranked):
    all_ips = set()
    for _uri, ips in ranked:
        all_ips.update(ips)
    for ip in sorted(all_ips):
        subprocess.run(
            ['fail2ban-client', 'set', 'nginx-404', 'banip', ip],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


def main():
    uri_ips = load_candidates()
    content, ranked = build_map(uri_ips)
    changed = write_and_validate(content)
    if changed:
        subprocess.run(['systemctl', 'reload', 'nginx'], check=True)
        if ranked:
            ban_ips(ranked)


if __name__ == '__main__':
    main()
