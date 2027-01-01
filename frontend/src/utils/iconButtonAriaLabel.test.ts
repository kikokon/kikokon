import ts from 'typescript';
import { describe, expect, it } from 'vitest';

const SOURCE_FILES = import.meta.glob<string>(
  ['../**/*.{ts,tsx}', '!../**/*.test.{ts,tsx}'],
  { query: '?raw', import: 'default', eager: true },
);

function hasNonEmptyJsxValue(attr: ts.JsxAttribute): boolean {
  const init = attr.initializer;
  if (!init) return false;
  if (ts.isStringLiteral(init)) {
    return init.text.trim().length > 0;
  }
  if (ts.isJsxExpression(init)) {
    const expr = init.expression;
    if (!expr) return false;
    if (ts.isStringLiteral(expr) || ts.isNoSubstitutionTemplateLiteral(expr)) {
      return expr.text.trim().length > 0;
    }
    if (expr.kind === ts.SyntaxKind.NullKeyword) return false;
    if (ts.isIdentifier(expr) && expr.text === 'undefined') return false;
    return true;
  }
  return true;
}

function getAttrName(attr: ts.JsxAttribute): string {
  return ts.isIdentifier(attr.name) ? attr.name.text : attr.name.getText();
}

export function findUnnamedIconButtons(source: string, filePath: string): string[] {
  const sourceFile = ts.createSourceFile(
    filePath,
    source,
    ts.ScriptTarget.Latest,
    true,
    filePath.endsWith('.tsx') ? ts.ScriptKind.TSX : ts.ScriptKind.TS,
  );
  const offenders: string[] = [];

  function visit(node: ts.Node): void {
    if (ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node)) {
      if (ts.isIdentifier(node.tagName) && node.tagName.text === 'Button') {
        let hasIcon = false;
        let hasLabel = false;
        let hasAriaLabel = false;

        for (const prop of node.attributes.properties) {
          if (!ts.isJsxAttribute(prop)) continue;
          const name = getAttrName(prop);
          if (name === 'icon' && hasNonEmptyJsxValue(prop)) hasIcon = true;
          if (name === 'label' && hasNonEmptyJsxValue(prop)) hasLabel = true;
          if (name === 'aria-label' && hasNonEmptyJsxValue(prop)) hasAriaLabel = true;
        }

        if (hasIcon && !hasLabel && !hasAriaLabel) {
          const { line } = sourceFile.getLineAndCharacterOfPosition(node.getStart(sourceFile));
          offenders.push(`${filePath}:${line + 1}`);
        }
      }
    }
    ts.forEachChild(node, visit);
  }

  visit(sourceFile);
  return offenders;
}

describe('TW-585: Symbol-Knöpfe haben einen zugänglichen Namen', () => {
  it('findet ein absichtlich eingebautes Gegenbeispiel ohne label und aria-label', () => {
    const sample = `
      export function Sample() {
        return (
          <div>
            {/* <Button icon="pi pi-refresh" /> */}
            <Button icon="pi pi-refresh" onClick={() => {}} />
            <Button icon="pi pi-trash" tooltip="Löschen" onClick={() => {}} />
            <Button icon="pi pi-times" aria-label="   " onClick={() => {}} />
            <Button icon="pi pi-check" aria-label="Bestätigen" onClick={() => {}} />
            <Button icon="pi pi-plus" label="Hinzufügen" onClick={() => {}} />
          </div>
        );
      }
    `;

    expect(findUnnamedIconButtons(sample, 'Sample.tsx')).toEqual([
      'Sample.tsx:6',
      'Sample.tsx:7',
      'Sample.tsx:8',
    ]);
  });

  it('enthält in frontend/src keinen <Button> mit icon ohne label und ohne aria-label', () => {
    const entries = Object.entries(SOURCE_FILES);
    expect(entries.length).toBeGreaterThan(20);

    const offenders: string[] = [];
    for (const [file, content] of entries) {
      offenders.push(...findUnnamedIconButtons(content, file));
    }

    expect(offenders).toEqual([]);
  });
});
