import React, { useCallback, useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { Card } from 'primereact/card';
import { Button } from 'primereact/button';
import { InputText } from 'primereact/inputtext';
import { IconField } from 'primereact/iconfield';
import { InputIcon } from 'primereact/inputicon';
import { Dropdown } from 'primereact/dropdown';
import { Tag } from 'primereact/tag';
import { ConfirmDialog, confirmDialog } from 'primereact/confirmdialog';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import { useUser } from '../context/UserContext';
import { canClearLogs } from '../utils/permissions';
import type { SystemLogsResponse } from '../types';

export const LogsPage: React.FC = () => {
  const notify = useNotify();
  const { currentUser } = useUser();
  const allowClearLogs = canClearLogs(currentUser.role);
  const [searchParams] = useSearchParams();
  const [logsData, setLogsData] = useState<SystemLogsResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [levelFilter, setLevelFilter] = useState<string>(() => searchParams.get('level') || '');
  const [searchQuery, setSearchQuery] = useState<string>(() => searchParams.get('search') || '');
  const [limit, setLimit] = useState<number>(200);
  const [autoRefresh, setAutoRefresh] = useState<boolean>(false);

  useEffect(() => {
    const paramLevel = searchParams.get('level');
    const paramSearch = searchParams.get('search');
    if (paramLevel !== null) setLevelFilter(paramLevel);
    if (paramSearch !== null) setSearchQuery(paramSearch);
  }, [searchParams]);

  const loadLogs = useCallback(async () => {
    setLoading(true);
    try {
      const res = await api.getSystemLogs({
        limit,
        level: levelFilter || undefined,
        search: searchQuery.trim() || undefined,
      });
      setLogsData(res);
    } catch {
      notify.error('Log-Datei konnte nicht geladen werden.');
    } finally {
      setLoading(false);
    }
  }, [limit, levelFilter, searchQuery, notify]);

  useEffect(() => {
    loadLogs();
  }, [loadLogs]);

  useEffect(() => {
    if (!autoRefresh) return;
    const timer = setInterval(() => {
      loadLogs();
    }, 10000);
    return () => clearInterval(timer);
  }, [autoRefresh, loadLogs]);

  const handleDownload = () => {
    if (!logsData || logsData.lines.length === 0) return;
    const blob = new Blob([logsData.lines.join('\n')], { type: 'text/plain;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `kikokon-logs-${new Date().toISOString().slice(0, 10)}.log`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  };

  const handleClear = () => {
    confirmDialog({
      header: 'System-Logs leeren?',
      message: 'Möchtest du die persistente Logdatei wirklich leeren?',
      icon: 'pi pi-exclamation-triangle',
      acceptClassName: 'p-button-danger',
      acceptLabel: 'Ja, leeren',
      rejectLabel: 'Abbrechen',
      accept: async () => {
        await api.clearSystemLogs();
        notify.info('System-Logs geleert.');
        loadLogs();
      },
    });
  };

  const getLineClass = (line: string) => {
    if (line.includes('[ERROR]')) return 'text-red-300 bg-red-900/20';
    if (line.includes('[WARNING]')) return 'text-yellow-300';
    return 'text-gray-200';
  };

  return (
    <div className="p-2 sm:p-4 max-w-7xl mx-auto flex flex-column gap-3">
      <ConfirmDialog />

      {/* Header */}
      <div className="surface-card p-3 sm:p-4 border-round shadow-1 border-1 surface-border flex flex-column md:flex-row justify-content-between align-items-start md:align-items-center gap-3">
        <div>
          <span className="text-purple-600 font-semibold text-xs uppercase tracking-wider">
            SYSTEM &amp; DIAGNOSE
          </span>
          <h2 className="text-xl sm:text-2xl font-bold text-900 m-0 mt-1">System-Logs</h2>
          <p className="text-600 m-0 mt-1 text-xs sm:text-sm">
            Direkte Einsicht in die Server-Logdatei mit Level- und Volltextfilter.
            {logsData?.file_path && (
              <span className="font-mono text-500 ml-2" style={{ overflowWrap: 'anywhere' }}>({logsData.file_path})</span>
            )}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button
            type="button"
            size="small"
            outlined={!autoRefresh}
            severity={autoRefresh ? 'info' : 'secondary'}
            icon="pi pi-sync"
            label={autoRefresh ? 'Auto (10s) an' : 'Auto-Refresh'}
            onClick={() => setAutoRefresh((prev) => !prev)}
          />
          <Button
            type="button"
            size="small"
            outlined
            severity="secondary"
            icon="pi pi-download"
            label="Export (.log)"
            disabled={!logsData || logsData.lines.length === 0}
            onClick={handleDownload}
          />
          {allowClearLogs && (
            <Button
              type="button"
              size="small"
              outlined
              severity="danger"
              icon="pi pi-trash"
              label="Leeren"
              onClick={handleClear}
            />
          )}
        </div>
      </div>

      {/* Filter Card */}
      <Card className="shadow-1 border-1 surface-border p-0">
        <div className="flex flex-wrap align-items-center gap-2 p-2">
          <IconField iconPosition="left" className="flex-1 min-w-15rem">
            <InputIcon className="pi pi-search" />
            <InputText
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Suche in Logzeilen (Route, Fehler, TW-Nr., Timeout...)"
              className="w-full p-inputtext-sm"
            />
          </IconField>
          <Dropdown
            optionValue="value"
            value={levelFilter}
            options={[
              { label: 'Alle Levels', value: '' },
              { label: 'ERROR', value: 'ERROR' },
              { label: 'WARNING', value: 'WARNING' },
              { label: 'INFO', value: 'INFO' },
            ]}
            optionLabel="label"
            onChange={(e) => setLevelFilter(e.value ?? '')}
            className="p-inputtext-sm"
          />
          <Dropdown
            value={limit}
            options={[
              { label: '100 Zeilen', value: 100 },
              { label: '200 Zeilen', value: 200 },
              { label: '500 Zeilen', value: 500 },
              { label: '1000 Zeilen', value: 1000 },
              { label: '2000 Zeilen', value: 2000 },
            ]}
            onChange={(e) => setLimit(e.value)}
            className="p-inputtext-sm"
          />
          <Button
            type="button"
            icon="pi pi-refresh"
            size="small"
            text
            loading={loading}
            aria-label="Neu laden"
            tooltip="Neu laden"
            onClick={loadLogs}
          />
          {logsData && (
            <Tag
              value={`${logsData.lines.length} / ${logsData.total_lines} Treffer`}
              severity="secondary"
              className="text-xs"
            />
          )}
        </div>
      </Card>

      {/* Log Output */}
      <Card className="shadow-1 border-1 surface-border p-0 overflow-hidden">
        {loading && !logsData ? (
          <div className="p-4 text-sm text-500">Lade Log-Einträge...</div>
        ) : !logsData || logsData.lines.length === 0 ? (
          <div className="p-6 text-center text-sm text-500">
            Keine passenden Log-Einträge gefunden.
          </div>
        ) : (
          <div
            className="surface-900 p-3 overflow-auto font-monospace text-xs"
            style={{ maxHeight: '65vh', fontFamily: 'Consolas, monospace', lineHeight: 1.55 }}
          >
            {logsData.lines.map((line, idx) => (
              <div
                key={idx}
                className={`px-2 py-0.5 border-round white-space-pre-wrap ${getLineClass(line)}`}
              >
                {line}
              </div>
            ))}
          </div>
        )}
      </Card>
    </div>
  );
};
