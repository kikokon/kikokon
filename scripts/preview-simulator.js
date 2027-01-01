(() => {
    if (document.querySelector('[data-tw-simulator-widget]')) return;

    const API_BASE = '/__tw/simulator/';
    const widget = document.createElement('div');
    widget.dataset.twSimulatorWidget = '';
    widget.style.cssText =
        'position:fixed;left:1rem;bottom:1rem;z-index:2147483646;color:#172135;font:13px/1.4 system-ui,-apple-system,sans-serif';

    const toggleBtn = document.createElement('button');
    toggleBtn.type = 'button';
    toggleBtn.textContent = 'Gerätesimulator';
    toggleBtn.style.cssText =
        'background:#172135;color:#fff;border:1px solid #334155;border-radius:999px;padding:.45rem .85rem;cursor:pointer;font:inherit;font-weight:600;box-shadow:0 2px 8px rgba(0,0,0,.2)';

    const panel = document.createElement('div');
    panel.hidden = true;
    panel.style.cssText =
        'margin-bottom:.5rem;background:#fff;border:1px solid #687386;border-radius:.5rem;padding:.75rem;width:min(22rem,90vw);max-height:55vh;overflow:auto;box-shadow:0 4px 16px rgba(0,0,0,.18)';

    const header = document.createElement('div');
    header.style.cssText = 'display:flex;justify-content:space-between;align-items:center;gap:.5rem;margin-bottom:.5rem';
    const title = document.createElement('strong');
    title.textContent = 'Gerätesimulator';
    const closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.textContent = '×';
    closeBtn.setAttribute('aria-label', 'Simulator-Leiste schließen');
    closeBtn.style.cssText = 'border:0;background:transparent;font-size:16px;cursor:pointer;padding:0 .25rem';
    header.append(title, closeBtn);

    const scenarioSelect = document.createElement('select');
    scenarioSelect.setAttribute('aria-label', 'Szenario wählen');
    scenarioSelect.style.cssText = 'width:100%;padding:.35rem;border:1px solid #94a3b8;border-radius:.35rem;margin-bottom:.5rem';

    const desc = document.createElement('div');
    desc.style.cssText = 'font-size:12px;color:#475569;margin-bottom:.5rem';

    const bodyBox = document.createElement('div');
    bodyBox.style.cssText = 'display:flex;flex-direction:column;gap:.4rem;font-size:12px';

    const reloadBtn = document.createElement('button');
    reloadBtn.type = 'button';
    reloadBtn.textContent = 'Ansicht neu laden';
    reloadBtn.style.cssText =
        'margin-top:.5rem;width:100%;padding:.35rem .5rem;border:1px solid #64748b;border-radius:.35rem;background:#f8fafc;cursor:pointer;font:inherit';
    reloadBtn.addEventListener('click', () => location.reload());

    panel.append(header, scenarioSelect, desc, bodyBox, reloadBtn);
    widget.append(panel, toggleBtn);
    document.body.append(widget);

    let currentState = null;

    function render(data) {
        currentState = data;
        const active = data.active_scenario || '';
        const list = Array.isArray(data.scenarios) ? data.scenarios : [];
        const faults = Array.isArray(data.faults) ? data.faults : [];
        toggleBtn.textContent =
            'Simulator: ' + (data.name || active || 'aktiv') + (faults.length ? ` (${faults.length} Störung)` : '');
        desc.textContent = data.description || '';

        scenarioSelect.textContent = '';
        for (const sc of list) {
            const opt = document.createElement('option');
            opt.value = sc.id;
            opt.textContent = sc.name + (sc.fault_count ? ` [${sc.fault_count} Störung]` : '');
            if (sc.id === active) opt.selected = true;
            scenarioSelect.append(opt);
        }

        bodyBox.textContent = '';
        const switches = data.switches && typeof data.switches === 'object' ? data.switches : {};
        const switchEntries = Object.entries(switches);
        if (switchEntries.length > 0) {
            const swTitle = document.createElement('div');
            swTitle.style.fontWeight = '600';
            swTitle.textContent = 'Schaltzustände';
            bodyBox.append(swTitle);
            for (const [key, val] of switchEntries) {
                const row = document.createElement('label');
                row.style.cssText = 'display:flex;justify-content:space-between;align-items:center;gap:.5rem;cursor:pointer';
                const span = document.createElement('span');
                span.textContent = key;
                const cb = document.createElement('input');
                cb.type = 'checkbox';
                cb.checked = Boolean(val);
                cb.addEventListener('change', async () => {
                    const res = await fetch(API_BASE + 'state', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ switches: { [key]: cb.checked } }),
                    });
                    if (res.ok) {
                        const updated = await res.json();
                        render(updated);
                        window.dispatchEvent(new CustomEvent('tw:simulator-changed', { detail: updated }));
                    }
                });
                row.append(span, cb);
                bodyBox.append(row);
            }
        }

        const meas = data.measurements && typeof data.measurements === 'object' ? data.measurements : {};
        const measEntries = Array.isArray(meas) ? meas.map((v, i) => [String(i), v]) : Object.entries(meas);
        if (measEntries.length > 0) {
            const mTitle = document.createElement('div');
            mTitle.style.fontWeight = '600';
            mTitle.textContent = 'Messwerte';
            bodyBox.append(mTitle);
            for (const [key, val] of measEntries.slice(0, 10)) {
                const row = document.createElement('div');
                row.style.cssText = 'display:flex;justify-content:space-between;gap:.5rem';
                const k = document.createElement('span');
                k.textContent = key;
                const v = document.createElement('code');
                v.textContent = typeof val === 'object' ? JSON.stringify(val) : String(val);
                row.append(k, v);
                bodyBox.append(row);
            }
        }

        if (faults.length > 0) {
            const fTitle = document.createElement('div');
            fTitle.style.cssText = 'font-weight:600;color:#b91c1c';
            fTitle.textContent = 'Aktive Störungen';
            bodyBox.append(fTitle);
            for (const f of faults) {
                const item = document.createElement('div');
                item.style.cssText = 'background:#fef2f2;border:1px solid #fecaca;border-radius:.25rem;padding:.25rem .4rem;color:#991b1b';
                item.textContent = typeof f === 'string' ? f : (f.message || f.code || JSON.stringify(f));
                bodyBox.append(item);
            }
        }
    }

    async function load() {
        try {
            const res = await fetch(API_BASE + 'scenarios', { cache: 'no-store' });
            if (!res.ok) return;
            render(await res.json());
        } catch {
            toggleBtn.textContent = 'Simulator offline';
        }
    }

    toggleBtn.addEventListener('click', () => {
        panel.hidden = !panel.hidden;
        if (!panel.hidden && !currentState) void load();
    });
    closeBtn.addEventListener('click', () => {
        panel.hidden = true;
    });
    scenarioSelect.addEventListener('change', async () => {
        const res = await fetch(API_BASE + 'scenario', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ scenario: scenarioSelect.value }),
        });
        if (res.ok) {
            const updated = await res.json();
            render(updated);
            window.dispatchEvent(new CustomEvent('tw:simulator-changed', { detail: updated }));
        }
    });

    void load();
})();
