import { describe, expect, it } from 'vitest';

const readCss = (path: string) =>
  (
    globalThis as unknown as {
      process: { getBuiltinModule: (id: string) => { readFileSync: (p: string, enc: string) => string } };
    }
  ).process
    .getBuiltinModule('node:fs')
    .readFileSync(path, 'utf8');

// TW-563: Eine gemeinsame mobile Regel statt Einzelkorrekturen je Komponente.
describe('theme.css: mobile Mindest-Trefferfläche 44 × 44 px (TW-563)', () => {
  const css = readCss('src/theme.css');
  const block = css.match(/\/\* TW-563[\s\S]*?@media \(max-width: 575\.98px\) \{([\s\S]*?)\n\}/);

  it('legt die Regel als eigenen Block unterhalb von sm (576 px) an', () => {
    expect(block).not.toBeNull();
  });

  it('gibt Knöpfen, Eingabefeldern, Dropdowns und MultiSelects mobil mindestens 44 px Höhe', () => {
    const rules = (block as RegExpMatchArray)[1];
    const minHeightRule = rules.match(/([^{}]*)\{[^}]*min-height: 44px !important;[^}]*\}/);
    expect(minHeightRule).not.toBeNull();
    const selectors = (minHeightRule as RegExpMatchArray)[1];
    for (const sel of ['html .p-button', 'html .p-inputtext', 'html .p-dropdown', 'html .p-multiselect', 'html .p-selectbutton .p-button']) {
      expect(selectors).toContain(sel);
    }
    // Das Label im Dropdown wächst nicht zusätzlich (sonst 44 px + Rahmen)
    expect(selectors).toContain('html .p-inputtext:not(.p-dropdown-label)');
  });

  it('macht Icon-Knöpfe mobil mindestens 44 px breit und zentriert Dropdown-Inhalte', () => {
    const rules = (block as RegExpMatchArray)[1];
    expect(rules).toMatch(/html \.p-button\.p-button-icon-only \{[^}]*min-width: 44px !important;/);
    expect(rules).toMatch(/html \.p-dropdown,\s*html \.p-multiselect \{[^}]*align-items: center;/);
  });

  it('lässt Desktop unverändert: keine 44-px-Mindesthöhe für .p-button außerhalb einer Media Query', () => {
    const outside = css.replace(/@media[^{]*\{(?:[^{}]*\{[^}]*\})*\s*\}/g, '');
    expect(outside).not.toMatch(/\.p-button[^{]*\{[^}]*min-height: 44px/);
  });
});

describe('theme.css: mobile Touch-Ziele für Passwort-Umschalter, Reiter und Tabellen-Aufklapppfeil (TW-586)', () => {
  const css = readCss('src/theme.css');
  const block = css.match(/\/\* TW-586[\s\S]*?@media \(max-width: 575\.98px\) \{([\s\S]*?)\n\}/);

  it('legt die Regeln unterhalb von sm (576 px) an', () => {
    expect(block).not.toBeNull();
  });

  it('vergrößert Passwort-Anzeigen-Schalter, TabView-Reiter und Tabellen-Expander mobil auf mindestens 44 × 44 px', () => {
    const rules = (block as RegExpMatchArray)[1];
    expect(rules).toMatch(
      /html \.p-password \.p-password-show-icon,\s*html \.p-password \.p-password-hide-icon \{[^}]*width: 44px;[^}]*height: 44px;/
    );
    expect(rules).toMatch(/html \.p-tabview \.p-tabview-nav li \.p-tabview-nav-link \{[^}]*min-height: 44px/);
    expect(rules).toMatch(
      /html \.p-datatable \.p-datatable-tbody > tr > td \.p-row-toggler \{[^}]*min-width: 44px;[^}]*min-height: 44px;/
    );
  });

  it('lässt Desktop unverändert: keine 44-px-Größen für Passwort-Icon, Tab-Reiter oder Row-Toggler außerhalb einer Media Query', () => {
    const outside = css.replace(/@media[^{]*\{(?:[^{}]*\{[^}]*\})*\s*\}/g, '');
    expect(outside).not.toMatch(/\.p-password-show-icon[^{]*\{[^}]*width: 44px/);
    expect(outside).not.toMatch(/\.p-tabview-nav-link[^{]*\{[^}]*min-height: 44px/);
    expect(outside).not.toMatch(/\.p-row-toggler[^{]*\{[^}]*min-width: 44px/);
  });
});

describe('theme.css: umbrechende Umschaltleisten & mobile TabView-Reiter (TW-584)', () => {
  const css = readCss('src/theme.css');

  it('definiert die gemeinsame Klasse .tw-toggle-bar mit Umbruch und ohne Button-Stauchung', () => {
    expect(css).toMatch(/\.tw-toggle-bar\s*\{[^}]*display:\s*flex;[^}]*flex-wrap:\s*wrap;[^}]*max-width:\s*100%;/);
    expect(css).toMatch(/\.tw-toggle-bar\s*>\s*\.p-button\s*\{[^}]*flex-shrink:\s*0;[^}]*max-width:\s*100%;/);
  });

  it('bricht TabView-Reiter unterhalb von 576 px um statt horizontal zu scrollen', () => {
    const block = css.match(/\/\* TW-584: TabView[\s\S]*?@media \(max-width: 575\.98px\) \{([\s\S]*?)\n\}/);
    expect(block).not.toBeNull();
    const rules = (block as RegExpMatchArray)[1];
    expect(rules).toMatch(/html \.p-tabview \.p-tabview-nav-content\s*\{[^}]*overflow-x:\s*visible;/);
    expect(rules).toMatch(/html \.p-tabview \.p-tabview-nav\s*\{[^}]*flex-wrap:\s*wrap;[^}]*overflow-x:\s*visible;/);
    expect(rules).toMatch(/html \.p-tabview \.p-tabview-nav li \.p-tabview-nav-link\s*\{[^}]*white-space:\s*normal;[^}]*max-width:\s*100%;/);
    expect(rules).toMatch(/html \.p-tabview \.p-tabview-nav li \.p-tabview-title\s*\{[^}]*white-space:\s*normal;/);
    // Keine alte Regel, die .p-tabview-nav wieder auf nowrap + horizontales Scrollen zwingt
    expect(css).not.toMatch(/\.p-tabview\s+\.p-tabview-nav\s*\{[^}]*flex-wrap:\s*nowrap/);
    expect(css).not.toMatch(/\.p-tabview\s+\.p-tabview-nav\s*\{[^}]*overflow-x:\s*auto/);
  });

  it('lässt Desktop-TabView unverändert (kein Umbruch außerhalb der Media Query)', () => {
    const outside = css.replace(/@media[^{]*\{(?:[^{}]*\{[^}]*\})*\s*\}/g, '');
    expect(outside).not.toMatch(/\.p-tabview-nav[^{]*\{[^}]*flex-wrap:\s*wrap/);
  });
});

describe('theme.css: gestapelte Tabellen-Karten unter 576 px (TW-587)', () => {
  const css = readCss('src/theme.css');
  const block = css.match(/\/\* TW-587[\s\S]*?@media \(max-width: 575\.98px\) \{([\s\S]*?)\n\}/);

  it('legt die Kartenregeln für .p-datatable-responsive-stack unterhalb von sm (576 px) an', () => {
    expect(block).not.toBeNull();
    const rules = (block as RegExpMatchArray)[1];
    expect(rules).toMatch(/html \.p-datatable\.p-datatable-responsive-stack > \.p-datatable-wrapper\s*\{[^}]*overflow:\s*visible;/);
    expect(rules).toMatch(/html \.p-datatable\.p-datatable-responsive-stack \.p-datatable-table\s*\{[^}]*width:\s*100% !important;[^}]*min-width:\s*0 !important;/);
    expect(rules).toMatch(/html \.p-datatable\.p-datatable-responsive-stack \.p-datatable-thead[\s\S]*?\{[^}]*display:\s*none;/);
    expect(rules).toMatch(/html \.p-datatable\.p-datatable-responsive-stack \.p-datatable-tbody > tr > td > \.p-column-title\s*\{[^}]*display:\s*block;/);
    expect(rules).toMatch(/html \.p-datatable\.p-datatable-responsive-stack \.p-datatable-tbody > tr\s*\{[^}]*display:\s*flex;[^}]*flex-direction:\s*column;/);
    expect(rules).toMatch(
      /html \.p-datatable\.p-datatable-responsive-stack \.p-datatable-tbody > tr > td\s*\{[^}]*width:\s*100% !important;[^}]*min-width:\s*0 !important;[^}]*max-width:\s*100% !important;[^}]*overflow-wrap:\s*anywhere;/
    );
    expect(rules).toMatch(
      /html \.p-datatable\.p-datatable-responsive-stack \.p-datatable-tbody > tr\.p-datatable-row-expansion > td[\s\S]*?\{[^}]*display:\s*block !important;/
    );
  });

  it('lässt Desktop-Tabellen unverändert (keine Kartenregeln außerhalb einer Media Query)', () => {
    const outside = css.replace(/@media[^{]*\{(?:[^{}]*\{[^}]*\})*\s*\}/g, '');
    expect(outside).not.toMatch(/\.p-datatable-responsive-stack/);
  });
});

describe('theme.css: Umbruch für Inline-Code (TW-637)', () => {
  const css = readCss('src/theme.css');

  it('bricht lange Pfade und Befehle in Inline-Code um, ohne Codeblöcke in <pre> zu ändern', () => {
    expect(css).toMatch(/:not\(pre\)\s*>\s*code\s*\{[^}]*overflow-wrap:\s*anywhere;/);
  });
});

describe('AutomationOverviewPanel.css: Umbruch mitten im Wort nur in der Handy-Ansicht (TW-778)', () => {
  const css = readCss('src/components/AutomationOverviewPanel.css');

  it('lässt Wörter in der Tabelle ab 576 px ganz', () => {
    const desktop = css.match(/@media \(min-width: 576px\) \{([\s\S]*?)\n\}/);
    expect(desktop?.[1]).toMatch(/\.automation-overview \.p-datatable \{[^}]*overflow-wrap: break-word;/);
    expect(desktop?.[1]).not.toMatch(/anywhere|word-break/);
  });
});

describe('theme.css: Formulare bleiben in ihrer Karte (TW-858)', () => {
  const css = readCss('src/theme.css');

  it('lässt fieldset schmaler werden als sein Inhalt', () => {
    expect(css).toMatch(/html fieldset \{\s*min-width: 0;/);
  });

  it('bricht ausgewählte Einträge im MultiSelect um, auch einzelne sehr lange', () => {
    expect(css).toMatch(/html \.p-multiselect\.p-multiselect-chip \.p-multiselect-label \{[^}]*flex-wrap: wrap;[^}]*white-space: normal;/);
    expect(css).toMatch(/html \.p-multiselect\.p-multiselect-chip \.p-multiselect-token \{[^}]*max-width: 100%;/);
  });
});
