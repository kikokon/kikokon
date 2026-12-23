import React, { useState, useEffect } from 'react';
import { Button } from 'primereact/button';
import { Card } from 'primereact/card';
import { Dialog } from 'primereact/dialog';
import { Dropdown } from 'primereact/dropdown';
import { InputText } from 'primereact/inputtext';
import { InputTextarea } from 'primereact/inputtextarea';
import { TabView, TabPanel } from 'primereact/tabview';
import { Tag } from 'primereact/tag';
import { api } from '../api/client';
import { MarkdownViewer } from './MarkdownViewer';
import { RoleDocPool, SharedInterfaceMockup } from '../types';

export const CollaborationHubModal: React.FC<{ visible: boolean; onHide: () => void }> = ({
  visible,
  onHide,
}) => {
  const [roleDocs, setRoleDocs] = useState<RoleDocPool[]>([]);
  const [mockups, setMockups] = useState<SharedInterfaceMockup[]>([]);
  const [selectedRole, setSelectedRole] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  // Simulation test state
  const [simulationResult, setSimulationResult] = useState<any>(null);
  const [simulatingEndpoint, setSimulatingEndpoint] = useState<string | null>(null);

  // Dialogs
  const [createDocDialog, setCreateDocDialog] = useState(false);
  const [createMockupDialog, setCreateMockupDialog] = useState(false);

  // Form states
  const [newDocRole, setNewDocRole] = useState<'SOLUTION_ARCHITECT' | 'SOFTWARE_ARCHITECT' | 'DEV_LEAD' | 'LEAD_PO' | 'INTERFACE_LEAD'>('SOFTWARE_ARCHITECT');
  const [newDocTitle, setNewDocTitle] = useState('');
  const [newDocGuidelines, setNewDocGuidelines] = useState('');

  const [newMockName, setNewMockName] = useState('');
  const [newMockPath, setNewMockPath] = useState('');
  const [newMockMethod, setNewMockMethod] = useState('GET');
  const [newMockDesc, setNewMockDesc] = useState('');
  const [newMockData, setNewMockData] = useState('{\n  "status": "success",\n  "data": []\n}');

  const loadData = async () => {
    setLoading(true);
    try {
      const [docs, mocks] = await Promise.all([
        api.getRoleDocs(selectedRole || undefined),
        api.getInterfaceMockups(),
      ]);
      setRoleDocs(docs);
      setMockups(mocks);
    } catch (err) {
      console.error('Failed to load hub data:', err);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (visible) {
      loadData();
    }
  }, [visible, selectedRole]);

  const handleSimulate = async (endpointPath: string) => {
    setSimulatingEndpoint(endpointPath);
    try {
      const res = await api.simulateMockup(endpointPath);
      setSimulationResult(res);
    } catch (err: any) {
      setSimulationResult({ error: err.message });
    }
  };

  const handleSaveDoc = async () => {
    if (!newDocTitle.trim() || !newDocGuidelines.trim()) return;
    try {
      await api.createRoleDoc({
        role_type: newDocRole,
        title: newDocTitle,
        guidelines_markdown: newDocGuidelines,
        version: '1.0.0',
        is_global_default: true,
      });
      setCreateDocDialog(false);
      setNewDocTitle('');
      setNewDocGuidelines('');
      loadData();
    } catch (err) {
      console.error('Failed to create role doc:', err);
    }
  };

  const handleSaveMockup = async () => {
    if (!newMockName.trim() || !newMockPath.trim()) return;
    try {
      let parsed = {};
      try {
        parsed = JSON.parse(newMockData);
      } catch {
        parsed = { raw: newMockData };
      }

      await api.createInterfaceMockup({
        name: newMockName,
        endpoint_path: newMockPath.startsWith('/') ? newMockPath : `/${newMockPath}`,
        http_method: newMockMethod,
        description: newMockDesc,
        mock_response_data: parsed,
        request_schema_sample: {},
        response_status_code: 200,
        is_active: true,
      });
      setCreateMockupDialog(false);
      setNewMockName('');
      setNewMockPath('');
      setNewMockDesc('');
      loadData();
    } catch (err) {
      console.error('Failed to create interface mockup:', err);
    }
  };

  const getRoleBadge = (role: string) => {
    switch (role) {
      case 'SOLUTION_ARCHITECT':
        return <Tag value="Solution Architect" severity="info" />;
      case 'SOFTWARE_ARCHITECT':
        return <Tag value="Software Architect" severity="success" />;
      case 'DEV_LEAD':
        return <Tag value="Dev Lead" severity="warning" />;
      case 'LEAD_PO':
        return <Tag value="Lead PO" severity="danger" />;
      case 'INTERFACE_LEAD':
        return <Tag value="Interface Lead" severity="info" />;
      default:
        return <Tag value={role} />;
    }
  };

  return (
    <Dialog
      header={
        <div className="flex align-items-center gap-2">
          <i className="pi pi-compass text-purple-600 text-xl"></i>
          <div>
            <h3 className="m-0 text-base font-bold text-900">
              Collaboration Hub: Rollen-Pool & Schnittstellen-Mockups (Epic 3)
            </h3>
            <span className="text-xs text-500 font-normal">
              Zentrale Vereinbarungen, Rollen-Vorgaben & interaktive REST-Schnittstellensimulation
            </span>
          </div>
        </div>
      }
      visible={visible}
      style={{ width: '900px', maxWidth: '95vw' }}
      onHide={onHide}
    >
      <TabView className="pt-2">
        {/* TAB 1: ROLLENSPEZIFISCHER DOKUMENTATIONS-POOL */}
        <TabPanel header="Rollen-Dokumentations-Pool" leftIcon="pi pi-users mr-2">
          <div className="flex align-items-center justify-content-between mb-3 flex-wrap gap-2">
            <div className="flex align-items-center gap-2">
              <span className="text-xs font-semibold text-700">Filter nach Rolle:</span>
              <Dropdown
                optionValue="value"
                value={selectedRole}
                optionLabel="label"
                onChange={(e) => setSelectedRole(e.value ?? null)}
                options={[
                  { label: 'Alle Rollen', value: null },
                  { label: 'Solution Architect', value: 'SOLUTION_ARCHITECT' },
                  { label: 'Software Architect', value: 'SOFTWARE_ARCHITECT' },
                  { label: 'Dev Lead', value: 'DEV_LEAD' },
                  { label: 'Lead PO', value: 'LEAD_PO' },
                  { label: 'Interface Lead', value: 'INTERFACE_LEAD' },
                ]}
                placeholder="Rolle wählen"
                className="p-inputtext-sm"
              />
            </div>
            <Button
              label="Neue Rollen-Vorgabe"
              icon="pi pi-plus"
              size="small"
              className="p-button-teal"
              onClick={() => setCreateDocDialog(true)}
            />
          </div>

          {loading ? (
            <div className="text-sm text-500 py-3">Lade Dokumentations-Pool...</div>
          ) : roleDocs.length === 0 ? (
            <div className="text-sm text-500 italic py-4 text-center surface-50 border-round">
              Keine Rollen-Dokumente vorhanden. Hinterlegen Sie verbindliche Architektur- oder PO-Leitlinien.
            </div>
          ) : (
            <div className="flex flex-column gap-3">
              {roleDocs.map((doc) => (
                <Card
                  key={doc.id}
                  className="surface-card border-1 surface-border shadow-none"
                  title={
                    <div className="flex align-items-center justify-content-between text-sm font-bold text-900">
                      <span>{doc.title}</span>
                      <div className="flex align-items-center gap-2">
                        {getRoleBadge(doc.role_type)}
                        <span className="text-xs text-500 font-mono">v{doc.version}</span>
                      </div>
                    </div>
                  }
                >
                  <div className="surface-50 p-3 border-round border-1 surface-border">
                    <MarkdownViewer content={doc.guidelines_markdown} maxHeight="16rem" />
                  </div>
                </Card>
              ))}
            </div>
          )}
        </TabPanel>

        {/* TAB 2: SCHNITTSTELLEN-MOCKUPS & SIMULATION */}
        <TabPanel header="Schnittstellen-Mockups & Simulation" leftIcon="pi pi-link mr-2">
          <div className="flex align-items-center justify-content-between mb-3">
            <span className="text-xs text-600">
              Mock-APIs für parallele Frontend-/Backend-Entwicklung ohne Blockaden
            </span>
            <Button
              label="Neues Mockup anlegen"
              icon="pi pi-plus"
              size="small"
              className="p-button-teal"
              onClick={() => setCreateMockupDialog(true)}
            />
          </div>

          <div className="grid">
            <div className="col-12 md:col-7">
              {mockups.length === 0 ? (
                <div className="text-sm text-500 italic py-4 text-center surface-50 border-round">
                  Keine Schnittstellen-Mockups registriert.
                </div>
              ) : (
                <div className="flex flex-column gap-2">
                  {mockups.map((mock) => (
                    <div
                      key={mock.id}
                      className="p-3 border-round surface-card border-1 surface-border hover:shadow-1 transition-all"
                    >
                      <div className="flex align-items-center justify-content-between mb-1">
                        <span className="font-bold text-sm text-900">{mock.name}</span>
                        <Tag value={mock.http_method} severity="info" />
                      </div>
                      <div className="text-xs font-mono text-purple-700 font-bold mb-1">
                        {mock.endpoint_path}
                      </div>
                      <p className="text-xs text-600 m-0 mb-2">{mock.description}</p>
                      <Button
                        label="Aufruf simulieren"
                        icon="pi pi-play"
                        size="small"
                        outlined
                        className="p-button-sm p-button-teal"
                        onClick={() => handleSimulate(mock.endpoint_path)}
                      />
                    </div>
                  ))}
                </div>
              )}
            </div>

            {/* Simulation Inspector */}
            <div className="col-12 md:col-5">
              <div className="surface-50 p-3 border-round border-1 surface-border h-full flex flex-column">
                <span className="text-xs font-bold text-700 uppercase mb-2">
                  Simulations-Tester & Response-Payload
                </span>
                {simulatingEndpoint ? (
                  <div className="flex-1 flex flex-column">
                    <div className="text-xs font-mono text-500 mb-2">
                      Endpunkt: <span className="text-purple-700 font-bold">{simulatingEndpoint}</span>
                    </div>
                    <pre className="flex-1 bg-gray-900 text-purple-300 p-2 border-round text-xs overflow-auto font-mono m-0">
                      {JSON.stringify(simulationResult, null, 2)}
                    </pre>
                  </div>
                ) : (
                  <div className="text-xs text-500 italic text-center my-auto">
                    Klicken Sie links auf "Aufruf simulieren", um eine API-Antwort in Echtzeit zu prüfen.
                  </div>
                )}
              </div>
            </div>
          </div>
        </TabPanel>
      </TabView>

      {/* CREATE ROLE DOC DIALOG */}
      <Dialog
        header="Neue Rollen-Vorgabe erstellen"
        visible={createDocDialog}
        style={{ width: '450px' }}
        onHide={() => setCreateDocDialog(false)}
        footer={
          <div className="flex justify-content-end gap-2">
            <Button label="Abbrechen" icon="pi pi-times" text onClick={() => setCreateDocDialog(false)} />
            <Button label="Vorgabe speichern" icon="pi pi-check" onClick={handleSaveDoc} />
          </div>
        }
      >
        <div className="flex flex-column gap-3 pt-2">
          <div>
            <label className="text-xs font-semibold text-700 block mb-1">Rolle</label>
            <Dropdown
              value={newDocRole}
              onChange={(e) => setNewDocRole(e.value)}
              options={[
                { label: 'Solution Architect', value: 'SOLUTION_ARCHITECT' },
                { label: 'Software Architect', value: 'SOFTWARE_ARCHITECT' },
                { label: 'Dev Lead', value: 'DEV_LEAD' },
                { label: 'Lead PO', value: 'LEAD_PO' },
                { label: 'Interface Lead', value: 'INTERFACE_LEAD' },
              ]}
              className="w-full"
            />
          </div>
          <div>
            <label className="text-xs font-semibold text-700 block mb-1">Titel</label>
            <InputText
              value={newDocTitle}
              onChange={(e) => setNewDocTitle(e.target.value)}
              placeholder="z.B. API-First & Idempotenz Guidelines"
              className="w-full"
            />
          </div>
          <div>
            <label className="text-xs font-semibold text-700 block mb-1">Markdown-Inhalt</label>
            <InputTextarea
              value={newDocGuidelines}
              onChange={(e) => setNewDocGuidelines(e.target.value)}
              rows={5}
              placeholder="Verbindliche Vorgaben, Definition of Ready, etc."
              className="w-full font-mono text-xs"
            />
          </div>
        </div>
      </Dialog>

      {/* CREATE MOCKUP DIALOG */}
      <Dialog
        header="Neues Schnittstellen-Mockup anlegen"
        visible={createMockupDialog}
        style={{ width: '500px' }}
        onHide={() => setCreateMockupDialog(false)}
        footer={
          <div className="flex justify-content-end gap-2">
            <Button label="Abbrechen" icon="pi pi-times" text onClick={() => setCreateMockupDialog(false)} />
            <Button label="Mockup anlegen" icon="pi pi-check" onClick={handleSaveMockup} />
          </div>
        }
      >
        <div className="flex flex-column gap-3 pt-2">
          <div>
            <label className="text-xs font-semibold text-700 block mb-1">Mockup Name</label>
            <InputText
              value={newMockName}
              onChange={(e) => setNewMockName(e.target.value)}
              placeholder="z.B. Weather Station Telemetry API"
              className="w-full"
            />
          </div>
          <div className="grid">
            <div className="col-4">
              <label className="text-xs font-semibold text-700 block mb-1">Methode</label>
              <Dropdown
                value={newMockMethod}
                onChange={(e) => setNewMockMethod(e.value)}
                options={['GET', 'POST', 'PUT', 'DELETE']}
                className="w-full"
              />
            </div>
            <div className="col-8">
              <label className="text-xs font-semibold text-700 block mb-1">Endpunkt Pfad</label>
              <InputText
                value={newMockPath}
                onChange={(e) => setNewMockPath(e.target.value)}
                placeholder="/api/v1/sensors/telemetry"
                className="w-full"
              />
            </div>
          </div>
          <div>
            <label className="text-xs font-semibold text-700 block mb-1">Beschreibung</label>
            <InputText
              value={newMockDesc}
              onChange={(e) => setNewMockDesc(e.target.value)}
              placeholder="Mockup für Sensor-Telemetrie-Werte"
              className="w-full"
            />
          </div>
          <div>
            <label className="text-xs font-semibold text-700 block mb-1">Response JSON Payload</label>
            <InputTextarea
              value={newMockData}
              onChange={(e) => setNewMockData(e.target.value)}
              rows={4}
              className="w-full font-mono text-xs"
            />
          </div>
        </div>
      </Dialog>
    </Dialog>
  );
};
