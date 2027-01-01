import React from 'react';
import { basePath, withBase } from '../utils/basePath';

interface MarkdownViewerProps {
  content: string;
  maxHeight?: string;
  className?: string;
}

const renderInline = (text: string): React.ReactNode[] => {
  const tokens = text.split(/(`[^`]+`|\*\*[^*]+\*\*|\*[^*]+\*)/g);
  return tokens.map((tok, idx) => {
    if (tok.startsWith('`') && tok.endsWith('`') && tok.length >= 2) {
      return (
        <code
          key={idx}
          className="px-1 py-0.5 bg-gray-100 border-1 surface-border border-round text-xs font-mono text-900"
          style={{ overflowWrap: 'break-word' }}
        >
          {tok.slice(1, -1)}
        </code>
      );
    }
    if (tok.startsWith('**') && tok.endsWith('**') && tok.length >= 4) {
      return (
        <strong key={idx} className="font-bold text-900">
          {tok.slice(2, -2)}
        </strong>
      );
    }
    if (tok.startsWith('*') && tok.endsWith('*') && tok.length >= 2) {
      return (
        <em key={idx} className="italic">
          {tok.slice(1, -1)}
        </em>
      );
    }
    return tok;
  });
};

export const MarkdownViewer: React.FC<MarkdownViewerProps> = ({
  content,
  maxHeight,
  className = '',
}) => {
  const lines = (content || '').replace(/\r\n/g, '\n').split('\n');
  const blocks: React.ReactNode[] = [];

  let i = 0;
  while (i < lines.length) {
    const line = lines[i];

    // Fenced code block
    if (line.trimStart().startsWith('```')) {
      const lang = line.trimStart().slice(3).trim();
      const codeLines: string[] = [];
      i++;
      while (i < lines.length && !lines[i].trimStart().startsWith('```')) {
        codeLines.push(lines[i]);
        i++;
      }
      i++; // skip closing ```
      blocks.push(
        <div key={`code-${i}`} className="my-2">
          {lang && (
            <div className="text-xs font-mono text-400 bg-gray-900 px-3 pt-2 border-round-top">
              {lang}
            </div>
          )}
          <pre
            className={`m-0 p-3 bg-gray-900 text-purple-300 text-xs font-mono overflow-x-auto ${
              lang ? 'border-round-bottom' : 'border-round'
            }`}
          >
            {codeLines.join('\n')}
          </pre>
        </div>
      );
      continue;
    }

    // Horizontal rule
    if (/^\s*([-*_])\1{2,}\s*$/.test(line)) {
      blocks.push(<hr key={`hr-${i}`} className="my-2 border-top-1 surface-border border-none" />);
      i++;
      continue;
    }

    // Markdown image: ![alt](url)
    const imgMatch = line.trim().match(/^!\[([^\]]*)\]\((\/[^\s)]*|https?:\/\/[^\s)]+)\)$/i);
    if (imgMatch) {
      const [, altText, imgUrl] = imgMatch;
      let url: URL | undefined;
      try {
        url = new URL(imgUrl, document.baseURI);
      } catch {
        // Ungültige Bild-URLs bleiben wie gewöhnlicher Markdown-Text sichtbar.
      }
      if (url) {
        blocks.push(
          <div key={`img-${i}`} className="my-2">
            {url.origin === window.location.origin ? (
              <img
                src={withBase(basePath() && /^\/(api\/v1|media)\//.test(url.pathname) ? url.pathname + url.search + url.hash : imgUrl)}
                alt={altText || 'Dokumentations-Screenshot'}
                style={{ maxWidth: '100%', maxHeight: '420px', borderRadius: '6px', border: '1px solid var(--surface-border)' }}
              />
            ) : (
              <a href={url.href} target="_blank" rel="noopener noreferrer">
                {altText ? `${altText} – ` : ''}externes Bild laden
              </a>
            )}
          </div>
        );
        i++;
        continue;
      }
    }

    // Headings
    const headingMatch = line.match(/^(#{1,4})\s+(.*)$/);
    if (headingMatch) {
      const level = headingMatch[1].length;
      const text = headingMatch[2];
      const cls =
        level === 1
          ? 'text-base font-bold text-900 mt-3 mb-1'
          : level === 2
          ? 'text-sm font-bold text-900 mt-3 mb-1'
          : 'text-xs font-bold text-800 uppercase mt-2 mb-1';
      blocks.push(
        <div key={`h-${i}`} role="heading" aria-level={level} className={cls}>
          {renderInline(text)}
        </div>
      );
      i++;
      continue;
    }

    // Markdown table
    if (
      line.trim().startsWith('|') &&
      i + 1 < lines.length &&
      /^\s*\|[\s:-]+\|/.test(lines[i + 1])
    ) {
      const parseRow = (r: string) =>
        r
          .trim()
          .replace(/^\|/, '')
          .replace(/\|$/, '')
          .split('|')
          .map((c) => c.trim());
      const headers = parseRow(line);
      i += 2; // skip header + separator
      const rows: string[][] = [];
      while (i < lines.length && lines[i].trim().startsWith('|')) {
        rows.push(parseRow(lines[i]));
        i++;
      }
      blocks.push(
        <div key={`tbl-${i}`} className="overflow-x-auto my-2">
          <table className="w-full border-collapse text-xs border-1 surface-border">
            <thead>
              <tr className="bg-gray-100">
                {headers.map((h, hi) => (
                  <th
                    key={hi}
                    className="p-2 text-left font-bold text-800 border-1 surface-border"
                  >
                    {renderInline(h)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((r, ri) => (
                <tr key={ri} className="bg-white">
                  {r.map((cell, ci) => (
                    <td key={ci} className="p-2 text-700 border-1 surface-border">
                      {renderInline(cell)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
      continue;
    }

    // Unordered list
    if (/^\s*[-*+]\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*[-*+]\s+/, ''));
        i++;
      }
      blocks.push(
        <ul key={`ul-${i}`} className="m-0 my-1 pl-4 flex flex-column gap-1">
          {items.map((it, idx) => (
            <li key={idx} className="text-xs text-800 line-height-3">
              {renderInline(it)}
            </li>
          ))}
        </ul>
      );
      continue;
    }

    // Ordered list
    if (/^\s*\d+\.\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*\d+\.\s+/, ''));
        i++;
      }
      blocks.push(
        <ol key={`ol-${i}`} className="m-0 my-1 pl-4 flex flex-column gap-1">
          {items.map((it, idx) => (
            <li key={idx} className="text-xs text-800 line-height-3">
              {renderInline(it)}
            </li>
          ))}
        </ol>
      );
      continue;
    }

    // Blockquote
    if (line.trimStart().startsWith('> ')) {
      const quoteLines: string[] = [];
      while (i < lines.length && lines[i].trimStart().startsWith('> ')) {
        quoteLines.push(lines[i].trimStart().slice(2));
        i++;
      }
      blocks.push(
        <blockquote
          key={`bq-${i}`}
          className="m-0 my-2 pl-3 border-left-3 border-purple-500 text-xs text-700 italic"
        >
          {quoteLines.map((q, qi) => (
            <div key={qi}>{renderInline(q)}</div>
          ))}
        </blockquote>
      );
      continue;
    }

    // Blank line
    if (!line.trim()) {
      i++;
      continue;
    }

    // Paragraph
    const paraLines: string[] = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !lines[i].trimStart().startsWith('```') &&
      !lines[i].match(/^(#{1,4})\s+/) &&
      !/^\s*[-*+]\s+/.test(lines[i]) &&
      !/^\s*\d+\.\s+/.test(lines[i]) &&
      !lines[i].trimStart().startsWith('> ')
    ) {
      paraLines.push(lines[i]);
      i++;
    }
    blocks.push(
      <p key={`p-${i}`} className="m-0 my-1 text-xs text-800 line-height-3">
        {renderInline(paraLines.join(' '))}
      </p>
    );
  }

  return (
    <div
      className={`text-sm text-800 ${maxHeight ? 'overflow-y-auto pr-2' : ''} ${className}`}
      style={maxHeight ? { maxHeight, overflowWrap: 'break-word' } : { overflowWrap: 'break-word' }}
    >
      {blocks}
    </div>
  );
};
