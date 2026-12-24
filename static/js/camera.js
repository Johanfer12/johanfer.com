(() => {
    const app = document.getElementById('camera-app');
    if (!app) return;

    const urls = {
        status: app.dataset.statusUrl,
        heartbeat: app.dataset.heartbeatUrl,
        leave: app.dataset.leaveUrl,
        stop: app.dataset.stopUrl,
        motion: app.dataset.motionUrl,
        motionCheck: app.dataset.motionCheckUrl,
        gallery: app.dataset.galleryUrl,
        galleryDelete: app.dataset.galleryDeleteUrl,
        stream: app.dataset.streamUrl,
        snapshot: app.dataset.snapshotUrl,
        audio: app.dataset.audioUrl,
    };

    const csrfInput = app.querySelector('input[name="csrfmiddlewaretoken"]');
    const csrfToken = csrfInput ? csrfInput.value : '';

    const liveAudioEl = document.getElementById('cam-live-audio');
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

    const motionToggle = document.getElementById('motion-toggle');
    const motionSwitchLabel = document.getElementById('motion-switch-label');

    const btnToggle = document.getElementById('btn-toggle');
    const btnAudio = document.getElementById('btn-audio');
    const btnSnapshot = document.getElementById('btn-snapshot');
    const btnGallery = document.getElementById('btn-gallery');
    const galleryBadge = document.getElementById('gallery-badge');
    const btnFullscreen = document.getElementById('btn-fullscreen');
    const btnPowerOff = document.getElementById('btn-power-off');

    // Galería modal
    const galleryModal = document.getElementById('gallery-modal');
    const galleryMotionStatus = document.getElementById('gallery-motion-status');
    const galleryDaysEl = document.getElementById('gallery-days');
    const galleryGridEl = document.getElementById('gallery-grid');
    const galleryEmptyEl = document.getElementById('gallery-empty');
    const btnTimelapse = document.getElementById('btn-timelapse');
    const btnMotionCheck = document.getElementById('btn-motion-check');
    const btnDeleteDay = document.getElementById('btn-delete-day');

    // Lightbox (ráfagas y timelapse)
    const lightbox = document.getElementById('cam-lightbox');
    const lightboxImg = document.getElementById('lightbox-img');
    const lightboxAudio = document.getElementById('lightbox-audio');
    const lightboxCaption = document.getElementById('lightbox-caption');
    const lightboxPlay = document.getElementById('lightbox-play');
    const lightboxDownload = document.getElementById('lightbox-download');
    const lightboxDelete = document.getElementById('lightbox-delete');
    const lightboxPrev = document.getElementById('lightbox-prev');
    const lightboxNext = document.getElementById('lightbox-next');

    const viewerId = (window.crypto && typeof window.crypto.randomUUID === 'function')
        ? window.crypto.randomUUID()
        : `v-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;

    const HEARTBEAT_MS = 15000;
    const POLL_STARTING_MS = 1200;

    let paused = false;
    let streamActive = false;
    let audioOn = false;
    let audioAvailable = false;
    let audioCtx = null;
    let audioAbort = null;
    let heartbeatTimer = null;
    let pollTimer = null;
    let reconnectTimer = null;
    let motionPollTimer = null;

    let galleryData = [];
    let selectedDay = '';

    // Estado del lightbox: puede mostrar una ráfaga (event) o un timelapse del día
    let lbMode = 'event'; // 'event' | 'timelapse'
    let lbEvent = null;
    let lbFrames = [];
    let lbIndex = 0;
    let lbPlayTimer = null;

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

    function formatShortTime(isoStr) {
        if (!isoStr) return '';
        const d = new Date(isoStr);
        if (Number.isNaN(d.getTime())) return '';
        return d.toLocaleTimeString('es-CO', { hour: '2-digit', minute: '2-digit' });
    }

    function formatDayLabel(dateStr) {
        const today = new Date();
        const pad = (n) => String(n).padStart(2, '0');
        const todayStr = `${today.getFullYear()}-${pad(today.getMonth() + 1)}-${pad(today.getDate())}`;
        const yest = new Date(today.getTime() - 86400000);
        const yestStr = `${yest.getFullYear()}-${pad(yest.getMonth() + 1)}-${pad(yest.getDate())}`;
        if (dateStr === todayStr) return 'Hoy';
        if (dateStr === yestStr) return 'Ayer';
        return dateStr;
    }

    function setOverlay(visible, { title = '', sub = '', spinning = false } = {}) {
        overlayEl.hidden = !visible;
        spinnerEl.hidden = !spinning;
        if (title) overlayTitle.textContent = title;
        if (sub !== undefined) overlaySub.textContent = sub;
    }

    function stopLiveAudio() {
        audioOn = false;
        if (audioAbort) {
            audioAbort.abort();
            audioAbort = null;
        }
        if (audioCtx) {
            audioCtx.close().catch(() => {});
            audioCtx = null;
        }
        liveAudioEl.pause();
        liveAudioEl.removeAttribute('src');
        btnAudio.textContent = '🔇 Audio';
        btnAudio.setAttribute('aria-pressed', 'false');
        btnAudio.classList.remove('btn--audio-on');
    }

    async function startLiveAudio() {
        if (!streamActive || paused) return;
        stopLiveAudio();

        const AudioCtx = window.AudioContext || window.webkitAudioContext;
        if (!AudioCtx || !window.ReadableStream) {
            // Fallback para navegadores muy antiguos
            audioOn = true;
            btnAudio.textContent = '🔊 Audio';
            btnAudio.setAttribute('aria-pressed', 'true');
            btnAudio.classList.add('btn--audio-on');
            liveAudioEl.src = `${urls.audio}?t=${Date.now()}`;
            liveAudioEl.play().catch(() => stopLiveAudio());
            return;
        }

        const SAMPLE_RATE = 16000;
        const JITTER_BUFFER_S = 0.08;
        const MAX_LAG_S = 0.4;

        audioOn = true;
        btnAudio.textContent = '🔊 Audio';
        btnAudio.setAttribute('aria-pressed', 'true');
        btnAudio.classList.add('btn--audio-on');

        const controller = new AbortController();
        audioAbort = controller;
        const ctx = new AudioCtx({ sampleRate: SAMPLE_RATE });
        audioCtx = ctx;
        if (ctx.state === 'suspended') {
            await ctx.resume().catch(() => {});
        }

        try {
            const resp = await fetch(`${urls.audio}?t=${Date.now()}`, {
                credentials: 'same-origin',
                cache: 'no-store',
                signal: controller.signal,
            });
            if (!resp.ok || !resp.body) throw new Error(`HTTP ${resp.status}`);

            const reader = resp.body.getReader();
            let headerSkipped = 0;
            let leftoverByte = null;
            let nextPlayTime = ctx.currentTime + JITTER_BUFFER_S;

            while (audioOn && !controller.signal.aborted) {
                const { value, done } = await reader.read();
                if (done || !value) break;

                let chunk = value;
                if (headerSkipped < 44) {
                    const need = 44 - headerSkipped;
                    if (chunk.byteLength <= need) {
                        headerSkipped += chunk.byteLength;
                        continue;
                    }
                    chunk = chunk.subarray(need);
                    headerSkipped = 44;
                }

                if (leftoverByte !== null) {
                    const merged = new Uint8Array(chunk.byteLength + 1);
                    merged[0] = leftoverByte;
                    merged.set(chunk, 1);
                    chunk = merged;
                    leftoverByte = null;
                }

                if (chunk.byteLength % 2 === 1) {
                    leftoverByte = chunk[chunk.byteLength - 1];
                    chunk = chunk.subarray(0, chunk.byteLength - 1);
                }

                const sampleCount = chunk.byteLength / 2;
                if (sampleCount === 0) continue;

                const view = new DataView(chunk.buffer, chunk.byteOffset, chunk.byteLength);
                const audioBuf = ctx.createBuffer(1, sampleCount, SAMPLE_RATE);
                const channel = audioBuf.getChannelData(0);
                for (let i = 0; i < sampleCount; i++) {
                    channel[i] = view.getInt16(i * 2, true) / 32768;
                }

                const now = ctx.currentTime;
                if (nextPlayTime < now + 0.02 || nextPlayTime - now > MAX_LAG_S) {
                    nextPlayTime = now + JITTER_BUFFER_S;
                }

                const src = ctx.createBufferSource();
                src.buffer = audioBuf;
                src.connect(ctx.destination);
                src.start(nextPlayTime);
                nextPlayTime += audioBuf.duration;
            }
        } catch (_err) {
            if (audioOn && !controller.signal.aborted) {
                stopLiveAudio();
            }
        }
    }

    function updateMotionUI(motion) {
        if (!motion) return;
        motionToggle.checked = Boolean(motion.enabled);
        if (motion.checking) {
            motionSwitchLabel.textContent = 'Revisando…';
            galleryMotionStatus.textContent = 'Analizando imagen y sonido…';
            btnMotionCheck.disabled = true;
            if (!motionPollTimer) {
                motionPollTimer = setTimeout(async () => {
                    motionPollTimer = null;
                    try {
                        const st = await fetchStatus();
                        if (st && st.motion) {
                            updateMotionUI(st.motion);
                            if (!st.motion.checking && !galleryModal.hidden) {
                                loadGallery();
                            }
                        }
                    } catch (_err) {
                        // ignore
                    }
                }, 2000);
            }
        } else {
            btnMotionCheck.disabled = false;
            motionSwitchLabel.textContent = motion.enabled ? 'Sensor activo' : 'Sensor 30 min';
            if (motion.enabled) {
                const nextStr = formatShortTime(motion.next_check_at);
                const lastStr = formatShortTime(motion.last_check_at);
                const parts = ['Sensor activo (cada 30 min)'];
                if (nextStr) parts.push(`próxima: ${nextStr}`);
                if (lastStr) parts.push(`última: ${lastStr}`);
                galleryMotionStatus.textContent = parts.join(' · ');
            } else {
                galleryMotionStatus.textContent = 'Sensor de movimiento apagado';
            }
        }

        if (typeof motion.captures_today === 'number' && motion.captures_today > 0) {
            galleryBadge.hidden = false;
            galleryBadge.textContent = motion.captures_today > 99 ? '99+' : String(motion.captures_today);
        }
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
        btnAudio.disabled = !(isLive && audioAvailable);
        if (!isLive && audioOn) {
            stopLiveAudio();
        }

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
        if (audioOn) stopLiveAudio();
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

    async function fetchJson(url) {
        const resp = await fetch(url, {
            credentials: 'same-origin',
            headers: { 'X-Requested-With': 'XMLHttpRequest' },
        });
        if (resp.status === 401 || resp.status === 403) {
            window.location.reload();
            return null;
        }
        return resp.json();
    }

    function fetchStatus() {
        return fetchJson(urls.status);
    }

    function handleDaemonPayload(data) {
        if (!data) return;
        audioAvailable = Boolean(data.audio_available);
        if (data.motion) updateMotionUI(data.motion);
        if (paused) return;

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
                    if (data.motion) updateMotionUI(data.motion);
                    usbChip.textContent = data.usb_on ? 'USB: encendido (apagando pronto)' : 'USB: apagado';
                }
            }).catch(() => {});
        }
    }

    // --- Galería agrupada por días y eventos ---
    function currentDayObj() {
        return galleryData.find((d) => d.date === selectedDay) || null;
    }

    function renderGallery() {
        galleryDaysEl.innerHTML = '';
        galleryGridEl.innerHTML = '';

        if (!galleryData.length) {
            galleryEmptyEl.hidden = false;
            btnDeleteDay.hidden = true;
            btnTimelapse.hidden = true;
            return;
        }

        galleryEmptyEl.hidden = true;
        if (!galleryData.some((d) => d.date === selectedDay)) {
            selectedDay = galleryData[0].date;
        }

        const dayObj = currentDayObj();
        btnDeleteDay.hidden = !dayObj;
        btnTimelapse.hidden = !(dayObj && dayObj.photo_count > 1);

        galleryData.forEach((day) => {
            const tab = document.createElement('button');
            tab.type = 'button';
            tab.className = 'gallery-day-tab';
            tab.setAttribute('role', 'tab');
            tab.setAttribute('aria-selected', day.date === selectedDay ? 'true' : 'false');
            tab.textContent = `${formatDayLabel(day.date)} (${day.event_count})`;
            tab.addEventListener('click', () => {
                selectedDay = day.date;
                renderGallery();
            });
            galleryDaysEl.appendChild(tab);
        });

        if (!dayObj) return;
        dayObj.events.forEach((ev) => {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'gallery-item';

            const img = document.createElement('img');
            img.src = ev.photos[0].url;
            img.alt = `Captura ${selectedDay} ${ev.time}`;
            img.loading = 'lazy';

            const badges = document.createElement('div');
            badges.className = 'gallery-item-badges';
            if (ev.count > 1) {
                const countBadge = document.createElement('span');
                countBadge.className = 'gallery-badge';
                countBadge.textContent = `${ev.count} fotos`;
                badges.appendChild(countBadge);
            }
            if (ev.audio_url) {
                const sndBadge = document.createElement('span');
                sndBadge.className = ev.sound_detected
                    ? 'gallery-badge gallery-badge--sound'
                    : 'gallery-badge';
                sndBadge.textContent = ev.sound_detected ? '🔊 Sonido' : '🔊';
                badges.appendChild(sndBadge);
            }

            const meta = document.createElement('div');
            meta.className = 'gallery-item-meta';
            const timeSpan = document.createElement('span');
            timeSpan.textContent = ev.time;
            const reasonSpan = document.createElement('span');
            reasonSpan.className = 'gallery-item-reason';
            reasonSpan.textContent = ev.reason;
            meta.append(timeSpan, reasonSpan);

            btn.append(img, badges, meta);
            btn.addEventListener('click', () => openEventLightbox(ev));
            galleryGridEl.appendChild(btn);
        });
    }

    async function loadGallery() {
        try {
            const data = await fetchJson(urls.gallery);
            if (!data) return;
            galleryData = data.days || [];
            if (typeof data.total_events === 'number') {
                galleryBadge.hidden = data.total_events === 0;
                galleryBadge.textContent = data.total_events > 99 ? '99+' : String(data.total_events);
            }
            renderGallery();
        } catch (_err) {
            // ignore
        }
    }

    function openGallery() {
        galleryModal.hidden = false;
        loadGallery();
    }

    function closeGallery() {
        galleryModal.hidden = true;
    }

    // --- Lightbox (ráfagas + audio + timelapse) ---
    function stopLightboxPlayback() {
        if (lbPlayTimer) {
            clearInterval(lbPlayTimer);
            lbPlayTimer = null;
        }
        lightboxPlay.textContent = '▶ Reproducir';
    }

    function toggleLightboxPlayback() {
        if (lbPlayTimer) {
            stopLightboxPlayback();
            return;
        }
        if (lbFrames.length <= 1) return;
        lightboxPlay.textContent = '⏸ Pausar';
        const interval = lbMode === 'timelapse' ? 350 : 420;
        lbPlayTimer = setInterval(() => {
            lbIndex = (lbIndex + 1) % lbFrames.length;
            renderLightboxFrame();
        }, interval);
    }

    function renderLightboxFrame() {
        const frame = lbFrames[lbIndex];
        if (!frame) return;
        lightboxImg.src = frame.url;
        lightboxCaption.textContent = `${frame.caption} (${lbIndex + 1}/${lbFrames.length})`;
        lightboxDownload.href = frame.url;
        lightboxDownload.download = `gatovision-${selectedDay}_${frame.name}`;
    }

    function openEventLightbox(ev) {
        stopLightboxPlayback();
        lbMode = 'event';
        lbEvent = ev;
        lbFrames = ev.photos.map((p) => ({
            url: p.url,
            name: p.name,
            caption: `${formatDayLabel(selectedDay)} · ${ev.time} · ${ev.reason}`,
        }));
        lbIndex = 0;

        if (ev.audio_url) {
            lightboxAudio.hidden = false;
            lightboxAudio.src = ev.audio_url;
        } else {
            lightboxAudio.hidden = true;
            lightboxAudio.pause();
            lightboxAudio.removeAttribute('src');
        }

        const multi = lbFrames.length > 1;
        lightboxPrev.hidden = !multi;
        lightboxNext.hidden = !multi;
        lightboxPlay.hidden = !multi;
        lightboxDelete.hidden = false;
        lightboxDelete.textContent = multi ? 'Borrar ráfaga' : 'Borrar';

        renderLightboxFrame();
        lightbox.hidden = false;
        if (multi) {
            toggleLightboxPlayback();
        }
    }

    function openDayTimelapse() {
        const dayObj = currentDayObj();
        if (!dayObj) return;
        stopLightboxPlayback();
        lbMode = 'timelapse';
        lbEvent = null;
        lbFrames = [];
        // Orden cronológico ascendente para el timelapse del día
        const chronological = [...dayObj.events].reverse();
        chronological.forEach((ev) => {
            ev.photos.forEach((p) => {
                lbFrames.push({
                    url: p.url,
                    name: p.name,
                    caption: `Timelapse ${formatDayLabel(selectedDay)} · ${ev.time} · ${ev.reason}`,
                });
            });
        });
        if (!lbFrames.length) return;
        lbIndex = 0;

        lightboxAudio.hidden = true;
        lightboxAudio.pause();
        lightboxAudio.removeAttribute('src');
        lightboxPrev.hidden = false;
        lightboxNext.hidden = false;
        lightboxPlay.hidden = false;
        lightboxDelete.hidden = true;

        renderLightboxFrame();
        lightbox.hidden = false;
        toggleLightboxPlayback();
    }

    function closeLightbox() {
        stopLightboxPlayback();
        lightboxAudio.pause();
        lightboxAudio.removeAttribute('src');
        lightbox.hidden = true;
        lbEvent = null;
        lbFrames = [];
    }

    function stepLightbox(delta) {
        if (!lbFrames.length) return;
        stopLightboxPlayback();
        lbIndex = (lbIndex + delta + lbFrames.length) % lbFrames.length;
        renderLightboxFrame();
    }

    // --- Eventos ---
    btnAudio.addEventListener('click', () => {
        if (audioOn) {
            stopLiveAudio();
        } else {
            startLiveAudio();
        }
    });

    motionToggle.addEventListener('change', async () => {
        const desired = motionToggle.checked;
        motionToggle.disabled = true;
        try {
            const data = await postJson(urls.motion, { enabled: desired });
            if (data && data.motion) {
                updateMotionUI(data.motion);
            }
        } catch (_err) {
            motionToggle.checked = !desired;
        } finally {
            motionToggle.disabled = false;
        }
    });

    btnMotionCheck.addEventListener('click', async () => {
        btnMotionCheck.disabled = true;
        galleryMotionStatus.textContent = 'Analizando imagen y sonido…';
        try {
            const data = await postJson(urls.motionCheck, {});
            if (data && data.motion) {
                updateMotionUI(data.motion);
            }
        } catch (_err) {
            btnMotionCheck.disabled = false;
        }
    });

    btnGallery.addEventListener('click', openGallery);
    btnTimelapse.addEventListener('click', openDayTimelapse);
    galleryModal.querySelectorAll('[data-close-gallery]').forEach((el) => {
        el.addEventListener('click', closeGallery);
    });

    btnDeleteDay.addEventListener('click', async () => {
        if (!selectedDay) return;
        if (!window.confirm(`¿Borrar todas las capturas del ${formatDayLabel(selectedDay)} (${selectedDay})?`)) return;
        try {
            await postJson(urls.galleryDelete, { day: selectedDay });
            selectedDay = '';
            await loadGallery();
        } catch (_err) {
            // ignore
        }
    });

    lightbox.querySelectorAll('[data-close-lightbox]').forEach((el) => {
        el.addEventListener('click', closeLightbox);
    });
    lightboxPrev.addEventListener('click', () => stepLightbox(-1));
    lightboxNext.addEventListener('click', () => stepLightbox(1));
    lightboxPlay.addEventListener('click', toggleLightboxPlayback);

    lightboxDelete.addEventListener('click', async () => {
        if (!lbEvent) return;
        try {
            await postJson(urls.galleryDelete, { day: selectedDay, event: lbEvent.id });
            closeLightbox();
            await loadGallery();
        } catch (_err) {
            // ignore
        }
    });

    document.addEventListener('keydown', (ev) => {
        if (!lightbox.hidden) {
            if (ev.key === 'Escape') closeLightbox();
            else if (ev.key === 'ArrowLeft') stepLightbox(-1);
            else if (ev.key === 'ArrowRight') stepLightbox(1);
            else if (ev.key === ' ') {
                ev.preventDefault();
                toggleLightboxPlayback();
            }
        } else if (!galleryModal.hidden && ev.key === 'Escape') {
            closeGallery();
        }
    });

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
                if (data.motion) updateMotionUI(data.motion);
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
            a.download = `gatovision-${stamp}.jpg`;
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
        loadGallery();
    }
})();
