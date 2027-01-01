function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function formatInlineMarkdown(raw: string): string {
  let out = escapeHtml(raw);
  out = out.replace(/`([^`]+)`/g, '<code>$1</code>');
  out = out.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  out = out.replace(/\*([^*]+)\*/g, '<em>$1</em>');
  out = out.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noreferrer">$1</a>');
  return out;
}

export function markdownToHtmlBody(markdown: string): string {
  const lines = markdown.replace(/\r\n/g, '\n').split('\n');
  const html: string[] = [];
  let inList = false;

  const closeList = () => {
    if (inList) {
      html.push('</ul>');
      inList = false;
    }
  };

  for (const line of lines) {
    const trimmed = line.trim();
    if (!trimmed) {
      closeList();
      continue;
    }
    if (trimmed === '---' || trimmed === '***') {
      closeList();
      html.push('<hr />');
      continue;
    }
    const h3 = trimmed.match(/^###\s+(.+)$/);
    if (h3) {
      closeList();
      html.push(`<h3>${formatInlineMarkdown(h3[1])}</h3>`);
      continue;
    }
    const h2 = trimmed.match(/^##\s+(.+)$/);
    if (h2) {
      closeList();
      html.push(`<h2>${formatInlineMarkdown(h2[1])}</h2>`);
      continue;
    }
    const h1 = trimmed.match(/^#\s+(.+)$/);
    if (h1) {
      closeList();
      html.push(`<h1>${formatInlineMarkdown(h1[1])}</h1>`);
      continue;
    }
    const li = trimmed.match(/^[-*•]\s+(.+)$/);
    if (li) {
      if (!inList) {
        html.push('<ul>');
        inList = true;
      }
      html.push(`<li>${formatInlineMarkdown(li[1])}</li>`);
      continue;
    }
    closeList();
    html.push(`<p>${formatInlineMarkdown(trimmed)}</p>`);
  }
  closeList();
  return html.join('\n');
}

export function buildStandaloneReleaseNotesHtml(options: {
  projectName: string;
  version: string;
  releaseTitle: string;
  markdown: string;
}): string {
  const title = escapeHtml(`${options.projectName} – ${options.version} (${options.releaseTitle})`);
  const body = markdownToHtmlBody(options.markdown);
  const stamp = new Date().toLocaleDateString('de-DE');

  return `<!DOCTYPE html>
<html lang="de">
<head>
  <meta charset="utf-8" />
  <title>${title}</title>
  <style>
    body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; color: #1e293b; max-width: 820px; margin: 2.5rem auto; padding: 0 1.5rem; line-height: 1.6; }
    header { border-bottom: 2px solid #0d9488; padding-bottom: 0.75rem; margin-bottom: 1.5rem; }
    .meta { color: #64748b; font-size: 0.875rem; }
    h1 { font-size: 1.5rem; margin: 0 0 0.25rem 0; color: #0f172a; }
    h2 { font-size: 1.2rem; margin-top: 1.5rem; color: #0f766e; }
    h3 { font-size: 1.05rem; margin-top: 1.25rem; color: #1e293b; }
    ul { padding-left: 1.35rem; }
    li { margin-bottom: 0.35rem; }
    code { background: #f1f5f9; padding: 0.1rem 0.35rem; border-radius: 4px; font-size: 0.9em; }
    hr { border: none; border-top: 1px solid #cbd5e1; margin: 1.25rem 0; }
    @media print { body { margin: 1cm; } }
  </style>
</head>
<body>
  <header>
    <h1>${title}</h1>
    <div class="meta">Release-Änderungsbericht · Stand: ${escapeHtml(stamp)}</div>
  </header>
  <main>${body}</main>
</body>
</html>`;
}
