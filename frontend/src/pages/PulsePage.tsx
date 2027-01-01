import React, { useEffect, useState } from 'react';
import { Card } from 'primereact/card';
import { InputTextarea } from 'primereact/inputtextarea';
import { Button } from 'primereact/button';
import { Dropdown } from 'primereact/dropdown';
import { Slider } from 'primereact/slider';
import { Tag } from 'primereact/tag';
import { DataTable } from 'primereact/datatable';
import { Column } from 'primereact/column';
import { api } from '../api/client';
import { useNotify } from '../context/ToastContext';
import { TeamPulseFeedback } from '../types';

export const PulsePage: React.FC = () => {
  const notify = useNotify();
  const [role, setRole] = useState('DEVELOPER');
  const [frictionScore, setFrictionScore] = useState<number>(2);
  const [category, setCategory] = useState('AI_PROMPT_DRIFT');
  const [feedbackNotes, setFeedbackNotes] = useState('');
  const [isSubmitting, setIsSubmitting] = useState(false);

  const [summary, setSummary] = useState<any>(null);
  const [loading, setLoading] = useState(true);

  const loadSummary = async () => {
    setLoading(true);
    try {
      const data = await api.getPulseSummary();
      setSummary(data);
    } catch (err) {
      console.error('Failed to load pulse summary', err);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadSummary();
  }, []);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!feedbackNotes.trim()) return;

    setIsSubmitting(true);
    try {
      await api.submitPulseFeedback({
        submitter_role: role,
        friction_score: frictionScore,
        category,
        feedback_notes: feedbackNotes,
      });
      setFeedbackNotes('');
      setFrictionScore(2);
      notify.success('Feedback übermittelt.');
      loadSummary();
    } catch (err: any) {
      notify.error(err.message || 'Fehler beim Übermitteln');
    } finally {
      setIsSubmitting(false);
    }
  };

  const roleOptions = [
    { label: 'Developer / Automator', value: 'DEVELOPER' },
    { label: 'System Architect', value: 'ARCHITECT' },
    { label: 'DevOps / Pi Operator', value: 'OPERATOR' },
    { label: 'Product Owner / Lead', value: 'PRODUCT_OWNER' },
  ];

  const categoryOptions = [
    { label: 'KI-Halluzination / Prompt Drift', value: 'AI_PROMPT_DRIFT' },
    { label: 'YAML & Syntax Reibung', value: 'YAML_SYNTAX' },
    { label: 'Hardware / Sensor Flakiness', value: 'HARDWARE_FLAKY' },
    { label: 'Docker ARM64 / Portainer Reibung', value: 'DOCKER_ARM64' },
    { label: 'Dokumentation & Wissenslücken', value: 'DOCUMENTATION' },
  ];

  const getFrictionColor = (score: number) => {
    if (score <= 2) return 'text-green-600';
    if (score === 3) return 'text-yellow-600';
    return 'text-red-600';
  };

  return (
    <div className="p-2 sm:p-4 max-w-7xl mx-auto flex flex-column gap-3 sm:gap-4">
      {/* Header */}
      <div>
        <span className="text-purple-600 font-semibold text-xs uppercase tracking-wider">BETRIEB</span>
        <h2 className="text-xl font-bold text-900 m-0 mt-1">Team-Puls</h2>
        <p className="text-xs text-500 m-0 mt-1">
          Rückmeldungen zu Reibungspunkten in Workflows, KI-Nutzung und Tooling sammeln und auswerten.
        </p>
      </div>

      <div className="grid">
        {/* Submit Feedback Card */}
        <div className="col-12 lg:col-6">
          <Card title="Feedback einreichen" className="shadow-1 border-1 surface-border h-full">
            <form onSubmit={handleSubmit} className="p-fluid flex flex-column gap-3">
              <div className="field">
                <label className="font-semibold text-xs">Deine Rolle</label>
                <Dropdown
                  value={role}
                  options={roleOptions}
                  onChange={(e) => setRole(e.value)}
                />
              </div>

              <div className="field">
                <label className="font-semibold text-xs">Reibungskategorie</label>
                <Dropdown
                  value={category}
                  options={categoryOptions}
                  onChange={(e) => setCategory(e.value)}
                />
              </div>

              <div className="field">
                <div className="flex justify-content-between align-items-center mb-2">
                  <label className="font-semibold text-xs">Reibungsgrad (Friction Score)</label>
                  <span className={`font-bold text-sm ${getFrictionColor(frictionScore)}`}>
                    {frictionScore} / 5 ({frictionScore <= 2 ? 'Reibungslos' : frictionScore === 3 ? 'Spürbare Reibung' : 'Kritischer Blocker'})
                  </span>
                </div>
                <Slider
                  value={frictionScore}
                  onChange={(e: any) => setFrictionScore(e.value)}
                  min={1}
                  max={5}
                  step={1}
                />
                <div className="flex justify-content-between text-xs text-400 mt-1">
                  <span>1 (Flüssig)</span>
                  <span>3 (Moderat)</span>
                  <span>5 (Blockiert)</span>
                </div>
              </div>

              <div className="field">
                <label className="font-semibold text-xs">Konkreter Erfahrungsbericht / Reibungspunkt</label>
                <InputTextarea
                  value={feedbackNotes}
                  onChange={(e) => setFeedbackNotes(e.target.value)}
                  rows={4}
                  placeholder="Wo traten Verzögerungen auf? Was hat die lokale KI falsch interpretiert? Gab es Probleme beim Flashen oder Container-Build?"
                  required
                />
              </div>

              <Button
                type="submit"
                label="Feedback übermitteln"
                icon="pi pi-send"
                loading={isSubmitting}
              />
            </form>
          </Card>
        </div>

        {/* Pulse Barometer & Metrics */}
        <div className="col-12 lg:col-6">
          <Card title="Puls-Barometer" className="shadow-1 border-1 surface-border h-full">
            <div className="flex flex-column align-items-center justify-content-center py-4">
              <div className="text-xs text-500 font-medium uppercase tracking-wider mb-1">
                Durchschnittlicher Reibungswert
              </div>
              <div className={`text-6xl font-black ${getFrictionColor(Math.round(summary?.average_friction || 1))}`}>
                {summary?.average_friction || '0.0'}
              </div>
              <span className="text-xs text-500 mt-1">
                Basierend auf {summary?.total_entries || 0} Rückmeldungen
              </span>
            </div>

            <div className="border-top-1 surface-border pt-3 mt-3">
              <span className="text-xs font-semibold text-700 block mb-2">Häufigste Reibungsquellen:</span>
              <div className="flex flex-wrap gap-2">
                {summary?.category_distribution &&
                  Object.entries(summary.category_distribution).map(([cat, count]: [string, any]) => (
                    <Tag
                      key={cat}
                      value={`${cat.replace('_', ' ')} (${count})`}
                      severity="secondary"
                    />
                  ))}
              </div>
            </div>
          </Card>
        </div>
      </div>

      {/* Recent Feedbacks Table */}
      <Card title="Letzte Rückmeldungen" className="shadow-1 border-1 surface-border p-0">
        <DataTable
          value={summary?.recent_entries || []}
          loading={loading}
          dataKey="id"
          removableSort
          responsiveLayout="scroll"
          emptyMessage="Noch kein Feedback vorhanden."
          className="p-datatable-sm"
        >
          <Column field="submitter_role" header="Rolle" sortable style={{ width: '150px' }} />
          <Column
            field="friction_score"
            header="Score"
            sortable
            body={(row: TeamPulseFeedback) => (
              <span className={`font-bold ${getFrictionColor(row.friction_score)}`}>
                {row.friction_score} / 5
              </span>
            )}
            style={{ width: '90px' }}
          />
          <Column field="category" header="Kategorie" sortable style={{ width: '180px' }} />
          <Column field="feedback_notes" header="Bericht" />
          <Column
            field="created_at"
            header="Datum"
            sortable
            body={(row: TeamPulseFeedback) => new Date(row.created_at).toLocaleDateString('de-AT')}
            style={{ width: '110px' }}
          />
        </DataTable>
      </Card>
    </div>
  );
};
