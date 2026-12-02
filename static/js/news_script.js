(() => {
    'use strict';

    /* ---------------------------------------------------------------------
     *  Constantes y estado global ligero
     * ------------------------------------------------------------------ */
    const SELECTORS = {
        grid: '.news-grid',
        total: '.total',
        counter: '.header-counter',
        notification: '#new-news-notification',
        notificationCount: '#new-news-count',
        notifCloseBtn: '#close-notification-btn',
        updateFeedBtn: '#updateFeedBtn',
        undoBtn: '#undoBtn',
        orderBtn: '#orderBtn',
        actionsMenu: '#newsActionsMenu',
        actionsToggle: '#newsActionsToggle',
    };

    // Los errores permanecen visibles hasta que el usuario los cierre.
    const showFeedback = (message) => {
        const feedback = document.getElementById('news-feedback');
        if (!feedback) return;
        feedback.hidden = false;
        document.getElementById('news-feedback-message').textContent = message;
    };
    document.getElementById('news-feedback-close')?.addEventListener('click', () => {
        document.getElementById('news-feedback').hidden = true;
    });
    const grid = document.querySelector('.news-grid');
    const emptyState = document.getElementById('news-empty');
    if (grid && emptyState) {
        const syncEmptyState = () => {
            emptyState.hidden = !!grid.querySelector('.news-card-container');
        };
        new MutationObserver(syncEmptyState).observe(grid, {childList: true});
        syncEmptyState();
    }

    const MAX_NEWS = 25;
    const NOTIF_DURATION = 10_000;         // 10 s
    const DELETE_ANIMATION_MS = {
        mobile: 320,
        desktop: 460,
    };

    const $ = (sel, ctx = document) => ctx.querySelector(sel);
    const $$ = (sel, ctx = document) => Array.from(ctx.querySelectorAll(sel));
    const CardUi = window.NewsCards;
    const isMobile = CardUi?.isMobile || (() => window.innerWidth <= 767);
    
    const DOM = Object.fromEntries(Object.entries(SELECTORS).map(([k, v]) => [k, $(v)]));
    const ACTION_BUTTON_SELECTOR = '.news-actions-list button';
    const setActionMenuOpen = (isOpen) => {
        if (!DOM.actionsMenu || !DOM.actionsToggle) return;
        DOM.actionsMenu.classList.toggle('is-open', isOpen);
        DOM.actionsToggle.setAttribute('aria-expanded', String(isOpen));
        DOM.actionsToggle.setAttribute('aria-label', isOpen ? 'Ocultar acciones' : 'Mostrar acciones');
        DOM.actionsToggle.title = isOpen ? 'Ocultar acciones' : 'Mostrar acciones';
        $$(ACTION_BUTTON_SELECTOR, DOM.actionsMenu).forEach(button => {
            button.tabIndex = isOpen ? 0 : -1;
        });
    };
    const INITIAL_CURSOR = (() => {
        try {
            const raw = $('#initial-news-cursor')?.textContent;
            return raw ? JSON.parse(raw) : null;
        } catch (_) {
            return null;
        }
    })();
    const VIEW_MODE = (() => {
        try {
            const raw = $('#news-view-mode')?.textContent;
            if (!raw) return {saved_only: false};
            const parsed = JSON.parse(raw);
            return {saved_only: !!parsed.saved_only};
        } catch (_) {
            return {saved_only: false};
        }
    })();

    const STATE = {
        notifTimer: null,
        notifStart: 0,
        notifRemaining: 0,
        pageVisible: true,
        pendingNews: [],
        totalPending: 0,
        userInteracted: false,
        lastChecked: new Date().toISOString(),
        latestNewsCursor: INITIAL_CURSOR,
        deleteStack: [],
        order: new URLSearchParams(location.search).get('order') || 'desc',
        currentPage: parseInt(new URLSearchParams(location.search).get('page') || '1', 10),
        deletingNews: new Set(), // IDs de noticias siendo eliminadas
        savingNews: new Set(), // IDs de noticias siendo guardadas/desguardadas
        restoringNews: false,
        syncingFromDb: false, // evita refrescos simultaneos al recuperar foco/conexion
        lastDbSyncAt: 0, // timestamp del ultimo sync fuerte con DB
        newsPollTimer: null, // intervalo de sondeo de noticias nuevas
        checkController: null,
        syncController: null,
        lifecycleSyncTimer: null,
        locallyDeletedIds: new Set(), // IDs borrados localmente para evitar reinserciones desde cache cliente
        cancelledDeletes: new Set(), // IDs cuyo borrado fue revertido antes de completar el flujo local
        mutationVersion: 0, // invalida respuestas viejas del feed tras mutaciones locales
        deferredSyncTimer: null,
        lastPointer: null,
        activeHoverCardId: null,
    };

    /* ---------------------------------------------------------------------
     *  Utilidades genéricas
     * ------------------------------------------------------------------ */
    // Trazas de depuración: solo con ?debug en la URL. En producción ensuciaban
    // la consola de cualquier visitante.
    const DEBUG = new URLSearchParams(location.search).has('debug');
    const log = DEBUG ? (...args) => console.log('[news]', ...args) : () => {};
    const err = (...args) => console.error('[news]', ...args);
    const SHARE_ICON_HTML = '<svg class="share-icon" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 483 483" aria-hidden="true"><path fill="currentColor" d="M395.72,0c-48.204,0-87.281,39.078-87.281,87.281c0,2.036,0.164,4.03,0.309,6.029l-161.233,75.674 c-15.668-14.971-36.852-24.215-60.231-24.215c-48.204,0.001-87.282,39.079-87.282,87.282c0,48.204,39.078,87.281,87.281,87.281 c15.206,0,29.501-3.907,41.948-10.741l69.789,58.806c-3.056,8.896-4.789,18.396-4.789,28.322c0,48.204,39.078,87.281,87.281,87.281 c48.205,0,87.281-39.078,87.281-87.281s-39.077-87.281-87.281-87.281c-15.205,0-29.5,3.908-41.949,10.74l-69.788-58.805 c3.057-8.891,4.789-18.396,4.789-28.322c0-2.035-0.164-4.024-0.308-6.029l161.232-75.674c15.668,14.971,36.852,24.215,60.23,24.215 c48.203,0,87.281-39.078,87.281-87.281C482.999,39.079,443.923,0,395.72,0z"/></svg>';
    const SHARE_CHECK_HTML = '<svg class="share-icon" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M20.285 6.709a1 1 0 0 1 .006 1.414l-9.3 9.4a1 1 0 0 1-1.421.005L3.71 11.72a1 1 0 1 1 1.414-1.414l5.146 5.146 8.593-8.68a1 1 0 0 1 1.422-.063z"/></svg>';
    // El dibujo vive en el sprite de la pagina (templates/news_icons.html),
    // el mismo que usa la tarjeta. Aqui solo se cambia a cual se apunta.
    const bookmarkIconHtml = (id) =>
        `<svg class="news-icon" aria-hidden="true"><use href="#${id}"></use></svg>`;

    const getCookie = (name) => {
        const value = document.cookie
            .split(';')
            .map(c => c.trim())
            .find(c => c.startsWith(`${name}=`));
        return value ? decodeURIComponent(value.split('=')[1]) : null;
    };

    /** Envuelve fetch y parsea JSON con control de errores */
    const fetchJson = (url, options = {}) => fetch(url, options)
        .then(r => r.ok ? r.json() : Promise.reject(new Error(r.statusText)));

    const setButtonBusy = (button, busy, {loadingClass = 'loading'} = {}) => {
        if (!button) return;
        button.disabled = busy;
        button.classList.toggle(loadingClass, busy);
        button.setAttribute('aria-busy', busy ? 'true' : 'false');
    };

    const flashButtonTitle = (button, message, duration = 1400) => {
        if (!button) return;
        const previous = button.title;
        button.title = message;
        button.classList.add('pulse');
        setTimeout(() => {
            button.title = previous;
            button.classList.remove('pulse');
        }, duration);
    };

    /** Devuelve posiciones (DOMRect) de cada contenedor de tarjeta */
    const capturePositions = () => CardUi.capturePositions(DOM.grid || document);

    /** Animación FLIP (First‑Last Invert Play) para re‑posicionamiento */
    const animateReposition = (oldPos, excludedIds = []) => {
        CardUi.animateReposition(oldPos, {
            excludedIds,
            onSettled: refreshHoverUnderPointer,
            allowMobile: true,
            viewportOnly: isMobile(),
        });
    };

    const createDeleteClone = (container) => {
        const rect = container.getBoundingClientRect();
        const clone = container.cloneNode(true);
        clone.id = '';
        clone.removeAttribute('data-news-id');
        clone.classList.add('collapsing');
        clone.style.position = 'fixed';
        clone.style.left = `${rect.left}px`;
        clone.style.top = `${rect.top}px`;
        clone.style.width = `${rect.width}px`;
        clone.style.height = `${rect.height}px`;
        clone.style.margin = '0';
        clone.style.pointerEvents = 'none';
        clone.style.zIndex = '1000';
        clone.style.transformOrigin = 'center center';
        clone.style.willChange = 'transform, opacity';
        const duration = isMobile() ? 300 : 440;
        clone.style.transition = `opacity ${isMobile() ? 200 : 340}ms ease, transform ${duration}ms cubic-bezier(0.22, 0.61, 0.36, 1)`;
        document.body.appendChild(clone);

        requestAnimationFrame(() => {
            clone.style.opacity = '0';
            clone.style.transform = 'scale(0.86)';
        });

        return clone;
    };

    const startGpuDelete = (container, oldPositions, excludedId) => {
        const clone = createDeleteClone(container);
        container.remove();
        if (oldPositions) animateReposition(oldPositions, [excludedId]);
        enforceCardLimit();
        refreshHoverUnderPointer();
        return clone;
    };

    /** Pequeña animación de fade/scale */
    const animateScaleOpacity = (el, {
        fromScale = 0.9,
        toScale = 1,
        duration = 400,
        prepared = false,
        onSettled = null,
    } = {}) => {
        if (!prepared) {
            el.style.opacity = '0';
            el.style.transform = `scale(${fromScale})`;
            el.style.transition = 'none';
            void el.offsetWidth; // re‑flow
        }
        requestAnimationFrame(() => {
            let settled = false;
            const finish = () => {
                if (settled) return;
                settled = true;
                el.style.transition = el.style.opacity = el.style.transform = '';
                el.style.willChange = '';
                el.classList.remove('is-inserting');
                el.removeEventListener('transitionend', onTransitionEnd);
                if (typeof onSettled === 'function') onSettled();
            };
            const onTransitionEnd = (event) => {
                if (event.target === el &&
                    (event.propertyName === 'transform' || event.propertyName === 'opacity')) finish();
            };
            el.style.willChange = 'transform, opacity';
            el.style.transition = `opacity ${duration}ms ease, transform ${duration}ms cubic-bezier(0.25,0.1,0.25,1)`;
            el.style.opacity = '1';
            el.style.transform = `scale(${toScale})`;
            el.addEventListener('transitionend', onTransitionEnd);
            setTimeout(finish, duration + 80);
        });
    };

    const normalizeText = (value) => (value || '').replace(/\s+/g, ' ').trim();
    const normalizeId = (value) => String(value ?? '').trim();
    const parseCreatedCursor = (cursor) => {
        if (!cursor) return null;
        const [createdAt, id] = String(cursor).split('|');
        const createdTime = Date.parse(createdAt);
        const numericId = Number(id);
        if (!Number.isFinite(createdTime) || !Number.isFinite(numericId)) return null;
        return {createdTime, id: numericId};
    };
    const isNewerCreatedCursor = (candidate, current) => {
        const next = parseCreatedCursor(candidate);
        if (!next) return false;
        const prev = parseCreatedCursor(current);
        if (!prev) return true;
        return next.createdTime > prev.createdTime ||
            (next.createdTime === prev.createdTime && next.id > prev.id);
    };
    const setLatestNewsCursor = (candidate) => {
        if (isNewerCreatedCursor(candidate, STATE.latestNewsCursor)) {
            STATE.latestNewsCursor = candidate;
        }
    };
    const isLocallyDeleted = (newsId) => STATE.locallyDeletedIds.has(normalizeId(newsId));
    const extractPayloadId = (item) => {
        if (!item) return '';
        return item.id != null ? normalizeId(item.id) : '';
    };
    const shouldSkipServerCard = (newsId) => {
        const normalizedId = normalizeId(newsId);
        return !!normalizedId && (STATE.deletingNews.has(normalizedId) || isLocallyDeleted(normalizedId));
    };
    const hasActiveUiMutation = () => STATE.deletingNews.size > 0 || STATE.savingNews.size > 0 || STATE.restoringNews;
    const pruneNewsFromClientCaches = (newsId) => {
        const targetId = normalizeId(newsId);
        if (!targetId) return;
        STATE.pendingNews = STATE.pendingNews.filter(item => normalizeId(item?.id) !== targetId);
    };
    const abortBackgroundReads = () => {
        if (STATE.syncController) STATE.syncController.abort();
        if (STATE.checkController) STATE.checkController.abort();
    };
    const beginUiMutation = () => {
        STATE.mutationVersion += 1;
        abortBackgroundReads();
        return STATE.mutationVersion;
    };
    const isStaleUiRead = (version) => version !== STATE.mutationVersion;
    const scheduleSilentSync = (reason, {delay = 900} = {}) => {
        if (STATE.deferredSyncTimer) {
            clearTimeout(STATE.deferredSyncTimer);
            STATE.deferredSyncTimer = null;
        }
        const scheduledVersion = STATE.mutationVersion;
        STATE.deferredSyncTimer = setTimeout(() => {
            STATE.deferredSyncTimer = null;
            if (isStaleUiRead(scheduledVersion)) return;
            refreshCurrentPageFromDb(reason, {animation: 'silent'});
        }, delay);
    };

    const resetCardFlipState = (container) => CardUi.resetFlipState(container);
    const resetGridFlipState = () => $$('.news-card-container', DOM.grid)
        .forEach(container => resetCardFlipState(container));

    const buildShareCardData = (container) => {
        const front = container?.querySelector('.card-front');
        const back = container?.querySelector('.card-back');
        const header = normalizeText(front?.querySelector('.meta-info')?.textContent) || 'Noticia';
        const title = normalizeText(front?.querySelector('.news-title')?.textContent) || 'Sin titulo';
        const summary = normalizeText(back?.querySelector('.news-description')?.textContent) || 'Sin resumen disponible';
        const imageEl = front?.querySelector('.news-image');
        // El original del medio y no la versión de Cloudflare: el proxy lo
        // pide sin cabecera Accept y recibiría el mismo JPEG dando un rodeo.
        const imageUrl = imageEl?.dataset.originalSrc || imageEl?.currentSrc || imageEl?.src || '';
        const link = container?.querySelector('.source-link')?.href || window.location.href;
        return { header, title, summary, imageUrl, link };
    };

    const buildShareText = ({ header, title, summary, link }) => (
        [title, summary, header, link].filter(Boolean).join('\n\n')
    );

    const wrapText = (ctx, text, maxWidth, maxLines = Infinity) => {
        const limit = Number.isFinite(maxLines) ? maxLines : Infinity;
        const words = (text || '').split(/\s+/).filter(Boolean);
        const lines = [];
        let current = '';

        const pushLine = (line) => {
            if (lines.length >= limit) return false;
            lines.push(line);
            return lines.length < limit;
        };

        const pushLongWord = (word) => {
            let chunk = '';
            for (const char of word) {
                const candidate = `${chunk}${char}`;
                if (ctx.measureText(candidate).width <= maxWidth || !chunk) {
                    chunk = candidate;
                    continue;
                }
                if (!pushLine(chunk)) return false;
                chunk = char;
            }
            current = chunk;
            return true;
        };

        for (const word of words) {
            const candidate = current ? `${current} ${word}` : word;
            if (ctx.measureText(candidate).width <= maxWidth) {
                current = candidate;
                continue;
            }
            if (current && !pushLine(current)) break;
            current = word;
            if (ctx.measureText(current).width > maxWidth && !pushLongWord(current)) break;
        }
        if (current && lines.length < limit) lines.push(current);

        if (Number.isFinite(limit) && lines.length === limit) {
            const last = lines[limit - 1];
            if (ctx.measureText(last).width > maxWidth) {
                let trimmed = last;
                while (trimmed.length > 1 && ctx.measureText(`${trimmed}...`).width > maxWidth) {
                    trimmed = trimmed.slice(0, -1);
                }
                lines[limit - 1] = `${trimmed}...`;
            } else if (words.join(' ') !== lines.join(' ')) {
                let trimmed = last;
                while (trimmed.length > 1 && ctx.measureText(`${trimmed}...`).width > maxWidth) {
                    trimmed = trimmed.slice(0, -1);
                }
                lines[limit - 1] = `${trimmed}...`;
            }
        }
        return lines;
    };

    const roundRect = (ctx, x, y, width, height, radius) => {
        const r = Math.min(radius, width / 2, height / 2);
        ctx.beginPath();
        ctx.moveTo(x + r, y);
        ctx.lineTo(x + width - r, y);
        ctx.quadraticCurveTo(x + width, y, x + width, y + r);
        ctx.lineTo(x + width, y + height - r);
        ctx.quadraticCurveTo(x + width, y + height, x + width - r, y + height);
        ctx.lineTo(x + r, y + height);
        ctx.quadraticCurveTo(x, y + height, x, y + height - r);
        ctx.lineTo(x, y + r);
        ctx.quadraticCurveTo(x, y, x + r, y);
        ctx.closePath();
    };

    const loadImage = (url) => new Promise((resolve, reject) => {
        if (!url) return reject(new Error('Sin imagen'));
        const img = new Image();
        img.onload = () => resolve(img);
        img.onerror = () => reject(new Error('No se pudo cargar imagen'));
        img.src = url;
    });

    const applyAdaptiveTitleSize = (scope = document) => {
        CardUi.fitCardText?.(scope);
    };

    // Recorta a la caja: con `cover` la imagen sobresale por arriba y por abajo,
    // y lo que asomara bajo el fundido se veria como una franja suelta.
    const drawImageCover = (ctx, img, x, y, w, h) => {
        const scale = Math.max(w / img.width, h / img.height);
        const drawW = img.width * scale;
        const drawH = img.height * scale;
        ctx.save();
        ctx.beginPath();
        ctx.rect(x, y, w, h);
        ctx.clip();
        ctx.drawImage(img, x + (w - drawW) / 2, y + (h - drawH) / 2, drawW, drawH);
        ctx.restore();
    };

    // La tarjeta a compartir copia el frente del feed: la imagen arriba a todo
    // el ancho, fundida con el fondo, y el titular encima de su parte baja. La
    // altura sale del texto; con un minimo fijo, un resumen corto dejaba media
    // tarjeta en negro.
    const SHARE_CARD = {
        width: 844,
        padding: 54,
        radius: 28,
        imageH: 560,
        // Imagen limpia que queda siempre por encima del titular, aunque sea largo.
        minImageVisible: 260,
        fadeH: 200,
        background: 'rgb(8, 13, 24)',
        header: {font: '600 22px Arial, sans-serif', lineHeight: 30, gap: 12, color: '#93c5fd'},
        title: {font: 'bold 48px Arial, sans-serif', lineHeight: 58, maxLines: 5, color: '#f2f5fb'},
        summary: {font: '400 34px Arial, sans-serif', lineHeight: 48, gap: 28, maxLines: 12, color: 'rgba(227, 233, 245, 0.86)'},
        bottomGap: 30,
        footer: {height: 70, font: '600 22px Arial, sans-serif', text: 'johanfer.com/noticias'},
    };

    const createShareCardBlob = async ({ header, title, summary, imageUrl }) => {
        const S = SHARE_CARD;
        const width = S.width;
        const pad = S.padding;
        const textW = width - (pad * 2);
        const canvas = document.createElement('canvas');
        canvas.width = width;
        canvas.height = 1;
        let ctx = canvas.getContext('2d');

        ctx.font = S.header.font;
        const headerLines = wrapText(ctx, header, textW);
        ctx.font = S.title.font;
        const titleLines = wrapText(ctx, title, textW, S.title.maxLines);
        ctx.font = S.summary.font;
        const summaryLines = wrapText(ctx, summary, textW, S.summary.maxLines);

        const titleBlockH = (headerLines.length * S.header.lineHeight)
            + S.header.gap
            + (titleLines.length * S.title.lineHeight);
        const textTop = Math.max(S.minImageVisible, S.imageH - titleBlockH);
        const summaryTop = textTop + titleBlockH + S.summary.gap;
        const height = Math.ceil(summaryTop
            + (summaryLines.length * S.summary.lineHeight)
            + S.bottomGap
            + S.footer.height);
        const imageH = Math.min(S.imageH, height);

        canvas.height = height;
        ctx = canvas.getContext('2d');
        ctx.fillStyle = S.background;
        ctx.fillRect(0, 0, width, height);

        try {
            const img = await loadImage(imageUrl
                ? `/noticias/image-proxy/?url=${encodeURIComponent(imageUrl)}`
                : '');
            drawImageCover(ctx, img, 0, 0, width, imageH);
        } catch (_) {
            const ph = ctx.createLinearGradient(0, 0, 0, imageH);
            ph.addColorStop(0, '#334155');
            ph.addColorStop(1, '#1e293b');
            ctx.fillStyle = ph;
            ctx.fillRect(0, 0, width, imageH);
        }

        // El fundido del feed: transparente, 0,8 donde empieza el texto y
        // opaco al pie de la imagen, que es donde arranca el resumen.
        const fadeStart = Math.max(0, textTop - S.fadeH);
        const fade = ctx.createLinearGradient(0, fadeStart, 0, imageH);
        fade.addColorStop(0, 'rgba(8, 13, 24, 0)');
        fade.addColorStop(Math.min(1, (textTop - fadeStart) / Math.max(1, imageH - fadeStart)), 'rgba(8, 13, 24, 0.8)');
        fade.addColorStop(1, S.background);
        ctx.fillStyle = fade;
        ctx.fillRect(0, fadeStart, width, imageH - fadeStart + 1);

        ctx.textBaseline = 'top';
        ctx.textAlign = 'left';
        let y = textTop;
        ctx.save();
        ctx.shadowColor = 'rgba(0, 0, 0, 0.75)';
        ctx.shadowBlur = 4;
        ctx.shadowOffsetY = 1;
        ctx.fillStyle = S.header.color;
        ctx.font = S.header.font;
        headerLines.forEach(line => {
            ctx.fillText(line, pad, y);
            y += S.header.lineHeight;
        });
        y += S.header.gap;
        ctx.shadowColor = 'rgba(0, 0, 0, 0.6)';
        ctx.shadowBlur = 14;
        ctx.shadowOffsetY = 4;
        ctx.fillStyle = S.title.color;
        ctx.font = S.title.font;
        titleLines.forEach(line => {
            ctx.fillText(line, pad, y);
            y += S.title.lineHeight;
        });
        ctx.restore();

        y = summaryTop;
        ctx.fillStyle = S.summary.color;
        ctx.font = S.summary.font;
        summaryLines.forEach(line => {
            ctx.fillText(line, pad, y);
            y += S.summary.lineHeight;
        });

        const footerY = height - S.footer.height;
        ctx.fillStyle = 'rgba(143, 180, 232, 0.18)';
        ctx.fillRect(pad, footerY, textW, 2);
        ctx.fillStyle = 'rgba(227, 233, 245, 0.5)';
        ctx.font = S.footer.font;
        ctx.fillText(S.footer.text, pad, footerY + 22);

        // Mascara final para exportar PNG con esquinas redondeadas reales
        ctx.save();
        ctx.globalCompositeOperation = 'destination-in';
        roundRect(ctx, 0, 0, width, height, S.radius);
        ctx.fillStyle = '#000';
        ctx.fill();
        ctx.restore();

        return new Promise((resolve, reject) => {
            canvas.toBlob((blob) => {
                if (!blob) return reject(new Error('No se pudo generar imagen'));
                resolve(blob);
            }, 'image/png');
        });
    };

    const copyImageToClipboard = async (blob) => {
        if (!navigator.clipboard?.write || typeof ClipboardItem === 'undefined') {
            throw new Error('El navegador no soporta copiar imagen al portapapeles');
        }
        await navigator.clipboard.write([new ClipboardItem({ 'image/png': blob })]);
    };

    const copyTextToClipboard = async (shareData) => {
        if (!navigator.clipboard?.writeText) {
            throw new Error('El navegador no soporta copiar texto al portapapeles');
        }
        await navigator.clipboard.writeText(buildShareText(shareData));
    };

    const tryNativeShare = async (blob, shareData) => {
        if (!navigator.share) return false;

        const textPayload = {
            title: shareData.title,
            text: buildShareText(shareData),
            url: shareData.link,
        };

        if (typeof File === 'undefined') {
            await navigator.share(textPayload);
            return true;
        }

        const file = new File([blob], 'noticia.png', {type: 'image/png'});
        const filePayload = {
            title: shareData.title,
            text: shareData.summary || shareData.header,
            url: shareData.link,
            files: [file],
        };

        if (!navigator.canShare || navigator.canShare({files: [file]})) {
            await navigator.share(filePayload);
            return true;
        }

        await navigator.share(textPayload);
        return true;
    };

    const showShareSuccess = (actionButton) => {
        if (!actionButton) return;
        const previousHTML = actionButton.innerHTML;
        actionButton.innerHTML = SHARE_CHECK_HTML;
        actionButton.classList.add('copied');
        flashButtonTitle(actionButton, 'Compartida');
        setTimeout(() => {
            actionButton.innerHTML = previousHTML || SHARE_ICON_HTML;
            actionButton.classList.remove('copied');
        }, 1100);
    };

    const shareNewsCard = async (container, id, actionButton) => {
        const shareData = buildShareCardData(container);
        setButtonBusy(actionButton, true);
        try {
            const imageBlob = await createShareCardBlob(shareData);
            if (isMobile()) {
                try {
                    if (await tryNativeShare(imageBlob, shareData)) {
                        showShareSuccess(actionButton);
                        return;
                    }
                } catch (shareError) {
                    if (shareError?.name === 'AbortError') return;
                    err(`No se pudo abrir compartir nativo para noticia ${id}:`, shareError);
                }
            }

            try {
                await copyImageToClipboard(imageBlob);
            } catch (clipboardError) {
                err(`No se pudo copiar imagen de noticia ${id}:`, clipboardError);
                await copyTextToClipboard(shareData);
            }
            showShareSuccess(actionButton);
        } catch (e) {
            err(`No se pudo compartir la noticia ${id}:`, e);
            showFeedback('No se pudo compartir la noticia en este navegador.');
        } finally {
            setButtonBusy(actionButton, false);
        }
    };

    const isSavedView = () => !!VIEW_MODE.saved_only;
    const getSavedIconHtml = (isSaved) => bookmarkIconHtml(isSaved ? 'ic-bookmark-saved' : 'ic-bookmark');
    const updateSaveButtonVisual = (button, isSaved) => {
        if (!button) return;
        button.classList.toggle('is-saved', !!isSaved);
        button.dataset.saved = isSaved ? 'true' : 'false';
        button.innerHTML = getSavedIconHtml(!!isSaved);
        button.title = isSaved ? 'Guardada' : 'Guardar';
        button.setAttribute('aria-label', isSaved ? 'Guardada' : 'Guardar');
    };

    /** Sella en el dataset lo que el JS necesita leer sin volver al servidor */
    const applyCardDataset = (card, data = null) => {
        if (!card) return;
        const resolvedId = normalizeId(data?.id || card.dataset.newsId || card.id.replace('news-', ''));
        if (resolvedId) {
            card.id = `news-${resolvedId}`;
            card.dataset.newsId = resolvedId;
        }

        const publishedAt = data?.published_at ?? card.dataset.publishedAt ?? '';
        const createdAt = data?.created_at ?? card.dataset.createdAt ?? '';

        if (publishedAt) card.dataset.publishedAt = publishedAt;
        else delete card.dataset.publishedAt;

        if (createdAt) card.dataset.createdAt = createdAt;
        else delete card.dataset.createdAt;
    };

    // El marcado lo pinta el servidor con news_card.html, la misma plantilla
    // que usa la carga inicial. Antes se reconstruia aqui y las dos copias
    // habian empezado a divergir.
    const createCardFromPayload = (item) => {
        const html = item?.html;
        if (!html) return {card: null};
        const temp = document.createElement('div');
        temp.innerHTML = html.trim();
        const card = temp.firstElementChild;
        applyCardDataset(card, item);
        return {card};
    };

    const refreshExistingCardFromPayload = (card, item) => {
        if (!card) return null;
        const { card: freshCard } = createCardFromPayload(item);
        if (!freshCard) return card;

        const cardId = card.dataset.newsId || card.id.replace('news-', '');
        const pointer = STATE.lastPointer;
        const shouldPreserveHoverState = pointer &&
            pointer.pointerType !== 'touch' &&
            !isMobile() &&
            STATE.activeHoverCardId === normalizeId(cardId);
        const currentInnerCard = card.querySelector('.news-card');
        const visualState = shouldPreserveHoverState && currentInnerCard ? {
            flipped: currentInnerCard.classList.contains('is-flipped'),
            imageHover: currentInnerCard.classList.contains('image-hover'),
            deleteHover: currentInnerCard.classList.contains('delete-hover'),
            hoverMode: currentInnerCard.dataset.hoverMode || '',
            pointerDeleteHover: card.classList.contains('pointer-delete-hover'),
        } : null;

        card.className = freshCard.className;
        card.id = freshCard.id;
        card.innerHTML = freshCard.innerHTML;
        card.removeAttribute('style');
        card.classList.remove('collapsing');
        applyCardDataset(card, item);

        if (visualState) {
            const freshInnerCard = card.querySelector('.news-card');
            if (freshInnerCard) {
                freshInnerCard.classList.toggle('is-flipped', visualState.flipped);
                freshInnerCard.classList.toggle('image-hover', visualState.imageHover);
                freshInnerCard.classList.toggle('delete-hover', visualState.deleteHover);
                if (visualState.hoverMode) freshInnerCard.dataset.hoverMode = visualState.hoverMode;
                freshInnerCard.dataset.flipLocked = 'false';
            }
            card.classList.toggle('pointer-delete-hover', visualState.pointerDeleteHover);
        }
        return card;
    };
    const appendReplacementCardFromPayload = (item) => {
        if (!item || !DOM.grid) return null;
        const payloadId = extractPayloadId(item);
        if (!payloadId || shouldSkipServerCard(payloadId) || $(`#news-${payloadId}`, DOM.grid)) return null;

        const { card } = createCardFromPayload(item);
        if (!card) return null;

        configureNewCard(card, payloadId);
        prepareCardInsertion(card);
        DOM.grid.appendChild(card);
        applyAdaptiveTitleSize(card);
        animateCardInsertion(card);
        pruneNewsFromClientCaches(payloadId);
        enforceCardLimit();
        refreshHoverUnderPointer();
        return card;
    };

    /** Asegura que no haya más de MAX_NEWS tarjetas visibles eliminando las más antiguas */
    const enforceCardLimit = () => {
        const cards = $$('.news-card-container', DOM.grid);
        if (cards.length <= MAX_NEWS) return; // Si no se excede, no hacer nada

        // Seleccionar las tarjetas sobrantes desde el índice MAX_NEWS (las más antiguas)
        const excessCards = cards.slice(MAX_NEWS);
        excessCards.forEach(card => {
            const cardId = card.id.replace('news-', '');
            card.remove();
            log(`Enforce limit: Removed excess card ${cardId}`);
        });
    };

    /* ---------------------------------------------------------------------
     *  Notificación de nuevas noticias
     * ------------------------------------------------------------------ */
    const showNotification = (count) => {
        if (!STATE.userInteracted && DOM.notification.classList.contains('show')) {
            STATE.totalPending += count;
        } else {
            STATE.totalPending = count;
        }
        DOM.notificationCount.textContent = `${STATE.totalPending} nuevas noticias añadidas`;
        DOM.notification.classList.remove('hiding');
        DOM.notification.classList.add('show');

        clearTimeout(STATE.notifTimer);
        if (STATE.pageVisible) {
            STATE.notifStart = Date.now();
            STATE.notifRemaining = NOTIF_DURATION;
            STATE.notifTimer = setTimeout(hideNotification, NOTIF_DURATION);
        } else {
            STATE.notifRemaining = NOTIF_DURATION;
        }
    };

    const hideNotification = () => {
        DOM.notification.classList.add('hiding');
        setTimeout(() => DOM.notification.classList.remove('show', 'hiding'), 500);
        clearTimeout(STATE.notifTimer);
        STATE.notifRemaining = STATE.totalPending = 0;
        STATE.userInteracted = false;
    };

    const getCurrentCardIds = () => $$('.news-card-container', DOM.grid)
        .map(card => normalizeId(card.dataset.newsId || card.id.replace('news-', '')));

    const parseTimestamp = (value) => {
        const parsed = Date.parse(value || '');
        return Number.isNaN(parsed) ? null : parsed;
    };

    // Fecha de publicación más vieja visible en la página actual. Si una
    // noticia nueva llega con fecha anterior (backlog de una fuente), no va a
    // aparecer en esta página y no debe anunciarse en el banner.
    const getVisiblePageOldestPublished = () => {
        if (STATE.order === 'asc') return null;
        const cards = $$('.news-card-container', DOM.grid);
        if (cards.length < MAX_NEWS) return null; // página sin llenar: todo entra
        const stamps = cards
            .map(card => parseTimestamp(card.dataset.publishedAt))
            .filter(stamp => stamp !== null);
        return stamps.length ? Math.min(...stamps) : null;
    };

    const sameCardSequence = (left, right) => (
        left.length === right.length && left.every((id, index) => id === right[index])
    );

    const applyPageMetadata = (data) => {
        updateCounters(data.total_news, data.total_pages);
        updatePagination(data.total_pages);
    };

    // Tope de espera a las imagenes de las tarjetas nuevas antes de mostrarlas.
    // Medido con el feed real, casi todas llegan en menos de un segundo porque
    // la ingesta ya las dejo calientes en Cloudflare; el tope es para la que
    // no llega, que entonces entra como antes, con la imagen despues.
    const NEW_CARD_IMAGE_WAIT = 2500;

    // Imagenes de las tarjetas que aun NO estan en la rejilla. Las que ya
    // estan se reutilizan con su imagen puesta, asi que no hay nada que
    // esperar por ellas. El marcado se lee en un <template>, que es inerte:
    // con un <div> el navegador podria empezar a pedir las imagenes por su
    // cuenta y la espera no serviria de nada.
    const preloadNewCardImages = (data) => {
        if (!CardUi.preloadImages || !DOM.grid) return Promise.resolve(null);
        const current = new Set(getCurrentCardIds());
        const specs = [];
        (data?.cards || []).forEach(item => {
            const id = normalizeId(extractPayloadId(item));
            if (!id || current.has(id) || shouldSkipServerCard(extractPayloadId(item)) || !item.html) return;
            const template = document.createElement('template');
            template.innerHTML = item.html;
            const image = template.content.querySelector('.news-image');
            const src = image?.getAttribute('src');
            if (!src) return;
            specs.push({key: id, src, originalSrc: image.dataset.originalSrc || ''});
        });
        if (!specs.length) return Promise.resolve(null);
        return CardUi.preloadImages(specs, {timeout: NEW_CARD_IMAGE_WAIT});
    };

    const renderPageFromServerData = (data, {animateMerge = false, animation = null, preloaded = null} = {}) => {
        if (!data || data.status !== 'success') return;
        const visibleCards = (data.cards || []).filter(item => !shouldSkipServerCard(extractPayloadId(item)));
        let renderAnimation = animation || (animateMerge ? 'merge' : 'none');
        const serverIds = visibleCards.map(item => normalizeId(extractPayloadId(item)));
        if (renderAnimation === 'silent') {
            if (sameCardSequence(getCurrentCardIds(), serverIds)) {
                applyPageMetadata(data);
                enforceCardLimit();
                return;
            }
            renderAnimation = 'merge';
        }
        const shouldReuseExisting = renderAnimation !== 'none' && !!DOM.grid;
        const shouldAnimateReposition = renderAnimation === 'merge';
        const shouldAnimateInsertions = renderAnimation === 'merge' || renderAnimation === 'insert-only';
        const oldPositions = shouldAnimateReposition && !isMobile() ? capturePositions() : null;
        const existingCards = shouldReuseExisting
            ? new Map($$('.news-card-container', DOM.grid).map(el => [el.dataset.newsId || el.id.replace('news-', ''), el]))
            : new Map();
        const insertedCards = [];
        const frag = document.createDocumentFragment();

        visibleCards.forEach(item => {
            const payloadId = extractPayloadId(item);
            let card = null;

            if (shouldReuseExisting && payloadId && existingCards.has(payloadId)) {
                card = refreshExistingCardFromPayload(existingCards.get(payloadId), item);
                existingCards.delete(payloadId);
            } else {
                const created = createCardFromPayload(item);
                card = created.card;
                if (!card) return;
                CardUi.usePreloadedImage?.(card, preloaded?.get(normalizeId(payloadId)));
                if (shouldAnimateInsertions) {
                    prepareCardInsertion(card);
                    insertedCards.push(card);
                }
            }

            const id = card.id.replace('news-', '');
            configureNewCard(card, id);
            frag.appendChild(card);
        });

        DOM.grid.innerHTML = '';
        DOM.grid.appendChild(frag);

        if (shouldAnimateReposition) {
            if (oldPositions) animateReposition(oldPositions);
        }
        if (shouldAnimateInsertions) {
            insertedCards.forEach((el, index) => animateCardInsertion(el, {delay: Math.min(index * 55, 220)}));
        }
        applyPageMetadata(data);
        enforceCardLimit();
    };

    const syncCurrentPageFromDb = async ({force = false, animation = 'merge'} = {}) => {
        const readVersion = STATE.mutationVersion;
        const now = Date.now();
        // cooldown para evitar duplicados por focus + visibilitychange seguidos
        if (!force && (now - STATE.lastDbSyncAt) < 1500) return;
        if (!navigator.onLine) return;
        if (STATE.syncController) STATE.syncController.abort();
        const syncController = new AbortController();
        STATE.syncController = syncController;

        STATE.syncingFromDb = true;
        try {
            const params = new URLSearchParams(location.search);
            const page = parseInt(params.get('page') || String(STATE.currentPage || 1), 10) || 1;
            const order = params.get('order') || STATE.order;
            const q = params.get('q') || '';
            STATE.currentPage = page;
            STATE.order = order;

            const data = await serverGetPage({
                page: STATE.currentPage,
                order: STATE.order,
                q,
                signal: syncController.signal
            });
            if (isStaleUiRead(readVersion)) return;
            // Las tarjetas nuevas esperan a sus imagenes para entrar ya
            // completas. Mientras tanto pudo pasar cualquier cosa (un borrado,
            // otra sincronizacion): se vuelve a comprobar antes de pintar.
            const preloaded = data?.status === 'success' ? await preloadNewCardImages(data) : null;
            if (isStaleUiRead(readVersion) || STATE.syncController !== syncController) return;
            renderPageFromServerData(data, {animation, preloaded});
            STATE.pendingNews.length = 0;
            STATE.lastDbSyncAt = Date.now();
        } catch (e) {
            if (e.name === 'AbortError') return;
            err('Sync DB al recuperar foco/conexion:', e);
        } finally {
            if (STATE.syncController === syncController) {
                STATE.syncController = null;
            }
            STATE.syncingFromDb = false;
        }
    };

    const refreshCurrentPageFromDb = (reason = 'sync', options = {}) => (
        syncCurrentPageFromDb({force: true, ...options}).catch((e) => {
            err(`Error reconciliando pagina actual (${reason}):`, e);
        })
    );

    const resumeLiveUpdates = ({force = false, delay = 120, animation = 'silent'} = {}) => {
        if (STATE.lifecycleSyncTimer) clearTimeout(STATE.lifecycleSyncTimer);
        STATE.lifecycleSyncTimer = setTimeout(async () => {
            STATE.lifecycleSyncTimer = null;
            await syncCurrentPageFromDb({force, animation});
            connectNewsStream();
        }, delay);
    };

    /* ---------------------------------------------------------------------
     *  Eliminación de noticias (móvil + escritorio fusionados)
     * ------------------------------------------------------------------ */
    const serverDeleteNews = (newsId, currentPage) => {
        const params = new URLSearchParams();
        const q = new URLSearchParams(location.search).get('q') || '';
        params.set('current_page', String(currentPage));
        params.set('order', STATE.order);
        params.set('saved_only', isSavedView() ? 'true' : 'false');
        if (q) params.set('q', q);

        return fetchJson(`/noticias/delete/${newsId}/`, {
            method: 'POST',
            headers: {
                'X-CSRFToken': getCookie('csrftoken'),
                'Content-Type': 'application/x-www-form-urlencoded',
            },
            body: params.toString(),
        });
    };

    const prepareCardInsertion = (el) => {
        if (!el) return;
        el.classList.add('is-inserting');
        el.style.opacity = '0';
        el.style.transition = 'none';
        el.style.transform = 'scale(0.94)';
    };

    const animateCardInsertion = (el, {delay = 0} = {}) => {
        if (!el) return;
        const start = () => {
            animateScaleOpacity(el, {
                fromScale: 0.94,
                duration: isMobile() ? 300 : 400,
                prepared: true,
                onSettled: () => {
                    CardUi.bindImageFallbacks?.(el);
                    applyAdaptiveTitleSize(el);
                },
            });
        };

        if (delay > 0) {
            setTimeout(start, delay);
        } else {
            start();
        }
    };

    const serverUndoNews = (newsId) => {
        const params = new URLSearchParams();
        const q = new URLSearchParams(location.search).get('q') || '';
        params.set('saved_only', isSavedView() ? 'true' : 'false');
        if (q) params.set('q', q);

        return fetchJson(`/noticias/undo/${newsId}/`, {
            method: 'POST',
            headers: {
                'X-CSRFToken': getCookie('csrftoken'),
                'Content-Type': 'application/x-www-form-urlencoded',
            },
            body: params.toString(),
        });
    };

    const serverGetLatestDeletedNews = () => {
        const params = new URLSearchParams();
        const q = new URLSearchParams(location.search).get('q') || '';
        params.set('saved_only', isSavedView() ? 'true' : 'false');
        if (q) params.set('q', q);
        return fetchJson(`/noticias/latest-deleted/?${params.toString()}`);
    };

    const serverGetPage = ({cursor, page, order, q, signal}) => {
        const params = new URLSearchParams();
        if (cursor) params.set('cursor', cursor);
        else if (page) params.set('page', page);
        if (order) params.set('order', order);
        if (q) params.set('q', q);
        if (isSavedView()) params.set('saved_only', 'true');
        return fetchJson(`/noticias/get-page/?${params.toString()}`, {signal});
    };

    const serverToggleSaveNews = (newsId) => fetchJson(`/noticias/save/${newsId}/`, {
        method: 'POST',
        headers: {
            'X-CSRFToken': getCookie('csrftoken'),
            'Content-Type': 'application/x-www-form-urlencoded',
        },
        body: `saved_only=${isSavedView() ? 'true' : 'false'}`,
    });

    const toggleSaveNews = (newsId) => {
        if (STATE.savingNews.has(newsId)) return;
        beginUiMutation();
        STATE.savingNews.add(newsId);

        const container = $(`#news-${newsId}`);
        const saveBtn = container?.querySelector('.save-btn');
        if (!container || !saveBtn) {
            STATE.savingNews.delete(newsId);
            return;
        }

        setButtonBusy(saveBtn, true);
        serverToggleSaveNews(newsId)
            .then(data => {
                if (data.status !== 'success') throw new Error(data.message || 'Error al guardar');

                updateSaveButtonVisual(saveBtn, !!data.is_saved);
                updateCounters(data.total_news, data.total_pages);

                const shouldRemoveFromCurrentView = (isSavedView() && !data.is_saved) || (!isSavedView() && data.is_saved);
                if (shouldRemoveFromCurrentView) {
                    const oldPositions = capturePositions();
                    container.remove();
                    if (oldPositions) animateReposition(oldPositions, [`news-${newsId}`]);
                    updateCounters(data.total_news, data.total_pages);
                    refreshCurrentPageFromDb('guardar/desguardar', {animation: 'insert-only'});
                }
            })
            .catch(e => {
                err('Error al guardar noticia:', e);
                showFeedback('No se pudo guardar la noticia.');
            })
            .finally(() => {
                setButtonBusy(saveBtn, false);
                STATE.savingNews.delete(newsId);
            });
    };

    const deleteNews = (newsId, triggerButton = null) => {
        const normalizedNewsId = normalizeId(newsId);
        STATE.cancelledDeletes.delete(normalizedNewsId);
        // Protección contra eliminaciones simultáneas
        if (STATE.deletingNews.has(normalizedNewsId)) return;
        beginUiMutation();
        STATE.deletingNews.add(normalizedNewsId);
        setButtonBusy(triggerButton, true);
        pruneNewsFromClientCaches(normalizedNewsId);
        
        const container = $(`#news-${normalizedNewsId}`);
        if (!container) {
            STATE.deletingNews.delete(normalizedNewsId);
            setButtonBusy(triggerButton, false);
            return err(`Contenedor no encontrado (${newsId})`);
        }
        container.classList.add('deleting');
        const currentPage = new URLSearchParams(location.search).get('page') || 1;

        const mobileView = isMobile();
        const oldPositions = capturePositions();
        let exitClone = startGpuDelete(container, oldPositions, `news-${normalizedNewsId}`);
        
        // No usar respaldo precargado para evitar problemas de orden cronológico
        // Siempre esperar la respuesta del servidor que calcula el reemplazo correcto
        // La tarjeta real sale del layout una sola vez; un clon compuesto por
        // GPU representa la salida mientras FLIP mueve las tarjetas visibles.
        const animationDuration = mobileView ? DELETE_ANIMATION_MS.mobile : DELETE_ANIMATION_MS.desktop;
        let pendingDeleteResponse = null;
        const finalizeSuccessfulDelete = (data) => {
            if (!data) return;
            if (STATE.cancelledDeletes.has(normalizedNewsId)) {
                STATE.cancelledDeletes.delete(normalizedNewsId);
                STATE.deletingNews.delete(normalizedNewsId);
                return;
            }
            STATE.locallyDeletedIds.add(normalizedNewsId);
            STATE.deletingNews.delete(normalizedNewsId);
            setButtonBusy(triggerButton, false);
            STATE.deleteStack = STATE.deleteStack.filter(id => normalizeId(id) !== normalizedNewsId);
            STATE.deleteStack.unshift(normalizedNewsId);
            if (STATE.deleteStack.length > 5) STATE.deleteStack.length = 5;
            pruneNewsFromClientCaches(normalizedNewsId);
            updateCounters(data.total_news, data.total_pages);
            appendReplacementCardFromPayload(data.card);
            refreshHoverUnderPointer();
            scheduleSilentSync('eliminar noticia');
        };
        const maybeFinalizeDelete = () => {
            if (!pendingDeleteResponse) return;
            const payload = pendingDeleteResponse;
            pendingDeleteResponse = null;
            finalizeSuccessfulDelete(payload);
        };
        const removeTimeout = setTimeout(() => {
            exitClone?.remove();
            exitClone = null;
            refreshHoverUnderPointer();
            maybeFinalizeDelete();
        }, animationDuration + 50);

        // Llamada al servidor en paralelo
        serverDeleteNews(normalizedNewsId, currentPage)
            .then(data => {
                if (STATE.cancelledDeletes.has(normalizedNewsId)) {
                    STATE.cancelledDeletes.delete(normalizedNewsId);
                    STATE.deletingNews.delete(normalizedNewsId);
                    setButtonBusy(triggerButton, false);
                    return;
                }
                if (data.status !== 'success') {
                    clearTimeout(removeTimeout);
                    exitClone?.remove();
                    err('Error del servidor al eliminar:', data.message);
                    // La UI fue optimista; recargar restaura el estado real.
                    window.location.reload();
                    return;
                }

                if (exitClone?.isConnected) {
                    pendingDeleteResponse = data;
                    return;
                }
                finalizeSuccessfulDelete(data);
            })
            .catch(e => {
                if (STATE.cancelledDeletes.has(normalizedNewsId)) {
                    STATE.cancelledDeletes.delete(normalizedNewsId);
                    STATE.deletingNews.delete(normalizedNewsId);
                    setButtonBusy(triggerButton, false);
                    return;
                }
                clearTimeout(removeTimeout);
                err('Error al eliminar noticia:', e);
                exitClone?.remove();
                window.location.reload();
            });

    };



    /* ---------------------------------------------------------------------
     *  Alta de tarjetas nuevas y actualización de feed
     * ------------------------------------------------------------------ */
    const loadNewNews = () => {
        if (!STATE.pendingNews.length) return;
        const newsToAdd = [...STATE.pendingNews];
        STATE.pendingNews.length = 0;
        log(`Reconciliando ${newsToAdd.length} noticias nuevas desde DB`);
        refreshCurrentPageFromDb('nuevas noticias', {animation: 'merge'});
    };

    const handleIncomingNewsPayload = (data) => {
        if (!data || data.status !== 'success') return;
        STATE.lastChecked = data.current_time || new Date().toISOString();
        if (data.cursor) setLatestNewsCursor(data.cursor);
        if (data.news_cards?.length) {
            // Deduplicar contra lo ya visible/pendiente para que el contador de
            // la notificación no se infle con payloads repetidos entre sondeos.
            const knownIds = new Set([
                ...getCurrentCardIds(),
                ...STATE.pendingNews.map(item => normalizeId(extractPayloadId(item))),
            ]);
            const freshCards = data.news_cards.filter(item => {
                const id = normalizeId(extractPayloadId(item));
                return id && !knownIds.has(id) && !STATE.locallyDeletedIds.has(id);
            });
            if (!freshCards.length) return;
            STATE.pendingNews.push(...freshCards);
            updateCounters(data.total_news, data.total_pages);
            // Anunciar solo las que entran en la página visible: el backlog
            // con fechas viejas se integra en silencio (queda páginas atrás).
            const oldestVisible = getVisiblePageOldestPublished();
            const announceCount = oldestVisible === null
                ? freshCards.length
                : freshCards.filter(item => {
                    const publishedStamp = parseTimestamp(item?.published_at);
                    return publishedStamp === null || publishedStamp >= oldestVisible;
                }).length;
            if (announceCount) showNotification(announceCount);
            if (hasActiveUiMutation()) {
                scheduleSilentSync('nuevas noticias durante mutacion', {delay: 1200});
                return;
            }
            loadNewNews();
        }
    };

    const checkForNewNews = () => {
        if (isSavedView()) return Promise.resolve();
        const readVersion = STATE.mutationVersion;
        if (STATE.checkController) STATE.checkController.abort();
        const checkController = new AbortController();
        STATE.checkController = checkController;
        const params = new URLSearchParams();
        if (STATE.latestNewsCursor) {
            params.set('cursor', STATE.latestNewsCursor);
        } else {
            params.set('last_checked', STATE.lastChecked);
        }

        return fetchJson(`/noticias/check-new-news/?${params.toString()}`, {signal: checkController.signal})
            .then(data => {
                if (data.status !== 'success') throw new Error(data.message);
                if (isStaleUiRead(readVersion)) return;
                handleIncomingNewsPayload(data);
            })
            .catch(e => {
                if (e.name === 'AbortError') return;
                err('Chequeo de noticias:', e);
            })
            .finally(() => {
                if (STATE.checkController === checkController) {
                    STATE.checkController = null;
                }
            });
    };

    /* ---------------------------------------------------------------------
     *  Paginación y contadores
     * ------------------------------------------------------------------ */
    const updatePagination = (serverTotalPages) => {
        const itemsPerPage = MAX_NEWS;
        const totalItems = parseInt(DOM.counter?.textContent || '0', 10);
        const currentPage = parseInt(new URLSearchParams(location.search).get('page') || '1', 10);
        const effectiveTotalPages = serverTotalPages ?? Math.ceil(totalItems / itemsPerPage);

        let pagination = $('.pagination');
        const needs = effectiveTotalPages > 1;
        if (!needs && pagination) {
            pagination.remove();
            log('Paginación removida: solo 1 página efectiva');
            return;
        }
        if (!needs) return;

        const buildLink = (pg) => {
            const params = new URLSearchParams(location.search);
            params.set('page', String(pg));
            const link = document.createElement('a');
            link.href = `?${params.toString()}`;
            link.textContent = pg === currentPage ? '···' : (pg < currentPage ? 'Anterior' : 'Siguiente');
            return link;
        };
        if (!pagination) {
            pagination = document.createElement('div');
            pagination.className = 'pagination';
            DOM.grid.parentNode.insertBefore(pagination, DOM.grid.nextSibling);
        }
        const nodes = [];
        if (currentPage > 1) nodes.push(buildLink(currentPage - 1));
        const active = document.createElement('span');
        active.className = 'active';
        active.textContent = `${currentPage} / ${effectiveTotalPages}`;
        nodes.push(active);
        if (currentPage < effectiveTotalPages) nodes.push(buildLink(currentPage + 1));
        pagination.replaceChildren(...nodes);
    };

    const updateCounters = (totalCount, totalPages) => {
        if (totalCount == null) return;
        const countText = String(totalCount);
        if (DOM.counter && DOM.counter.textContent.trim() !== countText) {
            DOM.counter.textContent = countText;
            DOM.counter.classList.add('counter-updated');
            setTimeout(() => DOM.counter.classList.remove('counter-updated'), 1_000);
        }
        if (DOM.total) {
            const suffix = isSavedView() ? 'guardadas' : 'noticias';
            if (DOM.counter && DOM.total.contains(DOM.counter)) {
                // Conservar el nodo .header-counter intacto para no romper la
                // animación ni el MutationObserver de reader_mode.js.
                DOM.counter.textContent = countText;
                let suffixNode = DOM.counter.nextSibling;
                if (suffixNode && suffixNode.nodeType === Node.TEXT_NODE) {
                    suffixNode.textContent = ` ${suffix}`;
                } else {
                    DOM.total.appendChild(document.createTextNode(` ${suffix}`));
                }
            } else {
                DOM.total.textContent = `${countText} ${suffix}`;
            }
        }
        updatePagination(totalPages);

        // Si la página actual ya no existe después de una mutación, ir a la última válida.
        const currentPage = parseInt(new URLSearchParams(location.search).get('page') || '1', 10);
        const cardsInPage = $$('.news-card-container', DOM.grid).length;
        if (cardsInPage === 0 && totalCount > 0 && currentPage > 1) {
            const params = new URLSearchParams(location.search);
            const safeTargetPage = Math.max(1, Math.min(currentPage, totalPages || 1));
            params.set('page', String(safeTargetPage));
            window.location.href = `?${params.toString()}`;
        }
    };

    /* ---------------------------------------------------------------------
     *  Configuración de tarjetas (botones, hover, etc.)
     * ------------------------------------------------------------------ */
    const configureNewCard = (container, id) => {
        if (!container) return;
        applyCardDataset(container, {id});
        const back = container.querySelector('.card-back');
        const links = back?.querySelector('.news-links');
        const saveBtn = container.querySelector('.save-btn');

        CardUi.addMobileDeleteButton(container, id);

        // Acción compartir para copiar tarjeta compacta al portapapeles
        if (links && !links.querySelector('.share-opener')) {
            const share = document.createElement('button');
            share.type = 'button';
            share.className = 'news-link share-opener';
            share.title = 'Copiar tarjeta';
            share.setAttribute('aria-label', 'Copiar tarjeta');
            share.innerHTML = SHARE_ICON_HTML;
            share.dataset.id = id;
            links.prepend(share);
        }

        if (saveBtn) {
            const isSaved = saveBtn.dataset.saved === 'true' || saveBtn.classList.contains('is-saved');
            updateSaveButtonVisual(saveBtn, isSaved);
        }

        CardUi.bindImageFallbacks?.(container);
        // Limitar lineas solo cuando el contenido supera la altura real.
        requestAnimationFrame(() => applyAdaptiveTitleSize(container));
    };

    // Configurar tarjetas existentes al cargar
    $$('.news-grid .news-card-container').forEach(el => {
        const id = el.id.replace('news-', '');
        configureNewCard(el, id);
    });

    const isCardActionTarget = CardUi.isCardActionTarget;
    const mobileTapState = {
        startX: 0,
        startY: 0,
        startScrollY: 0,
        startedAt: 0,
        moved: false,
        touchActive: false,
        hasTouchSequence: false,
        selectionActiveAtStart: false,
    };

    DOM.grid?.addEventListener('pointerdown', (e) => {
        if (!isMobile() || e.pointerType !== 'touch') return;
        mobileTapState.startX = e.clientX;
        mobileTapState.startY = e.clientY;
        mobileTapState.startScrollY = window.scrollY;
        mobileTapState.startedAt = Date.now();
        mobileTapState.moved = false;
        mobileTapState.touchActive = true;
        mobileTapState.hasTouchSequence = true;
        const container = e.target.closest('.news-card-container');
        mobileTapState.selectionActiveAtStart = CardUi.hasTextSelectionWithin(container);
    }, {passive: true});

    DOM.grid?.addEventListener('pointermove', (e) => {
        if (!isMobile() || e.pointerType !== 'touch') return;
        const dx = Math.abs(e.clientX - mobileTapState.startX);
        const dy = Math.abs(e.clientY - mobileTapState.startY);
        const scrolled = Math.abs(window.scrollY - mobileTapState.startScrollY);
        if (dx > 8 || dy > 8 || scrolled > 2) mobileTapState.moved = true;
    }, {passive: true});

    DOM.grid?.addEventListener('pointerup', (e) => {
        if (!isMobile() || e.pointerType !== 'touch') return;
        mobileTapState.touchActive = false;
        const dx = Math.abs(e.clientX - mobileTapState.startX);
        const dy = Math.abs(e.clientY - mobileTapState.startY);
        const scrolled = Math.abs(window.scrollY - mobileTapState.startScrollY);
        if (dx > 8 || dy > 8 || scrolled > 2) mobileTapState.moved = true;
    }, {passive: true});

    DOM.grid?.addEventListener('pointercancel', (e) => {
        if (!isMobile() || e.pointerType !== 'touch') return;
        mobileTapState.moved = true;
        mobileTapState.touchActive = false;
        mobileTapState.hasTouchSequence = false;
    }, {passive: true});

    // Delegación de eventos para reducir listeners por tarjeta
    DOM.grid?.addEventListener('click', (e) => {
        const hasTrackedTouch = mobileTapState.hasTouchSequence;
        mobileTapState.hasTouchSequence = false;

        const shareBtn = e.target.closest('.share-opener');
        if (shareBtn) {
            e.stopPropagation();
            const container = shareBtn.closest('.news-card-container');
            const id = container?.id?.replace('news-', '') || shareBtn.dataset.id;
            if (container && id) shareNewsCard(container, id, shareBtn);
            return;
        }

        const deleteBtn = e.target.closest('.delete-btn, .mobile-delete-btn');
        if (deleteBtn) {
            e.stopPropagation();
            deleteBtn.classList.add('pulse');
            setTimeout(() => deleteBtn.classList.remove('pulse'), 300);
            const container = deleteBtn.closest('.news-card-container');
            const id = deleteBtn.dataset.id || container?.id?.replace('news-', '');
            if (id) deleteNews(id, deleteBtn);
            return;
        }

        const saveBtn = e.target.closest('.save-btn');
        if (saveBtn) {
            e.stopPropagation();
            const container = saveBtn.closest('.news-card-container');
            const id = saveBtn.dataset.id || container?.id?.replace('news-', '');
            if (id) toggleSaveNews(id);
            return;
        }

        if (isMobile()) {
            const container = e.target.closest('.news-card-container');
            if (!container) {
                resetAllMobileTapCards();
                return;
            }
            if (container.classList.contains('collapsing') ||
                container.classList.contains('deleting') ||
                container.classList.contains('is-inserting')) return;
            if (isCardActionTarget(e.target)) return;

            const cardElement = container.querySelector('.news-card');
            if (!cardElement || cardElement.dataset.flipLocked === 'true') return;
            if (hasTrackedTouch && !CardUi.isValidMobileTap(mobileTapState, container)) return;
            if (!hasTrackedTouch && CardUi.hasTextSelectionWithin(container)) return;

            const shouldFlip = !cardElement.classList.contains('is-flipped');
            $$('.news-card-container', DOM.grid).forEach((card) => {
                if (card !== container) resetCardHoverMode(card);
            });
            cardElement.classList.toggle('is-flipped', shouldFlip);
            cardElement.classList.remove('image-hover', 'delete-hover');
            container.classList.remove('pointer-delete-hover');
            cardElement.dataset.hoverMode = shouldFlip ? 'flipped' : 'front';
            lockFlipUntilTransitionEnds(cardElement);
        }
    });

    const isPointerInProtectedMediaZone = CardUi.isPointerInProtectedMediaZone;

    const isPointerInDeleteButtonZone = (container, pointerEvent) => {
        if (!container || !pointerEvent || isMobile()) return false;
        const mediaZone = container.querySelector('.news-media-zone');
        const deleteBtn = container.querySelector('.mobile-delete-btn');
        if (!mediaZone || !deleteBtn) return false;

        const mediaRect = mediaZone.getBoundingClientRect();
        const buttonSize = deleteBtn.offsetWidth || 36;
        const topOffset = 10;
        const rightOffset = 10;
        const bleed = 4;
        const left = mediaRect.right - rightOffset - buttonSize - bleed;
        const right = mediaRect.right - rightOffset + bleed;
        const top = mediaRect.top + topOffset - bleed;
        const bottom = mediaRect.top + topOffset + buttonSize + bleed;
        const x = pointerEvent.clientX;
        const y = pointerEvent.clientY;

        return x >= left && x <= right && y >= top && y <= bottom;
    };

    const isPointerWithinCardBounds = CardUi.isPointerWithinCardBounds;

    const clearFlipLock = (cardElement) => {
        if (!cardElement) return;
        if (cardElement._flipEndHandler) {
            cardElement.removeEventListener('transitionend', cardElement._flipEndHandler);
            cardElement.removeEventListener('transitioncancel', cardElement._flipEndHandler);
            cardElement._flipEndHandler = null;
        }
        if (cardElement._flipUnlockTimer) {
            clearTimeout(cardElement._flipUnlockTimer);
            cardElement._flipUnlockTimer = null;
        }
        cardElement.dataset.flipLocked = 'false';
    };

    const lockFlipUntilTransitionEnds = (cardElement) => {
        if (!cardElement) return;
        clearFlipLock(cardElement);
        cardElement.dataset.flipLocked = 'true';

        cardElement._flipEndHandler = (ev) => {
            if (ev.target === cardElement && ev.propertyName === 'transform') clearFlipLock(cardElement);
        };
        cardElement.addEventListener('transitionend', cardElement._flipEndHandler);
        cardElement.addEventListener('transitioncancel', cardElement._flipEndHandler);
        cardElement._flipUnlockTimer = setTimeout(() => clearFlipLock(cardElement), 640);
    };

    const setCardHoverMode = (container, pointerEvent, {force = false} = {}) => {
        if (!container || !pointerEvent || pointerEvent.pointerType === 'touch' || isMobile()) return;
        const cardElement = container.querySelector('.news-card');
        if (!cardElement) return;
        if (container.classList.contains('collapsing') ||
            container.classList.contains('deleting') ||
            container.classList.contains('is-inserting')) return;
        if (!force && cardElement.dataset.flipLocked === 'true') return;

        const withinCardBounds = isPointerWithinCardBounds(container, pointerEvent);
        if (!withinCardBounds) return;

        const wasFlipped = cardElement.classList.contains('is-flipped');
        const overMediaZone = isPointerInProtectedMediaZone(container, pointerEvent);
        const overDeleteButton = !!pointerEvent.target?.closest?.('.mobile-delete-btn') ||
            isPointerInDeleteButtonZone(container, pointerEvent);
        const nextMode = wasFlipped
            ? 'flipped'
            : (overDeleteButton ? 'delete' : (overMediaZone ? 'image' : 'flipped'));
        if (cardElement.dataset.hoverMode === nextMode) return;

        const shouldFlip = nextMode === 'flipped';
        cardElement.dataset.hoverMode = nextMode;
        cardElement.classList.toggle('is-flipped', shouldFlip);
        cardElement.classList.toggle('image-hover', nextMode === 'image');
        cardElement.classList.toggle('delete-hover', nextMode === 'delete');
        container.classList.toggle('pointer-delete-hover', nextMode === 'delete');
        STATE.activeHoverCardId = shouldFlip
            ? normalizeId(container.dataset.newsId || container.id.replace('news-', ''))
            : null;

        if (wasFlipped !== shouldFlip) {
            lockFlipUntilTransitionEnds(cardElement);
        }
    };

    const resetCardHoverMode = (container) => {
        if (!container) return;
        const cardElement = container.querySelector('.news-card');
        if (!cardElement) return;
        const wasFlipped = cardElement.classList.contains('is-flipped');
        cardElement.classList.remove('is-flipped', 'image-hover', 'delete-hover');
        container.classList.remove('pointer-delete-hover');
        delete cardElement.dataset.hoverMode;
        const cardId = normalizeId(container.dataset.newsId || container.id.replace('news-', ''));
        if (STATE.activeHoverCardId === cardId) STATE.activeHoverCardId = null;
        if (wasFlipped) {
            lockFlipUntilTransitionEnds(cardElement);
        } else {
            clearFlipLock(cardElement);
        }
    };

    const resetAllDesktopHoverCards = () => {
        if (isMobile()) return;
        $$('.news-card-container', DOM.grid).forEach(resetCardHoverMode);
    };

    const resetAllMobileTapCards = () => {
        if (!isMobile()) return;
        $$('.news-card-container', DOM.grid).forEach(resetCardHoverMode);
    };

    const makePointerSnapshot = (event) => ({
        clientX: event.clientX,
        clientY: event.clientY,
        pointerType: event.pointerType || 'mouse',
        target: event.target,
    });

    const refreshHoverUnderPointer = () => {
        const pointer = STATE.lastPointer;
        if (!pointer || pointer.pointerType === 'touch' || isMobile()) return;

        const target = document.elementFromPoint(pointer.clientX, pointer.clientY);
        const container = target?.closest?.('.news-card-container');

        $$('.news-card-container', DOM.grid).forEach((card) => {
            if (card !== container) resetCardHoverMode(card);
        });

        if (!container || !isPointerWithinCardBounds(container, pointer)) return;
        setCardHoverMode(container, {
            ...pointer,
            target,
        }, {force: true});
    };

    DOM.grid?.addEventListener('pointerover', (e) => {
        STATE.lastPointer = makePointerSnapshot(e);
        const container = e.target.closest('.news-card-container');
        if (!container || (e.relatedTarget && container.contains(e.relatedTarget))) return;
        setCardHoverMode(container, e);
    });

    DOM.grid?.addEventListener('pointerout', (e) => {
        if (e.pointerType === 'touch' || isMobile()) return;
        const container = e.target.closest('.news-card-container');
        if (!container || (e.relatedTarget && container.contains(e.relatedTarget))) return;
        if (isPointerWithinCardBounds(container, e)) return;
        resetCardHoverMode(container);
    });

    DOM.grid?.addEventListener('pointercancel', (e) => {
        if (e.pointerType === 'touch' || isMobile()) return;
        const container = e.target.closest('.news-card-container');
        if (container) resetCardHoverMode(container);
    });

    let hoverFrame = null;
    document.addEventListener('pointermove', (e) => {
        if (e.pointerType === 'touch' || isMobile()) return;
        STATE.lastPointer = makePointerSnapshot(e);
        if (hoverFrame !== null) return;
        hoverFrame = requestAnimationFrame(() => {
            hoverFrame = null;
            const pointer = STATE.lastPointer;
            const container = pointer.target.closest?.('.news-card-container');
            CardUi.activeCards(DOM.grid || document).forEach((card) => {
                if (card !== container) resetCardHoverMode(card);
            });
            if (container?.isConnected) setCardHoverMode(container, pointer);
        });
    }, {capture: true, passive: true});
    const cancelHoverFrame = () => {
        cancelAnimationFrame(hoverFrame);
        hoverFrame = null;
    };
    document.addEventListener('mouseleave', cancelHoverFrame);
    window.addEventListener('blur', cancelHoverFrame);

    document.addEventListener('mouseleave', resetAllDesktopHoverCards);
    window.addEventListener('blur', resetAllDesktopHoverCards);
    document.addEventListener('click', (e) => {
        if (!isMobile()) return;
        if (!e.target.closest?.('.news-card-container')) resetAllMobileTapCards();
    });

    window.addEventListener('scroll', () => {
        if (!isMobile()) return;
        if (mobileTapState.touchActive) mobileTapState.moved = true;
    }, {passive: true});

    window.addEventListener('touchend', () => {
        mobileTapState.touchActive = false;
    }, {passive: true});

    window.addEventListener('touchcancel', () => {
        mobileTapState.moved = true;
        mobileTapState.touchActive = false;
        mobileTapState.hasTouchSequence = false;
    }, {passive: true});

    // Sondeo de noticias nuevas. Antes era una conexión SSE permanente, pero
    // cada conexión ocupaba un worker síncrono de gunicorn de forma indefinida
    // (3 pestañas abiertas = sitio sin workers). El polling corto usa el mismo
    // endpoint de chequeo y libera el worker en milisegundos.
    const NEWS_POLL_INTERVAL_MS = 15_000;

    const closeNewsStream = () => {
        if (STATE.lifecycleSyncTimer) {
            clearTimeout(STATE.lifecycleSyncTimer);
            STATE.lifecycleSyncTimer = null;
        }
        if (STATE.newsPollTimer) {
            clearInterval(STATE.newsPollTimer);
            STATE.newsPollTimer = null;
        }
        if (STATE.checkController) {
            STATE.checkController.abort();
            STATE.checkController = null;
        }
    };

    const connectNewsStream = () => {
        if (isSavedView()) return;
        closeNewsStream();
        checkForNewNews();
        STATE.newsPollTimer = setInterval(checkForNewNews, NEWS_POLL_INTERVAL_MS);
        log('Sondeo de noticias activo');
    };

    /* ---------------------------------------------------------------------
     *  Event listeners globales
     * ------------------------------------------------------------------ */
    // Visibilidad de la pestaña → pausa/reanuda notificación
    document.addEventListener('visibilitychange', () => {
        STATE.pageVisible = !document.hidden;
        if (!STATE.pageVisible) {
            resetAllDesktopHoverCards();
            clearTimeout(STATE.notifTimer);
            STATE.notifRemaining -= Date.now() - STATE.notifStart;
        } else if (STATE.notifRemaining > 0 && DOM.notification.classList.contains('show')) {
            STATE.notifStart = Date.now();
            STATE.notifTimer = setTimeout(hideNotification, STATE.notifRemaining);
        }
        if (STATE.pageVisible) {
            resumeLiveUpdates();
        } else {
            closeNewsStream();
        }
    });
    window.addEventListener('focus', () => resumeLiveUpdates());
    window.addEventListener('pageshow', () => resumeLiveUpdates({force: true}));
    window.addEventListener('online', () => resumeLiveUpdates({force: true}));
    window.addEventListener('beforeunload', closeNewsStream);

    // Interacción del usuario → marcar una sola vez sin mantener listeners activos
    ['click', 'scroll'].forEach(evt => document.addEventListener(
        evt,
        () => { STATE.userInteracted = true; },
        { once: true, passive: true }
    ));

    // Cerrar notificación manualmente
    DOM.notifCloseBtn?.addEventListener('click', hideNotification);

    setActionMenuOpen(false);
    DOM.actionsToggle?.addEventListener('click', () => {
        setActionMenuOpen(!DOM.actionsMenu?.classList.contains('is-open'));
    });
    DOM.actionsMenu?.addEventListener('click', (e) => {
        if (e.target.closest(ACTION_BUTTON_SELECTOR) && !e.target.closest('#newsActionsToggle')) {
            setActionMenuOpen(false);
        }
    });
    document.addEventListener('click', (e) => {
        if (DOM.actionsMenu?.classList.contains('is-open') && !DOM.actionsMenu.contains(e.target)) {
            setActionMenuOpen(false);
        }
    });
    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') setActionMenuOpen(false);
    });

    // Botón de actualizar feed. La pasada corre en el servidor en segundo plano
    // (tarda minutos y nginx corta a los 60 s), así que aquí solo se lanza y se
    // pregunta por su estado hasta que termina.
    const UPDATE_POLL_INTERVAL_MS = 5000;
    const UPDATE_POLL_LIMIT_MS = 10 * 60 * 1000;
    const wait = ms => new Promise(resolve => setTimeout(resolve, ms));

    const waitForFeedUpdate = async since => {
        const url = `/noticias/update-feed/estado/?since=${encodeURIComponent(since)}`;
        const deadline = Date.now() + UPDATE_POLL_LIMIT_MS;
        while (Date.now() < deadline) {
            await wait(UPDATE_POLL_INTERVAL_MS);
            try {
                const data = await fetchJson(url);
                if (data.status === 'done') return data;
            } catch (e) {
                // Un fallo suelto de red no significa que la pasada haya fallado.
                err('Estado de la actualización:', e);
            }
        }
        throw new Error('La actualización sigue en marcha; el feed se completará solo.');
    };

    DOM.updateFeedBtn?.addEventListener('click', async function () {
        if (isSavedView()) return;
        const btn = this;
        setButtonBusy(btn, true);
        try {
            const started = await fetchJson('/noticias/update-feed/', {
                method: 'POST',
                headers: {'X-CSRFToken': getCookie('csrftoken')},
            });
            if (started.status !== 'started' && started.status !== 'running') {
                throw new Error(started.message);
            }
            const result = await waitForFeedUpdate(started.since);
            if (result.total_news != null) updateCounters(result.total_news, result.total_pages);
            checkForNewNews();
            if (result.state !== 'ok') {
                showFeedback(result.reason || 'La actualización no se completó.');
            }
        } catch (e) {
            err('Actualizar feed:', e);
            showFeedback(e.message?.startsWith('La actualización sigue')
                ? e.message
                : 'No se pudo actualizar el feed. Vuelve a intentarlo desde el menú de acciones.');
        } finally {
            setButtonBusy(btn, false);
        }
    });

    // Botón deshacer
    DOM.undoBtn?.addEventListener('click', async () => {
        if (STATE.restoringNews) return;
        STATE.restoringNews = true;
        setButtonBusy(DOM.undoBtn, true);
        let last = STATE.deleteStack.shift();
        if (!last) {
            try {
                const latest = await serverGetLatestDeletedNews();
                if (latest.status === 'empty') {
                    showFeedback('No hay noticias eliminadas para recuperar.');
                    STATE.restoringNews = false;
                    setButtonBusy(DOM.undoBtn, false);
                    return;
                }
                if (latest.status !== 'success') throw new Error(latest.message || 'No se pudo consultar la última eliminada');
                last = latest.news_id || latest.card?.id;
            } catch (e) {
                err('Consultar última eliminada:', e);
                showFeedback('No se pudo consultar la última noticia eliminada');
                STATE.restoringNews = false;
                setButtonBusy(DOM.undoBtn, false);
                return;
            }
        }
        if (!last) {
            STATE.restoringNews = false;
            setButtonBusy(DOM.undoBtn, false);
            return;
        }
        beginUiMutation();
        const normalizedLast = normalizeId(last);
        resetGridFlipState();
        STATE.cancelledDeletes.add(normalizedLast);
        STATE.deletingNews.delete(normalizedLast);
        STATE.locallyDeletedIds.delete(normalizedLast);

        serverUndoNews(normalizedLast)
            .then(data => {
                if (data.status !== 'success') throw new Error(data.message);
                if (data.card?.id != null) {
                    STATE.locallyDeletedIds.delete(normalizeId(data.card.id));
                }
                STATE.cancelledDeletes.delete(normalizedLast);
                STATE.deletingNews.delete(normalizedLast);
                updateCounters(data.total_news, data.total_pages);
                refreshCurrentPageFromDb('restaurar noticia');
            })
            .catch(e => {
                STATE.cancelledDeletes.delete(normalizedLast);
                err('Deshacer:', e);
                showFeedback('No se pudo deshacer');
            })
            .finally(() => {
                STATE.restoringNews = false;
                setButtonBusy(DOM.undoBtn, false);
            });
    });

    // Botón cambiar orden
    const applyOrder = (order) => {
        STATE.order = order;
        const q = new URLSearchParams(location.search).get('q') || '';
        serverGetPage({page: STATE.currentPage, order: STATE.order, q})
            .then(data => {
                if (data.status !== 'success') throw new Error(data.message);
                renderPageFromServerData(data);
                const params = new URLSearchParams(location.search);
                params.set('order', STATE.order);
                history.replaceState(null, '', `?${params.toString()}`);
            })
            .catch(e => { err('Cambiar orden:', e); showFeedback('No se pudo cambiar el orden'); });
    };

    const setOrderIcon = () => {
        if (!DOM.orderBtn) return;
        const ascIcon = '<svg xmlns="http://www.w3.org/2000/svg" class="icon icon-tabler icon-tabler-sort-ascending-numbers" width="24" height="24" viewBox="0 0 24 24" stroke-width="2" stroke="currentColor" fill="none" stroke-linecap="round" stroke-linejoin="round"> <path stroke="none" d="M0 0h24v24H0z" fill="none"/> <path d="M4 15l3 3l3 -3" /> <path d="M7 6v12" /> <path d="M17 3a 2 2 0 0 1 2 2v3a 2 2 0 1 1 -4 0v-3a 2 2 0 0 1 2 -2z" /> <circle cx="17" cy="16" r="2" /> <path d="M19 16v3a 2 2 0 0 1 -2 2h-1.5" /> </svg>';
        const descIcon = '<svg xmlns="http://www.w3.org/2000/svg" class="icon icon-tabler icon-tabler-sort-descending-numbers" width="24" height="24" viewBox="0 0 24 24" stroke-width="2" stroke="currentColor" fill="none" stroke-linecap="round" stroke-linejoin="round"> <path stroke="none" d="M0 0h24v24H0z" fill="none"/> <path d="M4 15l3 3l3 -3" /> <path d="M7 6v12" /> <path d="M17 14a 2 2 0 0 1 2 2v3a 2 2 0 1 1 -4 0v-3a 2 2 0 0 1 2 -2z" /> <circle cx="17" cy="5" r="2" /> <path d="M19 5v3a 2 2 0 0 1 -2 2h-1.5" /> </svg>';
        DOM.orderBtn.innerHTML = STATE.order === 'asc' ? ascIcon : descIcon;
    };

    DOM.orderBtn?.addEventListener('click', () => {
        const newOrder = STATE.order === 'desc' ? 'asc' : 'desc';
        applyOrder(newOrder);
        STATE.order = newOrder;
        setOrderIcon();
    });

    /** Cambiar de página sin recargar. La usa la lectura continua del lector,
     *  que no puede seguir por un enlace: la recarga cortaría la voz. Devuelve
     *  false si esa página no existe. */
    const goToPage = async (page) => {
        const q = new URLSearchParams(location.search).get('q') || '';
        const data = await serverGetPage({page, order: STATE.order, q});
        if (data.status !== 'success' || page > (data.total_pages || 0) || !(data.cards || []).length) {
            return false;
        }
        const params = new URLSearchParams(location.search);
        params.set('page', String(page));
        // Antes de pintar: la paginación lee la página actual de la URL
        history.replaceState(null, '', `?${params.toString()}`);
        STATE.currentPage = page;
        renderPageFromServerData(data);
        window.scrollTo(0, 0);
        return true;
    };

    window.NewsFeed = {goToPage};

    /* ---------------------------------------------------------------------
     *  Arranque
     * ------------------------------------------------------------------ */
    // Sincronizar con DB al abrir
    document.addEventListener('DOMContentLoaded', () => {
        syncCurrentPageFromDb({force: true})
            .catch(e => err('Error al cargar página inicial:', e));
        connectNewsStream();
        // Establecer icono inicial según orden actual
        setOrderIcon();
    });

    enforceCardLimit(); // Aplicar límite al cargar la página inicialmente
    // updatePagination será llamada por updateCounters en la carga inicial

})();
