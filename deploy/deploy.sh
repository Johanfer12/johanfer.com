#!/bin/bash
# Despliegue de la aplicación Django.
#
# Copia de referencia versionada. El que se ejecuta de verdad vive en
# /home/johan/deploy.sh, FUERA del repo, a propósito: hace `git checkout .`
# sobre el propio repo y no puede estar dentro de lo que revierte.
#
# Si se cambia este fichero, hay que copiarlo a mano:
#   cp /home/johan/My_Bookshelf/deploy/deploy.sh /home/johan/deploy.sh
#   chmod +x /home/johan/deploy.sh
#
# OJO: no toca los temporizadores de systemd de las tareas programadas. Si se
# cambia algo en deploy/systemd/johanfer-{news,books,watching}.*, hay que
# copiarlo a /etc/systemd/system/ y hacer `sudo systemctl daemon-reload`.

set -Eeuo pipefail

# 1) Moverse al directorio del proyecto
cd /home/johan/My_Bookshelf || {
    echo "ERROR: No se pudo acceder a /home/johan/My_Bookshelf"
    exit 1
}

# 2) Revertir cambios locales (descartar modificaciones en el repositorio)
echo "Revirtiendo cambios locales (git checkout .)"
git checkout .

# 3) Obtener los últimos cambios del repositorio
echo "Haciendo pull de la rama main"
git pull origin main

# 4) Activar el entorno virtual
echo "Activando el entorno virtual..."
source env/bin/activate || {
    echo "ERROR: No se pudo activar el entorno virtual (esperaba /home/johan/My_Bookshelf/env)"
    exit 1
}

# 5) Instalar dependencias solo si requirements.txt cambió (evita CPU/red/SD en la Pi)
if [[ -f requirements.txt ]]; then
    REQ_HASH_FILE="env/.requirements.sha256"
    REQ_HASH="$(sha256sum requirements.txt | awk '{print $1}')"
    if [[ ! -f "$REQ_HASH_FILE" ]] || [[ "$(cat "$REQ_HASH_FILE")" != "$REQ_HASH" ]]; then
        echo "Instalando dependencias desde requirements.txt..."
        python -m pip install -r requirements.txt --no-cache-dir
        echo "$REQ_HASH" > "$REQ_HASH_FILE"
    else
        echo "requirements.txt sin cambios; se omite pip install."
    fi
else
    echo "ADVERTENCIA: requirements.txt no existe; se omite la instalación de dependencias."
fi

# 6) Ejecutar migraciones
echo "Aplicando migraciones..."
python manage.py migrate

# 7) Recopilar archivos estáticos
echo "Recopilando archivos estáticos..."
python manage.py collectstatic --noinput --clear

# 8) Reiniciar el servicio systemd de Gunicorn
echo "Reiniciando servicio bookshelf..."
sudo systemctl restart my_bookshelf.service

echo "Despliegue completado con éxito."
