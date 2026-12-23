import React, { useState } from 'react';
import { Dialog } from 'primereact/dialog';
import { Button } from 'primereact/button';
import { InputText } from 'primereact/inputtext';
import { InputTextarea } from 'primereact/inputtextarea';
import { Tag } from 'primereact/tag';
import { Card } from 'primereact/card';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import { SpecificationAnalysisResponse } from '../types';

interface SpecificationUploadModalProps {
  visible: boolean;
  onHide: () => void;
  projectId: string;
  projectName: string;
  onStructureCreated: () => void;
}

export const SpecificationUploadModal: React.FC<SpecificationUploadModalProps> = ({
  visible,
  onHide,
  projectId,
  projectName,
  onStructureCreated,
}) => {
  const notify = useNotify();
  const [docTitle, setDocTitle] = useState('');
  const [docText, setDocText] = useState('');
  const [analyzing, setAnalyzing] = useState(false);
  const [result, setResult] = useState<SpecificationAnalysisResponse | null>(null);

  const sampleSpecs = [
    {
      label: 'Beispiel 1: E-Government Bürgerportal (ID Austria, Kataster, SAP)',
      title: 'Lastenheft BürgerPortal Solardach Land Musterland',
      text: `1. Zielsetzung & Geltungsbereich:
Das Vorhaben umfasst die digitale Antragstellung zur Förderung von Solardächern und Fassadenbegrünung. 
Bürger authentifizieren sich via ID Austria (eIDAS). Das System prüft die Identität und liest das bereichsspezifische Personenkennzeichen (bPK) aus.

2. Fachliche Prüfung & Registerabgleich:
Das Vorhaben benötigt eine automatisierte Katasterprüfung über das GIS Musterland. Die Liegenschaftsdaten (Einlagezahl, Grundstücksnummer, Solarpotenzial >15m²) müssen verifiziert werden. Eine Doppelförderung mit Bundesmitteln (KLI.EN) ist durch Datenabgleich auszuschließen.

3. Haushaltsabwicklung & Auszahlung:
Bewilligte Anträge sind an die Landesbuchhaltung (SAP) zu übergeben. Gemäß Steiermärkischer Landeshaushaltsordnung (LHO) ist zwingend eine rechtliche Vier-Augen-Freigabe zwischen Sachbearbeiter und Referatsleitung vor Anweisung der Fördermittel erforderlich.`
    },
    {
      label: 'Beispiel 2: Modulare IoT- & Sensor-Telemetrie',
      title: 'Fachspezifikation IoT Telemetrie & Alarmierung',
      text: `Ziel: Aufbau einer zentralen Erfassungsplattform für Umwelt- und Pegelsensoren.
Eingabedaten: MQTT Broker Ingest, Zeitstempel, Geo-Koordinaten und Messwerte.
Fachlogik: Hysterese- und Schwellenwertprüfung, automatische Notfall-Alarmierung bei Pegelüberschreitung.
Export: Reporting-API für den Landeswarndienst und revisionssicheres Logging.`
    }
  ];

  const handleApplySample = (s: typeof sampleSpecs[0]) => {
    setDocTitle(s.title);
    setDocText(s.text);
  };

  const handleFileUpload = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (file) {
      setDocTitle(file.name.replace(/\.[^/.]+$/, ''));
      const reader = new FileReader();
      reader.onload = (event) => {
        setDocText(event.target?.result as string || '');
      };
      reader.readAsText(file);
    }
  };

  const handleAnalyze = async () => {
    if (!docText.trim()) return;
    setAnalyzing(true);
    try {
      const res = await api.analyzeSpecification(projectId, {
        document_title: docTitle.trim() || 'Fachlastenheft',
        document_text: docText.trim(),
      });
      setResult(res);
      onStructureCreated();
    } catch (err: any) {
      notify.error(`Fehler bei der Lastenheft-Analyse: ${err.message}`);
    } finally {
      setAnalyzing(false);
    }
  };

  const handleClose = () => {
    setResult(null);
    setDocTitle('');
    setDocText('');
    onHide();
  };

  return (
    <Dialog
      header={
        <div className="flex align-items-center gap-2">
          <i className="pi pi-file-import text-purple-600 text-xl" />
          <div>
            <h3 className="m-0 text-base font-bold text-900">
              Lastenheft hochladen & KI-Strukturanalyse
            </h3>
            <span className="text-xs text-500 font-normal">
              Projekt: <b>{projectName}</b>
            </span>
          </div>
        </div>
      }
      visible={visible}
      style={{ width: '90vw', maxWidth: '1400px' }}
      maximizable
      onHide={handleClose}
      footer={
        <div className="flex justify-content-between align-items-center w-full">
          {result ? (
            <span className="text-xs text-green-700 font-bold">
              ✓ {result.created_threads_count} Feature-Threads erfolgreich angelegt!
            </span>
          ) : (
            <span className="text-xs text-500">
              Unterstützt Text, Markdown oder hochgeladene Lastenheft-Dokumente
            </span>
          )}
          <div className="flex gap-2">
            <Button label="Schließen" icon="pi pi-times" text onClick={handleClose} />
            {!result && (
              <Button
                label="Lastenheft analysieren & Threads erstellen"
                icon="pi pi-sparkles"
                className="p-button-teal"
                loading={analyzing}
                disabled={!docText.trim()}
                onClick={handleAnalyze}
              />
            )}
          </div>
        </div>
      }
    >
      {!result ? (
        <div className="flex flex-column gap-3 pt-2">
          {/* Quick Samples */}
          <div className="surface-50 p-3 border-round border-1 surface-border">
            <span className="text-xs font-bold text-700 block mb-2 uppercase">
              Muster-Lastenhefte zur schnellen Demonstration:
            </span>
            <div className="flex flex-wrap gap-2">
              {sampleSpecs.map((s, idx) => (
                <Button
                  key={idx}
                  label={s.label}
                  size="small"
                  outlined
                  className="p-button-sm text-xs"
                  onClick={() => handleApplySample(s)}
                />
              ))}
            </div>
          </div>

          {/* File Upload or Paste */}
          <div className="grid">
            <div className="col-12 md:col-8">
              <label className="text-xs font-semibold text-700 block mb-1">
                Titel des Lastenhefts / Dokuments
              </label>
              <InputText
                value={docTitle}
                onChange={(e) => setDocTitle(e.target.value)}
                placeholder="z.B. Lastenheft Förderportal Solardach v1.2"
                className="w-full text-sm"
              />
            </div>
            <div className="col-12 md:col-4">
              <label className="text-xs font-semibold text-700 block mb-1">
                Datei auswählen (.txt / .md)
              </label>
              <input
                type="file"
                accept=".txt,.md,.json"
                onChange={handleFileUpload}
                className="text-xs w-full mt-1"
              />
            </div>
          </div>

          <div>
            <label className="text-xs font-semibold text-700 block mb-1">
              Lastenheft-Inhalt / Spezifikationstext
            </label>
            <InputTextarea
              value={docText}
              onChange={(e) => setDocText(e.target.value)}
              rows={9}
              placeholder="Fügen Sie hier den Volltext des Fachkonzepts oder Lastenhefts ein..."
              className="w-full font-mono text-xs"
            />
          </div>
        </div>
      ) : (
        /* Result View */
        <div className="flex flex-column gap-3 pt-2">
          <div className="p-3 bg-purple-50 border-1 border-purple-200 border-round">
            <div className="flex align-items-center gap-2 mb-1 text-purple-800 font-bold text-sm">
              <i className="pi pi-check-circle" /> KI-Strukturanalyse abgeschlossen
            </div>
            <p className="text-xs text-purple-900 m-0 leading-relaxed">
              {result.executive_summary}
            </p>
          </div>

          <div>
            <span className="text-xs font-bold text-700 uppercase block mb-2">
              Automatisch abgeleitete Feature-Threads ({result.identified_threads.length}):
            </span>
            <div className="flex flex-column gap-2 max-h-20rem overflow-y-auto pr-1">
              {result.identified_threads.map((th, idx) => (
                <Card
                  key={idx}
                  className="surface-card border-1 surface-border shadow-none"
                  title={
                    <div className="flex justify-content-between align-items-center text-sm font-bold text-900">
                      <span>{th.title}</span>
                      <div className="flex gap-2 align-items-center">
                        <Tag value={`${th.estimated_sp} SP`} severity="info" />
                        <Tag value={th.priority} severity={th.priority === 'CRITICAL' ? 'danger' : 'warning'} />
                      </div>
                    </div>
                  }
                >
                  <p className="text-xs text-700 m-0 mb-2">{th.objective}</p>
                  <div className="surface-50 p-2 border-round border-1 surface-border">
                    <span className="text-xs font-semibold text-600 block mb-1">
                      Abgeleitete Initial-Tasks:
                    </span>
                    <ul className="m-0 pl-3 text-xs text-700">
                      {th.sample_tasks.map((task, tIdx) => (
                        <li key={tIdx}>{task}</li>
                      ))}
                    </ul>
                  </div>
                </Card>
              ))}
            </div>
          </div>
        </div>
      )}
    </Dialog>
  );
};
