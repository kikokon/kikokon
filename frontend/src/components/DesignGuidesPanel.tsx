import React, { useCallback, useEffect, useState } from 'react';
import { Button } from 'primereact/button';
import { Column } from 'primereact/column';
import { confirmDialog } from 'primereact/confirmdialog';
import { DataTable } from 'primereact/datatable';
import { Dialog } from 'primereact/dialog';
import { Dropdown } from 'primereact/dropdown';
import { InputText } from 'primereact/inputtext';
import RepoPathField, { repoPathError } from './RepoPathField';
import { InputTextarea } from 'primereact/inputtextarea';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import type {
  DesignGuide,
  DummyProfile,
  ImplementationTemplate,
  ImplementationTemplateStatus,
} from '../types';
import {
  DUMMY_PROFILE_OPTIONS,
  dummyProfileLabel,
  TEMPLATE_STATUS_OPTIONS,
  templateStatusLabel,
  templateStatusSeverity,
} from '../utils/applications';

interface DesignGuidesPanelProps {
  onChanged?: () => void;
}

export const DesignGuidesPanel: React.FC<DesignGuidesPanelProps> = ({ onChanged }) => {
  const notify = useNotify();
  const [guides, setGuides] = useState<DesignGuide[]>([]);
  const [templates, setTemplates] = useState<ImplementationTemplate[]>([]);
  const [skillOptions, setSkillOptions] = useState<Array<{ label: string; value: string }>>([
    { label: 'Kein Skill', value: 'none' },
  ]);
  const [loading, setLoading] = useState(false);

  // Design Guide Dialog
  const [guideDialogOpen, setGuideDialogOpen] = useState(false);
  const [editingGuide, setEditingGuide] = useState<DesignGuide | null>(null);
  const [guideName, setGuideName] = useState('');
  const [guideDescription, setGuideDescription] = useState('');
  const [guidePenpotRef, setGuidePenpotRef] = useState('');
  const [guideTokensVersion, setGuideTokensVersion] = useState('');
  const [savingGuide, setSavingGuide] = useState(false);

  // Token Upload Dialog
  const [tokensDialogGuide, setTokensDialogGuide] = useState<DesignGuide | null>(null);
  const [tokensVersionInput, setTokensVersionInput] = useState('');
  const [tokensFile, setTokensFile] = useState<File | null>(null);
  const [uploadingTokens, setUploadingTokens] = useState(false);

  // Import Dialog (Datei oder Repo-URL, TW-429)
  const [importDialogOpen, setImportDialogOpen] = useState(false);
  const [importMode, setImportMode] = useState<'file' | 'repo'>('file');
  const [importFile, setImportFile] = useState<File | null>(null);
  const [importGitUrl, setImportGitUrl] = useState('');
  const [importFilePath, setImportFilePath] = useState('');
  const [importRef, setImportRef] = useState('');
  const [importingBundle, setImportingBundle] = useState(false);

  // Umsetzungsvorlage Dialog
  const [tplDialogOpen, setTplDialogOpen] = useState(false);
  const [editingTpl, setEditingTpl] = useState<ImplementationTemplate | null>(null);
  const [tplName, setTplName] = useState('');
  const [tplDescription, setTplDescription] = useState('');
  const [tplGuideId, setTplGuideId] = useState<string>('');
  const [tplProfile, setTplProfile] = useState<DummyProfile>('WEB_MOCK');
  const [tplTechnology, setTplTechnology] = useState('');
  const [tplComponentLib, setTplComponentLib] = useState('');
  const [tplGitUrl, setTplGitUrl] = useState('');
  const [tplRepoPath, setTplRepoPath] = useState('');
  const [pathError, setPathError] = useState('');
  const [tplPath, setTplPath] = useState('');
  const [tplSkillId, setTplSkillId] = useState('none');
  const [tplCommit, setTplCommit] = useState('');
  const [tplStatus, setTplStatus] = useState<ImplementationTemplateStatus>('DRAFT');
  const [savingTpl, setSavingTpl] = useState(false);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const [guidesRes, tplsRes, skillsRes] = await Promise.all([
        api.getDesignGuides(),
        api.getImplementationTemplates(),
        api.getSuperpowersSkills ? api.getSuperpowersSkills().catch(() => []) : Promise.resolve([]),
      ]);
      setGuides(guidesRes);
      setTemplates(tplsRes);
      setSkillOptions([
        { label: 'Kein Skill', value: 'none' },
        ...(skillsRes || []).map((s) => ({ label: `${s.name} (${s.id})`, value: s.id })),
      ]);
    } catch (err: unknown) {
      notify.error(err instanceof Error ? err.message : 'Design Guides konnten nicht geladen werden.');
    } finally {
      setLoading(false);
    }
  }, [notify]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const openCreateGuide = () => {
    setEditingGuide(null);
    setGuideName('');
    setGuideDescription('');
    setGuidePenpotRef('');
    setGuideTokensVersion('');
    setGuideDialogOpen(true);
  };

  const openEditGuide = (g: DesignGuide) => {
    setEditingGuide(g);
    setGuideName(g.name);
    setGuideDescription(g.description || '');
    setGuidePenpotRef(g.penpot_ref || '');
    setGuideTokensVersion(g.tokens_version || '');
    setGuideDialogOpen(true);
  };

  const handleSaveGuide = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!guideName.trim()) {
      notify.warn('Bitte einen Namen für den Design Guide eingeben.');
      return;
    }
    setSavingGuide(true);
    try {
      const payload = {
        name: guideName.trim(),
        description: guideDescription.trim(),
        penpot_ref: guidePenpotRef.trim(),
        tokens_version: guideTokensVersion.trim(),
      };
      if (editingGuide) {
        await api.updateDesignGuide(editingGuide.id, payload);
        notify.success(`Design Guide „${payload.name}“ aktualisiert.`);
      } else {
        await api.createDesignGuide(payload);
        notify.success(`Design Guide „${payload.name}“ angelegt.`);
      }
      setGuideDialogOpen(false);
      await loadData();
      onChanged?.();
    } catch (err: unknown) {
      notify.error(err instanceof Error ? err.message : 'Design Guide konnte nicht gespeichert werden.');
    } finally {
      setSavingGuide(false);
    }
  };

  const handleDeleteGuide = (g: DesignGuide) => {
    confirmDialog({
      header: 'Design Guide löschen',
      message: `Design Guide „${g.name}“ wirklich löschen?`,
      icon: 'pi pi-exclamation-triangle',
      acceptLabel: 'Löschen',
      rejectLabel: 'Abbrechen',
      acceptClassName: 'p-button-danger',
      accept: async () => {
        try {
          await api.deleteDesignGuide(g.id);
          notify.success(`Design Guide „${g.name}“ gelöscht.`);
          await loadData();
          onChanged?.();
        } catch (err: unknown) {
          notify.error(err instanceof Error ? err.message : 'Löschen fehlgeschlagen.');
        }
      },
    });
  };

  const openTokensUpload = (g: DesignGuide) => {
    setTokensDialogGuide(g);
    setTokensVersionInput(g.tokens_version || '');
    setTokensFile(null);
  };

  const handleUploadTokens = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!tokensDialogGuide || !tokensFile || !tokensVersionInput.trim()) {
      notify.warn('Bitte Token-Version und JSON-Datei angeben.');
      return;
    }
    setUploadingTokens(true);
    try {
      await api.uploadDesignGuideTokens(tokensDialogGuide.id, tokensFile, tokensVersionInput.trim());
      notify.success(`Token-Export (${tokensVersionInput.trim()}) gespeichert.`);
      setTokensDialogGuide(null);
      await loadData();
      onChanged?.();
    } catch (err: unknown) {
      notify.error(err instanceof Error ? err.message : 'Token-Upload fehlgeschlagen.');
    } finally {
      setUploadingTokens(false);
    }
  };

  const openImportDialog = () => {
    setImportMode('file');
    setImportFile(null);
    setImportGitUrl('');
    setImportFilePath('docs/vorlagen/design-guides.example.yaml');
    setImportRef('');
    setImportDialogOpen(true);
  };

  const handleImportBundle = async (e: React.FormEvent) => {
    e.preventDefault();
    if (importMode === 'file' && !importFile) {
      notify.warn('Bitte eine YAML- oder JSON-Datei auswählen.');
      return;
    }
    if (importMode === 'repo' && (!importGitUrl.trim() || !importFilePath.trim())) {
      notify.warn('Bitte Repository-URL und Dateipfad angeben.');
      return;
    }
    setImportingBundle(true);
    try {
      const res =
        importMode === 'file' && importFile
          ? await api.importDesignGuidesFile(importFile)
          : await api.importDesignGuides({
              git_url: importGitUrl.trim(),
              file_path: importFilePath.trim(),
              ref: importRef.trim(),
            });
      notify.success(
        `Import erfolgreich: ${res.guides_created} Guides neu (${res.guides_updated} aktualisiert), ${res.templates_created} Vorlagen neu (${res.templates_updated} aktualisiert).`
      );
      setImportDialogOpen(false);
      await loadData();
      onChanged?.();
    } catch (err: unknown) {
      notify.error(err instanceof Error ? err.message : 'Design-Import fehlgeschlagen.');
    } finally {
      setImportingBundle(false);
    }
  };

  const openCreateTemplate = () => {
    setEditingTpl(null);
    setTplName('');
    setTplDescription('');
    setTplGuideId('');
    setTplProfile('WEB_MOCK');
    setTplTechnology('');
    setTplComponentLib('');
    setTplGitUrl('');
    setTplRepoPath('');
    setPathError('');
    setTplPath('');
    setTplSkillId('none');
    setTplCommit('');
    setTplStatus('DRAFT');
    setTplDialogOpen(true);
  };

  const openEditTemplate = (t: ImplementationTemplate) => {
    setEditingTpl(t);
    setTplName(t.name);
    setTplDescription(t.description || '');
    setTplGuideId(t.design_guide_id || '');
    setTplProfile(t.dummy_profile || 'WEB_MOCK');
    setTplTechnology(t.technology || '');
    setTplComponentLib(t.component_library || '');
    setTplGitUrl(t.git_url || '');
    setTplRepoPath(t.repo_path || '');
    setPathError('');
    setTplPath(t.template_path || '');
    setTplSkillId(t.skill_id || 'none');
    setTplCommit(t.pinned_commit || '');
    setTplStatus(t.status || 'DRAFT');
    setTplDialogOpen(true);
  };

  const handleSaveTemplate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!tplName.trim()) {
      notify.warn('Bitte einen Namen für die Umsetzungsvorlage eingeben.');
      return;
    }
    setSavingTpl(true);
    try {
      const payload = {
        name: tplName.trim(),
        description: tplDescription.trim(),
        design_guide_id: tplGuideId || null,
        dummy_profile: tplProfile,
        technology: tplTechnology.trim(),
        component_library: tplComponentLib.trim(),
        git_url: tplGitUrl.trim(),
        repo_path: tplRepoPath.trim(),
        template_path: tplPath.trim(),
        skill_id: tplSkillId || 'none',
        pinned_commit: tplCommit.trim(),
        status: tplStatus,
      };
      if (editingTpl) {
        await api.updateImplementationTemplate(editingTpl.id, payload);
        notify.success(`Umsetzungsvorlage „${payload.name}“ aktualisiert.`);
      } else {
        await api.createImplementationTemplate(payload);
        notify.success(`Umsetzungsvorlage „${payload.name}“ angelegt.`);
      }
      setTplDialogOpen(false);
      await loadData();
      onChanged?.();
    } catch (err: unknown) {
      const invalid = repoPathError(err);
      setPathError(invalid);
      if (!invalid) notify.error(err instanceof Error ? err.message : 'Umsetzungsvorlage konnte nicht gespeichert werden.');
    } finally {
      setSavingTpl(false);
    }
  };

  const handleApproveToggle = async (t: ImplementationTemplate) => {
    try {
      if (t.status === 'APPROVED') {
        await api.draftImplementationTemplate(t.id);
        notify.info(`Vorlage „${t.name}“ auf Entwurf gesetzt.`);
      } else {
        await api.approveImplementationTemplate(t.id);
        notify.success(`Vorlage „${t.name}“ freigegeben.`);
      }
      await loadData();
      onChanged?.();
    } catch (err: unknown) {
      notify.error(err instanceof Error ? err.message : 'Statuswechsel fehlgeschlagen.');
    }
  };

  const handleDeleteTemplate = (t: ImplementationTemplate) => {
    confirmDialog({
      header: 'Umsetzungsvorlage löschen',
      message: `Umsetzungsvorlage „${t.name}“ wirklich löschen?`,
      icon: 'pi pi-exclamation-triangle',
      acceptLabel: 'Löschen',
      rejectLabel: 'Abbrechen',
      acceptClassName: 'p-button-danger',
      accept: async () => {
        try {
          await api.deleteImplementationTemplate(t.id);
          notify.success(`Umsetzungsvorlage „${t.name}“ gelöscht.`);
          await loadData();
          onChanged?.();
        } catch (err: unknown) {
          notify.error(err instanceof Error ? err.message : 'Löschen fehlgeschlagen.');
        }
      },
    });
  };

  return (
    <div className="flex flex-column gap-4">
      {/* Design Guides */}
      <div className="surface-card border-1 surface-border border-round p-3 flex flex-column gap-3">
        <div className="flex flex-wrap align-items-center justify-content-between gap-2">
          <div>
            <h3 className="m-0 text-base font-bold text-900">Design Guides ({guides.length})</h3>
            <span className="text-xs text-600">
              Penpot-Verweis und versionierte Design-Token-Exporte (JSON) als verbindliche Gestaltungsgrundlage.
            </span>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button
              type="button"
              size="small"
              outlined
              icon="pi pi-download"
              label="Importieren"
              onClick={openImportDialog}
            />
            <Button
              type="button"
              size="small"
              icon="pi pi-plus"
              label="Neuer Design Guide"
              onClick={openCreateGuide}
            />
          </div>
        </div>

        <DataTable
          value={guides}
          loading={loading}
          size="small"
          emptyMessage="Noch keine Design Guides angelegt."
          responsiveLayout="stack"
          breakpoint="575.98px"
        >
          <Column
            field="name"
            header="Name"
            body={(g: DesignGuide) => (
              <div className="flex flex-column gap-1">
                <span className="font-semibold text-900">{g.name}</span>
                {g.description && <span className="text-xs text-600">{g.description}</span>}
              </div>
            )}
          />
          <Column
            field="penpot_ref"
            header="Penpot-Verweis"
            body={(g: DesignGuide) =>
              g.penpot_ref ? (
                /^https?:\/\//i.test(g.penpot_ref) ? (
                  <a href={g.penpot_ref} target="_blank" rel="noreferrer" className="tw-touch-target inline-flex align-items-center text-xs text-primary">
                    {g.penpot_ref}
                  </a>
                ) : (
                  <span className="text-xs text-700">{g.penpot_ref}</span>
                )
              ) : (
                <span className="text-xs text-500">–</span>
              )
            }
          />
          <Column
            header="Token-Export"
            body={(g: DesignGuide) => {
              const count = g.tokens_json ? Object.keys(g.tokens_json).length : 0;
              return (
                <div className="flex flex-wrap align-items-center gap-2 text-xs">
                  {g.tokens_version ? (
                    <Tag value={`v${g.tokens_version}`} severity="info" />
                  ) : (
                    <span className="text-500">Keine Version</span>
                  )}
                  {count > 0 && <span className="text-700">{count} Schlüssel</span>}
                  {g.tokens_filename && <span className="text-500 font-mono" style={{ overflowWrap: 'anywhere' }}>{g.tokens_filename}</span>}
                </div>
              );
            }}
          />
          <Column
            header="Aktionen"
            body={(g: DesignGuide) => (
              <div className="flex flex-wrap gap-1">
                <Button
                  type="button"
                  size="small"
                  outlined
                  icon="pi pi-upload"
                  label="Tokens hochladen"
                  onClick={() => openTokensUpload(g)}
                />
                <Button
                  type="button"
                  size="small"
                  text
                  icon="pi pi-pencil"
                  aria-label={`Design Guide ${g.name} bearbeiten`}
                  onClick={() => openEditGuide(g)}
                />
                <Button
                  type="button"
                  size="small"
                  text
                  severity="danger"
                  icon="pi pi-trash"
                  aria-label={`Design Guide ${g.name} löschen`}
                  onClick={() => handleDeleteGuide(g)}
                />
              </div>
            )}
          />
        </DataTable>
      </div>

      {/* Umsetzungsvorlagen */}
      <div className="surface-card border-1 surface-border border-round p-3 flex flex-column gap-3">
        <div className="flex flex-wrap align-items-center justify-content-between gap-2">
          <div>
            <h3 className="m-0 text-base font-bold text-900">Umsetzungsvorlagen ({templates.length})</h3>
            <span className="text-xs text-600">
              Freigegebene Vorlagen mit festem Commit gehen lesend in den KI-Prompt und werden an Anwendungen vorgeschlagen.
            </span>
          </div>
          <Button
            type="button"
            size="small"
            icon="pi pi-plus"
            label="Neue Umsetzungsvorlage"
            onClick={openCreateTemplate}
          />
        </div>

        <DataTable
          value={templates}
          loading={loading}
          size="small"
          emptyMessage="Noch keine Umsetzungsvorlagen angelegt."
          responsiveLayout="stack"
          breakpoint="575.98px"
        >
          <Column
            field="name"
            header="Vorlage"
            body={(t: ImplementationTemplate) => (
              <div className="flex flex-column gap-1">
                <span className="font-semibold text-900">{t.name}</span>
                {t.design_guide_name && <span className="text-xs text-600">Guide: {t.design_guide_name}</span>}
              </div>
            )}
          />
          <Column
            header="Profil & Technik"
            body={(t: ImplementationTemplate) => (
              <div className="flex flex-column gap-1 text-xs">
                <span>{dummyProfileLabel(t.dummy_profile)}</span>
                {t.technology && <span className="font-mono text-600">{t.technology}</span>}
                {t.component_library && <span className="text-700">{t.component_library}</span>}
              </div>
            )}
          />
          <Column
            header="Repo, Pfad & Skill"
            body={(t: ImplementationTemplate) => (
              <div className="flex flex-column gap-1 text-xs" style={{ overflowWrap: 'anywhere' }}>
                {t.git_url && <span className="font-mono text-700" style={{ overflowWrap: 'anywhere' }}>{t.git_url}</span>}
                {t.template_path && <span className="font-mono text-primary" style={{ overflowWrap: 'anywhere' }}>{t.template_path}</span>}
                {t.skill_id && t.skill_id !== 'none' && <Tag value={`Skill: ${t.skill_id}`} severity="secondary" />}
              </div>
            )}
          />
          <Column
            header="Fester Commit"
            body={(t: ImplementationTemplate) =>
              t.pinned_commit ? (
                <code className="text-xs font-mono">{t.pinned_commit.slice(0, 8)}</code>
              ) : (
                <span className="text-xs text-500">–</span>
              )
            }
          />
          <Column
            field="status"
            header="Status"
            body={(t: ImplementationTemplate) => (
              <Tag value={templateStatusLabel(t.status)} severity={templateStatusSeverity(t.status)} />
            )}
          />
          <Column
            header="Aktionen"
            body={(t: ImplementationTemplate) => (
              <div className="flex flex-wrap gap-1">
                <Button
                  type="button"
                  size="small"
                  outlined={t.status !== 'APPROVED'}
                  severity={t.status === 'APPROVED' ? 'secondary' : 'success'}
                  icon={t.status === 'APPROVED' ? 'pi pi-undo' : 'pi pi-check'}
                  label={t.status === 'APPROVED' ? 'Auf Entwurf' : 'Freigeben'}
                  onClick={() => void handleApproveToggle(t)}
                />
                <Button
                  type="button"
                  size="small"
                  text
                  icon="pi pi-pencil"
                  aria-label={`Vorlage ${t.name} bearbeiten`}
                  onClick={() => openEditTemplate(t)}
                />
                <Button
                  type="button"
                  size="small"
                  text
                  severity="danger"
                  icon="pi pi-trash"
                  aria-label={`Vorlage ${t.name} löschen`}
                  onClick={() => handleDeleteTemplate(t)}
                />
              </div>
            )}
          />
        </DataTable>
      </div>

      {/* Dialog: Design Guide */}
      <Dialog
        header={editingGuide ? `Design Guide bearbeiten: ${editingGuide.name}` : 'Neuer Design Guide'}
        visible={guideDialogOpen}
        onHide={() => !savingGuide && setGuideDialogOpen(false)}
        style={{ width: 'min(92vw, 540px)' }}
        modal
      >
        <form onSubmit={handleSaveGuide} className="flex flex-column gap-3 pt-2">
          <div>
            <label htmlFor="dg-name" className="block text-xs font-bold mb-1">
              Name *
            </label>
            <InputText
              id="dg-name"
              value={guideName}
              onChange={(e) => setGuideName(e.target.value)}
              placeholder="z. B. Beispiel-Designsystem"
              className="w-full p-inputtext-sm"
              required
            />
          </div>
          <div>
            <label htmlFor="dg-penpot" className="block text-xs font-bold mb-1">
              Penpot-Verweis
            </label>
            <InputText
              id="dg-penpot"
              value={guidePenpotRef}
              onChange={(e) => setGuidePenpotRef(e.target.value)}
              placeholder="z. B. https://design.example.org"
              className="w-full p-inputtext-sm"
            />
          </div>
          <div>
            <label htmlFor="dg-version" className="block text-xs font-bold mb-1">
              Token-Version
            </label>
            <InputText
              id="dg-version"
              value={guideTokensVersion}
              onChange={(e) => setGuideTokensVersion(e.target.value)}
              placeholder="z. B. 1.0.0"
              className="w-full p-inputtext-sm"
            />
          </div>
          <div>
            <label htmlFor="dg-desc" className="block text-xs font-bold mb-1">
              Beschreibung
            </label>
            <InputTextarea
              id="dg-desc"
              value={guideDescription}
              onChange={(e) => setGuideDescription(e.target.value)}
              rows={2}
              autoResize
              placeholder="Kurzbeschreibung des Design Guides..."
              className="w-full"
            />
          </div>
          <div className="flex justify-content-end gap-2 pt-2 border-top-1 surface-border">
            <Button type="button" size="small" text label="Abbrechen" onClick={() => setGuideDialogOpen(false)} />
            <Button type="submit" size="small" icon="pi pi-save" label="Speichern" loading={savingGuide} />
          </div>
        </form>
      </Dialog>

      {/* Dialog: Token-Export JSON-Upload */}
      <Dialog
        header={`Token-Export hochladen: ${tokensDialogGuide?.name || ''}`}
        visible={Boolean(tokensDialogGuide)}
        onHide={() => !uploadingTokens && setTokensDialogGuide(null)}
        style={{ width: 'min(92vw, 480px)' }}
        modal
      >
        <form onSubmit={handleUploadTokens} className="flex flex-column gap-3 pt-2">
          <div>
            <label htmlFor="dg-upload-version" className="block text-xs font-bold mb-1">
              Token-Version *
            </label>
            <InputText
              id="dg-upload-version"
              value={tokensVersionInput}
              onChange={(e) => setTokensVersionInput(e.target.value)}
              placeholder="z. B. 1.2.0"
              className="w-full p-inputtext-sm"
              required
            />
          </div>
          <div>
            <label htmlFor="dg-upload-file" className="block text-xs font-bold mb-1">
              Token-JSON-Datei *
            </label>
            <input
              id="dg-upload-file"
              type="file"
              accept=".json,application/json"
              onChange={(e) => setTokensFile(e.target.files?.[0] || null)}
              className="w-full text-xs"
            />
          </div>
          <div className="flex justify-content-end gap-2 pt-2 border-top-1 surface-border">
            <Button type="button" size="small" text label="Abbrechen" onClick={() => setTokensDialogGuide(null)} />
            <Button
              type="submit"
              size="small"
              icon="pi pi-upload"
              label="Token-Export speichern"
              loading={uploadingTokens}
            />
          </div>
        </form>
      </Dialog>

      {/* Dialog: Umsetzungsvorlage */}
      <Dialog
        header={editingTpl ? `Vorlage bearbeiten: ${editingTpl.name}` : 'Neue Umsetzungsvorlage'}
        visible={tplDialogOpen}
        onHide={() => !savingTpl && setTplDialogOpen(false)}
        style={{ width: 'min(92vw, 660px)' }}
        modal
      >
        <form onSubmit={handleSaveTemplate} className="flex flex-column gap-3 pt-2">
          <div className="grid">
            <div className="col-12 md:col-7">
              <label htmlFor="tpl-name" className="block text-xs font-bold mb-1">
                Name *
              </label>
              <InputText
                id="tpl-name"
                value={tplName}
                onChange={(e) => setTplName(e.target.value)}
                placeholder="z. B. Beispiel-Vorlage mit Angular Material/CDK"
                className="w-full p-inputtext-sm"
                required
              />
            </div>
            <div className="col-12 md:col-5">
              <label htmlFor="tpl-status" className="block text-xs font-bold mb-1">
                Status
              </label>
              <Dropdown
                inputId="tpl-status"
                value={tplStatus}
                options={TEMPLATE_STATUS_OPTIONS}
                onChange={(e) => setTplStatus(e.value)}
                className="w-full p-inputtext-sm"
              />
            </div>
          </div>

          <div className="grid">
            <div className="col-12 md:col-6">
              <label htmlFor="tpl-guide" className="block text-xs font-bold mb-1">
                Design Guide
              </label>
              <Dropdown
                inputId="tpl-guide"
                value={tplGuideId}
                options={[
                  { label: 'Kein Design Guide', value: '' },
                  ...guides.map((g) => ({ label: g.name, value: g.id })),
                ]}
                optionLabel="label"
                optionValue="value"
                onChange={(e) => setTplGuideId(e.value || '')}
                className="w-full p-inputtext-sm"
              />
            </div>
            <div className="col-12 md:col-6">
              <label htmlFor="tpl-profile" className="block text-xs font-bold mb-1">
                Klick-Dummy-Profil
              </label>
              <Dropdown
                inputId="tpl-profile"
                value={tplProfile}
                options={DUMMY_PROFILE_OPTIONS}
                onChange={(e) => setTplProfile(e.value)}
                className="w-full p-inputtext-sm"
              />
            </div>
          </div>

          <div className="grid">
            <div className="col-12 md:col-6">
              <label htmlFor="tpl-tech" className="block text-xs font-bold mb-1">
                Technologie / Profil
              </label>
              <InputText
                id="tpl-tech"
                value={tplTechnology}
                onChange={(e) => setTplTechnology(e.target.value)}
                placeholder="z. B. jakarta-angular"
                className="w-full p-inputtext-sm"
              />
            </div>
            <div className="col-12 md:col-6">
              <label htmlFor="tpl-lib" className="block text-xs font-bold mb-1">
                Komponentenbibliothek
              </label>
              <InputText
                id="tpl-lib"
                value={tplComponentLib}
                onChange={(e) => setTplComponentLib(e.target.value)}
                placeholder="z. B. Angular Material / CDK"
                className="w-full p-inputtext-sm"
              />
            </div>
          </div>

          <div className="grid">
            <div className="col-12 md:col-6">
              <label htmlFor="tpl-git" className="block text-xs font-bold mb-1">
                Vorlagen-Repository (Git-URL)
              </label>
              <InputText
                id="tpl-git"
                value={tplGitUrl}
                onChange={(e) => setTplGitUrl(e.target.value)}
                placeholder="https://git.example.org/org/vorlage.git"
                className="w-full p-inputtext-sm"
              />
            </div>
            <div className="col-12 md:col-6">
              <label htmlFor="tpl-repo-path" className="block text-xs font-bold mb-1">
                Lokaler Repo-Pfad Worker (optional)
              </label>
              <RepoPathField
                id="tpl-repo-path"
                value={tplRepoPath}
                error={pathError}
                onChange={(value) => {
                  setPathError('');
                  setTplRepoPath(value);
                }}
                placeholder="z. B. /srv/repos/beispiel-vorlage"
              />
            </div>
          </div>

          <div className="grid">
            <div className="col-12 md:col-4">
              <label htmlFor="tpl-path" className="block text-xs font-bold mb-1">
                Ordner/Pfad im Repo
              </label>
              <InputText
                id="tpl-path"
                value={tplPath}
                onChange={(e) => setTplPath(e.target.value)}
                placeholder="z. B. docs/design"
                className="w-full p-inputtext-sm"
              />
            </div>
            <div className="col-12 md:col-4">
              <label htmlFor="tpl-skill" className="block text-xs font-bold mb-1">
                KI-Skill
              </label>
              <Dropdown
                inputId="tpl-skill"
                value={tplSkillId}
                options={skillOptions}
                optionLabel="label"
                optionValue="value"
                onChange={(e) => setTplSkillId(e.value || 'none')}
                className="w-full p-inputtext-sm"
              />
            </div>
            <div className="col-12 md:col-4">
              <label htmlFor="tpl-commit" className="block text-xs font-bold mb-1">
                Fester Commit (SHA)
              </label>
              <InputText
                id="tpl-commit"
                value={tplCommit}
                onChange={(e) => setTplCommit(e.target.value)}
                placeholder="40-stelliger Git-SHA"
                className="w-full p-inputtext-sm font-mono"
              />
            </div>
          </div>

          <div>
            <label htmlFor="tpl-desc" className="block text-xs font-bold mb-1">
              Beschreibung
            </label>
            <InputTextarea
              id="tpl-desc"
              value={tplDescription}
              onChange={(e) => setTplDescription(e.target.value)}
              rows={2}
              autoResize
              placeholder="Hinweise zur Vorlage..."
              className="w-full"
            />
          </div>

          <div className="flex justify-content-end gap-2 pt-2 border-top-1 surface-border">
            <Button type="button" size="small" text label="Abbrechen" onClick={() => setTplDialogOpen(false)} />
            <Button type="submit" size="small" icon="pi pi-save" label="Speichern" loading={savingTpl} />
          </div>
        </form>
      </Dialog>

      {/* Dialog: Design Guides & Umsetzungsvorlagen importieren (TW-429) */}
      <Dialog
        header="Design Guides & Umsetzungsvorlagen importieren"
        visible={importDialogOpen}
        onHide={() => !importingBundle && setImportDialogOpen(false)}
        style={{ width: 'min(92vw, 560px)' }}
        modal
      >
        <form onSubmit={handleImportBundle} className="flex flex-column gap-3 pt-2">
          <div className="tw-toggle-bar gap-2">
            <Button
              type="button"
              size="small"
              outlined={importMode !== 'file'}
              icon="pi pi-upload"
              label="Datei hochladen"
              onClick={() => setImportMode('file')}
            />
            <Button
              type="button"
              size="small"
              outlined={importMode !== 'repo'}
              icon="pi pi-cloud-download"
              label="Repo-URL"
              onClick={() => setImportMode('repo')}
            />
          </div>

          {importMode === 'file' ? (
            <div>
              <label htmlFor="dg-import-file" className="block text-xs font-bold mb-1">
                Import-Datei (YAML oder JSON) *
              </label>
              <input
                id="dg-import-file"
                type="file"
                accept=".yaml,.yml,.json,application/json,application/x-yaml,text/yaml"
                onChange={(e) => setImportFile(e.target.files?.[0] || null)}
                className="w-full text-xs"
              />
            </div>
          ) : (
            <>
              <div>
                <label htmlFor="dg-import-git-url" className="block text-xs font-bold mb-1">
                  Repository-URL (Forgejo) *
                </label>
                <InputText
                  id="dg-import-git-url"
                  value={importGitUrl}
                  onChange={(e) => setImportGitUrl(e.target.value)}
                  placeholder="https://git.example.org/example-org/design-system.git"
                  className="w-full p-inputtext-sm"
                  required
                />
              </div>
              <div className="grid">
                <div className="col-12 md:col-8">
                  <label htmlFor="dg-import-file-path" className="block text-xs font-bold mb-1">
                    Dateipfad im Repository *
                  </label>
                  <InputText
                    id="dg-import-file-path"
                    value={importFilePath}
                    onChange={(e) => setImportFilePath(e.target.value)}
                    placeholder="docs/vorlagen/design-guides.example.yaml"
                    className="w-full p-inputtext-sm"
                    required
                  />
                </div>
                <div className="col-12 md:col-4">
                  <label htmlFor="dg-import-ref" className="block text-xs font-bold mb-1">
                    Branch / Commit
                  </label>
                  <InputText
                    id="dg-import-ref"
                    value={importRef}
                    onChange={(e) => setImportRef(e.target.value)}
                    placeholder="main"
                    className="w-full p-inputtext-sm"
                  />
                </div>
              </div>
            </>
          )}

          <div className="flex justify-content-end gap-2 pt-2 border-top-1 surface-border">
            <Button type="button" size="small" text label="Abbrechen" onClick={() => setImportDialogOpen(false)} />
            <Button
              type="submit"
              size="small"
              icon="pi pi-download"
              label="Import starten"
              loading={importingBundle}
            />
          </div>
        </form>
      </Dialog>
    </div>
  );
};
