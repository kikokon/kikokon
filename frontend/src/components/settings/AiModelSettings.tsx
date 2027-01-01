import { useEffect, useState } from 'react';
import { InputNumber } from 'primereact/inputnumber';
import { InputText } from 'primereact/inputtext';
import { api } from '../../api/client';
import { SettingsCard, useSettingsForm } from './settingsForm';

export function AiModelSettings() {
  const { form, setForm } = useSettingsForm();
  const [litellmModelOptions, setLitellmModelOptions] = useState<string[]>([]);

  useEffect(() => {
    if (typeof api.getLiteLLMModels !== 'function') return;
    api.getLiteLLMModels().then((result) => setLitellmModelOptions(result.models || [])).catch(() => setLitellmModelOptions([]));
  }, []);

  return (
    <>
      <SettingsCard title="Budget und Modelle" subTitle="Token-Budget, Kosten und LiteLLM-Modelle">
        <div>
          <label htmlFor="max_context_tokens" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Max. Kontext-Budget (Tokens)
          </label>
          <InputNumber
            inputId="max_context_tokens"
            value={form.max_context_tokens ?? 60000}
            onValueChange={(e) => setForm((prev) => ({ ...prev, max_context_tokens: e.value ?? 60000 }))}
            min={1000}
            max={2000000}
            step={5000}
            useGrouping
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
        </div>
        <div>
          <label htmlFor="cost_per_1k" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Geschätzte Kosten pro 1.000 Tokens (EUR)
          </label>
          <InputNumber
            inputId="cost_per_1k"
            value={form.cost_per_1k_tokens_eur ?? 0.012}
            onValueChange={(e) => setForm((prev) => ({ ...prev, cost_per_1k_tokens_eur: e.value ?? 0.012 }))}
            min={0}
            max={10}
            minFractionDigits={3}
            maxFractionDigits={4}
            step={0.001}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
        </div>
        <div>
          <label htmlFor="litellm_default_model" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Standard-Modell (LiteLLM)
          </label>
          <InputText
            id="litellm_default_model"
            list="litellm-model-aliases"
            value={form.litellm_default_model ?? ''}
            onChange={(e) => setForm((prev) => ({ ...prev, litellm_default_model: e.target.value }))}
            placeholder="z. B. bedrock/anthropic.claude-3-5-sonnet"
            style={{ width: '100%' }}
          />
          <datalist id="litellm-model-aliases">
            {litellmModelOptions.map((model) => <option key={model} value={model} />)}
          </datalist>
        </div>
        <div>
          <label htmlFor="litellm_audit_model" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Vier-Augen-Audit-Modell (LiteLLM)
          </label>
          <InputText
            id="litellm_audit_model"
            list="litellm-model-aliases-audit"
            value={form.litellm_audit_model ?? ''}
            onChange={(e) => setForm((prev) => ({ ...prev, litellm_audit_model: e.target.value }))}
            placeholder="z. B. bedrock/anthropic.claude-3-5-sonnet"
            style={{ width: '100%' }}
          />
          <datalist id="litellm-model-aliases-audit">
            {litellmModelOptions.map((model) => <option key={model} value={model} />)}
          </datalist>
        </div>
        <div>
          <label htmlFor="prompt_retention_days" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Prompt-Historie Aufbewahrung (Tage, 0 = unbegrenzt)
          </label>
          <InputNumber
            inputId="prompt_retention_days"
            value={form.prompt_retention_days ?? 90}
            onValueChange={(e) => setForm((prev) => ({ ...prev, prompt_retention_days: e.value ?? 90 }))}
            min={0}
            max={3650}
            step={30}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
        </div>
      </SettingsCard>

      <SettingsCard title="Umfang der Prompts" subTitle="Was die KI höchstens mitbekommt">
        <div>
          <label htmlFor="ai_prompt_blocker_results_max" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            KI-Läufe: Ergebnisse erledigter Vorgänger-Tasks im Prompt (Anzahl, 0 = aus)
          </label>
          <InputNumber
            inputId="ai_prompt_blocker_results_max"
            value={form.ai_prompt_blocker_results_max ?? 3}
            onValueChange={(e) => setForm((prev) => ({ ...prev, ai_prompt_blocker_results_max: e.value ?? 3 }))}
            min={0}
            max={10}
            step={1}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
          <small className="text-600">Hat ein Task auf andere gewartet (Beziehung „blockiert“) und sind diese erledigt, gehen deren Kommentare und das Ergebnis ihres letzten KI-Laufs als Kontext mit.</small>
        </div>
        <div>
          <label htmlFor="ai_prompt_blocker_result_chars" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            KI-Läufe: Zeichen je Vorgänger-Task im Prompt
          </label>
          <InputNumber
            inputId="ai_prompt_blocker_result_chars"
            value={form.ai_prompt_blocker_result_chars ?? 2000}
            onValueChange={(e) => setForm((prev) => ({ ...prev, ai_prompt_blocker_result_chars: e.value ?? 2000 }))}
            min={300}
            max={8000}
            step={100}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
        </div>
        <div>
          <label htmlFor="skill_instruction_max_chars" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            KI-Skills: Länge einer Anweisung (Zeichen, höchstens)
          </label>
          <InputNumber
            inputId="skill_instruction_max_chars"
            value={form.skill_instruction_max_chars ?? 6000}
            onValueChange={(e) => setForm((prev) => ({ ...prev, skill_instruction_max_chars: e.value ?? 6000 }))}
            min={200}
            max={40000}
            step={500}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
          <small className="text-600">
            Die Anweisung eines Skills geht in jeden KI-Auftrag, der ihn nutzt. Die Grenze gilt beim Anlegen, Ändern und
            Importieren (AI Studio, Reiter „Skills“).
          </small>
        </div>
        <div>
          <label htmlFor="code_map_max_files" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Code-Karte: Maximal gecachte Dateien pro Projekt-Scan
          </label>
          <InputNumber
            inputId="code_map_max_files"
            value={form.code_map_max_files ?? 5000}
            onValueChange={(e) => setForm((prev) => ({ ...prev, code_map_max_files: e.value ?? 5000 }))}
            min={100}
            max={50000}
            step={500}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
        </div>
      </SettingsCard>

      <SettingsCard title="Anhänge und Kommentare">
        <div>
          <label htmlFor="ai_attachments_max_count" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            KI-Läufe: Maximale Bildanhänge pro Lauf (0 = keine)
          </label>
          <InputNumber
            inputId="ai_attachments_max_count"
            value={form.ai_attachments_max_count ?? 10}
            onValueChange={(e) => setForm((prev) => ({ ...prev, ai_attachments_max_count: e.value ?? 10 }))}
            min={0}
            max={50}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
          <small style={{ color: 'var(--text-color-secondary)' }}>
            Bilder aus Task, Thread oder Ticket werden als Dateien zum Worker übertragen.
          </small>
        </div>
        <div>
          <label htmlFor="ai_attachments_max_mb" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            KI-Läufe: Maximale Größe aller Bildanhänge (MB)
          </label>
          <InputNumber
            inputId="ai_attachments_max_mb"
            value={form.ai_attachments_max_mb ?? 20}
            onValueChange={(e) => setForm((prev) => ({ ...prev, ai_attachments_max_mb: e.value ?? 20 }))}
            min={1}
            max={100}
            suffix=" MB"
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
        </div>
        <div>
          <label htmlFor="comment_ai_timeout_seconds" style={{ display: 'block', fontWeight: 600, fontSize: '0.85rem', marginBottom: '0.35rem' }}>
            Kommentar-Mentions (@antigravity / @claude): Timeout (Sekunden)
          </label>
          <InputNumber
            inputId="comment_ai_timeout_seconds"
            value={form.comment_ai_timeout_seconds ?? 240}
            onValueChange={(e) => setForm((prev) => ({ ...prev, comment_ai_timeout_seconds: e.value ?? 240 }))}
            min={30}
            max={900}
            step={30}
            style={{ width: '100%' }}
            inputStyle={{ width: '100%' }}
          />
          <small className="text-600">Maximale Antwortzeit für Worker-CLIs im Kommentarstream (Standard: 240 s).</small>
        </div>
      </SettingsCard>
    </>
  );
}
