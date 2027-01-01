import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Button } from 'primereact/button';
import { Dropdown } from 'primereact/dropdown';
import { InputText } from 'primereact/inputtext';
import { InputTextarea } from 'primereact/inputtextarea';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import { Comment, CommentKind, MentionAgentTarget, SnippetType, Task, TaskPriority, TaskStatus, TeamUser } from '../types';
import { COMMENT_KIND_EDIT_OPTIONS, COMMENT_KIND_HELP, COMMENT_KIND_OPTIONS, commentKind, commentKindTag } from '../utils/commentKind';
import { useUser } from '../context/UserContext';
import { useSettings } from '../context/SettingsContext';
import { useReleaseGate } from '../context/ReleaseGateContext';
import { useNotify } from '../context/ToastContext';
import { MicButton } from './MicButton';
import { MarkdownViewer } from './MarkdownViewer';

interface CommentStreamProps {
  taskId?: string;
  threadId?: string;
  currentProjectId?: string | null;
  title?: string;
  onAdoptToDescription?: (text: string) => void;
  onAdoptAndAdvance?: (text: string) => void;
  onSnippetsSaved?: () => void;
  onTaskMutated?: () => void;
}

interface ExtractedYamlBlock {
  title: string;
  snippetType: SnippetType;
  codeContent: string;
}

const inferYamlSnippetType = (code: string): SnippetType => {
  if (/^\s*apiVersion:/m.test(code) && /^\s*kind:/m.test(code)) return 'K8S_MANIFEST';
  if (/^\s*(openapi|swagger):/m.test(code)) return 'OPENAPI_SPEC';
  if (/^\s*esphome:/m.test(code)) return 'ESPHOME_YAML';
  return 'GENERIC_YAML';
};

const extractYamlBlocks = (content: string): ExtractedYamlBlock[] => {
  const blocks: ExtractedYamlBlock[] = [];
  const regex = /```(?:yaml|yml)\s*\r?\n([\s\S]*?)```/gi;
  let match: RegExpExecArray | null;

  while ((match = regex.exec(content)) !== null) {
    const codeContent = (match[1] || '').trim();
    if (!codeContent) continue;

    const beforeText = content.slice(0, match.index).trimEnd();
    const prevLines = beforeText.split(/\r?\n/);
    const lastLine = (prevLines[prevLines.length - 1] || '').trim();
    const headingMatch =
      lastLine.match(/^#{1,6}\s+(.+)$/) || lastLine.match(/^\*\*(.+?)\*\*:?$/);
    const firstCommentMatch = codeContent.match(/^#\s*(.+)$/m);

    const rawTitle =
      headingMatch?.[1]?.trim() ||
      firstCommentMatch?.[1]?.trim() ||
      `YAML-Vorschlag #${blocks.length + 1}`;

    blocks.push({
      title: rawTitle.slice(0, 80),
      snippetType: inferYamlSnippetType(codeContent),
      codeContent,
    });
  }

  return blocks;
};

interface ParsedQuestion {
  question: string;
  options?: string[];
}

export type CommentActionType = 'set_task_application' | 'create_task' | 'update_task_status';

export interface ParsedCommentAction {
  type: CommentActionType;
  label: string;
  application_id?: string | null;
  application_name?: string | null;
  project_id?: string | null;
  project_name?: string | null;
  title?: string;
  description?: string;
  priority?: TaskPriority;
  task_kind?: Task['task_kind'];
  status?: TaskStatus;
}

export const isAiFailureComment = (comment: Comment): boolean =>
  Boolean(
    comment.is_ai_agent &&
      (comment.content.startsWith('⚠️') ||
        comment.content.startsWith('[SIMULIERTER FALLBACK') ||
        comment.content.startsWith('Entschuldigung, beim Verarbeiten'))
  );

const AI_MENTION_HANDLES = new Set([
  'antigravity',
  'agy',
  'claude',
  'gemini',
  'ollama',
  'ai',
  'litellm',
  'bedrock',
  'azure',
]);

const hasAiMention = (text: string, configuredHandles: string[] = []): boolean => {
  const matches = text.match(/@([a-zA-Z0-9_.-]+)/g) || [];
  const availableHandles = new Set(configuredHandles.map((handle) => handle.toLowerCase()));
  return matches.some((m) => {
    const handle = m.slice(1).toLowerCase();
    return AI_MENTION_HANDLES.has(handle) || availableHandles.has(handle);
  });
};

const resolveReplyHandle = (authorName: string): string => {
  const lower = authorName.toLowerCase();
  if (lower.includes('claude')) return 'claude';
  if (lower.includes('antigravity')) return 'antigravity';
  if (lower.includes('gemini')) return 'gemini';
  if (lower.includes('ollama')) return 'ollama';
  if (lower.includes('litellm') || lower.includes('enterprise')) return 'litellm';
  return 'claude';
};

const stripQuestionsBlock = (content: string): string =>
  content
    .replace(/```questions\s*[\s\S]*?```/gi, '')
    .replace(/```actions\s*[\s\S]*?```/gi, '')
    .trim();

export const extractCommentActions = (content: string): ParsedCommentAction[] => {
  const blockMatch = content.match(/```actions\s*([\s\S]*?)```/i);
  if (!blockMatch?.[1]) return [];
  try {
    const parsed = JSON.parse(blockMatch[1].trim());
    if (!Array.isArray(parsed)) return [];
    const validTypes = new Set<string>(['set_task_application', 'create_task', 'update_task_status']);
    const items: ParsedCommentAction[] = [];
    for (const raw of parsed) {
      if (!raw || typeof raw !== 'object') continue;
      const t = String(raw.type || '').trim();
      if (!validTypes.has(t)) continue;
      const fallbackLabel =
        t === 'create_task'
          ? `Task anlegen: ${String(raw.title || '').trim()}`
          : t === 'set_task_application'
          ? `Ziel-Anwendung setzen: ${String(raw.application_name || 'Projekt-Standard')}`
          : `Status setzen: ${String(raw.status || '')}`;
      const label = String(raw.label || fallbackLabel).trim();
      if (!label) continue;
      items.push({
        type: t as CommentActionType,
        label,
        application_id: typeof raw.application_id === 'string' ? raw.application_id : null,
        application_name:
          raw.application_name === null
            ? null
            : typeof raw.application_name === 'string'
            ? raw.application_name.trim()
            : undefined,
        project_id: typeof raw.project_id === 'string' ? raw.project_id : null,
        project_name: typeof raw.project_name === 'string' ? raw.project_name.trim() : undefined,
        title: typeof raw.title === 'string' ? raw.title.trim() : undefined,
        description: typeof raw.description === 'string' ? raw.description.trim() : undefined,
        task_kind: raw.task_kind,
        priority: typeof raw.priority === 'string' ? (raw.priority.toUpperCase() as TaskPriority) : undefined,
        status: typeof raw.status === 'string' ? (raw.status.toUpperCase() as TaskStatus) : undefined,
      });
    }
    return items.slice(0, 6);
  } catch {
    return [];
  }
};

const extractQuestions = (content: string): ParsedQuestion[] => {
  const blockMatch = content.match(/```questions\s*([\s\S]*?)```/i);
  if (blockMatch?.[1]) {
    try {
      const parsed = JSON.parse(blockMatch[1].trim());
      if (Array.isArray(parsed)) {
        const items = parsed
          .filter((q) => q && typeof q.question === 'string' && q.question.trim())
          .map((q) => ({
            question: q.question.trim(),
            options: Array.isArray(q.options)
              ? q.options.filter((o: unknown) => typeof o === 'string' && o.trim())
              : undefined,
          }));
        if (items.length > 0) return items.slice(0, 8);
      }
    } catch {
      // Fallback auf Markdown-Fragen unten
    }
  }

  const lines = content.split(/\r?\n/);
  const questions: ParsedQuestion[] = [];
  for (const raw of lines) {
    const cleaned = raw
      .trim()
      .replace(/^(\d+[.)]|[-*+])\s+/, '')
      .replace(/^\*\*(.+?)\*\*\s*/, '$1 ')
      .trim();
    if (cleaned.length >= 10 && cleaned.endsWith('?')) {
      questions.push({ question: cleaned });
    }
  }
  return questions.length >= 2 ? questions.slice(0, 6) : [];
};

export const CommentStream: React.FC<CommentStreamProps> = ({
  taskId,
  threadId,
  currentProjectId,
  title,
  onAdoptToDescription,
  onAdoptAndAdvance,
  onSnippetsSaved,
  onTaskMutated,
}) => {
  const { currentUser, users: contextUsers } = useUser();
  const { settings } = useSettings();
  const notify = useNotify();
  const runWithRelease = useReleaseGate();
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const [comments, setComments] = useState<Comment[]>([]);
  const [apiUsers, setApiUsers] = useState<TeamUser[]>([]);
  const [mentionAgents, setMentionAgents] = useState<MentionAgentTarget[]>([]);
  const [content, setContent] = useState('');
  const [kind, setKind] = useState<CommentKind | ''>('');
  const [mentionQuery, setMentionQuery] = useState<{ query: string; start: number; end: number } | null>(null);
  const [activeMentionIdx, setActiveMentionIdx] = useState(0);
  const [submitting, setSubmitting] = useState(false);
  const [loading, setLoading] = useState(false);
  const [awaitingAiReply, setAwaitingAiReply] = useState(false);
  const [aiWaitBaselineId, setAiWaitBaselineId] = useState<string | null>(null);
  const [retryingCommentId, setRetryingCommentId] = useState<string | null>(null);
  const [executingActionKey, setExecutingActionKey] = useState<string | null>(null);
  const [executedActions, setExecutedActions] = useState<Record<string, string>>({});
  const [openQaCommentId, setOpenQaCommentId] = useState<string | null>(null);
  const [qaAnswers, setQaAnswers] = useState<Record<string, Record<number, string>>>({});
  const [savingSnippetsId, setSavingSnippetsId] = useState<string | null>(null);
  const [savedSnippetCommentIds, setSavedSnippetCommentIds] = useState<Record<string, boolean>>({});
  const [editingCommentId, setEditingCommentId] = useState<string | null>(null);
  const [editContent, setEditContent] = useState('');
  const [editKind, setEditKind] = useState<CommentKind>('HINWEIS');
  const [savingEditId, setSavingEditId] = useState<string | null>(null);

  const startEditComment = (comment: Comment) => {
    setEditingCommentId(comment.id);
    setEditContent(comment.content);
    setEditKind(commentKind(comment));
  };

  const cancelEditComment = () => {
    setEditingCommentId(null);
    setEditContent('');
  };

  const handleSaveCommentEdit = async (commentId: string) => {
    const trimmed = editContent.trim();
    if (!trimmed) return;
    setSavingEditId(commentId);
    try {
      const updated = await api.updateComment(commentId, trimmed, editKind);
      setComments((prev) => prev.map((item) => (item.id === commentId ? updated : item)));
      setEditingCommentId(null);
      setEditContent('');
      notify.success('Kommentar aktualisiert.');
    } catch (err: any) {
      notify.error(err?.message || 'Kommentar konnte nicht aktualisiert werden');
    } finally {
      setSavingEditId(null);
    }
  };

  const buildAdoptText = (comment: Comment, cleanBody: string, questions: ParsedQuestion[]): string => {
    const idx = comments.findIndex((item) => item.id === comment.id);
    const extraSections: string[] = [];

    if (idx >= 0) {
      for (const next of comments.slice(idx + 1)) {
        if (next.is_ai_agent) break;
        const cleanedReply = next.content
          .replace(/^@[a-zA-Z0-9_.-]+\s+Hier sind meine Antworten auf deine Rückfragen:\s*/i, '')
          .replace(/\s*Bitte erstelle daraus jetzt die fertige Task-Beschreibung inkl\. Akzeptanzkriterien\.?\s*$/i, '')
          .trim();
        if (cleanedReply) {
          extraSections.push(cleanedReply);
        }
      }
    }

    const unsavedAnswers = qaAnswers[comment.id] || {};
    const unsavedLines = questions
      .map((q, qIdx) => {
        const ans = (unsavedAnswers[qIdx] || '').trim();
        return ans ? `${qIdx + 1}. **${q.question}**\n   Antwort: ${ans}` : null;
      })
      .filter((x): x is string => Boolean(x));

    if (extraSections.length === 0 && unsavedLines.length > 0) {
      extraSections.push(unsavedLines.join('\n\n'));
    }

    if (extraSections.length === 0) return cleanBody;
    return `${cleanBody}\n\n---\n\n### Geklärte Rückfragen & Antworten\n\n${extraSections.join('\n\n')}`;
  };

  const handleSaveYamlSnippets = async (commentId: string, yamlBlocks: ExtractedYamlBlock[]) => {
    if (!taskId || yamlBlocks.length === 0) return;
    setSavingSnippetsId(commentId);
    try {
      for (const blk of yamlBlocks) {
        await api.addSnippet(taskId, {
          title: blk.title,
          snippet_type: blk.snippetType,
          code_content: blk.codeContent,
        });
      }
      setSavedSnippetCommentIds((prev) => ({ ...prev, [commentId]: true }));
      notify.success(`${yamlBlocks.length} YAML-Snippet(s) am Task angehängt.`);
      onSnippetsSaved?.();
    } catch (err: any) {
      notify.error(err?.message || 'YAML-Snippets konnten nicht gespeichert werden');
    } finally {
      setSavingSnippetsId(null);
    }
  };

  const teamUsers = useMemo(() => {
    const merged = [...contextUsers];
    apiUsers.forEach((u) => {
      if (!merged.some((m) => m.username.toLowerCase() === u.username.toLowerCase())) {
        merged.push(u);
      }
    });
    return merged;
  }, [contextUsers, apiUsers]);

  const loadComments = async () => {
    setLoading(true);
    try {
      const list = await api.getComments({ task_id: taskId, thread_id: threadId });
      setComments(list);
    } catch {
      setComments([]);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadComments();
    api.getTeamUsers().then(setApiUsers).catch(() => setApiUsers([]));
    api.getMentionAgents().then(setMentionAgents).catch(() => setMentionAgents([]));
  }, [taskId, threadId]);

  useEffect(() => {
    if (!awaitingAiReply) return;

    const maxWaitMs = ((settings?.comment_ai_timeout_seconds ?? 240) + 15) * 1000;
    const startedAt = Date.now();
    const interval = setInterval(async () => {
      if (Date.now() - startedAt > maxWaitMs) {
        setAwaitingAiReply(false);
        return;
      }
      try {
        const fresh = await api.getComments({ task_id: taskId, thread_id: threadId });
        setComments(fresh);
        const baselineIdx = aiWaitBaselineId
          ? fresh.findIndex((c) => c.id === aiWaitBaselineId)
          : -1;
        const newerComments = baselineIdx >= 0 ? fresh.slice(baselineIdx + 1) : fresh;
        const newestAi = [...newerComments].reverse().find((c) => c.is_ai_agent);
        if (newestAi) {
          setAwaitingAiReply(false);
          if (extractQuestions(newestAi.content).length > 0) {
            setOpenQaCommentId(newestAi.id);
          }
        }
      } catch {
        // Polling-Fehler still ignorieren
      }
    }, 2500);

    return () => clearInterval(interval);
  }, [awaitingAiReply, aiWaitBaselineId, taskId, threadId]);

  const submitText = async (textToPost: string, chosenKind: CommentKind | '' = '') => {
    if (!textToPost.trim() || submitting) return false;
    const triggersAi = hasAiMention(textToPost, mentionAgents.map((agent) => agent.handle));
    setSubmitting(true);
    try {
      const created = await api.postComment({
        content: textToPost,
        author_name: currentUser.display_name,
        task_id: taskId || null,
        thread_id: threadId || null,
        ...(chosenKind ? { kind: chosenKind } : {}),
      });
      await loadComments();
      if (triggersAi) {
        setAiWaitBaselineId(created.id);
        setAwaitingAiReply(true);
      }
      return true;
    } catch (err: any) {
      notify.error(`Fehler beim Senden: ${err.message}`);
      return false;
    } finally {
      setSubmitting(false);
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const ok = await submitText(content, kind);
    if (ok) {
      setContent('');
      setKind('');
      setMentionQuery(null);
    }
  };

  const handleSendQaAnswers = async (comment: Comment, questions: ParsedQuestion[]) => {
    const answersForComment = qaAnswers[comment.id] || {};
    const answeredLines = questions
      .map((q, idx) => {
        const ans = (answersForComment[idx] || '').trim();
        return ans ? `${idx + 1}. **${q.question}**\n   Antwort: ${ans}` : null;
      })
      .filter(Boolean);

    if (answeredLines.length === 0) {
      notify.warn('Bitte mindestens eine Rückfrage beantworten.');
      return;
    }

    const handle = resolveReplyHandle(comment.author_name);
    const replyText = `@${handle} Hier sind meine Antworten auf deine Rückfragen:\n\n${answeredLines.join('\n\n')}\n\nBitte erstelle daraus jetzt die fertige Task-Beschreibung inkl. Akzeptanzkriterien.`;
    const ok = await submitText(replyText);
    if (ok) {
      setOpenQaCommentId(null);
    }
  };

  const handleRetryAi = async (comment: Comment) => {
    setRetryingCommentId(comment.id);
    try {
      await api.retryCommentAi(comment.id);
      setAiWaitBaselineId(comment.id);
      setAwaitingAiReply(true);
      notify.info('KI-Anfrage erneut im Hintergrund gestartet.');
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Erneutes Senden fehlgeschlagen.';
      notify.error(msg);
    } finally {
      setRetryingCommentId(null);
    }
  };

  const resolveApplicationIdByHint = async (
    explicitId?: string | null,
    nameHint?: string | null
  ): Promise<{ id: string | null; name: string }> => {
    if (explicitId) return { id: explicitId, name: nameHint || explicitId };
    if (nameHint === null || !nameHint || !nameHint.trim()) return { id: null, name: 'Projekt-Standard' };
    const needle = nameHint.trim().toLowerCase();
    const apps = await api.getApplications();
    const exact = apps.find((a) => a.name.toLowerCase() === needle);
    if (exact) return { id: exact.id, name: exact.name };
    const bySlug = apps.find((a) => {
      const slug = (a.git_url || '').replace(/\/+$/, '').split('/').pop()?.replace(/\.git$/i, '').toLowerCase();
      return Boolean(slug && slug === needle);
    });
    if (bySlug) return { id: bySlug.id, name: bySlug.name };
    throw new Error(`Anwendung „${nameHint}“ wurde im Katalog nicht gefunden.`);
  };

  const handleExecuteAction = async (commentId: string, actionIdx: number, action: ParsedCommentAction) => {
    const key = `${commentId}:${actionIdx}`;
    setExecutingActionKey(key);
    try {
      if (action.type === 'set_task_application') {
        if (!taskId) throw new Error('Kein aktiver Task zugeordnet.');
        const resolved = await resolveApplicationIdByHint(action.application_id, action.application_name);
        await api.updateTask(taskId, { application_id: resolved.id });
        setExecutedActions((prev) => ({ ...prev, [key]: `Ziel-Anwendung: ${resolved.name} ✓` }));
        notify.success(`Ziel-Anwendung auf „${resolved.name}“ gesetzt.`);
        onTaskMutated?.();
      } else if (action.type === 'update_task_status') {
        if (!taskId || !action.status) throw new Error('Kein gültiger Ziel-Status angegeben.');
        const updated = await runWithRelease({ taskId }, (releaseId) =>
          api.updateTask(taskId, { status: action.status, ...(releaseId && { release_id: releaseId }) })
        );
        if (!updated) return;
        setExecutedActions((prev) => ({ ...prev, [key]: `Status: ${action.status} ✓` }));
        notify.success(`Task-Status auf „${action.status}“ gesetzt.`);
        onTaskMutated?.();
      } else if (action.type === 'create_task') {
        const taskTitle = (action.title || action.label).trim();
        if (!taskTitle) throw new Error('Titel für neuen Task fehlt.');
        let targetAppId: string | null = null;
        if (action.application_id || (action.application_name && action.application_name.trim())) {
          const resolvedApp = await resolveApplicationIdByHint(action.application_id, action.application_name);
          targetAppId = resolvedApp.id;
        }
        let targetProjId: string | null = action.project_id ?? null;
        if (!targetProjId && action.project_name && action.project_name.trim()) {
          const projs = await api.getProjects();
          const needle = action.project_name.trim().toLowerCase();
          const matchedProj = projs.find((p) => p.name.toLowerCase() === needle);
          if (matchedProj) targetProjId = matchedProj.id;
        } else if (!targetProjId && !targetAppId && currentProjectId) {
          targetProjId = currentProjectId;
        }
        const draft: Partial<Task> = {
          title: taskTitle,
          task_kind: action.task_kind,
          description: action.description || '',
          priority: action.priority || 'MEDIUM',
          status: action.status || 'TODO',
          project_id: targetProjId,
          application_id: targetAppId,
        };
        const created = await runWithRelease({ draft }, (releaseId) =>
          api.createTask(releaseId ? { ...draft, release_id: releaseId } : draft)
        );
        if (!created) return;
        if (taskId && created.id && typeof api.createTaskLink === 'function') {
          await api.createTaskLink(taskId, created.id, 'RELATES_TO').catch(() => undefined);
        }
        const badge = created.task_key ? `${created.task_key} angelegt ✓` : 'Task angelegt ✓';
        setExecutedActions((prev) => ({ ...prev, [key]: badge }));
        notify.success(`Neuer Task ${created.task_key || `„${created.title}“`} angelegt.`);
        onTaskMutated?.();
      }
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Aktion konnte nicht ausgeführt werden.';
      notify.error(msg);
    } finally {
      setExecutingActionKey(null);
    }
  };

  const insertMention = (name: string) => {
    setContent((prev) => (prev ? `${prev} @${name} ` : `@${name} `));
    setMentionQuery(null);
    setTimeout(() => textareaRef.current?.focus(), 0);
  };

  const mentionSuggestions = useMemo(() => {
    if (!mentionQuery) return [];
    const q = mentionQuery.query.toLowerCase();
    const userItems = teamUsers.map((u) => ({
      handle: u.username,
      label: u.display_name || u.username,
      kind: 'user' as const,
      icon: 'pi pi-user',
    }));
    const aiItems = mentionAgents.map((a) => ({
      handle: a.handle,
      label: a.label,
      kind: 'ai' as const,
      icon: a.icon || 'pi pi-sparkles',
    }));
    return [...userItems, ...aiItems].filter(
      (item) =>
        !q || item.handle.toLowerCase().includes(q) || item.label.toLowerCase().includes(q)
    );
  }, [mentionQuery, teamUsers, mentionAgents]);

  const applyAutocompleteMention = (handle: string) => {
    if (!mentionQuery) return;
    const before = content.slice(0, mentionQuery.start);
    const after = content.slice(mentionQuery.end);
    const nextText = `${before}@${handle} ${after.replace(/^\s+/, '')}`;
    setContent(nextText);
    setMentionQuery(null);
    setActiveMentionIdx(0);
    setTimeout(() => textareaRef.current?.focus(), 0);
  };

  const handleTextChange = (val: string, cursorPos: number | null) => {
    setContent(val);
    const pos = cursorPos ?? val.length;
    const prefix = val.slice(0, pos);
    const match = prefix.match(/(?:^|\s)@([a-zA-Z0-9_.-]*)$/);
    if (match) {
      const q = match[1] || '';
      const atStart = pos - q.length - 1;
      setMentionQuery({ query: q, start: atStart, end: pos });
      setActiveMentionIdx(0);
    } else {
      setMentionQuery(null);
    }
  };

  return (
    <div className="flex flex-column gap-3 p-3 bg-white border-round border-1 surface-border">
      {/* Header */}
      <div className="flex justify-content-between align-items-center pb-2 border-bottom-1 surface-border">
        <span className="font-bold text-sm text-800">
          <i className="pi pi-comments mr-2 text-purple-600"></i>
          Diskussion & Team-Stream ({comments.length})
          {title && <span className="text-xs text-500 font-normal ml-2">• {title}</span>}
        </span>
        <Button
          type="button"
          icon="pi pi-refresh"
          className="p-button-text p-button-sm p-1"
          onClick={loadComments}
          tooltip="Aktualisieren"
          aria-label="Kommentare aktualisieren"
        />
      </div>

      {/* Quick Mention Shortcuts */}
      <div className="flex flex-wrap align-items-center gap-1">
        <span className="text-xs text-500 mr-1 self-center">Erwähnen:</span>
        {teamUsers.map((u) => (
          <button
            key={u.username}
            type="button"
            className="tw-touch-target text-xs bg-surface-100 hover:bg-purple-50 text-purple-800 border-none px-2 py-1 border-round cursor-pointer transition-colors"
            onClick={() => insertMention(u.username)}
          >
            @{u.username}
          </button>
        ))}
        {mentionAgents.map((agent) => (
          <button
            key={agent.handle}
            type="button"
            title={agent.label}
            className="tw-touch-target text-xs bg-purple-50 hover:bg-purple-100 text-purple-800 border-none px-2 py-1 border-round cursor-pointer transition-colors font-semibold"
            onClick={() => insertMention(agent.handle)}
          >
            <i className={`${agent.icon} mr-1 text-xs`} />@{agent.handle}
          </button>
        ))}
      </div>

      {/* Comments List */}
      {loading ? (
        <div className="text-center py-3 text-500 text-xs">
          <i className="pi pi-spin pi-spinner mr-1"></i> Lade Diskussion...
        </div>
      ) : comments.length === 0 ? (
        <div className="text-center py-4 text-500 text-xs surface-50 border-round border-1 surface-border">
          Noch keine Kommentare oder Rückfragen. Nutze @Name für Kollegen oder die oben angebotenen Worker-Mentions für KI-Feedback!
        </div>
      ) : (
        <div className="flex flex-column gap-2 max-h-28rem overflow-y-auto pr-1">
          {comments.map((c) => {
            const kindTag = commentKindTag(c);
            const questions = c.is_ai_agent ? extractQuestions(c.content) : [];
            const actions = c.is_ai_agent ? extractCommentActions(c.content) : [];
            const isFailedAi = isAiFailureComment(c);
            const cleanBody = stripQuestionsBlock(c.content);
            const yamlBlocks = c.is_ai_agent && taskId ? extractYamlBlocks(cleanBody) : [];
            const isQaOpen = openQaCommentId === c.id;
            const currentAnswers = qaAnswers[c.id] || {};
            const snippetsAlreadySaved = Boolean(savedSnippetCommentIds[c.id]);

            return (
              <div
                key={c.id}
                className={`p-3 border-round border-1 text-xs flex flex-column gap-2 ${
                  isFailedAi
                    ? 'bg-yellow-50 border-yellow-300 text-900'
                    : c.is_ai_agent
                    ? 'bg-purple-50 border-purple-200 text-purple-950'
                    : 'surface-50 border-surface-200 text-800'
                }`}
              >
                <div className="flex justify-content-between align-items-center">
                  <div className="flex align-items-center gap-2">
                    <span className="font-bold text-900">{c.author_name}</span>
                    {c.is_ai_agent && (
                      <Tag value="KI-Agent" severity="warning" className="text-xxs px-1.5 py-0.5" />
                    )}
                    {taskId && kindTag && (
                      <Tag
                        value={kindTag.label}
                        severity={kindTag.severity}
                        className="text-xxs px-1.5 py-0.5"
                        title={kindTag.help}
                        data-testid={`comment-kind-${c.id}`}
                      />
                    )}
                  </div>
                  <div className="flex align-items-center gap-2">
                    <span className="text-500 text-xxs">
                      {new Date(c.created_at).toLocaleString([], {
                        day: '2-digit',
                        month: '2-digit',
                        hour: '2-digit',
                        minute: '2-digit',
                      })}
                    </span>
                    {!c.is_ai_agent && editingCommentId !== c.id && (
                      <Button
                        type="button"
                        icon="pi pi-pencil"
                        size="small"
                        text
                        severity="secondary"
                        className="p-1 text-xs"
                        style={{ width: 'auto' }}
                        aria-label="Kommentar bearbeiten"
                        tooltip="Kommentar bearbeiten"
                        onClick={() => startEditComment(c)}
                      />
                    )}
                  </div>
                </div>

                {editingCommentId === c.id ? (
                  <div className="bg-white border-round p-2 border-1 border-purple-300 flex flex-column gap-2">
                    <InputTextarea
                      value={editContent}
                      onChange={(e) => setEditContent(e.target.value)}
                      rows={3}
                      autoResize
                      className="w-full text-xs"
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
                          e.preventDefault();
                          handleSaveCommentEdit(c.id);
                        } else if (e.key === 'Escape') {
                          e.preventDefault();
                          cancelEditComment();
                        }
                      }}
                    />
                    <div className="flex justify-content-end align-items-center gap-2">
                      {taskId && (
                        <Dropdown
                          value={editKind}
                          options={COMMENT_KIND_EDIT_OPTIONS}
                          optionLabel="label"
                          optionValue="value"
                          onChange={(e) => setEditKind(e.value)}
                          className="text-xs"
                          style={{ minWidth: '9rem' }}
                          tooltip={COMMENT_KIND_HELP[editKind]}
                          tooltipOptions={{ position: 'top' }}
                          aria-label="Art des Kommentars"
                          data-testid="comment-edit-kind"
                        />
                      )}
                      <Button
                        type="button"
                        label="Abbrechen"
                        size="small"
                        text
                        severity="secondary"
                        className="py-1 px-2 text-xs"
                        style={{ width: 'auto' }}
                        onClick={cancelEditComment}
                      />
                      <Button
                        type="button"
                        label="Speichern"
                        icon="pi pi-check"
                        size="small"
                        loading={savingEditId === c.id}
                        disabled={!editContent.trim()}
                        className="py-1 px-2 text-xs"
                        style={{ width: 'auto' }}
                        onClick={() => handleSaveCommentEdit(c.id)}
                      />
                    </div>
                  </div>
                ) : (
                  <div className="bg-white border-round p-2 border-1 surface-border">
                    <MarkdownViewer content={cleanBody} maxHeight="18rem" />
                  </div>
                )}

                {/* Action Bar for AI replies */}
                {c.is_ai_agent &&
                  (isFailedAi ||
                    questions.length > 0 ||
                    yamlBlocks.length > 0 ||
                    (!isFailedAi && (onAdoptToDescription || onAdoptAndAdvance))) && (
                    <div className="flex flex-wrap align-items-center gap-2 pt-1">
                      {isFailedAi && (
                        <Button
                          type="button"
                          label="Erneut versuchen"
                          icon="pi pi-refresh"
                          size="small"
                          severity="warning"
                          outlined
                          loading={retryingCommentId === c.id}
                          className="py-1 px-2 text-xs"
                          style={{ width: 'auto' }}
                          onClick={() => void handleRetryAi(c)}
                        />
                      )}
                      {yamlBlocks.length > 0 && taskId && (
                        <Button
                          type="button"
                          label={
                            snippetsAlreadySaved
                              ? `${yamlBlocks.length} YAML-Snippet(s) angehängt ✓`
                              : yamlBlocks.length === 1
                              ? 'YAML als Snippet anhängen'
                              : `${yamlBlocks.length} YAML-Vorschläge als Snippets anhängen`
                          }
                          icon={snippetsAlreadySaved ? 'pi pi-check' : 'pi pi-code'}
                          size="small"
                          severity={snippetsAlreadySaved ? 'secondary' : 'info'}
                          outlined={!snippetsAlreadySaved}
                          loading={savingSnippetsId === c.id}
                          disabled={snippetsAlreadySaved}
                          className="py-1 px-2 text-xs"
                          style={{ width: 'auto' }}
                          onClick={() => handleSaveYamlSnippets(c.id, yamlBlocks)}
                        />
                      )}
                      {questions.length > 0 && (
                        <Button
                          type="button"
                          label={
                            isQaOpen
                              ? 'Rückfragen ausblenden'
                              : `Rückfragen direkt beantworten (${questions.length})`
                          }
                          icon={isQaOpen ? 'pi pi-chevron-up' : 'pi pi-comments'}
                          size="small"
                          severity="help"
                          outlined={!isQaOpen}
                          className="py-1 px-2 text-xs"
                          onClick={() => setOpenQaCommentId(isQaOpen ? null : c.id)}
                        />
                      )}
                      {!isFailedAi && onAdoptToDescription && (
                        <Button
                          type="button"
                          label="In Beschreibung übernehmen"
                          icon="pi pi-file-import"
                          size="small"
                          outlined
                          className="py-1 px-2 text-xs"
                          style={{ width: 'auto' }}
                          onClick={() => onAdoptToDescription(buildAdoptText(c, cleanBody, questions))}
                        />
                      )}
                      {!isFailedAi && onAdoptAndAdvance && (
                        <Button
                          type="button"
                          label="Übernehmen & nächste Phase"
                          icon="pi pi-forward"
                          size="small"
                          severity="success"
                          outlined
                          className="py-1 px-2 text-xs"
                          style={{ width: 'auto' }}
                          onClick={() => onAdoptAndAdvance(buildAdoptText(c, cleanBody, questions))}
                        />
                      )}
                    </div>
                  )}

                {/* Proposed PO 1-Click Actions (```actions [...]```) */}
                {c.is_ai_agent && actions.length > 0 && (
                  <div className="bg-white border-1 border-purple-200 border-round p-2.5 flex flex-column gap-1.5 mt-1">
                    <div className="font-semibold text-purple-900 text-xs flex align-items-center gap-1.5">
                      <i className="pi pi-bolt text-purple-600" />
                      <span>Vorgeschlagene KIKokon-Aktionen (1-Klick-Freigabe):</span>
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {actions.map((act, actIdx) => {
                        const actionKey = `${c.id}:${actIdx}`;
                        const doneText = executedActions[actionKey];
                        const icon =
                          act.type === 'create_task'
                            ? 'pi pi-plus-circle'
                            : act.type === 'set_task_application'
                            ? 'pi pi-sitemap'
                            : 'pi pi-check-circle';
                        return (
                          <Button
                            key={actionKey}
                            type="button"
                            size="small"
                            outlined={!doneText}
                            severity={doneText ? 'success' : 'secondary'}
                            icon={doneText ? 'pi pi-check' : icon}
                            label={doneText || act.label}
                            disabled={Boolean(doneText)}
                            loading={executingActionKey === actionKey}
                            className="py-1 px-2 text-xs"
                            style={{ width: 'auto' }}
                            onClick={() => void handleExecuteAction(c.id, actIdx, act)}
                          />
                        );
                      })}
                    </div>
                  </div>
                )}

                {/* Interactive Q&A Form */}
                {c.is_ai_agent && questions.length > 0 && isQaOpen && (
                  <div className="bg-white border-1 border-purple-200 border-round p-3 flex flex-column gap-3 mt-1">
                    <div className="font-semibold text-purple-900 text-xs flex align-items-center gap-2">
                      <i className="pi pi-list-check" />
                      <span>Rückfragen direkt beantworten</span>
                    </div>
                    {questions.map((q, qIdx) => {
                      const val = currentAnswers[qIdx] || '';
                      return (
                        <div key={qIdx} className="flex flex-column gap-1 pb-2 border-bottom-1 surface-border">
                          <div className="font-semibold text-800">
                            {qIdx + 1}. {q.question}
                          </div>
                          {q.options && q.options.length > 0 && (
                            <div className="flex flex-wrap gap-1 my-1">
                              {q.options.map((opt) => (
                                <button
                                  key={opt}
                                  type="button"
                                  className={`text-xs border-1 border-round px-2 py-1 cursor-pointer transition-colors ${
                                    val === opt
                                      ? 'bg-purple-600 text-white border-purple-600 font-semibold'
                                      : 'bg-surface-50 text-700 surface-border hover:bg-purple-50'
                                  }`}
                                  onClick={() =>
                                    setQaAnswers((prev) => ({
                                      ...prev,
                                      [c.id]: { ...(prev[c.id] || {}), [qIdx]: opt },
                                    }))
                                  }
                                >
                                  {opt}
                                </button>
                              ))}
                            </div>
                          )}
                          <InputText
                            value={val}
                            onChange={(e) =>
                              setQaAnswers((prev) => ({
                                ...prev,
                                [c.id]: { ...(prev[c.id] || {}), [qIdx]: e.target.value },
                              }))
                            }
                            placeholder="Deine Antwort oder Ergänzung..."
                            className="p-inputtext-sm w-full text-xs"
                          />
                        </div>
                      );
                    })}
                    <div className="flex justify-content-end">
                      <Button
                        type="button"
                        label={`Antworten an @${resolveReplyHandle(c.author_name)} senden`}
                        icon="pi pi-send"
                        size="small"
                        loading={submitting}
                        onClick={() => handleSendQaAnswers(c, questions)}
                      />
                    </div>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      {awaitingAiReply && (
        <div className="flex align-items-center justify-content-between gap-2 px-3 py-2 bg-purple-50 border-1 border-purple-200 border-round text-xs text-purple-900">
          <span className="flex align-items-center gap-2">
            <i className="pi pi-spin pi-spinner" />
            <span>KI-Agent arbeitet asynchron im Hintergrund… Antwort erscheint automatisch.</span>
          </span>
          <Button
            type="button"
            label="Ausblenden"
            text
            size="small"
            className="p-0 text-xs"
            onClick={() => setAwaitingAiReply(false)}
          />
        </div>
      )}

      {/* Comment Input with @-Autocomplete */}
      <form onSubmit={handleSubmit} className="flex flex-column gap-2 pt-2 border-top-1 surface-border relative">
        {mentionQuery && mentionSuggestions.length > 0 && (
          <div
            className="bg-white border-1 surface-border border-round shadow-3 p-1 flex flex-column gap-1"
            style={{
              position: 'absolute',
              bottom: '100%',
              left: 0,
              right: 0,
              zIndex: 20,
              maxHeight: '180px',
              overflowY: 'auto',
            }}
          >
            {mentionSuggestions.map((item, idx) => (
              <button
                key={`${item.kind}-${item.handle}`}
                type="button"
                className={`w-full text-left border-none border-round px-2 py-1.5 cursor-pointer flex align-items-center justify-content-between text-xs ${
                  idx === activeMentionIdx ? 'bg-purple-50 text-purple-900 font-semibold' : 'bg-white text-800 hover:bg-gray-100'
                }`}
                onMouseDown={(e) => {
                  e.preventDefault();
                  applyAutocompleteMention(item.handle);
                }}
              >
                <span className="flex align-items-center gap-2">
                  <i className={item.icon} />
                  <span>@{item.handle}</span>
                  <span className="text-500 font-normal">({item.label})</span>
                </span>
                <Tag
                  value={item.kind === 'ai' ? 'KI' : 'Team'}
                  severity={item.kind === 'ai' ? 'warning' : 'info'}
                />
              </button>
            ))}
          </div>
        )}
        <InputTextarea
          ref={textareaRef}
          value={content}
          onChange={(e) => handleTextChange(e.target.value, e.target.selectionStart)}
          rows={2}
          placeholder="Nachricht schreiben... Tippe @ um Team-Mitglieder oder verfügbare KI-Agenten auszuwählen."
          className="w-full text-xs"
          onKeyDown={(e) => {
            if (mentionQuery && mentionSuggestions.length > 0) {
              if (e.key === 'ArrowDown') {
                e.preventDefault();
                setActiveMentionIdx((prev) => (prev + 1) % mentionSuggestions.length);
                return;
              }
              if (e.key === 'ArrowUp') {
                e.preventDefault();
                setActiveMentionIdx((prev) => (prev - 1 + mentionSuggestions.length) % mentionSuggestions.length);
                return;
              }
              if (e.key === 'Enter' || e.key === 'Tab') {
                e.preventDefault();
                const chosen = mentionSuggestions[activeMentionIdx] || mentionSuggestions[0];
                if (chosen) applyAutocompleteMention(chosen.handle);
                return;
              }
              if (e.key === 'Escape') {
                e.preventDefault();
                setMentionQuery(null);
                return;
              }
            }
            if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
              handleSubmit(e);
            }
          }}
        />
        {/* TW-519: Umbruch erlauben, sonst ragt „Senden“ auf 375/390 px aus dem Task-Detail-Dialog. */}
        <div className="flex flex-wrap justify-content-between align-items-center gap-2">
          <small className="text-400 text-xxs">Tipp: Strg+Enter zum schnellen Absenden</small>
          <div className="flex flex-wrap align-items-center justify-content-end gap-2">
            <MicButton value={content} onChange={(next) => handleTextChange(next, next.length)} />
            {taskId && (
              <Dropdown
                value={kind}
                options={COMMENT_KIND_OPTIONS}
                optionLabel="label"
                optionValue="value"
                onChange={(e) => setKind(e.value ?? '')}
                className="text-xs"
                style={{ minWidth: '12.5rem' }}
                tooltip={
                  kind
                    ? COMMENT_KIND_HELP[kind]
                    : 'Automatisch: Eine Frage an einen KI-Agenten (@…) wird zur Vorprüfung, alles andere zum Hinweis.'
                }
                tooltipOptions={{ position: 'top' }}
                aria-label="Art des Kommentars"
                data-testid="comment-kind"
              />
            )}
            <Button
              type="submit"
              label="Senden"
              icon="pi pi-send"
              size="small"
              className="p-button-sm"
              loading={submitting}
              disabled={!content.trim()}
            />
          </div>
        </div>
      </form>
    </div>
  );
};
