(() => {
    const config = document.currentScript?.dataset;
    const alias = config?.apexAlias?.toLowerCase();
    const apexScope = /^twpr-[a-f0-9]{32}-[a-f0-9]{40}$/.test(alias) ? alias : null;
    const scope = apexScope || config?.scope;
    const proxyPath = apexScope ? '/__tw/apex/' + apexScope + '/' : '/__tw/';
    if (!scope || document.querySelector('[data-tw-feedback-widget]')) return;

    const fragment = new URLSearchParams(location.hash.slice(1));
    const received = fragment.get('tw-feedback');
    const storageKey = 'tw-feedback:' + scope;
    const validToken = /^[A-Za-z0-9_-]{43}$/;
    let token = received;
    if (received !== null) {
        if (!validToken.test(received) || fragment.get('tw-scope') !== scope) return;
        history.replaceState(history.state, '', location.pathname + location.search);
        try { sessionStorage.setItem(storageKey, token); } catch { /* Storage kann gesperrt sein. */ }
    } else {
        try { token = sessionStorage.getItem(storageKey); } catch { return; }
        if (!token || !validToken.test(token)) return;
    }

    const STORY_MARKER = '[data-tw-story]';
    const storyKey = /^TW-[1-9][0-9]{0,9}$/;
    function request(path, payload) {
        const options = {
            method: 'GET',
            credentials: 'omit',
            redirect: 'error',
            cache: 'no-store',
            headers: { Authorization: 'Bearer ' + token },
        };
        if (payload) {
            options.method = 'POST';
            options.headers['Content-Type'] = 'application/json';
            options.body = JSON.stringify(payload);
        }
        return fetch(new URL(proxyPath + path, location.origin), options);
    }

    function button(text, onClick) {
        const element = document.createElement('button');
        element.type = 'button';
        element.textContent = text;
        if (onClick) element.addEventListener('click', onClick);
        return element;
    }

    function pageContext() {
        const hashRoute = /^#!?\//.test(location.hash) ? location.hash.split('?')[0] : '';
        const apexPage = location.pathname.endsWith('/f')
            ? new URLSearchParams(location.search).get('p')?.match(/^([\w-]+:[\w-]+)(?::|$)/)?.[1]
            : null;
        return {
            page: (location.pathname + (apexPage ? '?p=' + apexPage : hashRoute)).slice(0, 2048),
            viewport: { width: innerWidth, height: innerHeight },
        };
    }

    function clickContext(element) {
        const markers = [];
        const path = [];
        while (element) {
            const marker = element.getAttribute('data-tw-story')?.trim();
            if (storyKey.test(marker) && markers.length < 128) markers.push(marker);

            const tag = element.localName;
            let position = 1;
            for (let sibling = element.previousElementSibling; sibling; sibling = sibling.previousElementSibling) {
                if (sibling.localName === tag && sibling.namespaceURI === element.namespaceURI) position++;
            }
            path.unshift(tag + ':nth-of-type(' + position + ')');
            element = element.parentElement || element.getRootNode().host;
        }
        return { ...pageContext(), target: path.join(' > ').slice(-1024), markers };
    }

    const widget = document.createElement('div');
    widget.dataset.twFeedbackWidget = '';
    widget.style.cssText = 'position:fixed;right:1rem;bottom:1rem;z-index:2147483647;color:#172135;font:14px system-ui';
    const tools = document.createElement('div');
    tools.style.cssText = 'background:white;border:1px solid #687386;border-radius:.5rem;padding:.5rem;max-width:min(24rem,90vw);max-height:45vh;overflow:auto';
    const storyList = document.createElement('ul');
    storyList.hidden = true;
    const help = document.createElement('div');
    help.setAttribute('role', 'status');
    const highlights = document.createElement('div');
    highlights.style.cssText = 'pointer-events:none;position:fixed;inset:0;overflow:hidden';
    widget.append(highlights, tools);
    tools.append(storyList, help);

    const dialog = document.createElement('dialog');
    dialog.setAttribute('aria-label', 'Vorschau-Feedback');
    const form = document.createElement('form');
    const label = document.createElement('label');
    label.textContent = 'Ihre Rückmeldung';
    const message = document.createElement('textarea');
    message.rows = 5;
    message.cols = 36;
    message.required = true;
    message.maxLength = 4000;
    label.append(document.createElement('br'), message);
    const status = document.createElement('p');
    status.setAttribute('role', 'status');
    const screenshotPreview = document.createElement('img');
    screenshotPreview.alt = 'Screenshot zur Rückmeldung';
    screenshotPreview.style.cssText = 'display:block;max-width:100%;max-height:20vh';
    const upload = document.createElement('input');
    upload.type = 'file';
    upload.accept = 'image/png,image/jpeg,image/webp';
    upload.setAttribute('aria-label', 'Screenshot auswählen');
    const send = button('Senden');
    send.type = 'submit';

    let context = {};
    let screenshot;
    let selecting;
    let captureBusy = false;
    let sending = false;
    let enabled = false;

    const start = button('Vorschau-Feedback', () => {
        if (selecting) {
            selecting.abort();
            return;
        }
        const controller = new AbortController();
        selecting = controller;
        help.textContent = 'Klicken Sie auf die Stelle, zu der Sie Feedback geben möchten.';
        general.hidden = false;
        start.textContent = 'Auswahl abbrechen';
        controller.signal.addEventListener('abort', () => {
            selecting = undefined;
            start.textContent = 'Vorschau-Feedback';
            general.hidden = true;
            help.textContent = '';
        });
        document.addEventListener('keydown', (event) => {
            if (event.key === 'Escape') controller.abort();
        }, { signal: controller.signal });
        window.addEventListener('click', (event) => {
            if (event.composedPath().includes(widget)) return;
            const element = event.composedPath().find((node) => node instanceof Element);
            if (!element) return;
            event.preventDefault();
            event.stopImmediatePropagation();
            openFeedback(clickContext(element));
        }, { capture: true, signal: controller.signal });
    });
    const general = button('Allgemeine Rückmeldung', () => openFeedback(pageContext()));
    general.hidden = true;
    const toggle = button('Storys hervorheben', () => {
        enabled = !enabled;
        toggle.setAttribute('aria-pressed', String(enabled));
        storyList.hidden = !enabled;
        if (enabled) {
            help.textContent = 'Storys werden geladen …';
            void manifest.then((data) => {
                if (!enabled) return;
                help.textContent = data ? '' : 'Story-Titel konnten nicht geladen werden.';
                refreshHighlights();
            });
        } else {
            highlights.replaceChildren();
            help.textContent = '';
        }
    });
    toggle.setAttribute('aria-pressed', 'false');
    tools.append(start, general, toggle);
    widget.append(dialog);
    document.body.append(widget);

    function setScreenshot(data) {
        screenshot = data;
        if (data) screenshotPreview.src = 'data:image/jpeg;base64,' + data;
        else screenshotPreview.removeAttribute('src');
        removeScreenshot.hidden = !data;
        screenshotPreview.style.display = data ? 'block' : 'none';
    }

    function openFeedback(newContext) {
        selecting?.abort();
        context = newContext;
        message.value = '';
        upload.value = '';
        status.textContent = '';
        setScreenshot(undefined);
        dialog.showModal();
        message.focus();
    }

    const mark = button('Bereich markieren', () => {
        if (sending) return;
        dialog.close();
        const layer = document.createElement('div');
        layer.style.cssText = 'position:fixed;inset:0;cursor:crosshair;touch-action:none';
        const instruction = 'Ziehen Sie einen Rahmen. Escape bricht ab.';
        layer.setAttribute('aria-label', instruction);
        layer.tabIndex = 0;
        const tip = document.createElement('div');
        tip.textContent = instruction;
        tip.style.cssText = 'position:absolute;top:1rem;left:1rem;background:white;padding:.5rem;pointer-events:none';
        const box = document.createElement('div');
        box.style.cssText = 'position:absolute;pointer-events:none;border:2px solid #005ac1;background:#005ac126;box-sizing:border-box';
        box.hidden = true;
        layer.append(box, tip);
        widget.append(layer);
        layer.focus();
        const viewport = pageContext().viewport;
        let origin;
        let pointer;
        const point = (event) => ({
            x: Math.max(0, Math.min(event.clientX, viewport.width)),
            y: Math.max(0, Math.min(event.clientY, viewport.height)),
        });
        const rectangle = (event) => {
            const end = point(event);
            return {
                x: Math.round(Math.min(origin.x, end.x)),
                y: Math.round(Math.min(origin.y, end.y)),
                width: Math.round(Math.abs(origin.x - end.x)),
                height: Math.round(Math.abs(origin.y - end.y)),
            };
        };
        function finish(area) {
            listeners.abort();
            layer.remove();
            if (area?.width && area?.height) {
                context.viewport = viewport;
                context.area = area;
                status.textContent = 'Bereich markiert.';
            }
            dialog.showModal();
        }
        const listeners = new AbortController();
        const options = { signal: listeners.signal };
        document.addEventListener('pointerdown', (event) => {
            if (pointer !== undefined || event.button !== 0) return;
            origin = point(event);
            pointer = event.pointerId ?? 0;
            layer.setPointerCapture?.(pointer);
            box.hidden = false;
        }, options);
        document.addEventListener('pointermove', (event) => {
            if (!origin || (event.pointerId ?? 0) !== pointer) return;
            const { x, y, width, height } = rectangle(event);
            Object.assign(box.style, { left: x + 'px', top: y + 'px', width: width + 'px', height: height + 'px' });
        }, options);
        document.addEventListener('pointerup', (event) => {
            if (origin && (event.pointerId ?? 0) === pointer) finish(rectangle(event));
        }, options);
        document.addEventListener('pointercancel', () => finish(), options);
        document.addEventListener('keydown', (event) => {
            if (event.key === 'Escape') finish();
        }, options);
    });

    function encodeScreenshot(source, width, height) {
        const canvas = document.createElement('canvas');
        let scale = Math.min(1, 1600 / Math.max(width, height));
        for (let attempt = 0; attempt < 4; attempt++) {
            canvas.width = Math.max(1, Math.round(width * scale));
            canvas.height = Math.max(1, Math.round(height * scale));
            canvas.getContext('2d').drawImage(source, 0, 0, canvas.width, canvas.height);
            const data = canvas.toDataURL('image/jpeg', 0.8).split(',')[1];
            if (data && data.length <= 4 * Math.floor((512 * 1024) / 3)) return data;
            scale *= 0.7;
        }
        throw new Error('Screenshot zu groß');
    }

    async function acquireScreenshot(capture) {
        if (captureBusy || sending) return;
        captureBusy = true;
        mark.disabled = upload.disabled = captureTab.disabled = removeScreenshot.disabled = send.disabled = true;
        try {
            setScreenshot(await capture());
            status.textContent = 'Screenshot hinzugefügt.';
        } catch {
            status.textContent = 'Screenshot konnte nicht übernommen werden. Wählen Sie eine Bilddatei aus.';
        } finally {
            captureBusy = false;
            mark.disabled = upload.disabled = captureTab.disabled = removeScreenshot.disabled = send.disabled = false;
        }
    }

    const captureTab = button('Vorschau-Tab aufnehmen', () => acquireScreenshot(async () => {
        widget.style.visibility = 'hidden';
        dialog.close();
        let stream;
        try {
            stream = await navigator.mediaDevices.getDisplayMedia({
                video: { displaySurface: 'browser' },
                audio: false,
                preferCurrentTab: true,
                monitorTypeSurfaces: 'exclude',
            });
            if (stream.getVideoTracks()[0]?.getSettings().displaySurface !== 'browser') {
                throw new Error('Bitte einen Browser-Tab auswählen.');
            }
            const video = document.createElement('video');
            video.muted = true;
            video.srcObject = stream;
            await video.play();
            return encodeScreenshot(video, video.videoWidth, video.videoHeight);
        } finally {
            stream?.getTracks().forEach((track) => track.stop());
            widget.style.visibility = '';
            dialog.showModal();
        }
    }));
    captureTab.hidden = !navigator.mediaDevices?.getDisplayMedia;
    upload.addEventListener('change', () => {
        const file = upload.files[0];
        if (!file) return;
        void acquireScreenshot(async () => {
            const url = URL.createObjectURL(file);
            try {
                const image = new Image();
                image.src = url;
                await image.decode();
                return encodeScreenshot(image, image.naturalWidth, image.naturalHeight);
            } finally {
                URL.revokeObjectURL(url);
                upload.value = '';
            }
        });
    });
    const removeScreenshot = button('Screenshot entfernen', () => {
        if (sending) return;
        setScreenshot(undefined);
        status.textContent = '';
    });
    const screenshotLabel = document.createElement('label');
    screenshotLabel.textContent = 'Screenshot auswählen';
    screenshotLabel.append(upload);
    form.append(label, mark, captureTab, screenshotLabel, screenshotPreview, removeScreenshot, status, send,
        button('Schließen', () => {
            if (!sending && !captureBusy) dialog.close();
        }));
    dialog.append(form);
    dialog.addEventListener('cancel', (event) => {
        if (sending || captureBusy) event.preventDefault();
    });

    async function submit(payload) {
        try {
            const response = await request('feedback', payload);
            if (response.status === 201) return '';
            if (response.status === 401) {
                try { sessionStorage.removeItem(storageKey); } catch { /* Storage kann gesperrt sein. */ }
                return 'Dieser Freigabelink ist nicht mehr gültig.';
            }
            if (response.status === 429) return 'Bitte warten Sie eine Minute und versuchen Sie es erneut.';
        } catch { /* Die Eingaben bleiben für einen erneuten Versuch erhalten. */ }
        return 'Die Rückmeldung konnte nicht gesendet werden.';
    }

    form.addEventListener('submit', async (event) => {
        event.preventDefault();
        if (!message.value.trim() || sending || captureBusy) return;
        sending = send.disabled = true;
        const error = await submit({ ...context, message: message.value.trim(), screenshot });
        sending = send.disabled = false;
        status.textContent = error || 'Danke für Ihre Rückmeldung.';
        if (!error) {
            message.value = '';
            setScreenshot(undefined);
        }
    });

    let titles;
    const manifest = request('tw-stories.json')
        .then((response) => response.ok ? response.json() : null)
        .then((data) => {
            titles = data;
            return data;
        })
        .catch(() => null);
    const added = new Set();
    function refreshHighlights() {
        if (!enabled || !titles) return;
        const visibleStories = new Set();
        const outlines = document.createDocumentFragment();
        for (const element of document.querySelectorAll(STORY_MARKER)) {
            const key = element.getAttribute('data-tw-story').trim();
            if (!Object.hasOwn(titles, key)) continue;
            const { left, top, width, height } = element.getBoundingClientRect();
            if (width <= 0 || height <= 0 || left >= innerWidth || top >= innerHeight || left + width <= 0 || top + height <= 0) continue;
            visibleStories.add(key);
            const outline = document.createElement('div');
            outline.style.cssText = 'position:absolute;outline:2px solid #005ac1;color:white';
            Object.assign(outline.style, { left: left + 'px', top: top + 'px', width: width + 'px', height: height + 'px' });
            const tag = document.createElement('span');
            tag.style.cssText = 'position:absolute;top:0;left:0;background:#005ac1;padding:.12rem .35rem';
            tag.textContent = titles[key];
            outline.append(tag);
            outlines.append(outline);
        }
        highlights.replaceChildren(outlines);
        const keys = apexScope || scope.startsWith('pr-') ? Object.keys(titles) : [...visibleStories];
        for (const row of storyList.children) row.hidden = !keys.includes(row.dataset.story);
        for (const key of keys) {
            if (added.has(key)) continue;
            added.add(key);
            const row = document.createElement('li');
            row.dataset.story = key;
            const recommend = button('Passt so', async () => {
                recommend.disabled = true;
                const error = await submit({ kind: 'recommendation', story: key, ...pageContext() });
                recommend.disabled = !error;
                help.textContent = error || 'Empfehlung gesendet. Die Freigabe erteilt der Product Owner.';
            });
            recommend.setAttribute('aria-label', 'Passt so für ' + key + ' ' + titles[key]);
            row.append(titles[key] + ' ', recommend);
            storyList.append(row);
        }
        storyList.hidden = keys.length === 0;
    }

    let frame;
    function scheduleHighlights() {
        if (!enabled || frame !== undefined) return;
        frame = requestAnimationFrame(() => {
            frame = undefined;
            refreshHighlights();
        });
    }
    window.addEventListener('scroll', scheduleHighlights, true);
    window.addEventListener('resize', scheduleHighlights);
    new MutationObserver((mutations) => {
        if (mutations.some(({ target }) => !widget.contains(target))) scheduleHighlights();
    }).observe(document.body, { childList: true, subtree: true, attributes: true });
})();
