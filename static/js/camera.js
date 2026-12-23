(() => {
    const app = document.getElementById('camera-app');
    if (!app) return;

    const urls = {
        status: app.dataset.statusUrl,
        heartbeat: app.dataset.heartbeatUrl,
        leave: app.dataset.leaveUrl,
        stop: app.dataset.stopUrl,
        stream: app.dataset.streamUrl,
        snapshot: app.dataset.snapshotUrl,
    };

    const csrfInput = app.querySelector('input[name="csrfmiddlewaretoken"]');
    const csrfToken = csrfInput ? csrfInput.value : '';

    const statePill = document.getElementById('cam-state-pill');
    const stateText = document.getElementById('cam-state-text');
    const usbChip = document.getElementById('cam-usb-chip');
    const viewersChip = document.getElementById('cam-viewers-chip');
    const clockEl = document.getElementById('cam-clock');
    const stageEl = document.getElementById('cam-stage');
    const streamImg = document.getElementById('cam-stream');
    const overlayEl = document.getElementById('cam-overlay');
    const spinnerEl = document.getElementById('cam-spinner');
    const overlayTitle = document.getElementById('cam-overlay-title');
    const overlaySub = document.getElementById('cam-overlay-sub');

    const btnToggle = document.getElementById('btn-toggle');
    const btnSnapshot = document.getElementById('btn-snapshot');
    const btnFullscreen = document.getElementById('btn-fullscreen');
    const btnPowerOff = document.getElementById('btn-power-off');

    const viewerId = (window.crypto && typeof window.crypto.randomUUID === 'function')
        ? window.crypto.randomUUID()
        : `v-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;

    const HEARTBEAT_MS = 15000;
    const POLL_STARTING_MS = 1200;

    let paused = false;
    let streamActive = false;
    let heartbeatTimer = null;
    let pollTimer = null;
    let reconnectTimer = null;

    function updateClock() {
        const now = new Date();
        clockEl.textContent = now.toLocaleTimeString('es-CO', {
            hour: '2-digit',
            minute: '2-digit',
            second: '2-digit',
        });
    }
    updateClock();
    setInterval(updateClock, 1000);

    function setOverlay(visible, { title = '', sub = '', spinning = false } = {}) {
        overlayEl.hidden = !visible;
        spinnerEl.hidden = !spinning;
        if (title) overlayTitle.textContent = title;
        if (sub !== undefined) overlaySub.textContent = sub;
    }

    function setStatusUI(state, usbOn, viewers, errorMsg) {
        const labels = {
            on: 'En vivo',
            starting: 'Encendiendo USB…',
            stopping: 'Apagando…',
            off: 'Apagada',
            paused: 'Pausada',
            error: 'Error de cámara',
            unavailable: 'Servicio no disponible',
        };
        statePill.dataset.state = state;
        stateText.textContent = labels[state] || state;
        usbChip.textContent = usbOn ? 'USB: encendido' : 'USB: apagado';

        if (typeof viewers === 'number' && viewers > 0) {
            viewersChip.hidden = false;
            viewersChip.textContent = viewers === 1 ? '1 visor' : `${viewers} visores`;
        } else {
            viewersChip.hidden = true;
        }

        const isLive = state === 'on' && !paused;
        btnSnapshot.disabled = !isLive;
        btnFullscreen.disabled = !isLive;

        if (state === 'error' || state === 'unavailable') {
            detachStream();
            setOverlay(true, {
                title: labels[state],
                sub: errorMsg || 'No se pudo conectar con la cámara.',
                spinning: false,
            });
        }
    }

    function attachStream() {
        if (streamActive) return;
        streamActive = true;
        streamImg.hidden = false;
        streamImg.src = `${urls.stream}?t=${Date.now()}`;
        setOverlay(false);
    }

    function detachStream() {
        streamActive = false;
        streamImg.hidden = true;
        streamImg.removeAttribute('src');
    }

    function clearTimers() {
        if (heartbeatTimer) {
            clearInterval(heartbeatTimer);
            heartbeatTimer = null;
        }
        if (pollTimer) {
            clearTimeout(pollTimer);
            pollTimer = null;
        }
        if (reconnectTimer) {
            clearTimeout(reconnectTimer);
            reconnectTimer = null;
        }
    }

    async function postJson(url, body) {
        const resp = await fetch(url, {
            method: 'POST',
            credentials: 'same-origin',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': csrfToken,
                'X-Requested-With': 'XMLHttpRequest',
            },
            body: JSON.stringify(body),
        });
        if (resp.status === 401 || resp.status === 403) {
            window.location.reload();
            return null;
        }
        return resp.json();
    }

    async function fetchStatus() {
        const resp = await fetch(urls.status, {
            credentials: 'same-origin',
            headers: { 'X-Requested-With': 'XMLHttpRequest' },
        });
        if (resp.status === 401 || resp.status === 403) {
            window.location.reload();
            return null;
        }
        return resp.json();
    }

    function handleDaemonPayload(data) {
        if (!data || paused) return;
        setStatusUI(data.state, data.usb_on, data.viewers, data.last_error);

        if (data.state === 'on') {
            attachStream();
            return;
        }

        if (data.state === 'starting') {
            detachStream();
            setOverlay(true, {
                title: 'Encendiendo puertos USB…',
                sub: 'Esperando a que la Raspberry Pi detecte la cámara.',
                spinning: true,
            });
            pollTimer = setTimeout(async () => {
                try {
                    const next = await fetchStatus();
                    handleDaemonPayload(next);
                } catch (_err) {
                    setStatusUI('error', false, 0, 'Error de red consultando el estado.');
                }
            }, POLL_STARTING_MS);
        }
    }

    async function sendHeartbeat() {
        if (paused || document.visibilityState === 'hidden') return;
        try {
            const data = await postJson(urls.heartbeat, { viewer_id: viewerId });
            handleDaemonPayload(data);
        } catch (_err) {
            setStatusUI('error', false, 0, 'No se pudo comunicar con el servidor.');
        }
    }

    function sendLeaveBeacon() {
        if (!navigator.sendBeacon) return;
        const form = new FormData();
        form.append('csrfmiddlewaretoken', csrfToken);
        form.append('viewer_id', viewerId);
        navigator.sendBeacon(urls.leave, form);
    }

    function startWatching() {
        paused = false;
        btnToggle.textContent = 'Pausar';
        clearTimers();
        setStatusUI('starting', false, 0);
        setOverlay(true, {
            title: 'Encendiendo puertos USB…',
            sub: 'La cámara se activa automáticamente mientras esta página está abierta.',
            spinning: true,
        });
        sendHeartbeat();
        heartbeatTimer = setInterval(sendHeartbeat, HEARTBEAT_MS);
    }

    function pauseWatching({ notifyServer = true } = {}) {
        paused = true;
        btnToggle.textContent = 'Reanudar';
        clearTimers();
        detachStream();
        setStatusUI('paused', false, 0);
        setOverlay(true, {
            title: 'Transmisión en pausa',
            sub: 'Los puertos USB se apagarán automáticamente si no hay otros visores.',
            spinning: false,
        });
        if (notifyServer) {
            postJson(urls.leave, { viewer_id: viewerId }).then((data) => {
                if (data) {
                    usbChip.textContent = data.usb_on ? 'USB: encendido (apagando pronto)' : 'USB: apagado';
                }
            }).catch(() => {});
        }
    }

    streamImg.addEventListener('error', () => {
        if (paused || !streamActive || document.visibilityState === 'hidden') return;
        detachStream();
        setOverlay(true, {
            title: 'Reconectando transmisión…',
            sub: 'Esperando nuevos fotogramas de la cámara.',
            spinning: true,
        });
        reconnectTimer = setTimeout(() => {
            sendHeartbeat();
        }, 2000);
    });

    btnToggle.addEventListener('click', () => {
        if (paused) {
            startWatching();
        } else {
            pauseWatching({ notifyServer: true });
        }
    });

    btnPowerOff.addEventListener('click', async () => {
        paused = true;
        btnToggle.textContent = 'Encender';
        clearTimers();
        detachStream();
        setStatusUI('stopping', true, 0);
        setOverlay(true, {
            title: 'Apagando cámara y USB…',
            sub: 'Deteniendo transmisión y cortando energía del bus USB.',
            spinning: true,
        });
        try {
            const data = await postJson(urls.stop, {});
            if (data) {
                setStatusUI('off', data.usb_on, data.viewers);
                setOverlay(true, {
                    title: 'Cámara apagada',
                    sub: 'Los puertos USB están desactivados. Pulsa "Encender" cuando quieras volver a mirar.',
                    spinning: false,
                });
            }
        } catch (_err) {
            setStatusUI('error', false, 0, 'No se pudo apagar la cámara.');
        }
    });

    btnSnapshot.addEventListener('click', async () => {
        btnSnapshot.disabled = true;
        try {
            const resp = await fetch(`${urls.snapshot}?t=${Date.now()}`, {
                credentials: 'same-origin',
                cache: 'no-store',
            });
            if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
            const blob = await resp.blob();
            const blobUrl = URL.createObjectURL(blob);
            const now = new Date();
            const stamp = [
                now.getFullYear(),
                String(now.getMonth() + 1).padStart(2, '0'),
                String(now.getDate()).padStart(2, '0'),
                '-',
                String(now.getHours()).padStart(2, '0'),
                String(now.getMinutes()).padStart(2, '0'),
                String(now.getSeconds()).padStart(2, '0'),
            ].join('');
            const a = document.createElement('a');
            a.href = blobUrl;
            a.download = `gata-${stamp}.jpg`;
            document.body.appendChild(a);
            a.click();
            a.remove();
            setTimeout(() => URL.revokeObjectURL(blobUrl), 5000);
        } catch (_err) {
            // Ignorar si falló momentáneamente
        } finally {
            btnSnapshot.disabled = paused || !streamActive;
        }
    });

    btnFullscreen.addEventListener('click', () => {
        if (!document.fullscreenElement) {
            stageEl.requestFullscreen?.().catch(() => {});
        } else {
            document.exitFullscreen?.().catch(() => {});
        }
    });

    document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'hidden') {
            if (!paused) {
                clearTimers();
                detachStream();
                sendLeaveBeacon();
            }
        } else if (!paused) {
            startWatching();
        }
    });

    window.addEventListener('pagehide', () => {
        clearTimers();
        detachStream();
        sendLeaveBeacon();
    });

    if (document.visibilityState !== 'hidden') {
        startWatching();
    }
})();
