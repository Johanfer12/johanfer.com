(() => {
    'use strict';

    const isMobile = () => window.innerWidth <= 767;
    const cards = (root = document) => Array.from(root.querySelectorAll('.news-card-container'));

    const activeCards = (root = document) => Array.from(root.querySelectorAll(
        '.news-card.is-flipped, .news-card.image-hover, .news-card.delete-hover, .news-card[data-hover-mode]'
    ), (card) => card.closest('.news-card-container'));

    const capturePositions = (root = document) => new Map(
        cards(root).map((card) => [card, card.getBoundingClientRect()])
    );

    let cancelReposition = null;
    const animateReposition = (oldPositions, {
        excludedIds = [],
        onSettled = null,
        allowMobile = false,
        viewportOnly = false,
    } = {}) => {
        // Una nueva eliminación sustituye la animación anterior; sus timers no
        // deben borrar los estilos de la nueva ni repetir el reajuste del hover.
        if (cancelReposition) cancelReposition();
        const settled = () => { if (typeof onSettled === 'function') onSettled(); };
        if ((isMobile() && !allowMobile) || !oldPositions?.size ||
            window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) {
            settled();
            return;
        }

        let frame = null;
        let timer = null;
        let finished = false;
        const moving = [];
        const cleanup = () => {
            if (finished) return;
            finished = true;
            cancelAnimationFrame(frame);
            clearTimeout(timer);
            moving.forEach(({card, original, onEnd}) => {
                card.removeEventListener('transitionend', onEnd);
                Object.assign(card.style, original);
            });
            cancelReposition = null;
        };
        const finish = () => {
            if (finished) return;
            cleanup();
            settled();
        };
        cancelReposition = cleanup;

        frame = requestAnimationFrame(() => {
            const excluded = new Set(excludedIds);
            const height = window.innerHeight;
            const buffer = Math.min(height * 0.5, 360);
            // Primero todas las lecturas, después todas las escrituras: evita
            // alternar cálculo de geometría y cambios de estilo por tarjeta.
            oldPositions.forEach((rect, card) => {
                if (!card.isConnected || excluded.has(card.id)) return;
                const newRect = card.getBoundingClientRect();
                if (viewportOnly &&
                    (rect.bottom < -buffer || rect.top > height + buffer) &&
                    (newRect.bottom < -buffer || newRect.top > height + buffer)) return;
                const dx = rect.left - newRect.left;
                const dy = rect.top - newRect.top;
                if (Math.abs(dx) < 0.5 && Math.abs(dy) < 0.5) return;
                moving.push({card, dx, dy, original: {
                    transform: card.style.transform,
                    transition: card.style.transition,
                    willChange: card.style.willChange,
                }});
            });
            if (!moving.length) { finish(); return; }
            moving.forEach(({card, dx, dy}) => {
                card.style.transition = 'none';
                card.style.transform = `translate3d(${dx}px,${dy}px,0)`;
                card.style.willChange = 'transform';
            });
            frame = requestAnimationFrame(() => {
                const duration = isMobile() ? 300 : 400;
                let remaining = moving.length;
                moving.forEach((entry) => {
                    const {card, original} = entry;
                    let ended = false;
                    entry.onEnd = (event) => {
                        if (ended || event.target !== card || event.propertyName !== 'transform') return;
                        ended = true;
                        if (--remaining === 0) finish();
                    };
                    card.addEventListener('transitionend', entry.onEnd);
                    card.style.transition = `transform ${duration}ms cubic-bezier(0.22, 0.61, 0.36, 1)`;
                    card.style.transform = original.transform;
                });
                // WebViews y pestañas ocultas pueden omitir transitionend.
                timer = setTimeout(finish, duration + 80);
            });
        });
    };

    const addMobileDeleteButton = (container, id) => {
        const mediaZone = container?.querySelector('.card-front .news-media-zone');
        if (!mediaZone || mediaZone.querySelector('.mobile-delete-btn') || !container.querySelector('.delete-btn')) return null;

        const button = document.createElement('button');
        button.className = 'mobile-delete-btn';
        button.type = 'button';
        button.setAttribute('aria-label', 'Eliminar noticia');
        button.title = 'Eliminar noticia';
        button.dataset.id = id || String(container.dataset.newsId || '').trim();
        mediaZone.appendChild(button);
        return button;
    };

    const isPointerInProtectedMediaZone = (container, pointerEvent) => {
        if (!container || !pointerEvent) return false;
        const mediaZone = container.querySelector('.news-media-zone');
        if (!mediaZone) return false;

        // La imagen cubre toda la tarjeta y el texto va encima, asi que la
        // zona que no gira es la imagen que queda a la vista: hasta el titulo.
        const containerRect = container.getBoundingClientRect();
        const title = container.querySelector('.card-front .news-title');
        const protectedBottom = title
            ? title.getBoundingClientRect().top
            : containerRect.top + mediaZone.offsetHeight;
        const bleed = 3;
        const x = pointerEvent.clientX;
        const y = pointerEvent.clientY;

        return x >= (containerRect.left - bleed) &&
            x <= (containerRect.right + bleed) &&
            y >= (containerRect.top - bleed) &&
            y <= protectedBottom;
    };

    const isPointerWithinCardBounds = (container, pointerEvent) => {
        if (!container || !pointerEvent) return false;
        const rect = container.getBoundingClientRect();
        const bleed = 1;
        const x = pointerEvent.clientX;
        const y = pointerEvent.clientY;

        return x >= (rect.left - bleed) &&
            x <= (rect.right + bleed) &&
            y >= (rect.top - bleed) &&
            y <= (rect.bottom + bleed);
    };

    const isCardActionTarget = (target) => !!target?.closest?.([
        'a',
        'button',
        'input',
        'textarea',
        'select',
        '[role="button"]',
        '.news-link',
        '.news-links',
        '.mobile-delete-btn',
    ].join(', '));

    const hasTextSelectionWithin = (container) => {
        const selection = window.getSelection?.();
        if (!selection || selection.isCollapsed || selection.rangeCount === 0) return false;
        if (!container) return true;

        const isNodeWithin = (node) => {
            if (!node) return false;
            const element = node.nodeType === 3 ? node.parentElement : node;
            return !!element && container.contains(element);
        };

        if (isNodeWithin(selection.anchorNode) || isNodeWithin(selection.focusNode)) return true;

        try {
            return selection.getRangeAt(0).intersectsNode(container);
        } catch (_) {
            return false;
        }
    };

    const isValidMobileTap = (state, container, {maxDuration = 500} = {}) => {
        if (!state || state.moved || state.selectionActiveAtStart) return false;
        if (state.startedAt && (Date.now() - state.startedAt) > maxDuration) return false;
        return !hasTextSelectionWithin(container);
    };

    const resetFlipState = (container) => {
        const card = container?.querySelector('.news-card');
        if (!card) return;
        if (card._flipUnlockTimer) {
            clearTimeout(card._flipUnlockTimer);
            card._flipUnlockTimer = null;
        }
        card.classList.remove('is-flipped', 'image-hover', 'delete-hover');
        container.classList.remove('pointer-delete-hover');
        delete card.dataset.hoverMode;
        delete card.dataset.flipLocked;
    };

    // Dos escalones: si falla la versión de Cloudflare (news_images.py), se
    // prueba el original del medio, y solo si ese también falla, la genérica.
    const useFallbackImage = (image) => {
        const originalSrc = image?.dataset?.originalSrc;
        if (originalSrc && image.dataset.originalTried !== 'true' && image.getAttribute('src') !== originalSrc) {
            image.dataset.originalTried = 'true';
            image.src = originalSrc;
            return;
        }
        const fallbackSrc = image?.dataset?.fallbackSrc;
        if (!image || !fallbackSrc || image.dataset.fallbackApplied === 'true') return;
        image.dataset.fallbackApplied = 'true';
        image.src = fallbackSrc;
    };

    // Precarga de imagenes ANTES de insertar tarjetas nuevas. Sin esto la
    // tarjeta entraba con el hueco vacio y la imagen aparecia despues, porque
    // el navegador no empieza a pedirla hasta que el <img> esta en la pagina.
    //
    // Recorre los mismos escalones que useFallbackImage (version de
    // Cloudflare -> original del medio) y devuelve, por clave, la URL que
    // cargo de verdad, para que la tarjeta nazca ya apuntando a ella.
    //
    // El plazo es para TODO el lote: lo que no llegue a tiempo se queda sin
    // entrada en el mapa y esa tarjeta se comporta como antes. Una imagen
    // lenta no puede retrasar la entrada de las demas mas que eso.
    //
    // Las Image se guardan en `preloadKeepAlive` hasta la tanda siguiente: lo
    // que hace que el <img> de la tarjeta pinte sin pedir nada es que la
    // imagen siga decodificada en memoria.
    let preloadKeepAlive = [];
    const preloadOne = (url) => new Promise((resolve) => {
        if (!url || typeof Image !== 'function') return resolve(null);
        const image = new Image();
        image.decoding = 'async';
        image.onload = () => {
            // decode() se lanza pero NO se espera: en una pestana en segundo
            // plano su promesa no se resuelve, y la tanda entera se quedaba
            // esperando hasta el plazo. Con la imagen ya descargada, el <img>
            // de la tarjeta (decoding=sync) la pinta en su primer fotograma.
            image.decode?.().catch(() => {});
            resolve(image);
        };
        image.onerror = () => resolve(null);
        image.src = url;
    });

    const preloadImages = (specs, {timeout = 2500} = {}) => {
        const ready = new Map();
        const kept = [];
        preloadKeepAlive = kept;
        const jobs = (specs || []).map(async ({key, src, originalSrc}) => {
            const candidates = [src, originalSrc].filter((url, index, all) => url && all.indexOf(url) === index);
            for (const url of candidates) {
                const image = await preloadOne(url);
                if (image) {
                    kept.push(image);
                    ready.set(key, url);
                    return;
                }
            }
        });
        if (!jobs.length) return Promise.resolve(ready);
        return new Promise((resolve) => {
            const timer = setTimeout(() => resolve(ready), timeout);
            Promise.all(jobs).then(() => {
                clearTimeout(timer);
                resolve(ready);
            });
        });
    };

    // Deja el <img> de una tarjeta AUN SIN INSERTAR apuntando a la URL ya
    // precargada. `eager` y `sync` porque la imagen ya esta en memoria: con
    // `lazy` y `async` el navegador puede pintar un fotograma sin ella.
    const usePreloadedImage = (container, url) => {
        const image = container?.querySelector?.('.news-image');
        if (!image || !url) return;
        if (image.getAttribute('src') !== url) {
            // Cargo el original, no la version de Cloudflare: se marca como
            // probado para que un fallo posterior vaya directo a la generica.
            image.dataset.originalTried = 'true';
            image.setAttribute('src', url);
        }
        image.setAttribute('loading', 'eager');
        image.setAttribute('decoding', 'sync');
    };

    const bindImageFallbacks = (root = document) => {
        root.querySelectorAll?.('.news-image').forEach((image) => {
            if (!image.isConnected) return;
            if (image.complete && image.naturalWidth === 0) useFallbackImage(image);
            if (image.dataset.newsCardBound === 'true') return;
            image.dataset.newsCardBound = 'true';
            image.addEventListener('load', () => fitCardText(image.closest('.news-card-container') || document), {once: true});
        });
    };

    const getLineHeight = (element) => {
        if (!element) return 0;
        const style = window.getComputedStyle(element);
        const lineHeight = Number.parseFloat(style.lineHeight);
        if (!Number.isNaN(lineHeight)) return lineHeight;
        const fontSize = Number.parseFloat(style.fontSize) || 16;
        return fontSize * 1.2;
    };

    const fitTitleToSummary = (scope = document) => {
        const candidates = [];
        scope.querySelectorAll?.('.card-front').forEach((front) => {
            const container = front.closest('.news-card-container');
            // Una tarjeta que entra o sale todavia no tiene su altura real. Si
            // se mide durante el colapso, el titulo queda limitado a una o dos
            // lineas incluso despues de recuperar su tamano normal.
            if (container?.classList.contains('is-inserting') ||
                container?.classList.contains('inserting') ||
                container?.classList.contains('collapsing')) return;

            const title = front.querySelector('.news-title');
            if (!title) return;
            candidates.push({ front, title });
        });
        if (!candidates.length) return;

        // Fase 1 (escritura en lote): quitar recorte previo.
        candidates.forEach(({ title }) => {
            title.classList.remove('is-title-clamped');
            title.style.removeProperty('--title-lines');
        });

        // Fase 2 (lectura en lote): medir sin intercalar escrituras (evita reflows por tarjeta).
        const toClamp = [];
        candidates.forEach(({ front, title }) => {
            const lineHeight = getLineHeight(title);
            if (!lineHeight) return;
            const overflow = front.scrollHeight - front.clientHeight;
            if (overflow <= 1) return;
            const naturalLines = Math.max(1, Math.ceil(title.scrollHeight / lineHeight));
            const targetLines = Math.max(1, Math.min(
                naturalLines - 1,
                Math.floor((title.scrollHeight - overflow) / lineHeight)
            ));
            toClamp.push({ front, title, lines: targetLines });
        });
        if (!toClamp.length) return;

        // Fase 3 (escritura en lote): aplicar el límite estimado de una vez.
        toClamp.forEach((item) => {
            item.title.style.setProperty('--title-lines', String(item.lines));
            item.title.classList.add('is-title-clamped');
        });

        // Ajuste fino opcional (1 lectura + 1 escritura) si el redondeo dejó 1 línea de sobra.
        const stillOverflowing = toClamp.filter(
            (item) => item.lines > 1 && item.front.scrollHeight > item.front.clientHeight + 1
        );
        stillOverflowing.forEach((item) => {
            item.title.style.setProperty('--title-lines', String(item.lines - 1));
        });
    };

    const fitDescriptionToCard = (scope = document) => {
        if (isMobile()) return;
        const descriptions = [];
        scope.querySelectorAll?.('.news-description').forEach((description) => {
            const container = description.closest('.news-card-container');
            if (container?.classList.contains('is-inserting') ||
                container?.classList.contains('inserting') ||
                container?.classList.contains('collapsing')) return;
            descriptions.push(description);
        });
        if (!descriptions.length) return;

        // Fase 1 (escritura), fase 2 (lectura), fase 3 (escritura).
        descriptions.forEach((description) => description.classList.remove('is-description-compact'));
        const overflowing = descriptions.filter(
            (description) => description.scrollHeight > description.clientHeight + 1
        );
        // Un solo escalón, de 15 a 14 px: es el mínimo del texto secundario
        // (ver --text-sm). Si a 14 no cabe, el cuadro ya tiene su propio scroll.
        overflowing.forEach((description) => description.classList.add('is-description-compact'));
    };

    const fitCardText = (scope = document) => {
        fitTitleToSummary(scope);
        fitDescriptionToCard(scope);
    };

    document.addEventListener('error', (event) => {
        if (event.target?.matches?.('.news-image')) useFallbackImage(event.target);
    }, true);

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', () => {
            bindImageFallbacks();
            fitCardText();
        });
    } else {
        bindImageFallbacks();
        fitCardText();
    }

    // Coalescar pasadas de ajuste de títulos: cada pasada fuerza reflows por
    // tarjeta, así que múltiples llamadas seguidas (load + resize) se agrupan
    // en una sola. Las imágenes que cargan tarde ya re-ajustan su propia
    // tarjeta vía bindImageFallbacks.
    let cardTextFitTimer = null;
    const scheduleCardTextFit = () => {
        if (cardTextFitTimer) clearTimeout(cardTextFitTimer);
        cardTextFitTimer = window.setTimeout(() => {
            cardTextFitTimer = null;
            fitCardText();
        }, 120);
    };

    window.addEventListener('load', scheduleCardTextFit);
    window.addEventListener('resize', scheduleCardTextFit);

    window.NewsCards = {
        isMobile,
        cards,
        activeCards,
        capturePositions,
        animateReposition,
        addMobileDeleteButton,
        isPointerInProtectedMediaZone,
        isPointerWithinCardBounds,
        isCardActionTarget,
        hasTextSelectionWithin,
        isValidMobileTap,
        resetFlipState,
        bindImageFallbacks,
        preloadImages,
        usePreloadedImage,
        fitTitleToSummary,
        fitDescriptionToCard,
        fitCardText,
    };
})();
