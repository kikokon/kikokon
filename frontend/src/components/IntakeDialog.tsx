import React, { useState } from 'react';
import { Dialog } from 'primereact/dialog';
import { Button } from 'primereact/button';
import { InputText } from 'primereact/inputtext';
import { InputTextarea } from 'primereact/inputtextarea';
import { Dropdown } from 'primereact/dropdown';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import { MarkdownViewer } from './MarkdownViewer';
import { IntakeChatResponse } from '../types';

interface IntakeDialogProps {
  visible: boolean;
  onHide: () => void;
  onProjectCreated: () => void;
}

export const IntakeDialog: React.FC<IntakeDialogProps> = ({ visible, onHide, onProjectCreated }) => {
  const notify = useNotify();
  const [customerName, setCustomerName] = useState('');
  const [userMessage, setUserMessage] = useState('');
  const [loading, setLoading] = useState(false);
  const [intakeResult, setIntakeResult] = useState<IntakeChatResponse | null>(null);

  // Formular zur Übernahme
  const [projectName, setProjectName] = useState('');
  const [needsSummary, setNeedsSummary] = useState('');
  const [targetObjective, setTargetObjective] = useState('');
  const [portfolioPrio, setPortfolioPrio] = useState('MEDIUM');
  const [budgetSp, setBudgetSp] = useState(25);
  const [converting, setConverting] = useState(false);

  const handleChat = async () => {
    if (!userMessage.trim()) return;
    setLoading(true);
    try {
      const res = await api.chatIntake({
        customer_name: customerName,
        user_message: userMessage,
      });
      setIntakeResult(res);
      setProjectName(res.extracted_title || 'Neues Kundenprojekt');
      setNeedsSummary(res.extracted_needs || userMessage);
      setTargetObjective(res.extracted_objective || userMessage);
      setBudgetSp(res.suggested_budget_sp || 25);
    } catch (err: any) {
      notify.error(`Fehler beim KI-Intake: ${err.message}`);
    } finally {
      setLoading(false);
    }
  };

  const handleConvert = async () => {
    if (!projectName.trim()) return;
    setConverting(true);
    try {
      await api.convertIntakeToProject({
        project_name: projectName,
        customer_name: customerName || 'Kunde',
        needs_summary: needsSummary,
        target_objective: targetObjective,
        portfolio_prio: portfolioPrio,
        allocated_budget_sp: budgetSp,
      });
      onProjectCreated();
      onHide();
      // Reset
      setIntakeResult(null);
      setUserMessage('');
      setCustomerName('');
    } catch (err: any) {
      notify.error(`Fehler bei Projektumwandlung: ${err.message}`);
    } finally {
      setConverting(false);
    }
  };

  return (
    <Dialog
      header={
        <div className="flex align-items-center gap-2">
          <i className="pi pi-compass text-purple-600" />
          <span>Kunden-Vorhaben-Intake mit KI (PRM)</span>
        </div>
      }
      visible={visible}
      style={{ width: '90vw', maxWidth: '1300px' }}
      maximizable
      modal
      onHide={onHide}
    >
      <div className="flex flex-column gap-3 py-2">
        {!intakeResult ? (
          <div>
            <p className="text-sm text-600 m-0 mb-3">
              Kunden und Stakeholder können hier ihre Ausgangssituation, Probleme und Wünsche formulieren.
              Die KI strukturiert das Vorhaben und bereitet es für den Portfoliomanager vor.
            </p>

            <div className="flex flex-column gap-3">
              <div>
                <label className="block text-xs font-bold mb-1 uppercase tracking-wider text-500">
                  Auftraggeber / Kunde *
                </label>
                <InputText
                  className="w-full"
                  placeholder="z. B. Stadtwerke Smart Energy, Dr. Müller, Vertriebsleitung"
                  value={customerName}
                  onChange={(e) => setCustomerName(e.target.value)}
                />
              </div>

              <div>
                <label className="block text-xs font-bold mb-1 uppercase tracking-wider text-500">
                  Ausgangssituation & Bedürfnisse (Freitext) *
                </label>
                <InputTextarea
                  className="w-full"
                  rows={5}
                  placeholder="Beschreibe, was gelöst werden soll: z. B. 'Wir möchten PV-Überschuss intelligent an 4 Wallboxen verteilen, damit der Hausanschluss nie überlastet wird. Daten sollen in ein Dashboard fließen...'"
                  value={userMessage}
                  onChange={(e) => setUserMessage(e.target.value)}
                />
              </div>

              <div className="flex justify-content-end gap-2 mt-2">
                <Button label="Abbrechen" className="p-button-text" onClick={onHide} />
                <Button
                  label="Vorhaben durch KI strukturieren"
                  icon="pi pi-sparkles"
                  loading={loading}
                  onClick={handleChat}
                />
              </div>
            </div>
          </div>
        ) : (
          <div className="flex flex-column gap-3">
            {/* KI Analyse Box */}
            <div className="p-3 border-round bg-purple-50 border-1 border-purple-200 text-purple-900 text-sm">
              <span className="font-bold block mb-1">🤖 KI-Intake-Strukturierung:</span>
              <MarkdownViewer content={intakeResult.ai_reply} maxHeight="18rem" />
            </div>

            <div className="surface-card p-3 border-round border-1 surface-border flex flex-column gap-3">
              <span className="text-xs font-bold text-700 uppercase tracking-wider">
                Portfoliomanager-Freigabe & Umwandlung in Projekt
              </span>

              <div>
                <label className="block text-xs font-semibold mb-1">Verbindlicher Projektname</label>
                <InputText
                  className="w-full"
                  value={projectName}
                  onChange={(e) => setProjectName(e.target.value)}
                />
              </div>

              <div className="grid">
                <div className="col-6">
                  <label className="block text-xs font-semibold mb-1">Portfolio-Priorität</label>
                  <Dropdown
                    className="w-full"
                    value={portfolioPrio}
                    options={[
                      { label: 'Niedrig', value: 'LOW' },
                      { label: 'Mittel', value: 'MEDIUM' },
                      { label: 'Hoch', value: 'HIGH' },
                      { label: 'Strategisch (Prio 1)', value: 'STRATEGIC' },
                    ]}
                    onChange={(e) => setPortfolioPrio(e.value)}
                  />
                </div>
                <div className="col-6">
                  <label className="block text-xs font-semibold mb-1">Initial-Budget (Story Points)</label>
                  <InputText
                    type="number"
                    className="w-full"
                    value={String(budgetSp)}
                    onChange={(e) => setBudgetSp(Number(e.target.value))}
                  />
                </div>
              </div>

              <div>
                <label className="block text-xs font-semibold mb-1">Projektziel für KI & Entwicklung</label>
                <InputTextarea
                  className="w-full"
                  rows={3}
                  value={targetObjective}
                  onChange={(e) => setTargetObjective(e.target.value)}
                />
              </div>
            </div>

            <div className="flex justify-content-between align-items-center mt-2">
              <Button
                label="Zurück zum Entwurf"
                icon="pi pi-arrow-left"
                className="p-button-text p-button-sm"
                onClick={() => setIntakeResult(null)}
              />
              <Button
                label="In Portfolio übernehmen & Projekt starten"
                icon="pi pi-check"
                loading={converting}
                onClick={handleConvert}
              />
            </div>
          </div>
        )}
      </div>
    </Dialog>
  );
};
